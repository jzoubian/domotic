"""Estimation du chauffe-eau d'après le compteur de consommation.

Physique de la mesure : le compteur voit la maison entière. Quand le Shelly se
ferme, la consommation monte de la puissance du ballon ; quand le thermostat
coupe, elle retombe au niveau de la maison, Shelly encore fermé. Pour chaque
fermeture (lue dans le journal du contrôleur) :

- maison : consommation dans l'heure qui précède, Shelly ouvert ;
- le ballon chauffe quand la consommation dépasse la maison d'au moins la moitié
  de sa puissance nominale, ou reste assez forte pour le contenir : un gros
  appareil qui s'arrête pendant la chauffe ne doit pas passer pour le thermostat.
  Le doute allonge donc la chauffe estimée, jamais l'inverse ;
- puissance du ballon : écart moyen pendant la chauffe, la nuit seulement, quand
  la maison est assez calme pour que l'écart vienne du ballon.

Une journée de chauffe (de 6h à 6h) donne ainsi le temps de chauffe effectif,
soleil et nuit. Si le thermostat n'a pas coupé avant la dernière ouverture du
Shelly, le ballon aurait pu chauffer plus : ce temps est un minimum.

La prévision du jour est la moyenne des dernières mesures valides. Le contrôleur
en lit la puissance du ballon (`surplus.py`) ; le temps de chauffe prévu n'est
qu'affiché.

`measure_day` et `predict` sont pures ; `run` lit et écrit les bases.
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

from domotic import config, zelec
from domotic.journal import closed_periods
from domotic.water_heater import Params, Tempo
from domotic.zelec import Sample

log = logging.getLogger("domotic.estimate")

Period = tuple[datetime, datetime]

_MIN_HOUSE_SAMPLES = 10  # en dessous, on garde la mesure de la fermeture précédente
_SMOOTHING = 5  # relevés : une bouilloire ne doit pas passer pour le ballon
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
    max_house_spread_w: float
    min_coverage: float
    min_night_heating: timedelta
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
        max_house_spread_w=float(raw["max_house_spread_w"]),
        min_coverage=float(raw["min_coverage"]),
        min_night_heating=timedelta(minutes=raw["min_night_heating_min"]),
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


def _midmean(values: list[float]) -> float:
    """Moyenne de la moitié centrale : ignore les pointes, sans l'arrondi d'une médiane d'impulsions."""
    ordered = sorted(values)
    cut = len(ordered) // 4
    return statistics.fmean(ordered[cut:len(ordered) - cut])


def _spread(values: list[float]) -> float:
    deciles = statistics.quantiles(values, n=10, method="inclusive")
    return deciles[-1] - deciles[0]


def _smooth(flags: list[bool]) -> list[bool]:
    half = _SMOOTHING // 2
    windows = (flags[max(0, i - half):i + half + 1] for i in range(len(flags)))
    return [2 * sum(w) > len(w) for w in windows]


def _alone(load: list[Sample], closed: list[Period]) -> list[Sample]:
    """Relevés pris Shelly ouvert : la maison sans le ballon."""
    return [s for s in load if not any(s.start < end and start < s.end for start, end in closed)]


def _before(alone: list[Sample], start: datetime, cfg: EstimateConfig) -> list[float]:
    """Puissance de la maison avant une fermeture ; vide si trop peu de relevés."""
    watts = [s.watts for s in alone if start - cfg.house_window <= s.start and s.end <= start]
    return watts if len(watts) >= _MIN_HOUSE_SAMPLES else []


def _heating(inside: list[Sample], base: float, heater: Params) -> list[bool]:
    """Le ballon chauffe-t-il pendant chacun de ces relevés, pris Shelly fermé ?"""
    return _smooth([_above_house(s, base, heater) or s.watts >= HEATING_SHARE * heater.heater_power_w for s in inside])


def _above_house(s: Sample, base: float, heater: Params) -> bool:
    return s.watts - base >= heater.heater_power_w / 2


def measure_day(day: date, load: list[Sample], closed: list[Period], heater: Params, cfg: EstimateConfig) -> HeatingDay:
    """`load` : consommation, depuis au moins `house_window` avant la première fermeture."""
    runs = [(start, end) for start, end in closed if end - start >= _SHORTEST_RUN]
    if not runs:
        return HeatingDay(day, note="aucune chauffe commandée")
    alone = _alone(load, closed)

    solar = night = timedelta()
    full, last_heating = False, None
    house: list[float] = []
    night_house: list[float] = []
    night_excess: list[float] = []
    night_heating = timedelta()
    for start, end in runs:
        house = _before(alone, start, cfg) or house
        inside = [s for s in load if start <= s.start and s.end <= end]
        # Les relevés à cheval sur la fermeture et l'ouverture sont écartés : une minute de chaque côté.
        expected = (end - start - timedelta(minutes=2)).total_seconds()
        if not house or not inside or sum(s.duration_s for s in inside) < cfg.min_coverage * expected:
            return HeatingDay(day, note="relevés du compteur incomplets")
        if not any(house) or not any(s.wh for s in inside):
            # Une maison ne descend jamais à 0 W : ce n'est pas un ballon déjà chaud.
            return HeatingDay(day, note="compteur muet ou non raccordé")
        base = _midmean(house)
        flags = _heating(inside, base, heater)
        heated = (end - start) * (sum(flags) / len(flags))
        if any(flags):
            last_heating = max(s.end for s, on in zip(inside, flags) if on)
        full = not any(flags[-_SMOOTHING:])
        if heater.is_offpeak(start.astimezone(heater.timezone).time()):
            night += heated
            if _spread(house) <= cfg.max_house_spread_w:
                night_house = house
                night_excess += [s.watts - base for s, on in zip(inside, flags) if on and _above_house(s, base, heater)]
                night_heating += heated
        else:
            solar += heated
    return HeatingDay(
        day, solar, night, full,
        thermostat=last_heating if full else None,
        heater_power_w=_midmean(night_excess) if night_excess and night_heating >= cfg.min_night_heating else None,
        house_load_w=_midmean(night_house) if night_house else None,
        note="" if night_house or not night else "maison trop agitée avant la chauffe de nuit",
    )


def predict(day: date, measured: list[HeatingDay], cfg: EstimateConfig) -> Prediction:
    """Moyenne des dernières mesures valides, chaque grandeur ayant les siennes."""
    recent = sorted((d for d in measured if timedelta(0) < day - d.day <= timedelta(days=cfg.max_age_days)),
                    key=lambda d: d.day, reverse=True)

    def mean(values: list[float]) -> float | None:
        return statistics.fmean(values) if values else None

    heating_days = [d for d in recent if d.total is not None][:cfg.average_count]
    heating_s = mean([d.total.total_seconds() for d in heating_days])
    return Prediction(
        day,
        heater_power_w=mean([d.heater_power_w for d in recent if d.heater_power_w is not None][:cfg.average_count]),
        heating=None if heating_s is None else timedelta(seconds=heating_s),
        at_least=any(not d.full for d in heating_days),
    )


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
    measured = []
    with closing(read_only(cfg.zelec_store)) as meters, closing(read_only(ctrl.journal_path)) as journal:
        end = today_start
        for _ in range(cfg.max_age_days):
            start, _ = heater.heating_day(end - timedelta(hours=12))
            load = zelec.samples(meters, zelec.CONSUMPTION, start - cfg.house_window, end)
            if load:
                # dry_run=False : en simulation, le ballon n'a pas été commandé.
                closed = closed_periods(journal, start, end, ctrl.period_s, dry_run=False)
                measured.append(measure_day(start.astimezone(heater.timezone).date(), load, closed, heater, cfg))
            end = start
    prediction = predict(today_start.astimezone(heater.timezone).date(), measured, cfg)
    _save(cfg, ctrl, now, measured, prediction)
    return prediction


def _save(cfg: EstimateConfig, ctrl: config.Config, now: datetime, measured: list[HeatingDay], p: Prediction) -> None:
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


def main() -> None:
    ap = argparse.ArgumentParser(description="Estimation quotidienne du chauffe-eau (puissance du ballon, temps de chauffe)")
    ap.add_argument("--config", type=Path, default=Path("/etc/domotic/zelec.toml"))
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    log.info("%s", run(load_config(args.config), datetime.now(timezone.utc)))


if __name__ == "__main__":
    main()
