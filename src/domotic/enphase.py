"""Lecture de la production sur la passerelle Enphase (Envoy-S Standard, firmware 8).

Interface : HTTPS local, jeton propriétaire Enlighten (en-tête Bearer).
L'Envoy Standard n'a pas de tores de mesure : la production est la somme des
dernières remontées des micro-onduleurs, rafraîchies environ toutes les 15 min.
La nuit, les micro-onduleurs ne remontent plus rien : la donnée vieillit, ce
qui est normal.
"""

from __future__ import annotations

import base64
import json
import ssl
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from domotic.water_heater import PvReading

# L'Envoy présente un certificat auto-signé : la vérification TLS est
# désactivée. Acceptable sur le réseau local ; le jeton ne sort pas du LAN.
_INSECURE_TLS = ssl.create_default_context()
_INSECURE_TLS.check_hostname = False
_INSECURE_TLS.verify_mode = ssl.CERT_NONE


@dataclass(frozen=True)
class InverterReport:
    """Dernière remontée d'un micro-onduleur."""

    serial: str
    watts: float
    max_watts: float  # maximum observé par l'Envoy, pas la puissance nominale
    report_time: datetime  # UTC


def parse_reports(payload: list[dict]) -> list[InverterReport]:
    return [
        InverterReport(
            serial=str(inv["serialNumber"]),
            watts=float(inv["lastReportWatts"]),
            max_watts=float(inv["maxReportWatts"]),
            report_time=datetime.fromtimestamp(int(inv["lastReportDate"]), tz=timezone.utc),
        )
        for inv in payload
    ]


def aggregate(reports: list[InverterReport]) -> PvReading:
    """Agrège la réponse de /api/v1/production/inverters."""
    if not reports:
        raise ValueError("aucun micro-onduleur dans la réponse de l'Envoy")
    return PvReading(
        watts=sum(r.watts for r in reports),
        report_time=max(r.report_time for r in reports),
    )


def read_inverters(host: str, token_file: Path, timeout_s: float) -> list[InverterReport]:
    token = token_file.read_text().strip()  # relu à chaque fois : renouvellement à chaud
    req = urllib.request.Request(
        f"https://{host}/api/v1/production/inverters",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout_s, context=_INSECURE_TLS) as resp:
        return parse_reports(json.load(resp))


def token_expiry(token: str) -> datetime | None:
    """Date d'expiration du jeton (champ `exp` du JWT), sans vérifier sa signature."""
    try:
        payload_b64 = token.split(".")[1]
        payload_b64 += "=" * (-len(payload_b64) % 4)
        exp = json.loads(base64.urlsafe_b64decode(payload_b64))["exp"]
        return datetime.fromtimestamp(int(exp), tz=timezone.utc)
    except (IndexError, KeyError, ValueError):
        return None
