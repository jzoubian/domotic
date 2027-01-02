"""Commande du Shelly Pro 1 (API RPC locale, génération 2+).

Le contact sec du Shelly alimente la bobine du contacteur du ballon.

Chien de garde : chaque fermeture est envoyée avec `toggle_after`, ce qui
rouvre le contact automatiquement si la commande n'est pas renouvelée (par
exemple si le contrôleur ou le Pi s'arrête).

Mot de passe : si le Shelly répond 401, la commande est renvoyée avec une
authentification digest SHA-256 (RFC 7616), que `urllib` ne sait pas faire en
Python 3.13. Le fichier du mot de passe n'est lu qu'à ce moment : un fichier
absent ne bloque pas la chauffe d'un Shelly sans mot de passe.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import urllib.error
import urllib.request
from pathlib import Path

USER = "admin"  # imposé par le Shelly


def switch_url(host: str, channel: int, on: bool, watchdog_s: int | None) -> str:
    url = f"http://{host}/rpc/Switch.Set?id={channel}&on={'true' if on else 'false'}"
    if on and watchdog_s:
        url += f"&toggle_after={watchdog_s}"
    return url


def digest_header(challenge: str, user: str, password: str, method: str, uri: str, cnonce: str) -> str:
    """En-tête Authorization qui répond à l'en-tête WWW-Authenticate `challenge`."""
    scheme, _, rest = challenge.partition(" ")
    fields = urllib.request.parse_keqv_list(urllib.request.parse_http_list(rest))
    if scheme.lower() != "digest" or fields.get("algorithm", "").upper() != "SHA-256":
        raise ValueError("authentification non prise en charge (digest SHA-256 attendu)")
    realm, nonce, nc = fields["realm"], fields["nonce"], "00000001"  # nonce neuf à chaque commande

    def sha256(*parts: str) -> str:
        return hashlib.sha256(":".join(parts).encode()).hexdigest()

    response = sha256(sha256(user, realm, password), nonce, nc, cnonce, "auth", sha256(method, uri))
    return (f'Digest username="{user}", realm="{realm}", nonce="{nonce}", uri="{uri}", '
            f'algorithm=SHA-256, qop=auth, nc={nc}, cnonce="{cnonce}", response="{response}"')


def set_switch(host: str, channel: int, on: bool, watchdog_s: int | None, timeout_s: float,
               password_file: Path | None = None) -> dict:
    request = urllib.request.Request(switch_url(host, channel, on, watchdog_s))
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        if exc.code != 401:
            raise
        challenge = exc.headers.get("WWW-Authenticate", "")
        exc.close()
    if password_file is None:
        raise PermissionError("mot de passe exigé, mais password_file n'est pas configuré")
    password = password_file.read_text().strip()  # relu à chaque fois : changement sans redémarrage
    request.add_header("Authorization", digest_header(
        challenge, USER, password, request.get_method(), request.selector, secrets.token_hex(16)))
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        if exc.code != 401:
            raise
        exc.close()
        raise PermissionError("mot de passe refusé (401)") from None
