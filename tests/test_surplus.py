"""Excédent mesuré : compteurs simulés minute par minute, jusqu'à la décision."""

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from domotic import config, zelec
from domotic.journal import Journal
from domotic.surplus import SurplusError, heater_power_w, measure, read
from domotic.water_heater import Tempo, WaterHeaterController
from domotic.zelec import Sample

EXAMPLE = Path(__file__).parent.parent / "config" / "config.example.toml"
MINUTE = timedelta(minutes=1)
NOON = datetime(2026, 6, 15, 10, tzinfo=timezone.utc)  # 12h locale
HEATER_W = 2442


def series(watts, minutes=60, end=NOON):
    """Un relevé par minute jusqu'à `end` ; `watts` : constante ou fonction des minutes avant `end`."""
    w = watts if callable(watts) else lambda _: watts
    return [Sample(end - m * MINUTE, 60, w(m) / 60) for m in range(minutes, 0, -1)]


def surplus(load, solar, closed=(), now=NOON):
    return measure(load, solar, list(closed), HEATER_W, now, 15 * MINUTE, 0.75, 5 * MINUTE)


def test_surplus_is_production_minus_house_and_may_be_negative():
    assert surplus(series(600), series(1800)).watts == pytest.approx(1200)
    assert surplus(series(1500), series(1200)).watts == pytest.approx(-300)


@pytest.mark.parametrize("closed_min", [60, 15, 8, 1])
def test_heating_does_not_consume_the_surplus_that_justifies_it(closed_min):
    closed = [(NOON - closed_min * MINUTE - timedelta(seconds=20), NOON)]
    load = series(lambda m: 600 + HEATER_W * (m <= closed_min))
    assert surplus(load, series(1800), closed).watts == pytest.approx(1200)


def test_house_that_calms_down_during_heating_is_followed():
    # 2 kW de cuisson au moment de la fermeture, puis plus rien.
    closed = [(NOON - 60 * MINUTE, NOON)]
    load = series(lambda m: HEATER_W + (2300 if m > 30 else 300))
    assert surplus(load, series(1800), closed).house_w == pytest.approx(300)


def test_thermostat_cut_is_not_mistaken_for_an_empty_house():
    closed = [(NOON - 60 * MINUTE, NOON)]
    assert surplus(series(600), series(1800), closed).house_w == pytest.approx(600)


def test_short_peak_is_averaged():
    kettle = series(lambda m: 2600 if m in (4, 5) else 300)
    assert surplus(kettle, series(2000)).watts == pytest.approx(2000 - 300 - 2300 * 2 / 15)


@pytest.mark.parametrize("load, solar", [
    ([], series(1800)),
    (series(600), []),
    (series(600, end=NOON - 6 * MINUTE), series(1800, end=NOON - 6 * MINUTE)),  # domotic-zelec arrêté
    (series(600), series(1800, end=NOON - 6 * MINUTE)),
    (series(600, minutes=10), series(1800)),  # redémarré il y a 10 min
    (series(0), series(1800)),  # câble débranché : sans ce contrôle, toute la production serait de l'excédent
])
def test_doubtful_measurement_is_never_a_surplus(load, solar):
    with pytest.raises(SurplusError):
        surplus(load, solar)


@pytest.fixture
def cfg(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(EXAMPLE.read_text().replace("/var/lib/domotic", str(tmp_path))
                    .replace("dry_run = true", "dry_run = false"))
    return config.load(path)


def test_heater_power_is_the_last_night_measurement_or_the_setting(cfg):
    assert heater_power_w(cfg) == 3000  # pas encore d'estimation
    db = sqlite3.connect(cfg.estimate_store)
    db.execute("CREATE TABLE prediction (day TEXT, heater_power_w REAL)")
    db.executemany("INSERT INTO prediction VALUES (?, ?)",
                   [("2026-06-13", 2600), ("2026-06-14", 2442), ("2026-06-15", None)])
    db.commit()
    db.close()
    assert heater_power_w(cfg) == 2442
    cfg.estimate_store.write_text("n'importe quoi" * 100)
    assert heater_power_w(cfg) == 3000


def day(cfg, house_w, production_w, hours=4, heater_w=3000):
    """Journée simulée : le ballon chauffe quand le contrôleur ferme, et les compteurs le voient."""
    start = NOON - timedelta(hours=1)
    journal = Journal(cfg.journal_path, cfg.hash, cfg.text)
    meters = zelec.open_store(cfg.meter_store)
    for db in (journal.db, meters):
        db.execute("PRAGMA synchronous = OFF")  # une écriture par minute simulée : sans attendre le disque
    ctrl, on, states = WaterHeaterController(cfg.heater, start), False, []
    for m in range(60 * hours):
        now = start + m * MINUTE
        sample = [(zelec.CONSUMPTION, house_w(m) + heater_w * on), (zelec.PRODUCTION, production_w(m))]
        meters.executemany("INSERT INTO sample VALUES (?, 60, ?, 0, ?, 'h')",
                           [((now - MINUTE).isoformat(timespec="milliseconds"), name, w / 60) for name, w in sample])
        meters.commit()
        try:
            measured = read(cfg, journal.db, now)
        except SurplusError:
            measured = None
        on = ctrl.step(now, measured, Tempo.BLUE, clock_ok=True, heated=timedelta(0),
                       target=cfg.heater.heating_target).on
        journal.tick(ts=now, pv=None, tempo=Tempo.BLUE, on_wanted=on, reason="", dry_run=False, error=None)
        states.append(on)
    meters.close()
    journal.close()
    return states


def test_steady_sun_heats_without_interruption(cfg):
    states = day(cfg, lambda m: 400, lambda m: 2500)
    first = states.index(True)
    assert first <= 16 and all(states[first:])


def test_busy_house_prevents_heating_even_in_full_sun(cfg):
    # 31/12/2026 : 1300 W de maison. L'ancien seuil fixe aurait chauffé à perte.
    assert not any(day(cfg, lambda m: 1300, lambda m: 2500))


def test_heating_stops_when_the_house_takes_the_surplus(cfg):
    states = day(cfg, lambda m: 400 if m < 60 else 1800, lambda m: 2500)
    assert states[59] and not any(states[75:])
