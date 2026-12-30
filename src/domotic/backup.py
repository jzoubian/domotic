"""Sauvegarde quotidienne des bases SQLite vers un stockage distant, avec rclone.

Programme séparé du contrôleur : son échec ne change rien à la chauffe. Chaque
base est copiée, contrôlée, compressée, puis envoyée dans `jour/AAAA-MM-JJ/`.
La première sauvegarde du mois est aussi gardée dans `mois/AAAA-MM/`. Le
chiffrement est fait par le dépôt rclone (type `crypt`), pas ici.

Pendant la copie, SQLite bloque les écritures dans la base d'origine. Elle se
fait donc par petits lots, pour que le contrôleur n'attende jamais longtemps.

Les anciennes sauvegardes ne sont supprimées qu'après un envoi réussi, et
d'après leur nombre, pas leur âge : une longue panne n'efface rien.
"""

from __future__ import annotations

import argparse
import gzip
import json
import logging
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
import tomllib
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from domotic.estimate import read_only

log = logging.getLogger("domotic.backup")


class BackupError(Exception):
    pass


@dataclass(frozen=True)
class BackupConfig:
    databases: tuple[Path, ...]
    remote: str
    rclone_config: Path
    work_dir: Path
    status_file: Path
    timezone: ZoneInfo
    keep_days: int
    keep_months: int
    alert_after: timedelta
    copy_pages: int
    copy_pause_s: float
    copy_timeout_s: float


def load_config(path: Path) -> BackupConfig:
    raw = tomllib.loads(path.read_text())["backup"]
    cfg = BackupConfig(
        databases=tuple(Path(p) for p in raw["databases"]),
        remote=raw["remote"],
        rclone_config=Path(raw["rclone_config"]),
        work_dir=Path(raw["work_dir"]),
        status_file=Path(raw["status_file"]),
        timezone=ZoneInfo(raw["timezone"]),
        keep_days=int(raw["keep_days"]),
        keep_months=int(raw["keep_months"]),
        alert_after=timedelta(hours=raw["alert_after_h"]),
        copy_pages=int(raw["copy_pages"]),
        copy_pause_s=float(raw["copy_pause_s"]),
        copy_timeout_s=float(raw["copy_timeout_s"]),
    )
    if not cfg.databases or len({p.name for p in cfg.databases}) < len(cfg.databases):
        raise ValueError("databases : au moins une base, et des noms de fichier distincts")
    if min(cfg.keep_days, cfg.keep_months, cfg.copy_pages) < 1:
        raise ValueError("keep_days, keep_months et copy_pages : au moins 1")
    if not cfg.remote.endswith((":", "/")):
        raise ValueError("remote : doit finir par « : » ou « / »")
    return cfg


# --- Copie ------------------------------------------------------------------


def snapshot(source: Path, target: Path, cfg: BackupConfig) -> None:
    """Copie cohérente d'une base en cours d'utilisation, vérifiée."""
    deadline = time.monotonic() + cfg.copy_timeout_s

    def progress(_status: int, _remaining: int, _total: int) -> None:
        # Une écriture dans l'origine fait reprendre la copie au début : borner la durée.
        if time.monotonic() > deadline:
            raise BackupError(f"{source.name} : copie non terminée en {cfg.copy_timeout_s:.0f} s")

    with closing(read_only(source)) as src, closing(sqlite3.connect(target)) as dst:
        src.backup(dst, pages=cfg.copy_pages, sleep=cfg.copy_pause_s, progress=progress)
        verdict = dst.execute("PRAGMA quick_check(1)").fetchone()[0]
    if verdict != "ok":
        raise BackupError(f"{source.name} : base endommagée ({verdict})")


def _compress(source: Path, target: Path) -> None:
    with source.open("rb") as src, gzip.open(target, "wb", compresslevel=6) as dst:
        shutil.copyfileobj(src, dst, 1 << 20)


# --- Envoi ------------------------------------------------------------------


def _rclone(cfg: BackupConfig, *args: str) -> str:
    done = subprocess.run(["rclone", "--config", str(cfg.rclone_config), *args],
                          capture_output=True, text=True)
    if done.returncode:
        detail = done.stderr.strip().splitlines()[-1:] or [f"code {done.returncode}"]
        raise BackupError(f"rclone {args[0]} : {detail[0]}")
    return done.stdout


def _prune(cfg: BackupConfig, folder: str, keep: int) -> None:
    # Les noms sont des dates : l'ordre des textes est celui du temps.
    names = sorted(n.rstrip("/") for n in _rclone(cfg, "lsf", "--dirs-only", f"{cfg.remote}{folder}").splitlines())
    for name in names[:-keep]:
        log.info("suppression de %s/%s", folder, name)
        _rclone(cfg, "purge", f"{cfg.remote}{folder}/{name}")


def run(cfg: BackupConfig, now: datetime) -> int:
    """Sauvegarde toutes les bases ; renvoie la taille envoyée, en octets."""
    local = now.astimezone(cfg.timezone)
    day, month = f"jour/{local:%Y-%m-%d}", f"mois/{local:%Y-%m}"
    cfg.work_dir.mkdir(parents=True, exist_ok=True)
    size = 0
    with tempfile.TemporaryDirectory(dir=cfg.work_dir) as tmp:
        ready = Path(tmp) / "envoi"
        ready.mkdir()
        # Toutes les copies d'abord : une base illisible ne laisse pas un envoi partiel.
        for source in cfg.databases:
            plain = Path(tmp) / source.name
            snapshot(source, plain, cfg)
            packed = ready / f"{source.name}.gz"
            _compress(plain, packed)
            plain.unlink()
            size += packed.stat().st_size
        _rclone(cfg, "copy", str(ready), f"{cfg.remote}{day}")
        _rclone(cfg, "copy", "--ignore-existing", str(ready), f"{cfg.remote}{month}")
    _prune(cfg, "jour", cfg.keep_days)
    _prune(cfg, "mois", cfg.keep_months)
    return size


# --- État, lu par l'interface web -------------------------------------------


@dataclass(frozen=True)
class Status:
    last_success: datetime | None
    size_bytes: int | None  # dernier envoi réussi, compressé
    error: str | None  # None si le dernier essai a réussi
    alert_after: timedelta


def read_status(path: Path) -> Status | None:
    """None si aucune sauvegarde n'a encore été tentée."""
    try:
        raw = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    success = raw["last_success_utc"]
    return Status(datetime.fromisoformat(success) if success else None, raw["size_bytes"], raw["error"],
                  timedelta(hours=raw["alert_after_h"]))


def _write_status(path: Path, status: Status) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({
        "last_success_utc": status.last_success.isoformat() if status.last_success else None,
        "size_bytes": status.size_bytes,
        "error": status.error,
        "alert_after_h": status.alert_after / timedelta(hours=1),
    }, ensure_ascii=False))
    os.replace(tmp, path)


def run_and_record(cfg: BackupConfig, now: datetime) -> bool:
    """Un échec garde la date du dernier succès."""
    try:
        size = run(cfg, now)
    except (BackupError, OSError, sqlite3.Error) as exc:
        log.error("sauvegarde échouée : %s", exc)
        try:
            before = read_status(cfg.status_file)
        except (ValueError, KeyError, TypeError):  # état illisible : le réécrire
            before = None
        _write_status(cfg.status_file, Status(before and before.last_success, before and before.size_bytes,
                                              str(exc), cfg.alert_after))
        return False
    _write_status(cfg.status_file, Status(now, size, None, cfg.alert_after))
    log.info("sauvegarde réussie, %.1f Mo envoyés", size / 1e6)
    return True


def main() -> None:
    ap = argparse.ArgumentParser(description="Sauvegarde des bases (n'agit pas sur le contrôleur)")
    ap.add_argument("--config", type=Path, default=Path("/etc/domotic/backup.toml"))
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    raise SystemExit(0 if run_and_record(load_config(args.config), datetime.now(timezone.utc)) else 1)


if __name__ == "__main__":
    main()
