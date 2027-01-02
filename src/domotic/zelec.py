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

Toutes les `report_s` secondes, `Recorder` range les impulsions comptées dans une
table de relevés : début, durée, énergie. L'énergie d'un jour et la puissance
moyenne s'en déduisent ; `estimate.py` et l'interface web lisent cette table.

Le Pi 3 n'a pas d'horloge sauvegardée : après une coupure de courant, son heure
est fausse jusqu'à la première réponse NTP. Les relevés sont donc datés en temps
monotone, gardés en mémoire, et convertis en UTC seulement une fois l'heure
synchronisée. Une écriture en échec (base occupée) est retentée au relevé suivant.

Ce programme mesure seulement. Le contrôleur lit ses relevés (`surplus.py`) : son
arrêt supprime la chauffe solaire, pas celle de nuit.

La logique de comptage (`PulseMeter`, `Recorder`) est testée sans matériel ; seule
`watch()` touche aux GPIO (bibliothèque `gpiod`, dépendance optionnelle `pi`).
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import signal
import sqlite3
import time
import tomllib
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger("domotic.zelec")

JOULES_PER_KWH = 3.6e6

# Noms des deux compteurs : l'estimation et l'interface web les retrouvent ainsi.
CONSUMPTION = "consommation"
PRODUCTION = "production"

# Tampon du noyau, au maximum permis : une écriture lente sur la carte SD ne doit
# pas faire perdre d'impulsions (plus d'une minute à pleine puissance).
EVENT_BUFFER = 1024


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


@dataclass(frozen=True)
class Sample:
    """Énergie comptée par un compteur pendant un intervalle."""

    start: datetime  # UTC
    duration_s: float
    wh: float

    @property
    def end(self) -> datetime:
        return self.start + timedelta(seconds=self.duration_s)

    @property
    def watts(self) -> float:
        return self.wh * 3600 / self.duration_s


_SCHEMA = """
CREATE TABLE IF NOT EXISTS config (
    hash TEXT PRIMARY KEY,
    toml TEXT NOT NULL,
    first_seen_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sample (
    start_utc TEXT NOT NULL,
    duration_s REAL NOT NULL,
    meter TEXT NOT NULL,
    pulses INTEGER NOT NULL,
    wh REAL NOT NULL,
    config_hash TEXT NOT NULL REFERENCES config(hash)
);
CREATE INDEX IF NOT EXISTS sample_start ON sample(start_utc);
"""


def open_store(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.executescript(_SCHEMA)
    return db


def samples(db: sqlite3.Connection, meter: str, since: datetime, until: datetime) -> list[Sample]:
    return [
        Sample(datetime.fromisoformat(start), duration, wh)
        for start, duration, wh in db.execute(
            "SELECT start_utc, duration_s, wh FROM sample WHERE start_utc >= ? AND start_utc < ? AND meter = ?"
            " ORDER BY start_utc", (_iso(since), _iso(until), meter)
        )
    ]


def totals(db: sqlite3.Connection, since: datetime, until: datetime) -> dict[str, tuple[float, float]]:
    """Énergie (Wh) et durée couverte (s) de chaque compteur sur l'intervalle."""
    return {meter: (wh, duration) for meter, wh, duration in db.execute(
        "SELECT meter, sum(wh), sum(duration_s) FROM sample WHERE start_utc >= ? AND start_utc < ? GROUP BY meter",
        (_iso(since), _iso(until)))}


def _iso(ts: datetime) -> str:
    # Précision fixe : l'ordre des textes est celui des dates.
    return ts.isoformat(timespec="milliseconds")


class Recorder:
    """Découpe le comptage en relevés, et les écrit une fois l'heure connue."""

    def __init__(self, meters: Iterable[PulseMeter], db: sqlite3.Connection, config_hash: str,
                 config_text: str, start: float) -> None:
        self.meters = tuple(meters)
        self.db = db
        self.config = (config_hash, config_text)
        self._start = start
        self._counted = {m.spec.name: m.pulses for m in self.meters}
        self.pending: list[tuple[float, float, MeterSpec, int]] = []

    def cut(self, t: float) -> None:
        """Termine l'intervalle en cours à l'instant monotone t."""
        if t <= self._start:
            return
        for m in self.meters:
            self.pending.append((self._start, t - self._start, m.spec, m.pulses - self._counted[m.spec.name]))
            self._counted[m.spec.name] = m.pulses
        self._start = t

    def write(self, t: float, now: datetime) -> None:
        """Écrit les relevés en attente ; `now` (UTC) est l'heure exacte à l'instant t."""
        config_hash, text = self.config
        with self.db:  # tout ou rien : en cas d'erreur, les relevés restent en attente
            self.db.execute("INSERT OR IGNORE INTO config VALUES (?, ?, ?)", (config_hash, text, _iso(now)))
            self.db.executemany(
                "INSERT INTO sample VALUES (?, ?, ?, ?, ?, ?)",
                [(_iso(now - timedelta(seconds=t - start)), duration, spec.name, pulses,
                  1000 * pulses / spec.pulses_per_kwh, config_hash)
                 for start, duration, spec, pulses in self.pending],
            )
        self.pending.clear()


# --- Configuration ----------------------------------------------------------


@dataclass(frozen=True)
class ZelecConfig:
    text: str
    hash: str
    chip: str
    debounce_ms: float
    report_s: float
    clock_sync_file: Path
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
    if sorted(m.name for m in meters) != [CONSUMPTION, PRODUCTION]:
        raise ValueError(f"zelec : il faut un compteur « {CONSUMPTION} » et un compteur « {PRODUCTION} »")
    if len({m.gpio for m in meters}) != len(meters):
        raise ValueError("zelec : deux compteurs sur le même GPIO")
    cfg = ZelecConfig(
        text=text,
        hash=hashlib.sha256(text.encode()).hexdigest()[:12],
        chip=raw["chip"],
        debounce_ms=float(raw["debounce_ms"]),
        report_s=float(raw["report_s"]),
        clock_sync_file=Path(raw["clock_sync_file"]),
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
    with gpiod.request_lines(cfg.chip, consumer="domotic-zelec", config={offsets: settings},
                             event_buffer_size=EVENT_BUFFER) as req:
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
    db = open_store(cfg.store)
    meters = {m.gpio: PulseMeter(m) for m in cfg.meters}
    recorder = Recorder(meters.values(), db, cfg.hash, cfg.text, time.monotonic())
    log.info("démarrage, config %s, %s", cfg.hash, ", ".join(f"{m.name}=GPIO{m.gpio}" for m in cfg.meters))

    stop = False

    def _stop(*_):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    next_report = time.monotonic() + cfg.report_s

    def on_pulse(gpio: int, t: float) -> None:
        if not meters[gpio].pulse(t):
            log.warning("impulsion rejetée sur GPIO%d (trop rapprochée : parasite ?)", gpio)

    def should_stop() -> bool:
        # Appelé à chaque tour de boucle, au moins une fois par seconde :
        # le relevé sort même sans impulsion.
        nonlocal next_report
        now = time.monotonic()
        if now >= next_report:
            _save(cfg, recorder)
            _report(meters.values(), now)
            next_report = now + cfg.report_s
        return stop

    try:
        watch(cfg, on_pulse, should_stop)
    finally:
        _save(cfg, recorder)
        db.close()


def _save(cfg: ZelecConfig, recorder: Recorder) -> None:
    recorder.cut(time.monotonic())
    if not cfg.clock_sync_file.exists():
        log.warning("heure pas encore synchronisée : %d relevés en attente", len(recorder.pending))
        return
    try:
        recorder.write(time.monotonic(), datetime.now(timezone.utc))
    except sqlite3.Error as exc:
        log.warning("écriture impossible, %d relevés en attente : %s", len(recorder.pending), exc)


def _report(meters: Iterable[PulseMeter], now: float) -> None:
    for m in meters:
        p = m.power_w(now)
        log.info("%s : %s W (depuis le démarrage : %.3f kWh, %d impulsions, %d rejetées)",
                 m.spec.name, "?" if p is None else f"{p:.0f}", m.energy_kwh, m.pulses, m.rejected)


if __name__ == "__main__":
    main()
