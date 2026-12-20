"""Contrôle de l'heure du Pi par interrogation directe d'un serveur NTP (SNTP, RFC 4330).

Le Pi 3 n'a pas d'horloge sauvegardée, et les heures creuses dépendent de
l'heure. Le contrôleur ne règle pas l'horloge (systemd-timesyncd s'en charge) :
il vérifie que le serveur répond et que l'écart est petit.
"""

from __future__ import annotations

import os
import socket
import struct
import time
from dataclasses import dataclass

_NTP_TO_UNIX_S = 2_208_988_800  # de 1900 à 1970


def query_offset_s(server: str, timeout_s: float, port: int = 123) -> float:
    """Écart en secondes entre le serveur et l'horloge locale (positif : le Pi retarde)."""
    cookie = os.urandom(8)  # rendu tel quel par le serveur : écarte une réponse étrangère
    request = b"\x23" + bytes(39) + cookie  # version 4, mode client
    family, kind, proto, _, address = socket.getaddrinfo(server, port, type=socket.SOCK_DGRAM)[0]
    with socket.socket(family, kind, proto) as sock:
        sock.settimeout(timeout_s)
        sock.connect(address)
        sent = time.time()
        sock.send(request)
        reply = sock.recv(512)
        received = time.time()
    if len(reply) < 48 or reply[0] & 7 != 4 or reply[24:32] != cookie:
        raise ValueError("réponse NTP invalide")
    if reply[0] >> 6 == 3 or not 1 <= reply[1] <= 15:
        raise ValueError("serveur NTP non synchronisé")
    server_received, server_sent = (_unix(reply[i:i + 8]) for i in (32, 40))
    return ((server_received - sent) + (server_sent - received)) / 2


def _unix(stamp: bytes) -> float:
    seconds, fraction = struct.unpack("!II", stamp)
    # Modulo 2^32 : reste juste après le retour à zéro du compteur NTP en 2036.
    return (seconds - _NTP_TO_UNIX_S) % 2**32 + fraction / 2**32


@dataclass(frozen=True)
class ClockCheck:
    """Résultat d'une interrogation ; `offset_s` vaut None si elle a échoué."""

    offset_s: float | None
    error: str | None


class ClockSource:
    """Dit si l'heure est sûre : dernier contrôle réussi assez récent, écart assez petit.

    `last_check` décrit l'interrogation faite par le dernier appel à `ok()`,
    ou None s'il n'y en a pas eu.
    """

    def __init__(self, server: str, period_s: float, max_age_s: float, max_offset_s: float, timeout_s: float) -> None:
        self.server = server
        self.period_s = period_s
        self.max_age_s = max_age_s
        self.max_offset_s = max_offset_s
        self.timeout_s = timeout_s
        self._last_good = float("-inf")  # horloge monotone, insensible aux sauts d'heure
        self.last_check: ClockCheck | None = None

    def ok(self) -> bool:
        self.last_check = None
        # Après un échec, nouvel essai à chaque cycle.
        if time.monotonic() - self._last_good >= self.period_s:
            self._check()
        return time.monotonic() - self._last_good < self.max_age_s

    def _check(self) -> None:
        try:
            offset = query_offset_s(self.server, self.timeout_s)
        except (OSError, ValueError) as exc:
            self.last_check = ClockCheck(None, str(exc))
            return
        if abs(offset) > self.max_offset_s:
            self._last_good = float("-inf")  # heure fausse : plus aucune tolérance
            self.last_check = ClockCheck(offset, f"horloge décalée de {offset:.0f} s")
            return
        self._last_good = time.monotonic()
        self.last_check = ClockCheck(offset, None)
