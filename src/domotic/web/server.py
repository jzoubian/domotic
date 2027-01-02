"""Interface web de supervision et de configuration.

Processus séparé du contrôleur : il lit le journal SQLite, lit et modifie le
fichier de configuration, et n'interroge aucun équipement. Son arrêt ne change
rien à la chauffe.

Consultation libre ; toute modification demande le code à 6 chiffres. Prévu pour
le réseau local ou le VPN, jamais exposé sur Internet.
"""

from __future__ import annotations

import argparse
import logging
import sqlite3
import tomllib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from domotic import config, estimate, manual
from domotic.web import history, pages, readings, settings
from domotic.web.pin import PinError, PinGuard, read_pin

log = logging.getLogger("domotic.web")

MAX_FORM_BYTES = 10_000
_STATIC = {"/style.css": "text/css", "/app.js": "text/javascript"}


@dataclass(frozen=True)
class WebConfig:
    listen: str
    port: int
    controller_config: Path
    pin_file: Path
    max_pin_failures: int
    lockout_s: float
    zelec_config: Path | None = None  # None : compteurs non installés
    backup_status: Path | None = None  # None : sauvegarde non installée


def load_web_config(path: Path) -> WebConfig:
    raw = tomllib.loads(path.read_text())["web"]
    return WebConfig(
        listen=raw["listen"],
        port=int(raw["port"]),
        controller_config=Path(raw["controller_config"]),
        pin_file=Path(raw["pin_file"]),
        max_pin_failures=int(raw["max_pin_failures"]),
        lockout_s=float(raw["lockout_s"]),
        zelec_config=Path(raw["zelec_config"]) if "zelec_config" in raw else None,
        backup_status=Path(raw["backup_status"]) if "backup_status" in raw else None,
    )


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, cfg: WebConfig, guard: PinGuard) -> None:
        self.controller_config = cfg.controller_config
        self.zelec_config = cfg.zelec_config
        self.backup_status = cfg.backup_status
        self.guard = guard
        super().__init__((cfg.listen, cfg.port), Handler)


class Handler(BaseHTTPRequestHandler):
    server: Server
    timeout = 15  # un téléphone qui perd le réseau ne doit pas garder un fil occupé

    def do_GET(self) -> None:
        self._guarded(self._get)

    def do_POST(self) -> None:
        self._guarded(self._post)

    def _guarded(self, action) -> None:
        try:
            action()
        except ConnectionError:
            pass
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as exc:
            log.exception("page %s", self.path)
            self._html(pages.failure(exc), 500)

    def _get(self) -> None:
        url = urlsplit(self.path)
        if url.path in _STATIC:
            body = (resources.files("domotic.web") / url.path[1:]).read_bytes()
            return self._send(200, _STATIC[url.path], body)
        cfg = config.load(self.server.controller_config)
        if order := pages.ORDERS.get(url.path):
            return self._html(pages.order_form(order, cfg))
        if url.path == pages.HISTORY_PATH:
            if (wanted := history.parse_query(url.query)) is None:
                return self._html(pages.not_found(), 404)
            return self._html(history.view(cfg, _meters_config(self.server.zelec_config), *wanted,
                                           datetime.now(timezone.utc)))
        panel, editing = self._route(url.path)
        if panel is None:
            return self._html(pages.not_found(), 404)
        if editing:
            values = {s: settings.current(cfg.text, s) for s in panel.settings}
            return self._html(pages.edit(panel, values, cfg.hash))
        now = datetime.now(timezone.utc)
        snap = readings.read(cfg, now, _meters_config(self.server.zelec_config), self.server.backup_status)
        self._html(pages.view(panel, cfg, snap, now, _read_manual(cfg, now)))

    def _post(self) -> None:
        url_path = urlsplit(self.path).path
        order = pages.ORDERS.get(url_path)
        panel, editing = self._route(url_path)
        if order is None and not editing:
            return self._html(pages.not_found(), 404)
        size = int(self.headers.get("Content-Length") or 0)
        if not 0 <= size <= MAX_FORM_BYTES:
            return self._html(pages.not_found(), 413)
        form = parse_qs(self.rfile.read(size).decode("utf-8", "replace"))
        if order:
            return self._post_order(order, form)
        path = self.server.controller_config
        values = {}
        try:
            self.server.guard.check(form.get("pin", [""])[0])
            values = {s: s.parse(form.get(s.key, [])) for s in panel.settings}
            settings.save(path, form.get("hash", [""])[0], values)
        except (PinError, settings.SettingsError) as exc:
            log.warning("modification refusée (%s) : %s", self.client_address[0], exc)
            cfg = config.load(path)
            shown = {s: _typed(s, form, cfg.text) for s in panel.settings}
            return self._html(pages.edit(panel, shown, cfg.hash, str(exc)),
                              403 if isinstance(exc, PinError) else 400)
        log.info("configuration modifiée depuis %s : %s", self.client_address[0],
                 ", ".join(f"{s.section}.{s.key} = {v}" for s, v in values.items()))
        self._redirect(panel.path)

    def _post_order(self, order: pages.Order, form: dict[str, list[str]]) -> None:
        cfg = config.load(self.server.controller_config)
        try:
            self.server.guard.check(form.get("pin", [""])[0])
            hours = form.get("hours", [""])[0]
            if order.on is not None and hours not in order.durations(cfg):
                raise settings.SettingsError("Durée non proposée.")
        except (PinError, settings.SettingsError) as exc:
            log.warning("commande refusée (%s) : %s", self.client_address[0], exc)
            return self._html(pages.order_form(order, cfg, str(exc)), 403 if isinstance(exc, PinError) else 400)
        if order.on is None:
            cfg.manual_file.unlink(missing_ok=True)
        else:
            until = datetime.now(timezone.utc) + timedelta(hours=int(hours)) if hours else None
            # Lisible par le contrôleur, qui tourne sous un autre utilisateur.
            settings.replace_file(cfg.manual_file, manual.dumps(manual.Manual(order.on, until)), 0o644)
        log.info("commande manuelle depuis %s : %s %s", self.client_address[0], order.title, hours)
        self._redirect(pages.HEATER.path)

    def _redirect(self, path: str) -> None:
        self.send_response(303)
        self.send_header("Location", path)
        self.send_header("Content-Length", "0")
        self.end_headers()

    @staticmethod
    def _route(path: str) -> tuple[pages.Panel | None, bool]:
        for panel in pages.PANELS:
            if path == panel.path:
                return panel, False
            if panel.settings and path == f"{panel.path}/modifier":
                return panel, True
        return None, False

    def _html(self, body: str, status: int = 200) -> None:
        self._send(status, "text/html", body.encode())

    def _send(self, status: int, kind: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; style-src 'self'; script-src 'self'; connect-src 'self';"
                         " form-action 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args) -> None:
        log.debug(format, *args)


def _meters_config(path: Path | None) -> estimate.EstimateConfig | None:
    """Sans configuration lisible, l'interface se passe des compteurs."""
    if path is None:
        return None
    try:
        return estimate.load_config(path)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        log.warning("compteurs ignorés, %s illisible : %r", path, exc)
        return None


def _read_manual(cfg: config.Config, now: datetime) -> manual.Manual | str | None:
    """Commande en cours, None en automatique, ou le problème de lecture."""
    try:
        return manual.read(cfg.manual_file, now, cfg.manual_max_on)
    except (OSError, ValueError) as exc:
        return str(exc)


def _typed(setting: settings.Setting, form: dict[str, list[str]], text: str):
    """Valeur saisie si elle est recevable, sinon celle du fichier."""
    try:
        return setting.parse(form.get(setting.key, []))
    except settings.SettingsError:
        return settings.current(text, setting)


def main() -> None:
    ap = argparse.ArgumentParser(description="Interface web du contrôleur")
    ap.add_argument("--config", type=Path, default=Path("/etc/domotic/web.toml"))
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    cfg = load_web_config(args.config)
    read_pin(cfg.pin_file)  # un code absent ou mal formé se voit dès le démarrage
    guard = PinGuard(lambda: read_pin(cfg.pin_file), cfg.max_pin_failures, cfg.lockout_s)
    with Server(cfg, guard) as server:
        log.info("http://%s:%d, configuration %s", cfg.listen, cfg.port, cfg.controller_config)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
