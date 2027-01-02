"""Historique : bilans d'énergie par jour, regroupés par semaine, mois ou année."""

import sqlite3
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from domotic import config, energy, estimate, zelec
from domotic.energy import DayEnergy
from domotic.journal import Journal
from domotic.water_heater import PvReading, Tempo
from domotic.web.history import SCALES, History, periods
from test_web import fetch, site, store_estimate  # noqa: F401 (site : fixture)

PARIS = ZoneInfo("Europe/Paris")
SCALE = {s.key: s for s in SCALES}


def utc(*args):
    return datetime(*args, tzinfo=PARIS).astimezone(timezone.utc)


@pytest.fixture
def bases(tmp_path):
    meters = zelec.open_store(tmp_path / "zelec.sqlite")
    journal = Journal(tmp_path / "journal.sqlite", "h", "")
    yield meters, journal
    meters.close()
    journal.close()


def record(meters, start, hours, production_w, consumption_w):
    """Puissances constantes, un relevé par minute."""
    meters.executemany("INSERT INTO sample VALUES (?, 60, ?, 0, ?, 'h')", [
        (zelec._iso(start + timedelta(minutes=i)), meter, w / 60)
        for i in range(round(hours * 60)) for meter, w in ((zelec.PRODUCTION, production_w), (zelec.CONSUMPTION, consumption_w))])
    meters.commit()


def report(journal, ts, watts):
    journal.tick(ts=ts, pv=PvReading(watts, ts), tempo=Tempo.BLUE, on_wanted=False, reason="", dry_run=False, error=None)


@pytest.mark.parametrize(("day", "hours"), [(date(2026, 10, 25), 25), (date(2027, 3, 28), 23), (date(2027, 1, 2), 24)])
def test_a_civil_day_keeps_all_its_hours_at_clock_changes(bases, day, hours):
    meters, journal = bases
    record(meters, energy.midnight(day - timedelta(days=1), PARIS), 72, 0, 1000)
    measured = energy.measure(meters, journal.db, day, PARIS)
    assert measured.consumption_kwh == pytest.approx(hours)
    assert measured.covered_s == hours * 3600


def test_enlighten_power_is_integrated_but_gaps_are_not_filled():
    noon = utc(2027, 1, 2, 12)
    # Montée de 0 à 1000 W en une heure : 0,5 kWh. Puis 3 h sans remontée, et 15 min à 2000 W : 0,5 kWh.
    ramp = [(noon + timedelta(minutes=15 * i), 250.0 * i) for i in range(5)]
    later = [(noon + timedelta(hours=4, minutes=15 * i), 2000.0) for i in range(2)]
    assert energy.integrate_kwh(ramp + later) == pytest.approx(1.0)
    assert energy.integrate_kwh([]) is None  # passerelle muette : inconnu, pas zéro


def test_finished_days_are_stored_once_and_late_samples_are_caught_up(bases):
    meters, journal = bases
    record(meters, utc(2026, 12, 30, 12), 12, 500, 1000)
    record(meters, utc(2026, 12, 31), 20, 500, 1000)
    report(journal, utc(2026, 12, 29, 12), 800.0)  # journal plus ancien que les compteurs
    db = sqlite3.connect(":memory:")
    assert energy.update(db, meters, journal.db, utc(2027, 1, 1, 6), PARIS, "h") == 3
    days = energy.stored(db)
    assert [d.day.day for d in days] == [29, 30, 31]  # pas le jour en cours
    assert days[0].consumption_kwh is None and days[0].enlighten_kwh == 0
    assert days[1].consumption_kwh == pytest.approx(12) and days[1].production_kwh == pytest.approx(6)

    record(meters, utc(2026, 12, 31, 20), 28, 500, 1000)  # fin du 31 écrite en retard, puis le 1er
    assert energy.update(db, meters, journal.db, utc(2027, 1, 2, 6), PARIS, "h") == 2
    assert [round(d.consumption_kwh) for d in energy.stored(db)[1:]] == [12, 24, 24]


def constant_days(first, last):
    """10 kWh consommés et 4 produits chaque jour, ballon de 2400 W, 2 h de chauffe."""
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    return History([DayEnergy(d, 4, 10, 86400, 4.2) for d in days], dict.fromkeys(days, 2400.0), dict.fromkeys(days, 120.0))


def test_each_scale_adds_energies_and_averages_the_heater():
    now = utc(2029, 1, 1) - timedelta(seconds=1)  # dernier instant de 2028
    h = constant_days(date(2026, 1, 1), date(2028, 12, 31))
    for key, kwh in (("jours", 10), ("semaines", 70), ("mois", 310), ("annees", 3660)):  # 2028 bissextile
        shown, _ = periods(h, SCALE[key], 0, now, PARIS)
        assert shown[-1].consumption_kwh == pytest.approx(kwh)
        assert (shown[-1].power_w, shown[-1].heating_min) == (2400, 120)
        assert shown[-1].covered > 0.99 and "en cours" in shown[-1].label
    years, older = periods(h, SCALE["annees"], 0, now, PARIS)
    assert [p.consumption_kwh for p in years] == [None, None, 3650, 3650, 3660] and not older


@pytest.mark.parametrize("key", SCALE)
def test_pages_cover_the_whole_history_without_overlap(key):
    now = utc(2029, 6, 15, 12)
    h = constant_days(date(2026, 12, 20), date(2029, 6, 15))
    total, page, older = 0.0, 0, True
    while older:
        shown, older = periods(h, SCALE[key], page, now, PARIS)
        total += sum(p.consumption_kwh or 0 for p in shown)
        page += 1
    assert total == pytest.approx(10 * len(h.energy))


def test_one_false_power_does_not_move_the_month():
    h = constant_days(date(2027, 1, 1), date(2027, 1, 31))
    h.power_w[date(2027, 1, 10)] = 9000
    assert periods(h, SCALE["mois"], 0, utc(2027, 1, 31, 12), PARIS)[0][-1].power_w == 2400


def test_partly_measured_period_is_flagged():
    h = History([DayEnergy(date(2027, 1, 1), 4, 10, 43200, None)], {}, {})
    assert periods(h, SCALE["jours"], 0, utc(2027, 1, 3), PARIS)[0][-3].covered == pytest.approx(0.5)


def test_page_is_reached_from_home_and_shows_stored_and_current_days(site):  # noqa: F811
    url, path, journal = site
    now = datetime.now(timezone.utc)
    store_estimate(path, now)
    meters_cfg = estimate.load_config(path.parent / "zelec.toml")
    tz = config.load(path).heater.timezone
    yesterday = now.astimezone(tz).date() - timedelta(days=1)
    meters = zelec.open_store(meters_cfg.zelec_store)
    record(meters, energy.midnight(yesterday, tz), 24, 500, 1000)
    meters.close()
    assert 'href="/historique"' in fetch(url)[1]
    before = fetch(f"{url}/historique")[1]  # avant l'estimation de 6h : calculé à l'affichage
    estimate.run(replace(meters_cfg, controller_config=path), now)
    with sqlite3.connect(meters_cfg.store) as db:
        assert energy.stored(db)[-1].day == yesterday
    after = fetch(f"{url}/historique")[1]
    for page in (before, after):
        assert "24,0\u00a0kWh" in page and "12,0\u00a0kWh" in page
    assert "2\u202f650\u00a0W" in before
    for key in SCALE:
        assert fetch(f"{url}/historique?echelle={key}&page=1")[0] == 200
    for query in ("echelle=siecles", "page=-1", "page=x"):
        assert fetch(f"{url}/historique?{query}")[0] == 404


def test_unreadable_measures_are_reported(site):  # noqa: F811
    url, path, _ = site
    (path.parent / "zelec.sqlite").write_text("n'importe quoi" * 100)
    status, page = fetch(f"{url}/historique")
    assert status == 200 and "Mesures illisibles" in page
