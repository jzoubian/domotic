"""Temps de chauffe visé pour la journée en cours : le besoin prévu, plus une marge.

Physique du besoin : il n'est connu que si le thermostat a coupé avant
l'ouverture du Shelly. Sinon on mesure la durée commandée, et viser cette mesure
réduirait la chauffe jour après jour. D'où deux protections :

- une marge au-dessus de la prévision, pour aller d'ordinaire jusqu'à la coupure ;
- si la veille n'a pas été mesurée jusqu'à la coupure (chauffe trop courte, arrêt
  forcé, compteur muet), retour au réglage `heating_target_min`, assez long pour
  chauffer tout le ballon.

Le réglage est aussi un plafond : une erreur de la prévision ou de sa base ne peut
donc que ramener au réglage ou raccourcir la chauffe d'un seul jour.

`choose` est pure ; `read` lit la base de `domotic-estimate`, en lecture seule.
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
    predicted: timedelta | None  # besoin prévu à 6h
    reason: str


def choose(setting: timedelta, margin: timedelta, predicted: timedelta | None, reached_cut: bool) -> Target:
    """`reached_cut` : la veille a été mesurée, et le thermostat avait coupé."""
    if predicted is None:
        return Target(setting, None, "réglage : pas de prévision aujourd'hui")
    if not reached_cut:
        return Target(setting, predicted, "réglage : coupure du thermostat non constatée la veille")
    if predicted + margin >= setting:
        return Target(setting, predicted, "réglage : plafond de la prévision")
    return Target(predicted + margin, predicted, "prévision et marge")


def read(cfg: Config, now: datetime) -> Target:
    heater = cfg.heater
    today = heater.heating_day(now)[0].astimezone(heater.timezone).date()
    try:
        with closing(read_only(cfg.estimate_store)) as db:
            prediction = db.execute("SELECT heating_min FROM prediction WHERE day = ?", (today.isoformat(),)).fetchone()
            yesterday = db.execute(
                "SELECT full FROM heating_day WHERE day = ? AND solar_min IS NOT NULL AND night_min IS NOT NULL",
                ((today - timedelta(days=1)).isoformat(),)).fetchone()
    except sqlite3.Error as exc:  # base absente avant la première estimation, ou illisible
        return Target(heater.heating_target, None, f"réglage : prévision illisible ({exc})")
    predicted = None if prediction is None or prediction[0] is None else timedelta(minutes=prediction[0])
    return choose(heater.heating_target, heater.heating_margin, predicted, bool(yesterday and yesterday[0]))
