"""Comptage des impulsions Zélec : énergie et puissance à partir de trains d'impulsions simulés."""

from datetime import date
from pathlib import Path

import pytest

from domotic.zelec import DailyIndex, DailyStore, MeterSpec, PulseMeter, load_config

SPEC = MeterSpec(name="consommation", gpio=17, pulses_per_kwh=1000, max_power_w=45000)


def train(meter, power_w, n, t0=0.0):
    """n impulsions d'une charge constante ; renvoie l'instant de la dernière."""
    dt = meter.spec.joules_per_pulse / power_w
    for i in range(n):
        meter.pulse(t0 + i * dt)
    return t0 + (n - 1) * dt


def test_constant_load_gives_its_power():
    m = PulseMeter(SPEC)
    t = train(m, 3000, 10)  # ballon 3 kW à 1000 imp/kWh : une impulsion toutes les 1,2 s
    assert m.power_w(t) == pytest.approx(3000)


def test_energy_is_pulse_count_over_constant():
    m = PulseMeter(SPEC)
    train(m, 3000, 2500)
    assert m.energy_kwh == pytest.approx(2.5)


def test_power_unknown_before_second_pulse():
    m = PulseMeter(SPEC)
    assert m.power_w(0.0) is None
    m.pulse(0.0)
    assert m.power_w(5.0) is None


def test_power_decays_when_load_stops():
    m = PulseMeter(SPEC)
    t = train(m, 3000, 10)
    # Plus d'impulsion pendant 1 h : la puissance ne peut pas dépasser 1 Wh / 3600 s = 1 W.
    assert m.power_w(t + 3600) == pytest.approx(1.0)
    # Juste après la dernière impulsion, on garde la puissance mesurée.
    assert m.power_w(t + 0.5) == pytest.approx(3000)


def test_load_step_is_followed():
    m = PulseMeter(SPEC)
    t = train(m, 500, 5)
    t = train(m, 3500, 5, t0=t + SPEC.joules_per_pulse / 3500)
    assert m.power_w(t) == pytest.approx(3500)


def test_glitch_is_rejected_and_not_counted():
    m = PulseMeter(SPEC)
    m.pulse(0.0)
    m.pulse(1.2)
    assert not m.pulse(1.201)  # 1 ms plus tard : ~3,6 MW, impossible
    assert m.pulses == 2 and m.rejected == 1
    assert m.power_w(1.2) == pytest.approx(3000)


def test_example_config_loads():
    cfg = load_config(Path(__file__).parent.parent / "config" / "zelec.example.toml")
    assert {m.gpio for m in cfg.meters} == {17, 27}


def test_debounce_longer_than_real_pulses_is_refused(tmp_path):
    text = (Path(__file__).parent.parent / "config" / "zelec.example.toml").read_text()
    # 45 kW à 1000 imp/kWh : 80 ms entre impulsions ; un anti-rebond de 100 ms en perdrait.
    bad = tmp_path / "zelec.toml"
    bad.write_text(text.replace("debounce_ms = 5 ", "debounce_ms = 100 "))
    with pytest.raises(ValueError, match="debounce_ms"):
        load_config(bad)


def test_daily_index_restarts_at_midnight_and_survives_a_reboot(tmp_path):
    monday, tuesday = date(2026, 12, 21), date(2026, 12, 22)
    store = DailyStore(tmp_path / "zelec.sqlite")
    index = DailyIndex(PulseMeter(SPEC), store, monday, "abc")
    train(index.meter, 3000, 1500)
    assert index.kwh == pytest.approx(1.5)
    index.save()
    assert index.kwh == pytest.approx(1.5)  # enregistré, pas compté deux fois

    # Redémarrage du Pi dans la journée : on reprend l'index là où il était.
    index = DailyIndex(PulseMeter(SPEC), store, monday, "abc")
    train(index.meter, 3000, 500)
    assert index.kwh == pytest.approx(2.0)

    index.roll(tuesday)
    assert index.kwh == 0
    train(index.meter, 3000, 100, t0=1e6)
    assert index.kwh == pytest.approx(0.1)
    assert store.kwh(monday, SPEC) == pytest.approx(2.0)  # la veille reste dans l'historique
    store.close()
