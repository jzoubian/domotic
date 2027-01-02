"""Temps de chauffe visé : suites de journées où le ballon a un besoin réel, connu seulement à la coupure."""

import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from domotic import config, estimate, target
from domotic.estimate import HeatingDay, predict

EXAMPLES = Path(__file__).parent.parent / "config"
ESTIMATE = estimate.load_config(EXAMPLES / "zelec.example.toml")
MINUTE = timedelta(minutes=1)
SETTING, MARGIN = 360 * MINUTE, 60 * MINUTE
FIRST = date(2027, 1, 1)


def live(needs_min):
    """Temps visé chaque jour (min). La chauffe s'arrête à la coupure ou au temps visé ; None : arrêt forcé."""
    measured, aims = [], []
    for i, need in enumerate(needs_min):
        day = FIRST + timedelta(days=i)
        reached = bool(measured and measured[-1].total is not None and measured[-1].full)
        aim = target.choose(SETTING, MARGIN, predict(day, measured, ESTIMATE).heating, reached).heating
        aims.append(aim / MINUTE)
        if need is None:
            measured.append(HeatingDay(day))
        else:
            measured.append(HeatingDay(day, timedelta(), min(need * MINUTE, aim), full=need * MINUTE < aim))
    return aims


def test_steady_need_is_followed_with_the_margin_and_never_drifts_down():
    aims = live([180] * 60)
    assert aims[0] == 360  # rien de mesuré
    assert aims[1:] == pytest.approx([240] * 59)


def test_short_night_is_followed_by_a_full_one():
    # Invités : le besoin double d'un coup. Un seul matin juste, puis tout le ballon est chauffé.
    aims = live([150] * 10 + [300] * 10)
    assert aims[10] == 210
    assert aims[11] == 360
    assert all(aim > 300 for aim in aims[-5:])


def test_return_from_absence_heats_the_whole_tank():
    assert live([180] * 5 + [None] * 7 + [180])[-1] == 360  # arrêt forcé
    # Ballon entretenu en automatique : la première nuit est courte, pas la suivante.
    assert live([180] * 5 + [20] * 7 + [180] * 2)[-1] == 360


def test_setting_is_a_ceiling():
    assert max(live([330] * 20)) == 360


NOW = datetime(2027, 1, 2, 20, tzinfo=timezone.utc)


@pytest.fixture
def cfg(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text((EXAMPLES / "config.example.toml").read_text().replace("/var/lib/domotic", str(tmp_path)))
    return config.load(path)


def store(cfg, prediction_day="2027-01-02", measured_day="2027-01-01", full=1, night=143.0):
    db = sqlite3.connect(cfg.estimate_store)
    db.executescript(estimate._SCHEMA)
    db.execute("INSERT INTO prediction VALUES (?, 2442, 0, 0, 120, 0, '', '', '')", (prediction_day,))
    db.execute("INSERT INTO heating_day VALUES (?, 0, ?, ?, NULL, NULL, NULL, '', '', '', '')", (measured_day, night, full))
    db.commit()
    db.close()


def test_stored_prediction_is_applied_until_the_next_morning(cfg):
    store(cfg)
    assert target.read(cfg, NOW).heating == 240 * MINUTE
    assert target.read(cfg, NOW + timedelta(hours=8, minutes=50)).heating == 240 * MINUTE  # 5h50 locale
    assert target.read(cfg, NOW + timedelta(hours=9, minutes=1)).heating == SETTING  # 6h01, estimation pas encore faite


@pytest.mark.parametrize("stored", [
    None,  # base absente
    dict(prediction_day="2027-01-01"),  # domotic-estimate arrêté
    dict(measured_day="2026-12-31"),
    dict(full=0),
    dict(night=None),  # relevés incomplets
])
def test_any_doubt_applies_the_full_setting(cfg, stored):
    if stored is not None:
        store(cfg, **stored)
    assert target.read(cfg, NOW).heating == SETTING


def test_unreadable_store_applies_the_full_setting(cfg):
    cfg.estimate_store.write_text("n'importe quoi" * 100)
    assert target.read(cfg, NOW).heating == SETTING
