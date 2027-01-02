"""Journal SQLite : une ligne par cycle, reliée à la configuration utilisée.

Les autres tables gardent le détail reçu des équipements, pour la supervision :
l'interface web ne lit que ce journal et n'interroge aucun équipement.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS config (
    hash TEXT PRIMARY KEY,
    toml TEXT NOT NULL,
    first_seen_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tick (
    ts_utc TEXT NOT NULL,
    pv_w REAL,
    pv_report_utc TEXT,
    tempo TEXT NOT NULL,
    on_wanted INTEGER NOT NULL,
    reason TEXT NOT NULL,
    dry_run INTEGER NOT NULL,
    error TEXT,
    config_hash TEXT NOT NULL REFERENCES config(hash)
);
CREATE INDEX IF NOT EXISTS tick_ts ON tick(ts_utc);
CREATE TABLE IF NOT EXISTS surplus (
    ts_utc TEXT PRIMARY KEY,
    production_w REAL NOT NULL,
    house_w REAL NOT NULL,
    heater_power_w REAL NOT NULL,
    required_w REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS heating_target (
    ts_utc TEXT PRIMARY KEY,
    target_min REAL NOT NULL,
    predicted_min REAL,
    reason TEXT NOT NULL,
    config_hash TEXT NOT NULL REFERENCES config(hash)
);
CREATE TABLE IF NOT EXISTS inverter (
    serial TEXT NOT NULL,
    report_utc TEXT NOT NULL,
    watts REAL NOT NULL,
    max_watts REAL NOT NULL,
    PRIMARY KEY (serial, report_utc)
);
CREATE TABLE IF NOT EXISTS tempo_day (
    day TEXT PRIMARY KEY,
    color TEXT NOT NULL,
    period TEXT NOT NULL,
    read_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS enphase_token (
    read_utc TEXT NOT NULL,
    expires_utc TEXT
);
CREATE TABLE IF NOT EXISTS clock_check (
    ts_utc TEXT NOT NULL,
    ok INTEGER NOT NULL,
    offset_s REAL,
    error TEXT
);
CREATE INDEX IF NOT EXISTS clock_check_ts ON clock_check(ts_utc);
"""


def closed_periods(db: sqlite3.Connection, since: datetime, now: datetime, period_s: float,
                   dry_run: bool) -> list[tuple[datetime, datetime]]:
    """Périodes où le Shelly était fermé depuis `since`, d'après les cycles enregistrés.

    Un cycle dont la commande a échoué ne compte pas, et un cycle sans suite
    (contrôleur arrêté) compte au plus deux périodes. Une simulation ne compte que
    ses propres cycles.
    """
    rows = db.execute(
        "SELECT ts_utc, on_wanted AND dry_run = ? AND coalesce(error, '') NOT LIKE '%shelly: %'"
        " FROM tick WHERE ts_utc >= ? AND ts_utc <= ? ORDER BY ts_utc",
        (int(dry_run), since.isoformat(), now.isoformat()),
    ).fetchall()
    times = [datetime.fromisoformat(ts) for ts, _ in rows] + [now]
    longest = timedelta(seconds=2 * period_s)
    periods: list[tuple[datetime, datetime]] = []
    for (_, on), start, following in zip(rows, times, times[1:]):
        if not on:
            continue
        end = min(following, start + longest)
        if periods and periods[-1][1] == start:
            periods[-1] = (periods[-1][0], end)
        else:
            periods.append((start, end))
    return periods


def heated(db: sqlite3.Connection, since: datetime, now: datetime, period_s: float, dry_run: bool) -> timedelta:
    """Temps passé Shelly fermé. En cas de doute on compte moins, donc on chauffe plus."""
    return sum((end - start for start, end in closed_periods(db, since, now, period_s, dry_run)), timedelta())


class Journal:
    def __init__(self, path: Path, config_hash: str, config_text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript(_SCHEMA)
        self.config_hash = config_hash
        self._target = None  # dernier temps visé enregistré
        self.db.execute(
            "INSERT OR IGNORE INTO config VALUES (?, ?, ?)",
            (config_hash, config_text, datetime.now(timezone.utc).isoformat()),
        )
        self.db.commit()

    def tick(self, *, ts, pv, tempo, on_wanted, reason, dry_run, error) -> None:
        self.db.execute(
            "INSERT INTO tick VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                ts.isoformat(),
                pv.watts if pv else None,
                pv.report_time.isoformat() if pv else None,
                tempo.value,
                int(on_wanted),
                reason,
                int(dry_run),
                error,
                self.config_hash,
            ),
        )
        self.db.commit()

    def surplus(self, ts, measured, required_w: float) -> None:
        """Bilan des compteurs vu par la décision du cycle `ts`, et excédent minimal appliqué."""
        self.db.execute("INSERT OR REPLACE INTO surplus VALUES (?, ?, ?, ?, ?)",
                        (ts.isoformat(), measured.production_w, measured.house_w, measured.heater_power_w, required_w))
        self.db.commit()

    def heating_target(self, ts, target) -> None:
        """Temps de chauffe visé, enregistré au démarrage puis à chaque changement."""
        if target == self._target:
            return
        minute = timedelta(minutes=1)
        self.db.execute("INSERT OR REPLACE INTO heating_target VALUES (?, ?, ?, ?, ?)",
                        (ts.isoformat(), target.heating / minute,
                         None if target.predicted is None else target.predicted / minute, target.reason, self.config_hash))
        self.db.commit()
        self._target = target

    def heated(self, since: datetime, now: datetime, period_s: float, dry_run: bool) -> timedelta:
        return heated(self.db, since, now, period_s, dry_run)

    def inverters(self, reports) -> None:
        # Relue chaque minute, une remontée ne change que toutes les 15 min environ.
        self.db.executemany(
            "INSERT OR IGNORE INTO inverter VALUES (?, ?, ?, ?)",
            [(r.serial, r.report_time.isoformat(), r.watts, r.max_watts) for r in reports],
        )
        self.db.commit()

    def tempo_day(self, ts, known) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO tempo_day VALUES (?, ?, ?, ?)",
            (known.day.isoformat(), known.color.value, known.period, ts.isoformat()),
        )
        self.db.commit()

    def token_expiry(self, ts, expires) -> None:
        """Échéance du jeton Enphase ; le jeton lui-même n'est jamais journalisé."""
        self.db.execute(
            "INSERT INTO enphase_token VALUES (?, ?)",
            (ts.isoformat(), expires.isoformat() if expires else None),
        )
        self.db.commit()

    def clock_check(self, ts, ok, check) -> None:
        """Une interrogation NTP, et le verdict du contrôleur à ce moment-là."""
        self.db.execute(
            "INSERT INTO clock_check VALUES (?, ?, ?, ?)", (ts.isoformat(), int(ok), check.offset_s, check.error)
        )
        self.db.commit()

    def close(self) -> None:
        self.db.close()
