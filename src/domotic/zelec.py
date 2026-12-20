"""Lecture des compteurs Zélec EM380PU par leur sortie impulsions (S0).

Physique de la mesure : le compteur ferme son optocoupleur de sortie une fois
par quantum d'énergie (1 / impulsions_par_kWh). Câblage côté Pi
(voir docs/branchement-zelec.md) : SO+ sur un GPIO tiré à 3,3 V, SO− à la
masse. Chaque impulsion donne donc un **front descendant**.

- Énergie : nombre d'impulsions / impulsions_par_kWh.
- Puissance : un quantum divisé par l'intervalle entre les deux dernières
  impulsions. Sans nouvelle impulsion, la puissance ne peut pas dépasser
  quantum / (temps écoulé depuis la dernière impulsion) : on prend le minimum
  des deux, ce qui fait tendre la mesure vers 0 quand la charge s'arrête.

Les impulsions trop rapprochées pour être physiques (puissance supérieure à
`max_power_w`) sont rejetées comme parasites.

L'énergie est comptée par jour : `DailyStore` range les impulsions de chaque jour
local, donc l'index repart de zéro à minuit et survit à un redémarrage.

La logique de comptage (`PulseMeter`) est pure et testée ; seule `watch()`
touche au matériel (bibliothèque `gpiod`, dépendance optionnelle `pi`).
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import signal
import sqlite3
import time
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

log = logging.getLogger("domotic.zelec")

JOULES_PER_KWH = 3.6e6


@dataclass(frozen=True)
class MeterSpec:
    name: str               # « consommation », « production »
    gpio: int               # numéro BCM de la ligne (ex. 17 pour la broche 11)
    pulses_per_kwh: float   # lu sur la face avant du compteur
    max_power_w: float      # au-delà, l'impulsion est un parasite

    @property
    def joules_per_pulse(self) -> float:
        return JOULES_PER_KWH / self.pulses_per_kwh

    @property
    def min_interval_s(self) -> float:
        return self.joules_per_pulse / self.max_power_w


class PulseMeter:
    """Compteur d'impulsions d'un EM380PU. Les temps sont en secondes, horloge monotone."""

    def __init__(self, spec: MeterSpec):
        self.spec = spec
        self.pulses = 0
        self.rejected = 0
        self._last: float | None = None
        self._interval: float | None = None

    def pulse(self, t: float) -> bool:
        """Enregistre un front descendant à l'instant t. Renvoie False s'il est rejeté."""
        if self._last is not None:
            dt = t - self._last
            if dt < self.spec.min_interval_s:
                self.rejected += 1
                return False
            self._interval = dt
        self._last = t
        self.pulses += 1
        return True

    @property
    def energy_kwh(self) -> float:
        return self.pulses / self.spec.pulses_per_kwh

    def power_w(self, now: float) -> float | None:
        """Puissance moyenne estimée ; None tant que deux impulsions n'ont pas été vues."""
        if self._interval is None or self._last is None:
            return None
        q = self.spec.joules_per_pulse
        since_last = max(now - self._last, 0.0)
        bound = q / since_last if since_last > 0 else float("inf")
        return min(q / self._interval, bound)


class DailyStore:
    """Impulsions par compteur et par jour local (SQLite) ; garde l'historique."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS daily ("
            " day TEXT NOT NULL, meter TEXT NOT NULL, pulses INTEGER NOT NULL, kwh REAL NOT NULL,"
            " pulses_per_kwh REAL NOT NULL, config_hash TEXT NOT NULL, PRIMARY KEY (day, meter))"
        )

    def add(self, day: date, spec: MeterSpec, pulses: int, config_hash: str) -> None:
        self.db.execute(
            "INSERT INTO daily VALUES (?1, ?2, ?3, ?4, ?5, ?6) ON CONFLICT (day, meter) DO UPDATE SET"
            " pulses = pulses + ?3, kwh = kwh + ?4, pulses_per_kwh = ?5, config_hash = ?6",
            (day.isoformat(), spec.name, pulses, pulses / spec.pulses_per_kwh, spec.pulses_per_kwh, config_hash),
        )
        self.db.commit()

    def kwh(self, day: date, spec: MeterSpec) -> float:
        row = self.db.execute(
            "SELECT kwh FROM daily WHERE day = ? AND meter = ?", (day.isoformat(), spec.name)
        ).fetchone()
        return row[0] if row else 0.0

    def close(self) -> None:
        self.db.close()


class DailyIndex:
    """Index journalier d'un compteur : remis à zéro au changement de jour local."""

    def __init__(self, meter: PulseMeter, store: DailyStore, day: date, config_hash: str) -> None:
        self.meter = meter
        self.store = store
        self.day = day
        self.config_hash = config_hash
        self._saved = meter.pulses

    def roll(self, day: date) -> None:
        """À appeler avant chaque impulsion : range ce qui précède dans le bon jour."""
        if day != self.day:
            self.save()
            self.day = day

    def save(self) -> None:
        self.store.add(self.day, self.meter.spec, self.meter.pulses - self._saved, self.config_hash)
        self._saved = self.meter.pulses

    @property
    def kwh(self) -> float:
        unsaved = (self.meter.pulses - self._saved) / self.meter.spec.pulses_per_kwh
        return self.store.kwh(self.day, self.meter.spec) + unsaved


# --- Configuration ----------------------------------------------------------


@dataclass(frozen=True)
class ZelecConfig:
    text: str
    hash: str
    chip: str
    debounce_ms: float
    report_s: float
    timezone: ZoneInfo
    store: Path
    meters: tuple[MeterSpec, ...]


def load_config(path: Path) -> ZelecConfig:
    text = path.read_text()
    raw = tomllib.loads(text)["zelec"]
    meters = tuple(
        MeterSpec(
            name=m["name"],
            gpio=int(m["gpio"]),
            pulses_per_kwh=float(m["pulses_per_kwh"]),
            max_power_w=float(m["max_power_w"]),
        )
        for m in raw["meters"]
    )
    if len({m.name for m in meters}) != len(meters):
        raise ValueError("zelec : deux compteurs du même nom")
    if len({m.gpio for m in meters}) != len(meters):
        raise ValueError("zelec : deux compteurs sur le même GPIO")
    cfg = ZelecConfig(
        text=text,
        hash=hashlib.sha256(text.encode()).hexdigest()[:12],
        chip=raw["chip"],
        debounce_ms=float(raw["debounce_ms"]),
        report_s=float(raw["report_s"]),
        timezone=ZoneInfo(raw["timezone"]),
        store=Path(raw["store"]),
        meters=meters,
    )
    for m in meters:
        # L'anti-rebond matériel ne doit pas avaler de vraies impulsions.
        if cfg.debounce_ms / 1000 >= m.min_interval_s:
            raise ValueError(f"zelec : debounce_ms trop grand pour le compteur {m.name}")
    return cfg


# --- Matériel ---------------------------------------------------------------


def watch(cfg: ZelecConfig, on_pulse: Callable[[int, float], None], should_stop: Callable[[], bool]) -> None:
    """Attend les fronts descendants et appelle on_pulse(gpio, t_monotone_s)."""
    import gpiod  # dépendance optionnelle : uv sync --extra pi
    from gpiod.line import Bias, Direction, Edge

    settings = gpiod.LineSettings(
        direction=Direction.INPUT,
        edge_detection=Edge.FALLING,
        bias=Bias.PULL_UP,  # en plus de la résistance externe ; suffit pour un essai sur table
        debounce_period=timedelta(milliseconds=cfg.debounce_ms),
    )
    offsets = tuple(m.gpio for m in cfg.meters)
    with gpiod.request_lines(cfg.chip, consumer="domotic-zelec", config={offsets: settings}) as req:
        while not should_stop():
            if req.wait_edge_events(timedelta(seconds=1)):
                for ev in req.read_edge_events():
                    # Horodatage noyau, horloge CLOCK_MONOTONIC (même base que time.monotonic()).
                    on_pulse(ev.line_offset, ev.timestamp_ns / 1e9)


def main() -> None:
    p = argparse.ArgumentParser(description="Lecture des impulsions des compteurs Zélec")
    p.add_argument("--config", type=Path, required=True)
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    cfg = load_config(args.config)
    store = DailyStore(cfg.store)

    def today() -> date:
        return datetime.now(cfg.timezone).date()

    indexes = {m.gpio: DailyIndex(PulseMeter(m), store, today(), cfg.hash) for m in cfg.meters}
    log.info("démarrage, config %s, %s", cfg.hash, ", ".join(f"{m.name}=GPIO{m.gpio}" for m in cfg.meters))

    stop = False

    def _stop(*_):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    next_report = time.monotonic() + cfg.report_s

    def on_pulse(gpio: int, t: float) -> None:
        index = indexes[gpio]
        index.roll(today())
        if not index.meter.pulse(t):
            log.warning("impulsion rejetée sur GPIO%d (trop rapprochée : parasite ?)", gpio)

    def should_stop() -> bool:
        # Appelé à chaque tour de boucle, au moins une fois par seconde :
        # le rapport sort même sans impulsion (puissance qui retombe).
        nonlocal next_report
        now = time.monotonic()
        if now >= next_report:
            for index in indexes.values():
                index.roll(today())
                index.save()
            _report(indexes.values(), now)
            next_report = now + cfg.report_s
        return stop

    try:
        watch(cfg, on_pulse, should_stop)
    finally:
        for index in indexes.values():
            index.save()
        store.close()


def _report(indexes, now: float) -> None:
    for index in indexes:
        m = index.meter
        p = m.power_w(now)
        log.info(
            "%s : %s W, %.3f kWh aujourd'hui (depuis le démarrage : %d impulsions, %d rejetées)",
            m.spec.name, "?" if p is None else f"{p:.0f}", index.kwh, m.pulses, m.rejected,
        )
