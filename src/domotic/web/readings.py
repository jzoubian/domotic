"""Lecture des bases SQLite pour l'affichage (lecture seule)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from domotic import backup, zelec
from domotic.config import Config
from domotic.estimate import EstimateConfig, read_only
from domotic.journal import heated
from domotic.target import Target
from domotic.water_heater import Params, Surplus, Tempo


@dataclass(frozen=True)
class Tick:
    ts: datetime
    pv_w: float | None
    pv_report: datetime | None
    tempo: str
    on_wanted: bool
    reason: str
    dry_run: bool
    config_hash: str


@dataclass(frozen=True)
class Failure:
    ts: datetime
    message: str


@dataclass(frozen=True)
class TempoRow:
    day: date
    color: str
    period: str
    read: datetime


@dataclass(frozen=True)
class Inverter:
    serial: str
    report: datetime
    watts: float
    max_watts: float


@dataclass(frozen=True)
class Clock:
    """Contrôle NTP : dernier verdict du contrôleur, dernière réponse du serveur."""

    ok: bool
    checked: datetime
    error: str | None
    answered: datetime | None
    offset_s: float | None


@dataclass(frozen=True)
class Meter:
    """Journée d'un compteur Zélec."""

    watts: list[tuple[datetime, float]]  # puissance moyenne par tranche de BIN
    kwh: float
    last: datetime | None  # fin du dernier relevé


@dataclass(frozen=True)
class DayEstimate:
    """Une journée de chauffe : ce qui était prévu à 6h, ce qui a été mesuré ; None si inconnu."""

    day: date
    blue_w: float | None = None  # excédent minimal pour chauffer, aux prix actuels
    white_w: float | None = None
    predicted_power_w: float | None = None  # ballon, moyenne des dernières nuits
    heating_min: float | None = None  # temps de chauffe prévu
    at_least: bool = False
    solar_min: float | None = None  # chauffe effective mesurée
    night_min: float | None = None
    full: bool = False  # le thermostat a coupé
    thermostat: datetime | None = None
    heater_power_w: float | None = None
    house_load_w: float | None = None
    note: str = ""


@dataclass(frozen=True)
class Metering:
    """Compteurs Zélec et estimations ; `error` si une base est illisible."""

    consumption: Meter
    production: Meter
    estimates: list[DayEstimate]  # du plus ancien au plus récent
    heater_power_w: float  # mesurée la nuit, ou celle du réglage en attendant
    power_measured: bool
    error: str | None = None


BIN = timedelta(minutes=5)  # une impulsion y vaut 12 W, contre 60 W sur une minute
_HISTORY_DAYS = 60


@dataclass(frozen=True)
class Snapshot:
    """Tout ce que montrent les panneaux, lu d'un coup."""

    tick: Tick | None
    heated: timedelta  # depuis le début de la journée de chauffe
    target: Target  # temps de chauffe visé par le contrôleur
    surplus: list[tuple[datetime, Surplus, float]]  # aujourd'hui, avec l'excédent minimal appliqué par le contrôleur
    pv_today: list[tuple[datetime, float]]  # une valeur par remontée, pas par cycle
    inverters: list[Inverter]
    token_read: bool
    token_expires: datetime | None
    tempo: list[TempoRow]  # une saison, du plus récent au plus ancien
    clock: Clock | None
    enphase_failure: Failure | None
    tempo_failure: Failure | None
    metering: Metering | None  # None : compteurs non configurés
    backup: backup.Status | str | None  # str : état absent ou illisible ; None : sauvegarde non configurée


def _dt(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s) if s else None


def day_start(now: datetime, tz: ZoneInfo) -> datetime:
    """Minuit local, en UTC."""
    return datetime.combine(now.astimezone(tz).date(), time(), tz).astimezone(timezone.utc)


def _last_failure(db: sqlite3.Connection, since: str, prefixes: tuple[str, ...]) -> Failure | None:
    # Le contrôleur joint les erreurs d'un cycle sous la forme « source: message; … ».
    for ts, error in db.execute(
        "SELECT ts_utc, error FROM tick WHERE ts_utc >= ? AND error IS NOT NULL ORDER BY ts_utc DESC", (since,)
    ):
        for part in error.split("; "):
            if part.startswith(prefixes):
                return Failure(_dt(ts), part)
    return None


def _clock(db: sqlite3.Connection) -> Clock | None:
    last = db.execute("SELECT ok, ts_utc, error FROM clock_check ORDER BY ts_utc DESC LIMIT 1").fetchone()
    if last is None:
        return None
    answer = db.execute(
        "SELECT ts_utc, offset_s FROM clock_check WHERE offset_s IS NOT NULL ORDER BY ts_utc DESC LIMIT 1"
    ).fetchone() or (None, None)
    return Clock(bool(last[0]), _dt(last[1]), last[2], _dt(answer[0]), answer[1])


def _bins(rows: list[zelec.Sample], midnight: datetime) -> list[tuple[datetime, list[zelec.Sample]]]:
    """Relevés du jour groupés par tranche, repérée par son milieu."""
    bins: dict[int, list[zelec.Sample]] = {}
    for s in rows:
        bins.setdefault((s.start - midnight) // BIN, []).append(s)
    return [(midnight + (i + 0.5) * BIN, group) for i, group in bins.items()]


def _meter(rows: list[zelec.Sample], midnight: datetime) -> Meter:
    rows = [s for s in rows if s.start >= midnight]
    return Meter(
        watts=[(ts, 3600 * sum(s.wh for s in group) / sum(s.duration_s for s in group))
               for ts, group in _bins(rows, midnight)],
        kwh=sum(s.wh for s in rows) / 1000,
        last=rows[-1].end if rows else None,
    )


def _estimates(db: sqlite3.Connection, since: date, heater: Params) -> list[DayEstimate]:
    """L'excédent minimal est recalculé aux prix actuels : celui de la base date des prix et de la formule du jour."""
    found: dict[date, dict] = {}
    for day, power, heating, at_least in db.execute(
        "SELECT day, heater_power_w, heating_min, at_least"
        " FROM prediction WHERE day >= ?", (since.isoformat(),)
    ):
        found[date.fromisoformat(day)] = dict(
            blue_w=None if power is None else heater.required_surplus_w(Tempo.BLUE, power),
            white_w=None if power is None else heater.required_surplus_w(Tempo.WHITE, power),
            predicted_power_w=power, heating_min=heating, at_least=bool(at_least))
    for day, solar, night, full, thermostat, power, house, note in db.execute(
        "SELECT day, solar_min, night_min, full, thermostat_utc, heater_power_w, house_load_w, note"
        " FROM heating_day WHERE day >= ?", (since.isoformat(),)
    ):
        found.setdefault(date.fromisoformat(day), {}).update(
            solar_min=solar, night_min=night, full=bool(full), thermostat=_dt(thermostat),
            heater_power_w=power, house_load_w=house, note=note)
    return [DayEstimate(day, **values) for day, values in sorted(found.items())]


def _target(db: sqlite3.Connection, cfg: Config) -> Target:
    """Temps visé appliqué par le contrôleur ; le réglage tant qu'il n'a rien enregistré avec cette configuration."""
    row = db.execute("SELECT target_min, predicted_min, reason FROM heating_target WHERE config_hash = ?"
                     " ORDER BY ts_utc DESC LIMIT 1", (cfg.hash,)).fetchone()
    if row is None:
        return Target(cfg.heater.heating_target, None, "réglage")
    return Target(timedelta(minutes=row[0]), None if row[1] is None else timedelta(minutes=row[1]), row[2])


def _metering(cfg: Config, meters: EstimateConfig, now: datetime) -> Metering:
    # Une panne des compteurs ne doit pas masquer l'état du chauffe-eau.
    midnight = day_start(now, cfg.heater.timezone)
    load: list[zelec.Sample] = []
    solar: list[zelec.Sample] = []
    estimates: list[DayEstimate] = []
    error = None
    try:
        with closing(read_only(meters.zelec_store)) as db:
            load = zelec.samples(db, zelec.CONSUMPTION, midnight, now)
            solar = zelec.samples(db, zelec.PRODUCTION, midnight, now)
        if meters.store.exists():  # créée par la première estimation, à 6h
            with closing(read_only(meters.store)) as db:
                estimates = _estimates(db, now.date() - timedelta(days=_HISTORY_DAYS), cfg.heater)
    except sqlite3.Error as exc:
        error = str(exc)
    measured = [e.predicted_power_w for e in estimates if e.predicted_power_w is not None]
    power = measured[-1] if measured else cfg.heater.heater_power_w
    return Metering(_meter(load, midnight), _meter(solar, midnight), estimates, power, bool(measured), error)


def _backup(path: Path | None) -> backup.Status | str | None:
    if path is None:
        return None
    try:
        return backup.read_status(path) or "aucune sauvegarde tentée"
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return f"état illisible ({exc!r})"


def read(cfg: Config, now: datetime, meters: EstimateConfig | None = None,
         backup_status: Path | None = None) -> Snapshot:
    midnight = day_start(now, cfg.heater.timezone).isoformat()
    last_day = (now - timedelta(days=1)).isoformat()
    with closing(read_only(cfg.journal_path)) as db:
        row = db.execute(
            "SELECT ts_utc, pv_w, pv_report_utc, tempo, on_wanted, reason, dry_run, config_hash"
            " FROM tick ORDER BY ts_utc DESC LIMIT 1"
        ).fetchone()
        token = db.execute("SELECT expires_utc FROM enphase_token ORDER BY read_utc DESC LIMIT 1").fetchone()
        return Snapshot(
            tick=Tick(_dt(row[0]), row[1], _dt(row[2]), row[3], bool(row[4]), row[5], bool(row[6]), row[7]) if row else None,
            heated=heated(db, cfg.heater.heating_day(now)[0], now, cfg.period_s, cfg.dry_run),
            target=_target(db, cfg),
            surplus=[
                (_dt(ts), Surplus(production, house, power, _dt(ts)), required)
                for ts, production, house, power, required in db.execute(
                    "SELECT ts_utc, production_w, house_w, heater_power_w, required_w FROM surplus"
                    " WHERE ts_utc >= ? ORDER BY ts_utc", (midnight,))
            ],
            pv_today=[
                (_dt(report), w)
                for report, w, _ in db.execute(
                    "SELECT pv_report_utc, pv_w, max(ts_utc) FROM tick"
                    " WHERE ts_utc >= ? AND pv_report_utc >= ? GROUP BY pv_report_utc ORDER BY pv_report_utc",
                    (midnight, midnight),
                )
            ],
            inverters=[
                Inverter(serial, _dt(report), w, max_w)
                for serial, report, w, max_w in db.execute(
                    "SELECT serial, max(report_utc), watts, max_watts FROM inverter GROUP BY serial ORDER BY serial"
                )
            ],
            token_read=token is not None,
            token_expires=_dt(token[0]) if token else None,
            tempo=[
                TempoRow(date.fromisoformat(day), color, period, _dt(read_utc))
                for day, color, period, read_utc in db.execute(
                    "SELECT day, color, period, read_utc FROM tempo_day ORDER BY day DESC LIMIT 367"
                )
            ],
            clock=_clock(db),
            enphase_failure=_last_failure(db, last_day, ("enphase:",)),
            tempo_failure=_last_failure(db, last_day, ("tempo:", "tempo demain:")),
            metering=_metering(cfg, meters, now) if meters else None,
            backup=_backup(backup_status),
        )
