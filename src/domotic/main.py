"""Boucle principale : mesurer, décider, commander, journaliser.

Le fichier de configuration est comparé à chaque cycle. S'il a changé et qu'il
est valide, le contrôleur ouvre le Shelly et repart avec la nouvelle version ;
s'il est invalide, il garde l'ancienne.
"""

from __future__ import annotations

import argparse
import logging
import signal
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from domotic import config as config_mod
from domotic import enphase, manual, shelly, surplus, target
from domotic.journal import Journal
from domotic.manual import Manual
from domotic.ntp import ClockSource
from domotic.tempo import TempoSource
from domotic.water_heater import WaterHeaterController

log = logging.getLogger("domotic")

TOKEN_WARNING = timedelta(days=30)


class _TokenWatch:
    """Suit l'échéance du jeton : journalisée quand elle change, rappelée chaque jour."""

    def __init__(self, cfg: config_mod.Config, journal: Journal) -> None:
        self.file = cfg.enphase_token_file
        self.journal = journal
        self._known: tuple[datetime | None] | None = None
        self._last_warning: datetime | None = None

    def check(self, now: datetime) -> None:
        remind = self._last_warning is None or now - self._last_warning > timedelta(days=1)
        try:
            exp = enphase.token_expiry(self.file.read_text().strip())
        except (OSError, ValueError) as exc:
            if remind:
                log.error("jeton Enphase illisible : %s", exc)
                self._last_warning = now
            return
        if self._known != (exp,):
            self._known = (exp,)
            self.journal.token_expiry(now, exp)
            remind = True
        if remind:
            _warn_expiry(exp, now)
            self._last_warning = now


def _warn_expiry(exp: datetime | None, now: datetime) -> None:
    if exp is None:
        log.warning("date d'expiration du jeton Enphase inconnue")
    elif exp - now < TOKEN_WARNING:
        log.warning("le jeton Enphase expire le %s : le renouveler", exp.date())


class _ConfigWatch:
    """Détecte une nouvelle version valide du fichier de configuration."""

    def __init__(self, cfg: config_mod.Config) -> None:
        self.cfg = cfg
        self._rejected: str | None = None

    def poll(self) -> config_mod.Config | None:
        try:
            text = self.cfg.path.read_text()
        except (OSError, ValueError) as exc:
            log.warning("configuration illisible, version %s conservée : %s", self.cfg.hash, exc)
            return None
        if text in (self.cfg.text, self._rejected):
            return None
        try:
            return config_mod.parse(text, self.cfg.path)
        except Exception as exc:  # fichier mal formé, clé absente, valeur incohérente
            self._rejected = text
            log.error("nouvelle configuration invalide, version %s conservée : %r", self.cfg.hash, exc)
            return None


def _actuate(cfg: config_mod.Config, on: bool) -> None:
    shelly.set_switch(cfg.shelly_host, cfg.shelly_channel, on, cfg.shelly_watchdog_s, cfg.http_timeout_s,
                      cfg.shelly_password_file)


def _manual(cfg: config_mod.Config, now: datetime) -> tuple[Manual | None, str | None]:
    """Commande manuelle en cours. Fichier illisible : arrêt, la volonté de l'utilisateur est inconnue."""
    try:
        return manual.read(cfg.manual_file, now, cfg.manual_max_on), None
    except (OSError, ValueError) as exc:
        return Manual(False, None), f"manuel: {exc}"


def run(cfg: config_mod.Config, once: bool = False) -> config_mod.Config | None:
    """Tourne jusqu'à l'arrêt (None) ou jusqu'à une nouvelle configuration (renvoyée)."""
    now = datetime.now(timezone.utc)
    ctrl = WaterHeaterController(cfg.heater, now)
    tempo_src = TempoSource(cfg.tempo_url, cfg.tempo_retry_s, cfg.http_timeout_s)
    tomorrow_src = TempoSource(cfg.tempo_tomorrow_url, cfg.tempo_retry_s, cfg.http_timeout_s,
                               start=cfg.tempo_tomorrow_from)
    clock = ClockSource(cfg.ntp_server, cfg.ntp_period_s, cfg.ntp_max_age_s, cfg.ntp_max_offset_s, cfg.http_timeout_s)
    journal = Journal(cfg.journal_path, cfg.hash, cfg.text)
    log.info("démarrage, config %s, %s", cfg.hash, "SIMULATION" if cfg.dry_run else "COMMANDE RÉELLE")
    token_watch = _TokenWatch(cfg, journal)
    config_watch = _ConfigWatch(cfg)

    stop = False

    def _stop(*_):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    if not cfg.dry_run:
        try:
            _actuate(cfg, False)  # état sûr au démarrage
        except Exception as exc:  # la boucle renvoie la commande à chaque cycle
            log.warning("Shelly injoignable au démarrage : %s", exc)

    last_on: bool | None = None
    last_aim: target.Target | None = None
    try:
        while not stop:
            t0 = time.monotonic()
            now = datetime.now(timezone.utc)
            errors = []
            token_watch.check(now)

            clock_ok = clock.ok()
            if clock.last_check:
                journal.clock_check(now, clock_ok, clock.last_check)
                if clock.last_check.error:
                    errors.append(f"ntp: {clock.last_check.error}")

            try:
                reports = enphase.read_inverters(cfg.enphase_host, cfg.enphase_token_file, cfg.http_timeout_s)
                pv = enphase.aggregate(reports)
                journal.inverters(reports)
            except Exception as exc:  # affichage seulement : la décision vient des compteurs
                pv = None
                errors.append(f"enphase: {exc}")

            try:
                measured = surplus.read(cfg, journal.db, now)
            except Exception as exc:  # excédent inconnu : plus de chauffe solaire, la nuit continue
                measured = None
                errors.append(f"compteurs: {exc}")

            local = now.astimezone(cfg.heater.timezone)
            today = local.date()
            tempo = tempo_src.color(today, local.time())
            if tempo_src.error:
                errors.append(f"tempo: {tempo_src.error}")
            order, problem = _manual(cfg, now)
            if problem:
                errors.append(problem)
            day_start, _ = cfg.heater.heating_day(now)
            heated = journal.heated(day_start, now, cfg.period_s, cfg.dry_run)
            aim = target.read(cfg, now)
            if aim != last_aim:
                log.info("temps de chauffe visé : %.0f min — %s", aim.heating / timedelta(minutes=1), aim.reason)
                last_aim = aim
            decision = ctrl.step(now, measured, tempo, clock_ok=clock_ok, heated=heated, target=aim.heating, manual=order)

            if not cfg.dry_run:
                try:
                    _actuate(cfg, decision.on)  # renvoyé à chaque cycle : réarme le chien de garde
                except Exception as exc:
                    errors.append(f"shelly: {exc}")

            # Couleur du lendemain : pour l'affichage, après la commande, sans effet sur elle.
            tomorrow_src.color(today + timedelta(days=1), local.time())
            if tomorrow_src.error:
                errors.append(f"tempo demain: {tomorrow_src.error}")
            for src in (tempo_src, tomorrow_src):
                if src.known:
                    journal.tempo_day(now, src.known)

            if measured:
                journal.surplus(now, measured, cfg.heater.required_surplus_w(tempo, measured.heater_power_w))
            error = "; ".join(errors) or None
            journal.tick(ts=now, pv=pv, tempo=tempo, on_wanted=decision.on,
                         reason=decision.reason, dry_run=cfg.dry_run, error=error)
            if decision.on != last_on:
                log.info("%s — %s (excédent=%s, tempo=%s)", "MARCHE" if decision.on else "ARRÊT",
                         decision.reason, f"{measured.watts:.0f} W" if measured else "n/d", tempo.value)
                last_on = decision.on
            if error:
                log.warning(error)

            if once:
                break
            time.sleep(max(0.0, cfg.period_s - (time.monotonic() - t0)))
            if not stop and (new_cfg := config_watch.poll()) is not None:
                log.info("nouvelle configuration %s, remplace %s", new_cfg.hash, cfg.hash)
                return new_cfg
    finally:
        if not cfg.dry_run:
            try:
                _actuate(cfg, False)
            except Exception as exc:
                log.warning("impossible d'ouvrir le Shelly à l'arrêt (chien de garde actif) : %s", exc)
        journal.close()
        log.info("arrêt")
    return None


def main() -> None:
    ap = argparse.ArgumentParser(description="Contrôleur solaire du chauffe-eau")
    ap.add_argument("--config", type=Path, default=Path("/etc/domotic/controller/config.toml"))
    ap.add_argument("--once", action="store_true", help="un seul cycle (essai)")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    cfg: config_mod.Config | None = config_mod.load(args.config)
    while cfg is not None:
        cfg = run(cfg, once=args.once)


if __name__ == "__main__":
    main()
