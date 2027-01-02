"""Estimation du chauffe-eau sur des journées de consommation simulées, impulsion par impulsion."""

import random
import sqlite3
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from domotic import config, estimate, zelec
from domotic.estimate import HeatingDay, NextTarget, next_target, predict, thermostat_cut
from domotic.journal import Journal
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


def measure_day(day, load, closed, heater, cfg, power_w=2700):
    return estimate.measure_day(day, load, closed, heater, cfg, power_w)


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


def test_car_plugged_in_before_the_heating_is_not_the_tank():
    # Nuit du 31/12/2026 : voiture en charge de 22h09 à 5h27 (2,3 kW), ballon de 2,4 kW de 1h48 à 3h46.
    house = lambda ts: 3200 if at(22, 9) <= ts < at(5, 27, 27) else 900
    run = (at(1, 48, 27), at(5, 50, 27))
    d = measure_day(DAY, consumption([(run[0], at(3, 46, 27))], power_w=2400, house_w=house), [run], HEATER, CFG, 2400)
    assert minutes(d.night) == pytest.approx(118, abs=2)
    assert d.full and abs(d.thermostat - at(3, 46, 27)) <= 2 * MINUTE
    assert d.heater_power_w == pytest.approx(2400, abs=60)


def test_car_that_stops_during_the_heating_leaves_the_cut_ambiguous():
    # Deux marches de la taille du ballon en moins de 3 h 15 : rien ne dit laquelle est la sienne.
    house = lambda ts: 3200 if ts < at(3, 30, 27) else 900
    run = (at(1, 48, 27), at(5, 50, 27))
    d = measure_day(DAY, consumption([(run[0], at(4, 30, 27))], power_w=2400, house_w=house), [run], HEATER, CFG, 2400)
    assert d.total is None and "ambiguë" in d.note


def test_dishwasher_run_during_the_heating_is_not_the_thermostat():
    # Nuit du 30/12/2026 : une résistance de 2,5 kW pendant 16 min.
    house = lambda ts: 2950 if at(3, 10, 27) <= ts < at(3, 26, 27) else 450
    run = (at(2, 50, 27), at(5, 50, 27))
    d = measure_day(DAY, consumption([(run[0], at(5, 35, 27))], house_w=house), [run], HEATER, CFG)
    assert minutes(d.night) == pytest.approx(165, abs=2) and d.full


def test_appliance_switched_at_the_closing_leaves_the_day_unmeasured():
    # La voiture s'arrête quand le Shelly se ferme : la marche du ballon est invisible.
    house = lambda ts: 2750 if ts < at(2, 50, 27) else 450
    run = (at(2, 50, 27), at(5, 50, 27))
    d = measure_day(DAY, consumption([(run[0], at(4, 50, 27))], house_w=house), [run], HEATER, CFG)
    assert d.total is None and "brouillé" in d.note


def test_heating_longer_than_a_cold_tank_needs_is_not_believed():
    run = (at(23, 50), at(5, 50, 27))
    assert measure_day(DAY, consumption([run]), [run], HEATER, CFG).total is None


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


def day(n, total_min=None, full=True):
    return HeatingDay(date(2026, 12, n), None if total_min is None else timedelta(), 
                      None if total_min is None else timedelta(minutes=total_min), full)


def test_prediction_averages_the_last_valid_measurements():
    measured = [day(1, 999)] + [day(n, 100 + n) for n in range(10, 15)]
    measured += [day(15, 60, full=True), day(16)]  # puis absence
    p = predict(date(2026, 12, 17), measured, [], CFG)
    assert minutes(p.heating) == pytest.approx((60 + 114 + 113 + 112 + 111) / 5)
    assert p.heater_power_w is None  # aucune marche : le contrôleur garde la valeur précédente
    assert not p.at_least
    assert predict(date(2026, 12, 17), measured + [day(16, 180, full=False)], [], CFG).at_least
    assert predict(date(2027, 3, 1), measured, [], CFG).heating is None  # trop ancien


def test_power_is_the_median_of_every_rise_even_when_the_cut_is_unknown():
    # Chauffe solaire ; nuit dont la coupure est ambiguë (voiture) ; four allumé à la fermeture du Shelly.
    sun, night, oven = (at(9), at(11)), (at(1, 48, 27), at(5, 50, 27)), (at(14), at(15))

    def house(ts):
        return 3200 if at(22) <= ts < at(3, 30, 27) else 1300 if at(14) <= ts < at(14, 30) else 900

    closed = [sun, oven, night]
    load = consumption([sun, oven, (night[0], at(4, 30, 27))], power_w=2400, house_w=house)
    assert measure_day(DAY, load, closed, HEATER, CFG, 2400).heater_power_w is None
    steps = estimate.heater_steps(load, closed, HEATER)
    assert len(steps) == 3 and max(steps) > 2700  # celle du four est faussée
    assert predict(date(2026, 12, 27), [], steps, CFG).heater_power_w == pytest.approx(2400, abs=60)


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
    assert 1100 < white < blue < 1260  # ballon de 2,7 kW mesuré à 60 W près, rachat à 10 cts
    # Premier jour : réglage de départ. Relancé le même jour, l'ajustement ne fait qu'un pas.
    assert stored.execute("SELECT day, target_min FROM heating_target").fetchall() == [("2026-12-27", 180)]
    stored.execute("INSERT INTO heating_target VALUES ('2026-12-26', 180, 180, '', '', '', '')")
    stored.commit()
    for _ in range(2):
        estimate.run(cfg, at(6, 0, 27))
    assert stored.execute("SELECT target_min FROM heating_target WHERE day = '2026-12-27'").fetchall() == [(175,)]
    stored.close()
    assert before == (ctrl.path.read_text(), ctrl.journal_path.read_bytes())


NIGHT = (at(2, 50, 27), at(5, 50, 27))


@pytest.mark.parametrize("heating_end, house, expected", [
    (at(4, 30, 27), lambda ts: 250, True),
    (NIGHT[1], lambda ts: 250, False),
    # Voiture en charge (2,3 kW) avant, pendant et après : l'ouverture du Shelly ne change rien, ou retire le ballon.
    (at(4, 30, 27), lambda ts: 3200, True),
    (NIGHT[1], lambda ts: 3200, False),
    # Nuit du 01/01/2027 : début brouillé, journée non mesurée, mais la fin est nette.
    (at(4, 30, 27), lambda ts: 2750 if ts < NIGHT[0] else 450, True),
    # Un appareil de 1,2 kW s'arrête en même temps que le Shelly s'ouvre : on ne tranche pas.
    (at(4, 30, 27), lambda ts: 2400 if ts < NIGHT[1] else 1200, None),
])
def test_opening_of_the_shelly_tells_whether_the_thermostat_had_cut(heating_end, house, expected):
    load = consumption([(NIGHT[0], heating_end)], house_w=house, end=at(7, day=27))
    assert thermostat_cut(load, [NIGHT], 2700) is expected


def test_only_the_last_opening_of_the_day_counts():
    # Chauffe solaire interrompue par un nuage, ballon encore froid ; la nuit l'amène au thermostat.
    sun = (at(11), at(12))
    load = consumption([sun, (NIGHT[0], at(4, 30, 27))], end=at(7, day=27))
    assert thermostat_cut(load, [sun], 2700) is False
    assert thermostat_cut(load, [sun, NIGHT], 2700) is True


def test_silent_or_missing_meter_does_not_look_like_a_cut():
    silent = [Sample(s.start, 60, 0) for s in consumption([], end=at(7, day=27))]
    assert thermostat_cut(silent, [NIGHT], 2700) is None
    assert thermostat_cut([], [NIGHT], 2700) is None
    assert thermostat_cut(consumption([]), [], 2700) is None


def target_after(cut, closed_min, previous_min=180, heater=HEATER):
    previous = NextTarget(DAY, timedelta(minutes=previous_min), timedelta(minutes=180), "")
    return minutes(next_target(date(2026, 12, 27), previous, cut, timedelta(minutes=closed_min), heater).heating)


def test_target_moves_only_when_the_day_proves_something():
    assert target_after(True, 180) == 175
    assert target_after(False, 180) == 185
    assert target_after(None, 180) == 180
    assert target_after(False, 90) == 180  # arrêt forcé ou panne : la chauffe n'a pas eu son temps
    assert target_after(True, 90) == 175  # coupé encore plus tôt
    assert target_after(True, 300) == 180  # marche forcée : la coupure a pu venir après 180 min
    assert target_after(None, 0) == 180


def test_target_stays_between_the_floor_and_the_night():
    assert target_after(True, 60, previous_min=60) == 60
    assert target_after(False, 460, previous_min=460) == 460  # 22h10 - 5h50


def test_changed_setting_restarts_the_adjustment():
    heater = replace(HEATER, heating_target=timedelta(minutes=240))
    assert target_after(True, 180, heater=heater) == 240
    assert target_after(True, 180, heater=replace(HEATER, heating_step=timedelta())) == 180


@pytest.mark.parametrize("need_min, start_min", [(120, 180), (240, 180)])
def test_target_settles_around_the_need_of_the_tank(need_min, start_min):
    """Ballon simulé : la chaleur qui manque un jour s'ajoute au besoin du lendemain."""
    target = NextTarget(DAY, timedelta(minutes=start_min), HEATER.heating_target, "")
    missing, history = 0.0, []
    for i in range(1, 91):
        heated = minutes(target.heating)
        missing = min(300, max(0.0, missing + need_min - heated))  # 300 min : ballon entièrement froid
        target = next_target(DAY + timedelta(days=i), target, missing == 0, target.heating, HEATER)
        history.append((heated, missing))
    assert all(abs(h - need_min) <= 10 and m <= 10 for h, m in history[-14:])
