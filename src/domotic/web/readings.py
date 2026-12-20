"""Lecture du journal SQLite pour l'affichage (lecture seule)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from domotic.config import Config
from domotic.journal import heated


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
class Snapshot:
    """Tout ce que montrent les panneaux, lu d'un coup."""

    tick: Tick | None
    heated: timedelta  # depuis le début de la journée de chauffe
    pv_today: list[tuple[datetime, float]]  # une valeur par remontée, pas par cycle
    inverters: list[Inverter]
    token_read: bool
    token_expires: datetime | None
    tempo: list[TempoRow]  # une saison, du plus récent au plus ancien
    clock: Clock | None
    enphase_failure: Failure | None
    tempo_failure: Failure | None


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


def read(cfg: Config, now: datetime) -> Snapshot:
    midnight = day_start(now, cfg.heater.timezone).isoformat()
    last_day = (now - timedelta(days=1)).isoformat()
    with closing(sqlite3.connect(f"{cfg.journal_path.absolute().as_uri()}?mode=ro", uri=True, timeout=5)) as db:
        row = db.execute(
            "SELECT ts_utc, pv_w, pv_report_utc, tempo, on_wanted, reason, dry_run, config_hash"
            " FROM tick ORDER BY ts_utc DESC LIMIT 1"
        ).fetchone()
        token = db.execute("SELECT expires_utc FROM enphase_token ORDER BY read_utc DESC LIMIT 1").fetchone()
        return Snapshot(
            tick=Tick(_dt(row[0]), row[1], _dt(row[2]), row[3], bool(row[4]), row[5], bool(row[6]), row[7]) if row else None,
            heated=heated(db, cfg.heater.heating_day(now)[0], now, cfg.period_s, cfg.dry_run),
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
        )
