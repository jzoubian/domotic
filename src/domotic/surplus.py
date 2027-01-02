"""Excédent solaire mesuré par les compteurs Zélec : production moins maison.

Physique de la mesure : le compteur de consommation voit la maison et le ballon.
Shelly fermé, on retire la puissance du ballon, sinon la chauffe effacerait
l'excédent qui la justifie. Un relevé trop faible pour contenir le ballon prouve
que le thermostat a coupé : rien n'est alors retiré. Si la maison consomme assez
pour masquer cette coupure, l'excédent est surestimé, sans conséquence : le
Shelly reste fermé sur un ballon qui ne consomme rien.

La moyenne sur `surplus_window` absorbe les pointes de la maison et les passages
de nuages. Relevés absents, trop vieux ou incomplets : `SurplusError`, et le
contrôleur renonce à la chauffe solaire. La chauffe de nuit n'en dépend pas.

`measure` est pure ; `read` lit les bases, en lecture seule.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from domotic import zelec
from domotic.config import Config
from domotic.estimate import read_only
from domotic.journal import closed_periods
from domotic.water_heater import Surplus
from domotic.zelec import Sample

# Part de la puissance du ballon sous laquelle un relevé exclut qu'il chauffe. La
# marge couvre l'incertitude sur cette puissance et l'arrondi à l'impulsion (60 W sur 1 min).
_HEATING_SHARE = 0.75


class SurplusError(Exception):
    """Excédent inconnu."""


def measure(load: list[Sample], solar: list[Sample], closed: list[tuple[datetime, datetime]],
            heater_power_w: float, now: datetime, window: timedelta, min_coverage: float,
            max_age: timedelta) -> Surplus:
    """Moyennes sur la fenêtre qui finit au dernier relevé commun aux deux compteurs."""
    if not load or not solar:
        raise SurplusError("aucun relevé récent")
    until = min(load[-1].end, solar[-1].end)
    if now - until > max_age:
        raise SurplusError(f"dernier relevé vieux de {(now - until) / timedelta(minutes=1):.0f} min")

    def inside(samples: list[Sample]) -> list[Sample]:
        return [s for s in samples if until - window <= s.start and s.end <= until]

    def mean_w(samples: list[Sample], watts: list[float]) -> float:
        seconds = sum(s.duration_s for s in samples)
        if seconds < min_coverage * window.total_seconds():
            raise SurplusError("relevés incomplets")
        return sum(w * s.duration_s for w, s in zip(watts, samples)) / seconds

    consumed, produced = inside(load), inside(solar)
    if not any(s.wh for s in consumed):  # une maison ne descend jamais à 0 W
        raise SurplusError("compteur de consommation muet")
    kept, house = [], []
    for s in consumed:
        if any(start <= s.start and s.end <= end for start, end in closed):
            heating = s.watts >= _HEATING_SHARE * heater_power_w
            kept.append(s)
            house.append(max(0.0, s.watts - heater_power_w) if heating else s.watts)
        elif not any(s.start < end and start < s.end for start, end in closed):
            kept.append(s)
            house.append(s.watts)
        # Sinon le relevé est à cheval sur une manœuvre du Shelly : écarté.
    return Surplus(mean_w(produced, [s.watts for s in produced]), mean_w(kept, house), heater_power_w, until)


def heater_power_w(cfg: Config) -> float:
    """Puissance du ballon : dernière prévision de 6h (mesurée la nuit), sinon le réglage."""
    try:
        with closing(read_only(cfg.estimate_store)) as db:
            row = db.execute("SELECT heater_power_w FROM prediction WHERE heater_power_w IS NOT NULL"
                             " ORDER BY day DESC LIMIT 1").fetchone()
    except sqlite3.Error:  # base absente avant la première estimation, ou illisible
        row = None
    return row[0] if row else cfg.heater.heater_power_w


def read(cfg: Config, journal: sqlite3.Connection, now: datetime) -> Surplus:
    since = now - cfg.surplus_window - cfg.surplus_max_age
    try:
        with closing(read_only(cfg.meter_store)) as db:
            load, solar = (zelec.samples(db, meter, since, now) for meter in (zelec.CONSUMPTION, zelec.PRODUCTION))
        # dry_run=False : en simulation, le ballon n'est pas commandé et rien n'est à retirer.
        closed = closed_periods(journal, since, now, cfg.period_s, dry_run=False)
    except sqlite3.Error as exc:
        raise SurplusError(str(exc)) from exc
    return measure(load, solar, closed, heater_power_w(cfg), now,
                   cfg.surplus_window, cfg.surplus_min_coverage, cfg.surplus_max_age)
