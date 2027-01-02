"""Comportement du contrôleur sur des scénarios de journée simulés (pas de 1 min)."""

from dataclasses import replace
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from domotic.manual import Manual
from domotic.water_heater import OffPeakRange, Params, Surplus, Tariff, Tempo, WaterHeaterController

PARIS = ZoneInfo("Europe/Paris")
PARAMS = Params(
    # Jour bleu, ballon de 3 kW : rentable à partir de 1370 W d'excédent environ, marche à partir de 1770 W.
    heater_power_w=3000,
    hysteresis_w=400,
    prices={Tempo.BLUE: Tariff(13.56, 16.54), Tempo.WHITE: Tariff(15.36, 19.21), Tempo.RED: Tariff(16.15, 72.95)},
    resale=10.0,
    offpeak=(OffPeakRange(time(22), time(6)),),
    offpeak_margin=timedelta(minutes=10),
    heating_target=timedelta(hours=3),
    heating_step=timedelta(minutes=5),
    heating_floor=timedelta(hours=1),
    heating_day_start=time(6),
    change_interval=timedelta(minutes=15),
    max_report_age=timedelta(minutes=20),
    window_start=time(9, 0),
    window_end=time(17, 0),
    unknown_tempo_is_red_months=frozenset({11, 12, 1, 2, 3}),
    timezone=PARIS,
)


def paris(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=PARIS).astimezone(timezone.utc)


def simulate(start, profile_w, tempo=Tempo.BLUE, ctrl=None, clock_ok=True, manual=None,
             heated=timedelta(0)):
    """Déroule un profil d'excédent minute par minute ; renvoie les décisions."""
    ctrl = ctrl or WaterHeaterController(PARAMS, start - timedelta(hours=1))
    out = []
    for i, w in enumerate(profile_w):
        now = start + timedelta(minutes=i)
        surplus = None if w is None else Surplus(w + 500, 500, PARAMS.heater_power_w, now)
        out.append(ctrl.step(now, surplus, tempo, clock_ok=clock_ok, heated=heated,
                             target=ctrl.params.heating_target, manual=manual))
        heated += timedelta(minutes=out[-1].on)
    return ctrl, out


def first_on(decisions):
    return next(i for i, d in enumerate(decisions) if d.on)


def test_hysteresis_keeps_heating_between_thresholds():
    _, ds = simulate(paris(2026, 6, 15, 11), [1500] * 30)
    assert not any(d.on for d in ds)  # rentable, mais sous le seuil de marche
    _, ds = simulate(paris(2026, 6, 15, 11), [2500] * 30 + [1500] * 60)
    assert all(d.on for d in ds)


def test_min_on_time_before_stopping_on_low_surplus():
    _, ds = simulate(paris(2026, 6, 15, 11), [2500] + [500] * 20)
    assert all(d.on for d in ds[:15])  # marche maintenue 15 min
    assert not ds[15].on


def test_min_off_time_before_restarting():
    ctrl, ds = simulate(paris(2026, 6, 15, 11), [2500] + [500] * 15)
    assert not ds[-1].on  # arrêt à t=15
    stop = paris(2026, 6, 15, 11, 15)
    _, ds2 = simulate(stop + timedelta(minutes=1), [2500] * 20, ctrl=ctrl)
    assert first_on(ds2) == 14
    assert ds2[0].reason == "durée minimale d'arrêt non atteinte"


@pytest.mark.parametrize("tempo", [Tempo.RED])
def test_red_day_never_heats(tempo):
    _, ds = simulate(paris(2026, 1, 15, 11), [2800] * 120, tempo=tempo)
    assert not any(d.on for d in ds)


def test_unknown_tempo_in_winter_is_treated_as_red():
    _, ds = simulate(paris(2026, 2, 10, 11), [2800] * 60, tempo=Tempo.UNKNOWN)
    assert not any(d.on for d in ds)


def test_unknown_tempo_in_summer_is_allowed():
    # Tempo n'a pas de jour rouge d'avril à octobre.
    _, ds = simulate(paris(2026, 7, 10, 11), [2800] * 30, tempo=Tempo.UNKNOWN)
    assert ds[-1].on


def test_missing_measurement_opens_immediately_even_during_min_on():
    _, ds = simulate(paris(2026, 6, 15, 11), [2500, None])
    assert ds[0].on and not ds[1].on
    assert ds[1].reason == "excédent inconnu (compteurs)"


def test_window_end_stops_heating():
    _, ds = simulate(paris(2026, 6, 15, 16, 40), [2600] * 40)
    at_17 = 20
    assert ds[at_17 - 1].on and not ds[at_17].on
    assert ds[at_17].reason == "hors plage solaire"


def test_window_is_local_time_across_dst():
    # 29/03/2026 : passage à l'heure d'été. 9h locale = 07:00 UTC.
    _, ds = simulate(paris(2026, 3, 29, 8, 50), [2800] * 30, tempo=Tempo.BLUE)
    assert all(d.reason == "hors plage solaire" for d in ds[:10])
    assert first_on(ds) == 10


def test_rejects_naive_or_local_time():
    ctrl = WaterHeaterController(PARAMS, paris(2026, 6, 15, 9))
    with pytest.raises(ValueError):
        ctrl.step(datetime(2026, 6, 15, 11), None, Tempo.BLUE, clock_ok=True, heated=timedelta(0), target=PARAMS.heating_target)
    with pytest.raises(ValueError):
        ctrl.step(datetime(2026, 6, 15, 11, tzinfo=PARIS), None, Tempo.BLUE, clock_ok=True, heated=timedelta(0), target=PARAMS.heating_target)


def test_params_require_hysteresis():
    with pytest.raises(ValueError):
        Params(**{**PARAMS.__dict__, "hysteresis_w": 0})


def night(start, tempo=Tempo.RED, hours=10, **kw):
    """Nuit minute par minute, sans production ; heures locales de marche."""
    _, ds = simulate(start, [None] * 60 * hours, tempo=tempo, **kw)
    on = [(start + timedelta(minutes=i)).astimezone(PARIS) for i, d in enumerate(ds) if d.on]
    return on, ds


@pytest.mark.parametrize("heated_h, start", [
    (0, time(2, 50)),  # pas de soleil : les 3 h en fin de nuit
    (2, time(4, 50)),  # 2 h de soleil : il manque 1 h
])
def test_night_completes_the_heating_time_as_late_as_possible_even_on_a_red_day(heated_h, start):
    on, _ = night(paris(2026, 1, 15, 21), heated=timedelta(hours=heated_h))
    assert (on[0].time(), on[-1].time()) == (start, time(5, 49))
    assert len(on) == (3 - heated_h) * 60  # sans interruption


def test_no_night_heating_once_the_sun_gave_enough():
    assert not night(paris(2026, 1, 15, 21), heated=timedelta(hours=3))[0]


def test_solar_heating_stops_once_the_heating_time_is_reached():
    # Grand soleil de 9h à 17h : 3 h de chauffe, puis le surplus est laissé à la vente.
    _, ds = simulate(paris(2026, 6, 15, 9), [2800] * 60 * 8)
    start = first_on(ds)
    assert [d.on for d in ds] == [False] * start + [True] * 180 + [False] * (480 - start - 180)
    assert ds[-1].reason == "temps de chauffe atteint"


def test_reached_heating_time_stops_the_sun_even_during_min_on():
    # 5 min manquantes : l'arrêt n'attend pas les 15 min de marche minimale.
    _, ds = simulate(paris(2026, 6, 15, 11), [2800] * 60, heated=timedelta(hours=2, minutes=55))
    assert sum(d.on for d in ds) == 5


def test_forced_heating_goes_beyond_the_heating_time():
    _, ds = simulate(paris(2026, 6, 15, 11), [2800] * 30, heated=timedelta(hours=3), manual=Manual(True, None))
    assert all(d.on for d in ds)


def test_target_longer_than_the_night_uses_all_of_it_inside_the_margins():
    params = Params(**{**PARAMS.__dict__, "heating_target": timedelta(hours=9)})
    start = paris(2026, 1, 15, 21)
    on, _ = night(start, ctrl=WaterHeaterController(params, start))
    assert (on[0].time(), on[-1].time()) == (time(22, 10), time(5, 49))


def test_outage_during_the_night_does_not_shift_heating_into_peak_hours():
    ctrl, _ = simulate(paris(2026, 1, 15, 21), [None] * 60 * 6)  # jusqu'à 3h : 10 min de chauffe
    simulate(paris(2026, 1, 16, 3), [None] * 60, ctrl=ctrl, clock_ok=False)
    on, _ = night(paris(2026, 1, 16, 4), hours=3, ctrl=ctrl, heated=timedelta(minutes=10))
    assert (on[0].time(), on[-1].time()) == (time(4, 0), time(5, 49))


def test_night_heating_does_not_flicker_when_cycles_are_irregular():
    now, heated, decisions = paris(2026, 1, 16, 2), timedelta(0), []
    ctrl = WaterHeaterController(PARAMS, now)
    for i in range(225):  # jusqu'à 5h48 environ
        decisions.append(ctrl.step(now, None, Tempo.BLUE, clock_ok=True, heated=heated, target=PARAMS.heating_target).on)
        elapsed = timedelta(seconds=60 + 0.7 * (-1) ** i)
        # Le cumul lu dans le journal peut s'écarter un peu du temps réel.
        heated += (elapsed + timedelta(seconds=0.2)) * decisions[-1]
        now += elapsed
    assert sum(a != b for a, b in zip(decisions, decisions[1:])) == 1


def test_heating_day_starts_at_six_local_time():
    before, after = (PARAMS.heating_day(paris(2026, 1, 16, *hm)) for hm in ((5, 59), (6, 0)))
    assert before == (paris(2026, 1, 15, 6), paris(2026, 1, 16, 6))
    assert after[0] == before[1]


def test_offpeak_follows_the_legal_hour_when_clocks_change():
    on, _ = night(paris(2026, 3, 28, 21), tempo=Tempo.BLUE)  # nuit d'une heure plus courte
    # 3 h réelles avant 5h50, dont l'heure sautée : départ à 1h50 et non 2h50.
    assert (on[0].time(), on[-1].time()) == (time(1, 50), time(5, 49))
    assert len(on) == 3 * 60


def test_unverified_clock_means_peak_hours_and_no_heating():
    on, ds = night(paris(2026, 1, 15, 21), clock_ok=False)
    assert not on and ds[-1].reason == "heure non vérifiée (NTP)"
    _, ds = simulate(paris(2026, 6, 15, 11), [2800] * 60, clock_ok=False)
    assert not any(d.on for d in ds)


def test_end_of_offpeak_is_immediate_whatever_the_minimum_on_time():
    start = paris(2026, 6, 15, 5, 45)  # en marche depuis 5 min seulement à 5h50
    _, ds = simulate(start, [None] * 10)
    assert [d.on for d in ds] == [True] * 5 + [False] * 5


@pytest.mark.parametrize("tempo, clock_ok", [(Tempo.RED, True), (Tempo.UNKNOWN, False)])
def test_forced_heating_works_on_a_red_day_and_without_internet(tempo, clock_ok):
    _, ds = simulate(paris(2026, 1, 15, 18), [None] * 60, tempo=tempo, clock_ok=clock_ok, manual=Manual(True, None))
    assert all(d.on for d in ds)


def test_forced_heating_needs_no_sun_and_stops_as_soon_as_it_is_cancelled():
    start = paris(2026, 6, 15, 18)
    ctrl, ds = simulate(start, [None] * 3, manual=Manual(True, None))
    assert all(d.on for d in ds)
    _, ds = simulate(start + timedelta(minutes=3), [None], ctrl=ctrl)
    assert not ds[0].on
    # Même arrêt immédiat dans la plage solaire, sous un ciel couvert.
    ctrl, _ = simulate(paris(2026, 6, 15, 11), [200] * 3, manual=Manual(True, None))
    _, ds = simulate(paris(2026, 6, 15, 11, 3), [200], ctrl=ctrl)
    assert not ds[0].on


def test_forced_stop_wins_over_night_and_sun():
    stop = Manual(False, None)
    assert not night(paris(2026, 1, 15, 21), manual=stop)[0]
    _, ds = simulate(paris(2026, 6, 15, 11), [2800] * 30, manual=stop)
    assert not any(d.on for d in ds)


@pytest.mark.parametrize("tempo", [Tempo.BLUE, Tempo.WHITE])
@pytest.mark.parametrize("resale", [0, 10])
def test_at_the_required_surplus_a_day_hour_costs_the_same_as_a_night_hour(tempo, resale):
    params, price, heater = replace(PARAMS, resale=resale), PARAMS.prices[tempo], 2442

    def day_minus_night(surplus):  # le surplus consommé n'est plus vendu
        return (heater - surplus) * price.peak + surplus * resale - heater * price.offpeak

    required = params.required_surplus_w(tempo, heater)
    assert day_minus_night(required) == pytest.approx(0, abs=1e-6)
    assert day_minus_night(required + 100) < 0 < day_minus_night(required - 100)


def test_selling_at_ten_cents_requires_more_sun():
    assert PARAMS.required_surplus_w(Tempo.BLUE, 2442) == pytest.approx(1113, abs=1)
    assert PARAMS.required_surplus_w(Tempo.WHITE, 2442) == pytest.approx(1021, abs=1)
    assert PARAMS.required_surplus_w(Tempo.UNKNOWN, 2442) == PARAMS.required_surplus_w(Tempo.BLUE, 2442)


def test_surplus_sold_above_the_night_price_is_never_used_for_heating():
    start = paris(2026, 6, 15, 11)
    ctrl = WaterHeaterController(replace(PARAMS, resale=14.0), start - timedelta(hours=1))
    _, ds = simulate(start, [5000] * 30, ctrl=ctrl)  # 14,0 > 13,56 cts en heures creuses
    assert not any(d.on for d in ds)


def test_the_measured_heater_power_sets_the_threshold():
    now = paris(2026, 6, 15, 11)
    for heater_w, heats in ((2442, True), (3000, False)):  # marche à 1513 W ou à 1767 W
        ctrl = WaterHeaterController(PARAMS, now - timedelta(hours=1))
        assert ctrl.step(now, Surplus(2100, 500, heater_w, now), Tempo.BLUE,
                         clock_ok=True, heated=timedelta(0), target=PARAMS.heating_target).on is heats
