"""Commande manuelle du chauffe-eau : fichier écrit par l'interface web, lu par le contrôleur.

Fichier absent : mode automatique. Une chauffe forcée a toujours une fin ; un
arrêt forcé peut durer jusqu'à son annulation.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path


# L'heure du cycle est lue un peu avant le fichier, que l'interface a pu écrire entre-temps.
_TOLERANCE = timedelta(minutes=5)


@dataclass(frozen=True)
class Manual:
    on: bool
    until: datetime | None  # UTC


def dumps(manual: Manual) -> str:
    return json.dumps({"on": manual.on, "until_utc": manual.until.isoformat() if manual.until else None})


def read(path: Path, now: datetime, max_on: timedelta) -> Manual | None:
    """Commande en cours, None en automatique. Lève ValueError si le fichier est incohérent."""
    try:
        raw = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    try:
        on, until = raw["on"], raw["until_utc"]
        manual = Manual(on, datetime.fromisoformat(until) if until is not None else None)
        if not isinstance(on, bool) or (manual.until and manual.until.utcoffset() != timedelta(0)):
            raise ValueError("type ou fuseau inattendu")
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"commande manuelle illisible : {exc!r}") from exc
    if manual.until is not None and manual.until <= now:
        return None
    if on and (manual.until is None or manual.until - now > max_on + _TOLERANCE):
        raise ValueError("chauffe forcée sans fin, ou plus longue que la durée permise")
    return manual
