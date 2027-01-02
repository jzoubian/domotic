"""Décision de chauffe du ballon d'eau chaude.

Physique du système : le Shelly commande seul la bobine du contacteur triphasé
du ballon. Il ferme en journée quand l'excédent solaire mesuré rend la chauffe
moins chère que la nuit suivante. Les heures creuses complètent ce qui manque
pour atteindre le temps de chauffe visé, le plus tard possible : l'eau est
chaude le matin et refroidit moins longtemps. Une fois ce temps atteint, la
chauffe solaire s'arrête aussi : le surplus reste disponible pour la vente ou un
autre usage. Le cumul repart de zéro à `heating_day_start`.

Le thermostat du ballon coupe de lui-même quand l'eau est chaude ; ce module
n'a donc pas besoin de connaître la température.

Coût de la chauffe en journée : la maison consomme d'abord la production, le
ballon prend l'excédent, qui n'est alors plus vendu, et complète au réseau. La
chauffe vaut le coup si
    (ballon - excédent) x prix HP + excédent x rachat < ballon x prix HC.

Règle de sûreté : toute incertitude (heure non vérifiée, mesure absente ou
périmée, couleur Tempo inconnue en période Tempo) ouvre le Shelly, et aucune
chauffe automatique en heures pleines un jour rouge. Seule la commande manuelle
passe outre : c'est le secours quand l'automatisme ne peut pas chauffer.

Ce module est pur : pas d'entrée-sortie, l'heure est fournie par l'appelant
(en UTC), ce qui le rend entièrement testable.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from enum import Enum
from zoneinfo import ZoneInfo

from domotic.manual import Manual


class Tempo(Enum):
    BLUE = "bleu"
    WHITE = "blanc"
    RED = "rouge"
    UNKNOWN = "inconnu"


@dataclass(frozen=True)
class PvReading:
    """Production photovoltaïque telle que remontée par l'Envoy ; affichage seulement."""

    watts: float
    report_time: datetime  # UTC : dernière remontée d'un micro-onduleur


@dataclass(frozen=True)
class Surplus:
    """Bilan mesuré par les compteurs, moyenné sur `surplus_window`."""

    production_w: float
    house_w: float  # consommation sans le ballon
    heater_power_w: float  # puissance du ballon retenue pour le calcul
    until: datetime  # UTC : fin du dernier relevé

    @property
    def watts(self) -> float:
        """Négatif si la maison achète."""
        return self.production_w - self.house_w


@dataclass(frozen=True)
class Tariff:
    """Prix d'achat d'une couleur Tempo, en centimes d'euro TTC par kWh."""

    offpeak: float
    peak: float

    def __post_init__(self) -> None:
        if not (self.offpeak > 0 and self.peak > 0):
            raise ValueError("les prix doivent être positifs")


@dataclass(frozen=True)
class OffPeakRange:
    """Plage d'heures creuses en heure locale ; peut passer minuit."""

    start: time
    end: time

    @property
    def minutes(self) -> float:
        return (_minutes(self.end) - _minutes(self.start)) % 1440

    def contains(self, local: time, margin_min: float) -> bool:
        elapsed = (_minutes(local) - _minutes(self.start)) % 1440
        return margin_min <= elapsed < self.minutes - margin_min


def _minutes(t: time) -> float:
    return t.hour * 60 + t.minute + t.second / 60


@dataclass(frozen=True)
class Params:
    heater_power_w: float  # réglage, tant que les compteurs ne l'ont pas mesurée
    hysteresis_w: float  # excédent demandé au-delà du minimum pour démarrer
    prices: dict[Tempo, Tariff]  # bleu, blanc, rouge
    resale: float  # prix de rachat du surplus, en centimes d'euro par kWh
    offpeak: tuple[OffPeakRange, ...]
    offpeak_margin: timedelta  # retirée au début et à la fin de chaque plage
    heating_target: timedelta  # temps de chauffe par journée de chauffe : départ de l'ajustement quotidien (`estimate.py`)
    heating_step: timedelta  # ajustement quotidien ; zéro : temps de chauffe fixe
    heating_floor: timedelta  # l'ajustement ne descend pas plus bas
    heating_day_start: time  # heure locale de remise à zéro du cumul
    change_interval: timedelta  # entre deux changements d'état
    max_report_age: timedelta  # remontée Enphase, affichage seulement
    window_start: time  # heure locale
    window_end: time  # heure locale
    unknown_tempo_is_red_months: frozenset[int]
    timezone: ZoneInfo

    def __post_init__(self) -> None:
        if not self.hysteresis_w > 0:
            raise ValueError("hysteresis_w doit être > 0")
        if not self.heater_power_w > 0:
            raise ValueError("heater_power_w doit être > 0")
        if not self.resale >= 0:
            raise ValueError("le prix de rachat doit être >= 0")
        for r in self.offpeak:
            if r.minutes <= 2 * self._margin_min:
                raise ValueError("plage d'heures creuses plus courte que ses marges")
        if not self.heating_target > timedelta(0):
            raise ValueError("heating_target_min doit être > 0")
        if not self.heating_step >= timedelta(0):
            raise ValueError("heating_step_min doit être >= 0")
        if not timedelta(0) < self.heating_floor <= self.heating_target:
            raise ValueError("heating_floor_min doit être > 0 et au plus heating_target_min")
        if not self.window_start < self.window_end:
            raise ValueError("window_start doit précéder window_end")

    @property
    def _margin_min(self) -> float:
        return self.offpeak_margin.total_seconds() / 60

    def bounded_target(self, target: timedelta) -> timedelta:
        """Entre le plancher et ce que les heures creuses peuvent fournir sans soleil."""
        night = sum((timedelta(minutes=r.minutes) - 2 * self.offpeak_margin for r in self.offpeak), timedelta())
        return max(self.heating_floor, min(target, max(night, self.heating_target)))

    def is_offpeak(self, local: time) -> bool:
        return any(r.contains(local, self._margin_min) for r in self.offpeak)

    def heating_day(self, now: datetime) -> tuple[datetime, datetime]:
        """Début et fin (UTC) de la journée de chauffe en cours."""
        local = now.astimezone(self.timezone)
        first = local.date() - timedelta(days=local.time() < self.heating_day_start)
        return (self._utc(first, self.heating_day_start),
                self._utc(first + timedelta(days=1), self.heating_day_start))

    def night_start(self, now: datetime, heated: timedelta, target: timedelta) -> datetime | None:
        """Début (UTC) le plus tardif pour finir la chauffe en heures creuses ; None si rien ne manque.

        Si les heures creuses ne suffisent pas, c'est leur début.
        """
        missing = target - heated
        if missing <= timedelta(0):
            return None
        start = None
        for begin, end in reversed(self._offpeak_periods(now)):
            start = max(begin, end - missing)
            missing -= end - start
            if missing <= timedelta(0):
                break
        return start

    def _offpeak_periods(self, now: datetime) -> list[tuple[datetime, datetime]]:
        """Heures creuses (UTC), marges retirées, de la journée de chauffe en cours."""
        day_start, day_end = self.heating_day(now)
        first = day_start.astimezone(self.timezone).date()
        periods = []
        for r in self.offpeak:
            for offset in (-1, 0, 1):
                day = first + timedelta(days=offset)
                begin = self._utc(day, r.start) + self.offpeak_margin
                end = self._utc(day + timedelta(days=r.end <= r.start), r.end) - self.offpeak_margin
                begin, end = max(begin, day_start), min(end, day_end)
                if begin < end:
                    periods.append((begin, end))
        return sorted(periods)

    def _utc(self, day, local: time) -> datetime:
        return datetime.combine(day, local, self.timezone).astimezone(timezone.utc)

    def required_surplus_w(self, tempo: Tempo, heater_power_w: float) -> float:
        """Excédent à partir duquel chauffer coûte moins cher qu'en heures creuses ; infini si jamais."""
        if tempo is Tempo.UNKNOWN:  # hors période rouge : le plus exigeant des deux
            return max(self.required_surplus_w(t, heater_power_w) for t in (Tempo.BLUE, Tempo.WHITE))
        price = self.prices[tempo]
        if self.resale >= price.offpeak:
            return math.inf  # vendre le surplus et chauffer la nuit rapporte toujours plus
        if price.peak <= price.offpeak:
            return 0.0
        return heater_power_w * (price.peak - price.offpeak) / (price.peak - self.resale)

    def is_red(self, tempo: Tempo, local: datetime) -> bool:
        return tempo is Tempo.RED or (tempo is Tempo.UNKNOWN and local.month in self.unknown_tempo_is_red_months)


@dataclass(frozen=True)
class Decision:
    on: bool
    reason: str


def _require_utc(now: datetime) -> None:
    # Les durées sont calculées en UTC : une soustraction de datetimes locales
    # partageant le même tzinfo ignorerait les changements d'heure.
    if now.tzinfo is None or now.utcoffset() != timedelta(0):
        raise ValueError("now doit être une datetime UTC")


class WaterHeaterController:
    def __init__(self, params: Params, now: datetime) -> None:
        _require_utc(now)
        self.params = params
        self.on = False
        # La durée minimale d'arrêt s'applique dès le démarrage.
        self.since = now
        self._night = False  # chauffe en heures creuses commencée
        self._solar = False  # la marche en cours vient-elle du soleil ?

    def step(self, now: datetime, surplus: Surplus | None, tempo: Tempo, *,
             clock_ok: bool, heated: timedelta, target: timedelta, manual: Manual | None = None) -> Decision:
        """`heated` : temps de chauffe déjà cumulé depuis le début de la journée de chauffe ; `target` : temps visé."""
        _require_utc(now)
        self._night = self._night_due(now, heated, target)
        decision = self._without_sun(now, clock_ok, manual)
        if decision is not None:
            self._solar = False
            return decision
        if self.on and not self._solar:
            # Fin des heures creuses ou d'une chauffe forcée : la durée minimale de
            # marche ne protège que la chauffe solaire.
            self._set(False, now, "")
        decision = self._sun(now, surplus, tempo, heated >= target)
        self._solar = decision.on
        return decision

    def _night_due(self, now: datetime, heated: timedelta, target: timedelta) -> bool:
        if not self.params.is_offpeak(now.astimezone(self.params.timezone).time()):
            return False
        start = self.params.night_start(now, heated, target)
        # Une fois commencée, la chauffe continue : à chaque cycle, `start` avance
        # avec le cumul et reste à quelques secondes de `now`.
        return start is not None and (self._night or now >= start)

    def _without_sun(self, now: datetime, clock_ok: bool, manual: Manual | None) -> Decision | None:
        """Décisions qui ne dépendent pas de l'excédent ; None si c'est au soleil de décider."""
        if manual is not None:
            return self._set(manual.on, now, "chauffe forcée" if manual.on else "arrêt forcé")
        if not clock_ok:
            return self._set(False, now, "heure non vérifiée (NTP)")
        if self._night:
            return self._set(True, now, "heures creuses")
        return None

    def _sun(self, now: datetime, surplus: Surplus | None, tempo: Tempo, reached: bool) -> Decision:
        blocked = self._blocking_reason(now, surplus, tempo, reached)
        if blocked is not None:
            return self._set(False, now, blocked)
        assert surplus is not None  # garanti par _blocking_reason

        p = self.params
        required = p.required_surplus_w(tempo, surplus.heater_power_w)
        settled = now - self.since >= p.change_interval
        if self.on:
            if surplus.watts >= required:
                return Decision(True, "excédent suffisant")
            if not settled:
                return Decision(True, "excédent bas, durée minimale de marche non atteinte")
            return self._set(False, now, f"excédent {surplus.watts:.0f} W sous le minimum")
        # L'excédent est déjà une moyenne sur `surplus_window` : pas d'autre confirmation.
        if surplus.watts < required + p.hysteresis_w:
            return Decision(False, "excédent insuffisant")
        if not settled:
            return Decision(False, "durée minimale d'arrêt non atteinte")
        return self._set(True, now, f"excédent {surplus.watts:.0f} W au-dessus du seuil de marche")

    def _blocking_reason(self, now: datetime, surplus: Surplus | None, tempo: Tempo, reached: bool) -> str | None:
        p = self.params
        local = now.astimezone(p.timezone)
        if not (p.window_start <= local.time() < p.window_end):
            return "hors plage solaire"
        if tempo is Tempo.RED:
            return "jour rouge"
        if p.is_red(tempo, local):
            return "couleur Tempo inconnue en période Tempo"
        if reached:
            return "temps de chauffe atteint"
        if surplus is None:
            return "excédent inconnu (compteurs)"
        return None

    def _set(self, on: bool, now: datetime, reason: str) -> Decision:
        if on != self.on:
            self.on = on
            self.since = now
        return Decision(on, reason)
