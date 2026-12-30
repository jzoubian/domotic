"""Estimation du chauffe-eau sur des journées de consommation simulées, impulsion par impulsion."""

import random
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from domotic import config, estimate, zelec
from domotic.estimate import HeatingDay, balance, house_load, measure_day, predict, required_surplus_w
from domotic.journal import Journal
from domotic.water_heater import Tempo
from domotic.zelec import Sample

PARIS = ZoneInfo("Europe/Paris")
EXAMPLES = Path(__file__).parent.parent / "config"
CFG = estimate.load_config(EXAMPLES / "zelec.example.toml")
HEATER = config.load(EXAMPLES / "config.example.toml").heater
DAY = date(2026, 12, 26)
MINUTE = timedelta(minutes=1)


def at(h, mi=0, day=26):
    return datetime(2026, 12, day, h, mi, tzinfo=PARIS).astimezone(timezone.utc)


def consumption(heating, power_w=2700, house_w=lambda ts: 250, start=at(5), end=at(6, day=27)):
    """Relevés d'une minute ; seules les impulsions entières de 1 Wh sont vues. `heating` : périodes de chauffe réelle."""
    rng = random.Random(0)
    out, energy, counted = [], 0.0, 0
    ts = start + timedelta(seconds=23)  # les relevés ne sont pas calés sur les cycles du contrôleur
    while ts < end:
        overlap = sum(max(timedelta(), min(b, ts + MINUTE) - max(a, ts)) / MINUTE for a, b in heating)
        energy += (house_w(ts) + rng.uniform(-40, 40) + power_w * overlap) / 60
        out.append(Sample(ts, 60, int(energy) - counted))
        counted = int(energy)
        ts += MINUTE
    return out


def minutes(d):
    return d / MINUTE


def test_night_heating_gives_power_house_load_and_thermostat_cut():
    # Shelly fermé 3 h, le thermostat coupe au bout de 1 h 40.
    load = consumption([(at(2, 50, 27), at(4, 30, 27))])
    d = measure_day(DAY, load, [(at(2, 50, 27), at(5, 50, 27))], HEATER, CFG)
    assert d.heater_power_w == pytest.approx(2700, abs=40)
    assert d.house_load_w == pytest.approx(250, abs=25)
    assert minutes(d.night) == pytest.approx(100, abs=2) and d.solar == timedelta()
    assert d.full and abs(d.thermostat - at(4, 30, 27)) <= 2 * MINUTE


def test_solar_and_night_heating_add_up():
    def house(ts):  # four et plaques pendant et après la chauffe solaire
        return 2000 if at(12) <= ts < at(12, 20) else 400 if at(9) <= ts < at(18) else 250

    sun, night = (at(11), at(13)), (at(4, 50, 27), at(5, 50, 27))
    d = measure_day(DAY, consumption([sun, (night[0], at(5, 20, 27))], house_w=house), [sun, night], HEATER, CFG)
    assert minutes(d.solar) == pytest.approx(120, abs=2)
    assert minutes(d.night) == pytest.approx(30, abs=2)
    assert d.total == d.solar + d.night and d.full


def test_heating_until_the_shelly_opens_is_only_a_minimum():
    run = (at(2, 50, 27), at(5, 50, 27))
    d = measure_day(DAY, consumption([run]), [run], HEATER, CFG)
    assert minutes(d.night) == pytest.approx(180, abs=1)
    assert not d.full and d.thermostat is None


def test_kettle_after_the_thermostat_cut_is_not_heating():
    kettle = lambda ts: 2300 if at(12, 30) <= ts < at(12, 32) else 250
    d = measure_day(DAY, consumption([(at(11), at(12))], house_w=kettle), [(at(11), at(13))], HEATER, CFG)
    assert minutes(d.solar) == pytest.approx(60, abs=2)
    assert abs(d.thermostat - at(12)) <= 2 * MINUTE


def test_tank_already_hot_heats_zero_minutes_and_says_nothing_of_the_power():
    d = measure_day(DAY, consumption([]), [(at(4, 50, 27), at(5, 50, 27))], HEATER, CFG)
    assert d.total == timedelta() and d.full
    assert d.heater_power_w is None and d.house_load_w == pytest.approx(250, abs=25)


def test_restless_house_before_the_night_gives_no_power():
    # Lave-vaisselle par à-coups de 2 kW dans l'heure qui précède.
    house = lambda ts: 2250 if at(2, 0, 27) <= ts < at(2, 50, 27) and ts.minute % 10 < 3 else 250
    run = (at(2, 50, 27), at(5, 50, 27))
    d = measure_day(DAY, consumption([run], house_w=house), [run], HEATER, CFG)
    assert d.heater_power_w is None and d.house_load_w is None and "agitée" in d.note
    assert minutes(d.night) == pytest.approx(180, abs=2)


def test_controller_restart_during_the_night_keeps_the_house_level():
    runs = [(at(2, 50, 27), at(3, 30, 27)), (at(3, 32, 27), at(5, 50, 27))]
    d = measure_day(DAY, consumption([runs[0], (runs[1][0], at(5, 0, 27))]), runs, HEATER, CFG)
    assert minutes(d.night) == pytest.approx(128, abs=3) and d.full
    assert d.heater_power_w == pytest.approx(2700, abs=40)


def test_missing_samples_or_no_command_leave_the_day_unmeasured():
    run = (at(2, 50, 27), at(5, 50, 27))
    load = [s for s in consumption([run]) if not at(3, 0, 27) <= s.start < at(4, 30, 27)]
    assert measure_day(DAY, load, [run], HEATER, CFG).total is None
    # Arrêt forcé pendant une absence : ne doit pas tirer la moyenne vers zéro.
    assert measure_day(DAY, consumption([]), [], HEATER, CFG).total is None


def test_unwired_meter_is_not_a_tank_already_hot():
    # Programme en marche, câble absent : des relevés, mais aucune impulsion.
    silent = [Sample(s.start, 60, 0) for s in consumption([])]
    d = measure_day(DAY, silent, [(at(2, 50, 27), at(5, 50, 27))], HEATER, CFG)
    assert d.total is None and "muet" in d.note
    assert balance(silent, production(1500), at(12), CFG) is None


def day(n, total_min=None, full=True, power=None, house=None):
    return HeatingDay(date(2026, 12, n), None if total_min is None else timedelta(), 
                      None if total_min is None else timedelta(minutes=total_min), full, None, power, house)


def test_prediction_averages_the_last_valid_measurements():
    measured = [day(1, 999, power=9999, house=999)] + [day(n, 100 + n, power=2700, house=200 + n) for n in range(10, 15)]
    measured += [day(15, 60, full=True), day(16)]  # chauffe au soleil sans mesure de nuit, puis absence
    p = predict(date(2026, 12, 17), measured, CFG)
    assert minutes(p.heating) == pytest.approx((60 + 114 + 113 + 112 + 111) / 5)
    assert p.heater_power_w == 2700
    assert not p.at_least
    assert predict(date(2026, 12, 17), measured + [day(16, 180, full=False)], CFG).at_least
    assert predict(date(2027, 3, 1), measured, CFG).heating is None  # trop ancien


@pytest.mark.parametrize("tempo", [Tempo.BLUE, Tempo.WHITE])
def test_at_the_required_surplus_an_hour_of_heating_costs_the_same_as_at_night(tempo):
    power, price = 2.4, HEATER.prices[tempo]
    surplus = required_surplus_w(1000 * power, HEATER, tempo) / 1000
    assert (power - surplus) * price.peak == pytest.approx(power * price.offpeak)


def production(watts, start=at(5), end=at(18)):
    return [Sample(start + i * MINUTE, 60, watts / 60) for i in range((end - start) // MINUTE)]


def test_heating_does_not_consume_the_surplus_that_justifies_it():
    # 1500 W de soleil, maison 250 W ; le thermostat coupe à 12h, Shelly fermé jusqu'à 13h.
    closed = [(at(11), at(13))]
    house = house_load(consumption([(at(11), at(12))]), closed, 2700, HEATER, CFG)
    for until in (at(10, 30), at(11, 30), at(12, 40), at(13, 30)):
        b = balance(house, production(1500), until, CFG)
        assert b.house_w == pytest.approx(250, abs=30) and b.surplus_w == pytest.approx(1250, abs=30)


def test_surplus_follows_the_daytime_house_and_is_unknown_without_samples():
    busy = lambda ts: 1200 if at(10) <= ts < at(14) else 250
    house = house_load(consumption([], house_w=busy), [], 2700, HEATER, CFG)
    assert balance(house, production(1500), at(12), CFG).surplus_w == pytest.approx(300, abs=30)
    assert balance(house, production(0), at(12), CFG).surplus_w == pytest.approx(-1200, abs=30)
    assert balance(house, production(1500, end=at(11)), at(12), CFG) is None


@pytest.fixture
def installation(tmp_path):
    for name in ("config", "zelec"):
        text = (EXAMPLES / f"{name}.example.toml").read_text()
        text = text.replace("/etc/domotic/controller", str(tmp_path)).replace("/var/lib/domotic", str(tmp_path))
        (tmp_path / f"{name}.toml").write_text(text)
    return config.load(tmp_path / "config.toml"), estimate.load_config(tmp_path / "zelec.toml")


def test_daily_run_reads_the_journal_and_stores_the_prediction_without_touching_the_controller(installation):
    ctrl, cfg = installation
    journal = Journal(ctrl.journal_path, ctrl.hash, ctrl.text)
    run = (at(2, 50, 27), at(5, 50, 27))
    rows = [((at(2, 30, 27) + i * MINUTE)) for i in range(205)]
    journal.db.executemany(
        "INSERT INTO tick VALUES (?, NULL, NULL, 'bleu', ?, '', 0, NULL, ?)",
        [(ts.isoformat(), int(run[0] <= ts < run[1]), ctrl.hash) for ts in rows])
    journal.db.commit()
    journal.close()
    db = zelec.open_store(cfg.zelec_store)
    db.executemany("INSERT INTO sample VALUES (?, 60, 'consommation', ?, ?, 'h')",
                   [(s.start.isoformat(timespec="milliseconds"), s.wh, s.wh)
                    for s in consumption([(run[0], at(4, 50, 27))])])
    db.commit()
    db.close()
    before = ctrl.path.read_text(), ctrl.journal_path.read_bytes()

    for _ in range(2):  # relancé : même résultat, pas de doublon
        p = estimate.run(cfg, at(6, 0, 27))
    assert p.day == date(2026, 12, 27) and minutes(p.heating) == pytest.approx(120, abs=2)
    stored = sqlite3.connect(cfg.store)
    [(d, night, full)] = stored.execute("SELECT day, night_min, full FROM heating_day WHERE night_min IS NOT NULL").fetchall()
    assert (d, full) == ("2026-12-26", 1) and night == pytest.approx(120, abs=2)
    [(blue, white)] = stored.execute("SELECT required_surplus_blue_w, required_surplus_white_w FROM prediction").fetchall()
    assert 470 < blue < 500 < white < 560
    stored.close()
    assert before == (ctrl.path.read_text(), ctrl.journal_path.read_bytes())
