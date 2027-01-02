"""Sauvegarde : copie d'une base en service, restauration, versions et échecs, avec le vrai rclone."""

import gzip
import shutil
import sqlite3
import subprocess
import threading
import time
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from domotic import backup

EXAMPLE = Path(__file__).parent.parent / "config" / "backup.example.toml"
NOW = datetime(2026, 12, 30, 5, 30, tzinfo=timezone.utc)

needs_rclone = pytest.mark.skipif(shutil.which("rclone") is None, reason="rclone absent (fourni par nix develop)")


def commit(repository):
    """Nouvelle version du logiciel ; renvoie le nom attendu de son dossier."""
    def git(*args):
        return subprocess.run(["git", "-C", str(repository), "-c", "user.name=essai", "-c", "user.email=essai@localhost",
                               "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, text=True).stdout
    git("init", "-q")
    git("commit", "-q", "--allow-empty", "-m", "version")
    return f"{git('log', '-1', '--format=%cs').strip()}_{git('rev-parse', 'HEAD')[:7]}"


def fill(path, rows, size=100):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS tick (n INTEGER, data BLOB)")
        db.executemany("INSERT INTO tick VALUES (?, randomblob(?))", ((n, size) for n in range(rows)))


def count(path):
    with closing(sqlite3.connect(path)) as db:
        return db.execute("SELECT count(*) FROM tick").fetchone()[0]


@pytest.fixture
def cfg(tmp_path):
    (tmp_path / "rclone.conf").touch()
    (tmp_path / "code").mkdir()
    source = tmp_path / "journal.sqlite"
    fill(source, 10)
    return replace(backup.load_config(EXAMPLE), databases=(source,), remote=f"{tmp_path}/drive/",
                   rclone_config=tmp_path / "rclone.conf", repository=tmp_path / "code",
                   work_dir=tmp_path / "work",
                   status_file=tmp_path / "status.json")


def restored(cfg, version, tmp_path):
    out = tmp_path / "restored.sqlite"
    out.write_bytes(gzip.decompress((Path(cfg.remote) / "version" / version / "journal.sqlite.gz").read_bytes()))
    return count(out)


def test_controller_keeps_writing_during_the_copy(cfg, tmp_path):
    source = cfg.databases[0]
    fill(source, 2000, size=4000)  # ~ 8 Mo, soit 80 lots de 25 pages
    slow = replace(cfg, copy_pages=25, copy_pause_s=0.01)
    waits, stop = [], threading.Event()

    def controller():
        with closing(sqlite3.connect(source)) as db:  # même délai d'attente que le contrôleur : 5 s
            for _ in range(5):
                t = time.monotonic()
                with db:
                    db.execute("INSERT INTO tick VALUES (-1, NULL)")
                waits.append(time.monotonic() - t)
                stop.wait(0.05)

    writer = threading.Thread(target=controller)
    writer.start()
    backup.snapshot(source, tmp_path / "copy.sqlite", slow)
    writer.join()
    assert len(waits) == 5 and max(waits) < 1
    assert 2010 <= count(tmp_path / "copy.sqlite") <= 2015


def test_copy_that_never_ends_is_abandoned(cfg, tmp_path):
    fill(cfg.databases[0], 100, size=4000)
    with pytest.raises(backup.BackupError, match="non terminée"):
        backup.snapshot(cfg.databases[0], tmp_path / "copy.sqlite", replace(cfg, copy_pages=1, copy_timeout_s=0))


@needs_rclone
def test_one_copy_per_version_and_the_old_one_is_frozen_by_an_update(cfg, tmp_path):
    source = cfg.databases[0]
    old = commit(cfg.repository)
    for day in range(6):  # mise à jour entre le 3e et le 4e jour
        if day == 3:
            new = commit(cfg.repository)
        assert backup.run_and_record(cfg, NOW + timedelta(days=day))
        fill(source, 1)
    assert sorted(p.name for p in (Path(cfg.remote) / "version").iterdir()) == sorted([old, new])
    assert restored(cfg, old, tmp_path) == 10 + 2  # dernier état avant la mise à jour
    assert restored(cfg, new, tmp_path) == 10 + 5  # dernier état tout court
    assert list(cfg.work_dir.iterdir()) == []


@needs_rclone
def test_unknown_version_is_a_recorded_failure(cfg):
    assert not backup.run_and_record(cfg, NOW)  # code copié sans son dépôt git
    assert "git" in backup.read_status(cfg.status_file).error
    assert not Path(cfg.remote).exists()


@needs_rclone
def test_failure_is_recorded_and_deletes_nothing(cfg, tmp_path):
    commit(cfg.repository)
    assert backup.run_and_record(cfg, NOW)
    before = sorted(Path(cfg.remote).rglob("*.gz"))
    source = cfg.databases[0]
    fill(source, 500)
    damaged = bytearray(source.read_bytes())
    damaged[3 * 4096:6 * 4096] = b"\xff" * (3 * 4096)
    source.write_bytes(damaged)
    assert not backup.run_and_record(cfg, NOW + timedelta(days=5))
    status = backup.read_status(cfg.status_file)
    assert status.last_success == NOW and "journal.sqlite" in status.error
    assert sorted(Path(cfg.remote).rglob("*.gz")) == before


@needs_rclone
def test_unreachable_storage_is_a_recorded_failure(cfg):
    commit(cfg.repository)
    assert not backup.run_and_record(replace(cfg, remote="inconnu:"), NOW)
    status = backup.read_status(cfg.status_file)
    assert status.last_success is None and "rclone" in status.error
