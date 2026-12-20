"""Commande du Shelly Pro 1 (API RPC locale, génération 2+).

Le contact sec du Shelly alimente la bobine du contacteur du ballon.

Chien de garde : chaque fermeture est envoyée avec `toggle_after`, ce qui
rouvre le contact automatiquement si la commande n'est pas renouvelée (par
exemple si le contrôleur ou le Pi s'arrête).
"""

from __future__ import annotations

import json
import urllib.request


def switch_url(host: str, channel: int, on: bool, watchdog_s: int | None) -> str:
    url = f"http://{host}/rpc/Switch.Set?id={channel}&on={'true' if on else 'false'}"
    if on and watchdog_s:
        url += f"&toggle_after={watchdog_s}"
    return url


def set_switch(host: str, channel: int, on: bool, watchdog_s: int | None, timeout_s: float) -> dict:
    with urllib.request.urlopen(switch_url(host, channel, on, watchdog_s), timeout=timeout_s) as resp:
        return json.load(resp)
