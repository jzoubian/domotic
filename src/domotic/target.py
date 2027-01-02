"""Temps de chauffe visé aujourd'hui, ajusté à 6h par `domotic-estimate`.

Sans valeur du jour (estimation en panne, base illisible, réglage modifié depuis),
c'est le réglage `heating_target_min` : une panne des compteurs ne peut ni arrêter
ni allonger la chauffe de nuit. Lecture seule.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta

from domotic.config import Config
from domotic.estimate import read_only


@dataclass(frozen=True)
class Target:
    heating: timedelta
    reason: str


def read(cfg: Config, now: datetime) -> Target:
    heater = cfg.heater
    today = heater.heating_day(now)[0].astimezone(heater.timezone).date()
    try:
        with closing(read_only(cfg.estimate_store)) as db:
            row = db.execute("SELECT target_min, setting_min, reason FROM heating_target WHERE day = ?",
                             (today.isoformat(),)).fetchone()
        if row is None:
            return Target(heater.heating_target, "réglage : pas d'ajustement aujourd'hui")
        heating, setting = timedelta(minutes=row[0]), timedelta(minutes=row[1])
    except (sqlite3.Error, TypeError, ValueError, OverflowError) as exc:
        return Target(heater.heating_target, f"réglage : ajustement illisible ({exc})")
    if setting != heater.heating_target:
        return Target(heater.heating_target, "réglage modifié depuis 6h")
    if not heater.heating_step:
        return Target(heater.heating_target, "réglage fixe")
    return Target(heater.bounded_target(heating), row[2])
