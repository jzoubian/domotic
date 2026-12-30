"""Sauvegarde : copie d'une base en service, restauration, rotation et échecs, avec le vrai rclone."""

import gzip
import shutil
import sqlite3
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
    source = tmp_path / "journal.sqlite"
    fill(source, 10)
    return replace(backup.load_config(EXAMPLE), databases=(source,), remote=f"{tmp_path}/drive/",
                   rclone_config=tmp_path / "rclone.conf", work_dir=tmp_path / "work",
                   status_file=tmp_path / "status.json")


def restored(cfg, folder, tmp_path):
    out = tmp_path / "restored.sqlite"
    out.write_bytes(gzip.decompress((Path(cfg.remote) / folder / "journal.sqlite.gz").read_bytes()))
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
def test_backups_can_be_restored_and_old_ones_are_rotated(cfg, tmp_path):
    cfg = replace(cfg, keep_days=3, keep_months=2)
    source = cfg.databases[0]
    for day in range(70):  # du 30 décembre au 9 mars
        assert backup.run_and_record(cfg, NOW + timedelta(days=day))
        fill(source, 1)
    drive = Path(cfg.remote)
    assert sorted(p.name for p in (drive / "jour").iterdir()) == ["2027-03-07", "2027-03-08", "2027-03-09"]
    assert sorted(p.name for p in (drive / "mois").iterdir()) == ["2027-02", "2027-03"]
    assert restored(cfg, "jour/2027-03-09", tmp_path) == 10 + 69
    assert restored(cfg, "mois/2027-03", tmp_path) == 10 + 61  # état du 1er mars, pas du dernier jour
    assert list(cfg.work_dir.iterdir()) == []


@needs_rclone
def test_failure_is_recorded_and_deletes_nothing(cfg, tmp_path):
    assert backup.run_and_record(cfg, NOW)
    before = sorted(Path(cfg.remote).rglob("*.gz"))
    source = cfg.databases[0]
    fill(source, 500)
    damaged = bytearray(source.read_bytes())
    damaged[3 * 4096:6 * 4096] = b"\xff" * (3 * 4096)
    source.write_bytes(damaged)
    assert not backup.run_and_record(replace(cfg, keep_days=1, keep_months=1), NOW + timedelta(days=5))
    status = backup.read_status(cfg.status_file)
    assert status.last_success == NOW and "journal.sqlite" in status.error
    assert sorted(Path(cfg.remote).rglob("*.gz")) == before


@needs_rclone
def test_unreachable_storage_is_a_recorded_failure(cfg):
    assert not backup.run_and_record(replace(cfg, remote="inconnu:"), NOW)
    status = backup.read_status(cfg.status_file)
    assert status.last_success is None and "rclone copy" in status.error
