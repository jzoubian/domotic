"""Couleur Tempo du jour.

Source par défaut : api-couleur-tempo.fr (service public, sans compte), qui
répond par exemple :
    {"dateJour": "2026-12-06", "codeJour": 1, "periode": "2026-2027", "libCouleur": "Bleu"}
avec codeJour : 0 = inconnu, 1 = bleu, 2 = blanc, 3 = rouge.

Le « jour Tempo » va de 6h à 6h. La couleur ne sert qu'en heures pleines, entre
6h et 22h : celle du jour calendaire est donc la bonne.

La couleur du lendemain est annoncée vers 11h (application EDF), 17h au plus tard
selon le contrat : elle n'est demandée qu'à partir de `tomorrow_from`, puis relue
une fois à partir de `tomorrow_check`, au cas où elle aurait changé entre-temps.
"""

from __future__ import annotations

import json
import logging
import time as _time
import urllib.request
from dataclasses import dataclass
from datetime import date, time, timedelta

from domotic.water_heater import Tempo

log = logging.getLogger("domotic.tempo")

_CODES = {1: Tempo.BLUE, 2: Tempo.WHITE, 3: Tempo.RED}


def parse(payload: dict, expected_day: date) -> Tempo:
    # Une réponse portant sur un autre jour est traitée comme inconnue.
    if payload.get("dateJour") != expected_day.isoformat():
        return Tempo.UNKNOWN
    return _CODES.get(payload.get("codeJour"), Tempo.UNKNOWN)


@dataclass(frozen=True)
class TempoDay:
    """Jour Tempo dont la couleur est publiée."""

    day: date
    color: Tempo
    period: str  # saison Tempo, ex. « 2026-2027 »


def season_start(day: date) -> date:
    """La saison Tempo va du 1er septembre au 31 août."""
    return date(day.year if day.month >= 9 else day.year - 1, 9, 1)


@dataclass(frozen=True)
class SeasonCount:
    """Contingents annuels, et jours déjà passés à la date du relevé (incluse).

    Le relevé couvre la période d'avant le journal. Il n'est pris en compte que
    pendant sa propre saison : les compteurs repartent donc de zéro tout seuls
    au 1er septembre.
    """

    white_total: int
    red_total: int
    count_date: date
    white_at_count: int
    red_at_count: int

    def used(self, colors: dict[date, str], today: date) -> tuple[int, int, int]:
        """Jours blancs passés, rouges passés, et jours sans couleur enregistrée ; aujourd'hui compris."""
        first = season_start(today)
        white = red = 0
        if first <= self.count_date <= today:
            white, red = self.white_at_count, self.red_at_count
            first = self.count_date + timedelta(days=1)
        days = [first + timedelta(days=i) for i in range((today - first).days + 1)]
        seen = [colors.get(d) for d in days]
        return white + seen.count(Tempo.WHITE.value), red + seen.count(Tempo.RED.value), seen.count(None)


class TempoSource:
    """Garde la couleur d'un jour une fois connue ; réessaie périodiquement sinon.

    Aucune lecture avant l'heure `start`. Une couleur lue avant l'heure `check`
    est relue ensuite, jusqu'à une réponse valable ; d'ici là, elle est conservée.

    `known` et `error` décrivent le dernier appel à `color()` : jour qui vient
    d'être obtenu, ou échec de lecture. Ils valent None sinon.
    """

    def __init__(self, url: str, retry_s: float, timeout_s: float,
                 start: time = time.min, check: time = time.min) -> None:
        self.url = url
        self.retry_s = retry_s
        self.timeout_s = timeout_s
        self.start = start
        self.check = check
        self._day: date | None = None
        self._color = Tempo.UNKNOWN
        self._settled = False  # couleur lue après l'heure de vérification
        self._last_attempt = float("-inf")
        self.known: TempoDay | None = None
        self.error: str | None = None

    def color(self, day: date, clock: time) -> Tempo:
        """Couleur du jour `day` ; `clock` est l'heure locale de l'appel."""
        self.known = self.error = None
        if day != self._day:
            self._day, self._color, self._settled = day, Tempo.UNKNOWN, False
            self._last_attempt = float("-inf")
        due = clock >= self.start and (self._color is Tempo.UNKNOWN or (clock >= self.check and not self._settled))
        if due and _time.monotonic() - self._last_attempt >= self.retry_s:
            self._last_attempt = _time.monotonic()
            try:
                with urllib.request.urlopen(self.url, timeout=self.timeout_s) as resp:
                    payload = json.load(resp)
                color = parse(payload, day)
                if color is not Tempo.UNKNOWN:
                    if self._color not in (Tempo.UNKNOWN, color):
                        log.warning("couleur du %s corrigée : %s, et non %s", day, color.value, self._color.value)
                    self._color, self._settled = color, clock >= self.check
                    self.known = TempoDay(day, color, str(payload.get("periode", "")))
            except Exception as exc:  # réponse illisible comprise : la couleur ne change pas
                self.error = str(exc)
        return self._color
