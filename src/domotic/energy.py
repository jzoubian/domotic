"""Bilan d'énergie par jour civil : ce que montrent les courbes de longue durée.

Les relevés à la minute font environ un million de lignes par an : trop pour les
additionner à chaque affichage sur un Pi 3. Une journée terminée ne change plus :
`estimate.py` enregistre son bilan, chaque jour à 6h. Les bases d'origine restent la
référence : effacer la table `energy_day` suffit pour tout recalculer.

- Compteurs : somme des relevés, avec la durée qu'ils couvrent. Un trou de mesure
  manque au total ; la durée couverte permet de le signaler.
- Enlighten : la passerelle donne une puissance, intégrée ici entre les remontées.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from domotic import zelec
from domotic.journal import pv_reports

# Remontées toutes les 15 min au plus : au-delà, il en manque et la puissance est inconnue.
MAX_REPORT_GAP = timedelta(minutes=30)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS energy_day (
    day TEXT PRIMARY KEY,
    production_kwh REAL,
    consumption_kwh REAL,
    covered_s REAL NOT NULL,
    enlighten_kwh REAL,
    computed_utc TEXT NOT NULL,
    config_hash TEXT NOT NULL
);
"""


@dataclass(frozen=True)
class DayEnergy:
    """Énergies d'un jour civil, en kWh ; None : aucune mesure."""

    day: date
    production_kwh: float | None
    consumption_kwh: float | None
    covered_s: float  # durée couverte par les relevés des deux compteurs
    enlighten_kwh: float | None


def midnight(day: date, tz: ZoneInfo) -> datetime:
    """Minuit local, en UTC : un jour de changement d'heure dure 23 ou 25 h."""
    return datetime.combine(day, time(), tz).astimezone(timezone.utc)


def integrate_kwh(reports: list[tuple[datetime, float]]) -> float | None:
    """Énergie sous la courbe de puissance (trapèzes), sans combler les trous."""
    if not reports:
        return None
    joules = sum(
        (w0 + w1) / 2 * (t1 - t0).total_seconds()
        for (t0, w0), (t1, w1) in zip(reports, reports[1:]) if t1 - t0 <= MAX_REPORT_GAP
    )
    return joules / zelec.JOULES_PER_KWH


def measure(meters: sqlite3.Connection, journal: sqlite3.Connection, day: date, tz: ZoneInfo) -> DayEnergy:
    start, end = midnight(day, tz), midnight(day + timedelta(days=1), tz)
    totals = zelec.totals(meters, start, end)
    production = totals.get(zelec.PRODUCTION)
    consumption = totals.get(zelec.CONSUMPTION)
    return DayEnergy(
        day,
        production_kwh=production and production[0] / 1000,
        consumption_kwh=consumption and consumption[0] / 1000,
        covered_s=min(production[1], consumption[1]) if production and consumption else 0,
        enlighten_kwh=integrate_kwh(pv_reports(journal, start, end)),
    )


def stored(db: sqlite3.Connection) -> list[DayEnergy]:
    """Bilans enregistrés, du plus ancien au plus récent ; aucun avant la première estimation."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'energy_day'").fetchone():
        return []
    return [
        DayEnergy(date.fromisoformat(day), *values) for day, *values in db.execute(
            "SELECT day, production_kwh, consumption_kwh, covered_s, enlighten_kwh FROM energy_day ORDER BY day")
    ]


def first_day(meters: sqlite3.Connection, journal: sqlite3.Connection, tz: ZoneInfo) -> date | None:
    """Jour de la plus ancienne mesure."""
    oldest = [ts for db, query in ((meters, "SELECT min(start_utc) FROM sample"), (journal, "SELECT min(ts_utc) FROM tick"))
              if (ts := db.execute(query).fetchone()[0])]
    return min(datetime.fromisoformat(ts).astimezone(tz).date() for ts in oldest) if oldest else None


def measure_since(meters: sqlite3.Connection, journal: sqlite3.Connection, since: date | None, until: date,
                  tz: ZoneInfo) -> list[DayEnergy]:
    """Jours de `since` (à défaut, la première mesure) à `until`, non compris."""
    day = since or first_day(meters, journal, tz)
    days = []
    while day is not None and day < until:
        days.append(measure(meters, journal, day, tz))
        day += timedelta(days=1)
    return days


def update(db: sqlite3.Connection, meters: sqlite3.Connection, journal: sqlite3.Connection, now: datetime,
           tz: ZoneInfo, config_hash: str) -> int:
    """Enregistre les journées terminées qui manquent ; renvoie leur nombre.

    La dernière enregistrée est refaite : ses relevés ont pu être écrits en retard
    (heure pas encore synchronisée, base occupée).
    """
    db.executescript(_SCHEMA)
    last = db.execute("SELECT max(day) FROM energy_day").fetchone()[0]
    days = measure_since(meters, journal, date.fromisoformat(last) if last else None, now.astimezone(tz).date(), tz)
    with db:
        db.executemany(
            "INSERT OR REPLACE INTO energy_day VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(d.day.isoformat(), d.production_kwh, d.consumption_kwh, d.covered_s, d.enlighten_kwh,
              now.isoformat(), config_hash) for d in days])
    return len(days)
