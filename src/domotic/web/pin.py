"""Code à 6 chiffres exigé pour modifier la configuration.

Le code accompagne chaque enregistrement : ni session, ni cookie. Un million de
combinaisons s'essaient vite par programme ; après quelques échecs, toute
modification est donc bloquée un moment, même avec le bon code.
"""

from __future__ import annotations

import hmac
import math
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path


class PinError(Exception):
    """Code refusé ; le message est destiné à l'utilisateur."""


def read_pin(path: Path) -> str:
    pin = path.read_text().strip()
    if not re.fullmatch(r"[0-9]{6}", pin):
        raise ValueError(f"{path} doit contenir exactement 6 chiffres")
    return pin


class PinGuard:
    def __init__(self, read: Callable[[], str], max_failures: int, lockout_s: float,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._read = read  # relu à chaque essai : changement de code sans redémarrage
        self._max = max_failures
        self._lockout_s = lockout_s
        self._clock = clock
        self._failures = 0
        self._locked_until = float("-inf")
        self._lock = threading.Lock()

    def check(self, pin: str) -> None:
        with self._lock:
            left = self._locked_until - self._clock()
            if left > 0:
                raise PinError(f"Trop de codes faux. Réessayer dans {math.ceil(left / 60)} min.")
            try:
                expected = self._read()
            except (OSError, ValueError) as exc:
                raise PinError(f"Code illisible sur le Pi : {exc}") from exc
            if hmac.compare_digest(pin.encode(), expected.encode()):
                self._failures = 0
                return
            self._failures += 1
            if self._failures >= self._max:
                self._failures = 0
                self._locked_until = self._clock() + self._lockout_s
                raise PinError("Trop de codes faux. Modifications bloquées quelques minutes.")
            raise PinError("Code faux.")
