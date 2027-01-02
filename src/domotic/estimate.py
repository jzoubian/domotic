"""Estimation du chauffe-eau d'après le compteur de consommation.

Physique de la mesure : le compteur voit la maison entière. La résistance du
ballon tire une puissance constante, de l'eau froide à l'eau chaude : sa chauffe
est un créneau, une marche montante quand le Shelly se ferme, une descendante de
même taille quand le thermostat coupe. Le niveau entre les deux ne prouve rien :
une voiture en charge tire presque autant que le ballon. Pour chaque fermeture
(lue dans le journal du contrôleur), on cherche donc la marche descendante :

- de la taille du ballon, au plus `max_heating` après la fermeture (ballon froid) ;
- qui n'est pas la fin d'un appareil démarré pendant la chauffe.

Aucune ou plusieurs candidates, ou fermeture brouillée par un autre appareil :
la journée n'est pas mesurée, plutôt que devinée.

Une journée de chauffe (de 6h à 6h) donne ainsi le temps de chauffe effectif,
soleil et nuit. Si le thermostat n'a pas coupé avant la dernière ouverture du
Shelly, le ballon aurait pu chauffer plus : ce temps est un minimum.

La puissance prévue du ballon est la médiane des marches montantes, de jour comme
de nuit : elle n'exige pas que la coupure du thermostat soit identifiée. Le
contrôleur la lit (`surplus.py`). Le temps de chauffe prévu, moyenne des
dernières mesures valides, n'est qu'affiché.

Le temps de chauffe visé, lui, est appliqué (`target.py`). Il s'ajuste d'un pas par
jour selon une seule question : le ballon chauffait-il encore quand le Shelly s'est
ouvert ? L'instant étant connu, la réponse est plus sûre que l'heure de la coupure.

`measure_day`, `predict`, `thermostat_cut` et `next_target` sont pures ; `run` lit et écrit les bases.
"""

from __future__ import annotations

import argparse
import logging
import sqlite3
import statistics
import tomllib
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from domotic import config, energy, zelec
from domotic.journal import closed_periods
from domotic.water_heater import Params, Tempo
from domotic.zelec import Sample

log = logging.getLogger("domotic.estimate")

Period = tuple[datetime, datetime]

_SIDE = 4  # relevés de chaque côté d'une marche ; leur médiane ignore une pointe d'une minute
_STEP_TOLERANCE = 0.15  # écart relatif entre une marche et la puissance du ballon
_EDGE_SHARE = 0.6  # à l'ouverture, marche minimale prouvant que le ballon chauffait encore
_APPLIANCE_SHARE = 0.7  # un appareil peut s'arrêter un peu plus haut qu'il n'a démarré
_NO_STEP_SHARE = 0.25  # à l'ouverture, marche trop petite pour être l'arrêt du ballon
_TARGET_TOLERANCE = timedelta(minutes=5)  # écart entre temps visé et temps Shelly fermé (cycles, redémarrage)
_SAME_RUN = timedelta(minutes=5)  # redémarrage du contrôleur : une seule chauffe
# Part de la puissance du ballon sous laquelle un relevé exclut qu'il chauffe. La
# marge couvre l'incertitude sur cette puissance et l'arrondi à l'impulsion (60 W sur 1 min).
HEATING_SHARE = 0.75
_SHORTEST_RUN = timedelta(minutes=3)  # plus court : aucun relevé entièrement dedans


@dataclass(frozen=True)
class EstimateConfig:
    text: str
    hash: str
    controller_config: Path
    zelec_store: Path
    store: Path
    house_window: timedelta
    min_coverage: float
    max_heating: timedelta
    average_count: int
    max_age_days: int


def load_config(path: Path) -> EstimateConfig:
    meters = zelec.load_config(path)
    raw = tomllib.loads(meters.text)["estimate"]
    cfg = EstimateConfig(
        text=meters.text,
        hash=meters.hash,
        controller_config=Path(raw["controller_config"]),
        zelec_store=meters.store,
        store=Path(raw["store"]),
        house_window=timedelta(minutes=raw["house_window_min"]),
        min_coverage=float(raw["min_coverage"]),
        max_heating=timedelta(minutes=raw["max_heating_min"]),
        average_count=int(raw["average_count"]),
        max_age_days=int(raw["max_age_days"]),
    )
    if not (0 < cfg.min_coverage <= 1 and cfg.average_count >= 1 and cfg.max_age_days >= 1):
        raise ValueError("estimate : min_coverage entre 0 et 1, average_count et max_age_days au moins 1")
    return cfg


@dataclass(frozen=True)
class HeatingDay:
    """Ce que le compteur dit d'une journée de chauffe ; None : pas mesurable."""

    day: date  # jour où elle commence, à 6h
    solar: timedelta | None = None  # chauffe effective hors heures creuses
    night: timedelta | None = None  # chauffe effective en heures creuses
    full: bool = False  # le thermostat avait coupé avant la dernière ouverture du Shelly
    thermostat: datetime | None = None  # UTC : heure de cette coupure
    heater_power_w: float | None = None
    house_load_w: float | None = None  # la nuit, juste avant la chauffe
    note: str = ""

    @property
    def total(self) -> timedelta | None:
        return None if self.solar is None or self.night is None else self.solar + self.night


@dataclass(frozen=True)
class Prediction:
    day: date
    heater_power_w: float | None
    heating: timedelta | None
    at_least: bool  # au moins une journée moyennée sans coupure du thermostat


@dataclass(frozen=True)
class NextTarget:
    """Temps de chauffe visé pour la journée qui commence."""

    day: date
    heating: timedelta
    setting: timedelta  # `heating_target` en vigueur : s'il change, l'ajustement repart de lui
    reason: str


def _level(samples: list[Sample]) -> float | None:
    return statistics.median(s.watts for s in samples) if len(samples) == _SIDE else None


def _step(load: list[Sample], start: datetime, end: datetime) -> float | None:
    """Marche entre les relevés finis avant `start` et ceux commencés après `end` ; None s'il en manque."""
    before = _level([s for s in load if start - 2 * _SIDE * timedelta(minutes=1) <= s.start and s.end <= start][-_SIDE:])
    after = _level([s for s in load if end <= s.start < end + 2 * _SIDE * timedelta(minutes=1)][:_SIDE])
    return None if before is None or after is None else after - before


def _runs(closed: list[Period]) -> list[list[Period]]:
    """Fermetures regroupées par chauffe."""
    runs: list[list[Period]] = []
    for period in closed:
        if runs and period[0] - runs[-1][-1][1] <= _SAME_RUN:
            runs[-1].append(period)
        else:
            runs.append([period])
    return [r for r in runs if r[-1][1] - r[0][0] >= _SHORTEST_RUN]


def _closed_time(run: list[Period], until: datetime) -> timedelta:
    return sum((max(timedelta(), min(end, until) - start) for start, end in run), timedelta())


def heater_steps(load: list[Sample], closed: list[Period], heater: Params) -> list[float]:
    """Marches crédibles du ballon aux fermetures."""
    steps = [_step(load, run[0][0], run[0][0]) for run in _runs(closed)]
    return [w for w in steps if w is not None and 0.7 <= w / heater.heater_power_w <= 1.3]


def _steps(inside: list[Sample], smallest: float) -> list[tuple[datetime, float]]:
    """Marches (instant, hauteur) d'au moins `smallest`, chacune à son maximum."""
    found = []
    heights = {}
    for i in range(_SIDE, len(inside) - _SIDE):
        # Le relevé `i` contient la marche : il n'est compté d'aucun côté.
        height = _level(inside[i + 1:i + 1 + _SIDE]) - _level(inside[i - _SIDE:i])
        if abs(height) >= smallest:
            heights[i] = height
    for i, height in sorted(heights.items(), key=lambda item: -abs(item[1])):
        if all(abs(i - k) > _SIDE for k, _ in found):
            found.append((i, height))
    steps = []
    for i, height in sorted(found):
        before, after = _level(inside[i - _SIDE:i]), _level(inside[i + 1:i + 1 + _SIDE])
        # La moyenne du relevé dit à quel moment de sa minute la marche a eu lieu.
        share = min(1.0, max(0.0, (inside[i].watts - after) / (before - after)))
        steps.append((inside[i].start + share * (inside[i].end - inside[i].start), height))
    return steps


def _cuts(inside: list[Sample], power_w: float) -> list[tuple[datetime, float]]:
    """Marches descendantes qui peuvent être la coupure du thermostat."""
    running: list[float] = []  # appareils démarrés pendant la chauffe
    cuts = []
    for ts, height in _steps(inside, power_w / 2):
        if height > 0:
            running.append(height)
            continue
        own = [w for w in running if w >= _APPLIANCE_SHARE * -height]
        if own:
            running.remove(min(own, key=lambda w: abs(w + height)))
        elif abs(-height - power_w) <= _STEP_TOLERANCE * power_w:
            cuts.append((ts, -height))
    return cuts


def measure_day(day: date, load: list[Sample], closed: list[Period], heater: Params, cfg: EstimateConfig,
                power_w: float) -> HeatingDay:
    """`load` : consommation, depuis au moins `house_window` avant la première fermeture ; `power_w` : ballon."""
    runs = _runs(closed)
    if not runs:
        return HeatingDay(day, note="aucune chauffe commandée")
    solar = night = timedelta()
    full, cut, night_power, night_house = False, None, None, None
    for run in runs:
        start, end = run[0][0], run[-1][1]
        before = [s for s in load if start - cfg.house_window <= s.start and s.end <= start]
        inside = [s for s in load if start <= s.start and s.end <= end]
        # Les relevés à cheval sur la fermeture et l'ouverture sont écartés : une minute de chaque côté.
        expected = (end - start - timedelta(minutes=2)).total_seconds()
        rise = _step(load, start, start)
        if rise is None or sum(s.duration_s for s in inside) < cfg.min_coverage * expected:
            return HeatingDay(day, note="relevés du compteur incomplets")
        if not any(s.wh for s in before) or not any(s.wh for s in inside):
            # Une maison ne descend jamais à 0 W : ce n'est pas un ballon déjà chaud.
            return HeatingDay(day, note="compteur muet ou non raccordé")

        drop = None
        if abs(rise - power_w) <= 2 * _STEP_TOLERANCE * power_w:
            limit = start + cfg.max_heating
            cuts = [c for c in _cuts(inside, power_w) if c[0] <= limit]
            if len(cuts) > 1:
                return HeatingDay(day, note="coupure du thermostat ambiguë")
            if cuts:
                cut, drop = cuts[0]
                full = True
            else:
                fall = _step(load, end, end)
                if end > limit or fall is None or -fall < _EDGE_SHARE * power_w:
                    return HeatingDay(day, note="coupure du thermostat introuvable")
                full, cut = False, None
            heated = _closed_time(run, cut or end)
        elif all(s.watts < HEATING_SHARE * power_w for s in inside[:_SIDE]):
            full, cut, heated = True, None, timedelta()  # ballon déjà chaud
        else:
            return HeatingDay(day, note="début de chauffe brouillé par un autre appareil")

        if heater.is_offpeak(start.astimezone(heater.timezone).time()):
            night += heated
            night_house = statistics.median(s.watts for s in before)
            if drop is not None:
                night_power = (rise + drop) / 2
        else:
            solar += heated
    return HeatingDay(day, solar, night, full, thermostat=cut, heater_power_w=night_power, house_load_w=night_house)


def predict(day: date, measured: list[HeatingDay], steps: list[float], cfg: EstimateConfig) -> Prediction:
    """Puissance : médiane de `steps`, les marches montantes récentes. Temps de chauffe : moyenne des dernières mesures."""
    recent = sorted((d for d in measured if timedelta(0) < day - d.day <= timedelta(days=cfg.max_age_days)),
                    key=lambda d: d.day, reverse=True)
    heating_days = [d for d in recent if d.total is not None][:cfg.average_count]
    return Prediction(
        day,
        heater_power_w=statistics.median(steps) if steps else None,
        heating=sum((d.total for d in heating_days), timedelta()) / len(heating_days) if heating_days else None,
        at_least=any(not d.full for d in heating_days),
    )


def thermostat_cut(load: list[Sample], closed: list[Period], power_w: float) -> bool | None:
    """Le thermostat avait-il coupé à la dernière ouverture du Shelly ? None : impossible à dire."""
    runs = _runs(closed)
    if not runs:
        return None
    start, end = runs[-1][0][0], runs[-1][-1][1]
    last = [s for s in load if start <= s.start and end - 2 * _SIDE * timedelta(minutes=1) <= s.start and s.end <= end]
    before = _level(last[-_SIDE:])
    if not before:  # relevés absents, ou compteur muet : une maison ne descend jamais à 0 W
        return None
    if before < HEATING_SHARE * power_w:
        return True  # trop peu pour contenir le ballon
    step = _step(load, end, end)
    if step is None:
        return None
    if -step >= _EDGE_SHARE * power_w:
        return False  # le ballon s'est arrêté avec le Shelly
    # Consommation forte mais inchangée par l'ouverture : elle vient d'un autre appareil (voiture).
    return True if abs(step) <= _NO_STEP_SHARE * power_w else None


def next_target(day: date, previous: NextTarget | None, cut: bool | None, closed: timedelta, heater: Params) -> NextTarget:
    """`cut` et `closed` : coupure du thermostat et temps Shelly fermé de la veille."""
    setting, step = heater.heating_target, heater.heating_step
    if previous is None or previous.setting != setting:
        return NextTarget(day, setting, setting, "réglage de départ")
    if not step:
        return NextTarget(day, setting, setting, "réglage fixe")

    def move(by: timedelta, reason: str) -> NextTarget:
        return NextTarget(day, heater.bounded_target(previous.heating + by), setting, reason)

    if not closed:
        return move(timedelta(), "inchangé : aucune chauffe la veille")
    if cut is None:
        return move(timedelta(), "inchangé : coupure du thermostat indéterminée la veille")
    if cut:
        if closed > previous.heating + _TARGET_TOLERANCE:  # marche forcée : la coupure a pu venir après le temps visé
            return move(timedelta(), "inchangé : chauffe plus longue que prévu la veille")
        return move(-step, "réduit : le thermostat avait coupé la veille")
    if closed < previous.heating - _TARGET_TOLERANCE:  # arrêt forcé, panne
        return move(timedelta(), "inchangé : chauffe écourtée la veille")
    return move(step, "augmenté : le thermostat n'avait pas coupé la veille")


# --- Bases de données -------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS config (
    hash TEXT PRIMARY KEY,
    toml TEXT NOT NULL,
    first_seen_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS heating_day (
    day TEXT PRIMARY KEY,
    solar_min REAL,
    night_min REAL,
    full INTEGER NOT NULL,
    thermostat_utc TEXT,
    heater_power_w REAL,
    house_load_w REAL,
    note TEXT NOT NULL,
    computed_utc TEXT NOT NULL,
    config_hash TEXT NOT NULL REFERENCES config(hash),
    controller_config_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS prediction (
    day TEXT PRIMARY KEY,
    heater_power_w REAL,
    required_surplus_blue_w REAL,
    required_surplus_white_w REAL,
    heating_min REAL,
    at_least INTEGER NOT NULL,
    computed_utc TEXT NOT NULL,
    config_hash TEXT NOT NULL REFERENCES config(hash),
    controller_config_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS heating_target (
    day TEXT PRIMARY KEY,
    target_min REAL NOT NULL,
    setting_min REAL NOT NULL,
    reason TEXT NOT NULL,
    computed_utc TEXT NOT NULL,
    config_hash TEXT NOT NULL REFERENCES config(hash),
    controller_config_hash TEXT NOT NULL
);
"""


def read_only(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True, timeout=5)


def _minutes(d: timedelta | None) -> float | None:
    return None if d is None else d / timedelta(minutes=1)


def run(cfg: EstimateConfig, now: datetime) -> Prediction:
    """Mesure les journées de chauffe terminées, puis prévoit celle qui commence."""
    ctrl = config.load(cfg.controller_config)
    heater = ctrl.heater
    today_start, _ = heater.heating_day(now)
    days: list[tuple[date, list[Sample], list[Period]]] = []
    with closing(read_only(cfg.zelec_store)) as meters, closing(read_only(ctrl.journal_path)) as journal:
        end = today_start
        for _ in range(cfg.max_age_days):
            start, _ = heater.heating_day(end - timedelta(hours=12))
            load = zelec.samples(meters, zelec.CONSUMPTION, start - cfg.house_window, end)
            if load:
                # dry_run=False : en simulation, le ballon n'a pas été commandé.
                closed = closed_periods(journal, start, end, ctrl.period_s, dry_run=False)
                days.append((start.astimezone(heater.timezone).date(), load, closed))
            end = start
    steps = [w for _, load, closed in days for w in heater_steps(load, closed, heater)]
    power_w = statistics.median(steps) if steps else heater.heater_power_w
    measured = [measure_day(day, load, closed, heater, cfg, power_w) for day, load, closed in days]
    prediction = predict(today_start.astimezone(heater.timezone).date(), measured, steps, cfg)
    yesterday = prediction.day - timedelta(days=1)
    load, closed = next(((load, closed) for day, load, closed in days if day == yesterday), ([], []))
    target = next_target(prediction.day, _previous_target(cfg.store, prediction.day), thermostat_cut(load, closed, power_w),
                         sum((end - start for start, end in closed), timedelta()), heater)
    log.info("temps de chauffe visé : %.0f min — %s", _minutes(target.heating), target.reason)
    _save(cfg, ctrl, now, measured, prediction, target)
    # En dernier : une erreur ici ne doit pas priver le contrôleur du temps visé.
    with (closing(read_only(cfg.zelec_store)) as meters, closing(read_only(ctrl.journal_path)) as journal,
          closing(sqlite3.connect(cfg.store)) as db):
        log.info("bilans d'énergie enregistrés : %d jour(s)", energy.update(db, meters, journal, now, heater.timezone, cfg.hash))
    return prediction


def _previous_target(store: Path, day: date) -> NextTarget | None:
    """Dernier temps visé avant `day` : relancer l'estimation le même jour n'ajoute pas un pas."""
    if not store.exists():
        return None
    with closing(sqlite3.connect(store)) as db:
        db.executescript(_SCHEMA)  # base d'une version sans cette table
        row = db.execute("SELECT day, target_min, setting_min, reason FROM heating_target WHERE day < ?"
                         " ORDER BY day DESC LIMIT 1", (day.isoformat(),)).fetchone()
    return row and NextTarget(date.fromisoformat(row[0]), timedelta(minutes=row[1]), timedelta(minutes=row[2]), row[3])


def _save(cfg: EstimateConfig, ctrl: config.Config, now: datetime, measured: list[HeatingDay], p: Prediction,
          target: NextTarget) -> None:
    cfg.store.parent.mkdir(parents=True, exist_ok=True)
    stamp = (now.isoformat(), cfg.hash, ctrl.hash)
    required = [None if p.heater_power_w is None else ctrl.heater.required_surplus_w(tempo, p.heater_power_w)
                for tempo in (Tempo.BLUE, Tempo.WHITE)]
    with closing(sqlite3.connect(cfg.store)) as db:
        db.executescript(_SCHEMA)
        with db:
            db.executemany("INSERT OR IGNORE INTO config VALUES (?, ?, ?)",
                           [(cfg.hash, cfg.text, stamp[0]), (ctrl.hash, ctrl.text, stamp[0])])
            db.executemany(
                "INSERT OR REPLACE INTO heating_day VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(d.day.isoformat(), _minutes(d.solar), _minutes(d.night), int(d.full),
                  d.thermostat.isoformat() if d.thermostat else None, d.heater_power_w, d.house_load_w, d.note, *stamp)
                 for d in measured],
            )
            db.execute(
                "INSERT OR REPLACE INTO prediction VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (p.day.isoformat(), p.heater_power_w, *required, _minutes(p.heating), int(p.at_least), *stamp),
            )
            db.execute(
                "INSERT OR REPLACE INTO heating_target VALUES (?, ?, ?, ?, ?, ?, ?)",
                (target.day.isoformat(), _minutes(target.heating), _minutes(target.setting), target.reason, *stamp),
            )


def main() -> None:
    ap = argparse.ArgumentParser(description="Estimation quotidienne du chauffe-eau (puissance du ballon, temps de chauffe)")
    ap.add_argument("--config", type=Path, default=Path("/etc/domotic/zelec.toml"))
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    log.info("%s", run(load_config(args.config), datetime.now(timezone.utc)))


if __name__ == "__main__":
    main()
