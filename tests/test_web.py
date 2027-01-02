"""Interface web : modification protégée du fichier réel, affichage depuis le journal."""

import sqlite3
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

import pytest

from domotic import backup, config, estimate, manual, zelec
from domotic.enphase import InverterReport
from domotic.journal import Journal
from domotic.ntp import ClockCheck
from domotic.target import Target
from domotic.tempo import TempoDay
from domotic.water_heater import PvReading, Surplus, Tempo
from domotic.web import settings
from domotic.web.pin import PinError, PinGuard, read_pin
from domotic.web.server import Server, WebConfig

EXAMPLE = Path(__file__).parent.parent / "config" / "config.example.toml"
PIN = "042137"


@pytest.fixture
def site(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(EXAMPLE.read_text().replace("/var/lib/domotic", str(tmp_path))
                    .replace("/etc/domotic/controller/manual.json", str(tmp_path / "manual.json")))
    cfg = config.load(path)
    meters = tmp_path / "zelec.toml"
    meters.write_text((EXAMPLE.parent / "zelec.example.toml").read_text().replace("/var/lib/domotic", str(tmp_path)))
    server = Server(WebConfig("127.0.0.1", 0, path, tmp_path / "x", 3, 300, meters,
                              tmp_path / "status.json"), PinGuard(lambda: PIN, 3, 300))
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    journal = Journal(cfg.journal_path, cfg.hash, cfg.text)
    yield f"http://127.0.0.1:{server.server_port}", path, journal
    journal.close()
    server.shutdown()
    server.server_close()


def fetch(url, form=None):
    data = urlencode(form, doseq=True).encode() if form is not None else None
    try:
        with urllib.request.urlopen(url, data, timeout=5) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def tempo_form(path, **changes):
    form = {"pin": PIN, "hash": config.load(path).hash, "retry_s": "600",
            "unknown_tempo_is_red_months": ["12", "1", "2"]}
    return form | changes


def tick(journal, now, error=None, pv=None):
    journal.tick(ts=now, pv=pv, tempo=Tempo.BLUE, on_wanted=False, reason="production insuffisante",
                 dry_run=True, error=error)


def test_saving_changes_only_the_edited_values(site):
    url, path, journal = site
    tick(journal, datetime.now(timezone.utc))
    before = path.read_text()
    status, page = fetch(f"{url}/tempo/modifier", tempo_form(path))
    assert status == 200 and "appliquée au prochain cycle" in page
    cfg = config.load(path)
    assert cfg.tempo_retry_s == 600
    assert cfg.heater.unknown_tempo_is_red_months == {12, 1, 2}
    # Toutes les autres lignes, et les commentaires des lignes modifiées, sont intacts.
    changed = [(a, b) for a, b in zip(before.splitlines(), path.read_text().splitlines(), strict=True) if a != b]
    assert len(changed) == 2
    for a, b in changed:
        assert a.partition("#")[2] == b.partition("#")[2]


def test_wrong_pin_changes_nothing_then_locks(site):
    url, path, _ = site
    before = path.read_text()
    for _ in range(3):
        assert fetch(f"{url}/tempo/modifier", tempo_form(path, pin="000000"))[0] == 403
    assert fetch(f"{url}/tempo/modifier", tempo_form(path))[0] == 403  # bon code, mais bloqué
    assert path.read_text() == before


def test_lockout_ends_and_success_resets_the_count():
    clock = [0.0]
    guard = PinGuard(lambda: PIN, 2, 300, lambda: clock[0])
    for bad_then_good in range(3):
        with pytest.raises(PinError):
            guard.check("1")
        guard.check(PIN)
    for _ in range(2):
        with pytest.raises(PinError):
            guard.check("1")
    with pytest.raises(PinError):
        guard.check(PIN)
    clock[0] = 301.0
    guard.check(PIN)


def test_new_pin_applies_without_restart(tmp_path):
    file = tmp_path / "web.pin"
    file.write_text(PIN + "\n")
    guard = PinGuard(lambda: read_pin(file), 5, 300)
    guard.check(PIN)
    file.write_text("777777\n")
    guard.check("777777")
    with pytest.raises(PinError):
        guard.check(PIN)
    file.write_text("")  # fichier vidé : rien ne passe, pas même un code vide
    with pytest.raises(PinError):
        guard.check("")


@pytest.mark.parametrize("changes", [
    {"retry_s": "1"},                              # harcèlerait l'API publique
    {"retry_s": "abc"},
    {"unknown_tempo_is_red_months": ["13"]},
    {"hash": "000000000000"},                      # fichier modifié entre-temps
])
def test_unacceptable_values_are_refused(site, changes):
    url, path, _ = site
    before = path.read_text()
    assert fetch(f"{url}/tempo/modifier", tempo_form(path, **changes))[0] == 400
    assert path.read_text() == before


def test_undeclared_settings_cannot_be_changed(site):
    url, path, _ = site
    fetch(f"{url}/tempo/modifier", tempo_form(path, dry_run="false", host="192.168.1.66"))
    cfg = config.load(path)
    assert cfg.dry_run is True and cfg.enphase_host == "192.168.1.249"


def test_incoherent_configuration_is_never_written(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(EXAMPLE.read_text())
    margin = settings.IntSetting("water_heater", "offpeak_margin_min", "Marge", "min", 0, 9999, "")
    with pytest.raises(settings.SettingsError):
        settings.save(path, config.load(path).hash, {margin: 300})  # plus rien des heures creuses
    assert path.read_text() == EXAMPLE.read_text()
    assert list(tmp_path.iterdir()) == [path]


def test_panels_show_what_the_controller_recorded(site):
    url, path, journal = site
    now = datetime.now(timezone.utc)
    today = now.astimezone(config.load(path).heater.timezone).date()
    journal.inverters([InverterReport("SN1", 187, 209, now)])
    journal.token_expiry(now, now + timedelta(days=12, hours=1))
    journal.tempo_day(now, TempoDay(today, Tempo.WHITE, "2026-2027"))
    tick(journal, now, pv=PvReading(1336, now), error="enphase: <panne>; tempo demain: hors ligne")

    _, page = fetch(f"{url}/suivi")
    assert "1\u202f336\u00a0W" in page and "SN1" in page and "dans 12 j" in page
    assert "&lt;panne&gt;" in page and "<panne>" not in page and "hors ligne" not in page
    _, page = fetch(f"{url}/tempo")
    assert "Blanc" in page and "Pas encore publiée" in page and "hors ligne" in page


def test_silent_controller_is_reported_on_every_panel(site):
    url, _, journal = site
    tick(journal, datetime.now(timezone.utc) - timedelta(hours=2))
    for panel in ("/", "/chauffe-eau", "/suivi", "/tempo", "/tarifs"):
        assert "Contrôleur muet depuis 2 h" in fetch(url + panel)[1]


def command(path):
    cfg = config.load(path)
    return manual.read(cfg.manual_file, datetime.now(timezone.utc), cfg.manual_max_on)


def test_forced_heating_reaches_the_controller_and_can_be_cancelled(site):
    url, path, journal = site
    tick(journal, datetime.now(timezone.utc))
    status, page = fetch(f"{url}/chauffe-eau/marche", {"pin": PIN, "hours": "2"})
    assert status == 200 and "Chauffe forcée jusqu" in page
    order = command(path)
    assert order.on and timedelta(minutes=119) < order.until - datetime.now(timezone.utc) <= timedelta(hours=2)
    # Le contrôleur tourne sous un autre utilisateur : il doit pouvoir lire le fichier.
    assert config.load(path).manual_file.stat().st_mode & 0o777 == 0o644

    _, page = fetch(f"{url}/chauffe-eau/auto", {"pin": PIN})
    assert "Mode automatique" in page and command(path) is None


def test_forced_stop_may_last_until_cancelled(site):
    url, path, _ = site
    fetch(f"{url}/chauffe-eau/arret", {"pin": PIN, "hours": ""})
    assert command(path) == manual.Manual(False, None)


@pytest.mark.parametrize("form, status", [
    ({"pin": "000000", "hours": "2"}, 403),
    ({"pin": PIN, "hours": "12"}, 400),  # plus long que max_on_h
    ({"pin": PIN, "hours": ""}, 400),    # chauffe sans fin
])
def test_refused_forced_heating_writes_nothing(site, form, status):
    url, path, _ = site
    assert fetch(f"{url}/chauffe-eau/marche", form)[0] == status
    assert command(path) is None


def test_price_change_moves_the_required_surplus(site):
    url, path, _ = site
    before = config.load(path)
    form = {s.key: str(settings.current(before.text, s)) for s in settings.PRICES}
    form |= {"pin": PIN, "hash": before.hash, "blue_peak": "20,50", "resale": "9,5"}
    status, page = fetch(f"{url}/tarifs/modifier", form)
    after = config.load(path).heater
    assert status == 200 and "20,50" in page
    assert after.prices[Tempo.BLUE].peak == 20.5
    assert after.resale == 9.5 and "9,50 cts" in page
    assert after.required_surplus_w(Tempo.BLUE, 3000) > before.heater.required_surplus_w(Tempo.BLUE, 3000)
    assert f"{after.required_surplus_w(Tempo.BLUE, 3000):,.0f}".replace(",", "\u202f") in page
    assert after.prices[Tempo.RED] == before.heater.prices[Tempo.RED]


def test_ntp_state_is_shown(site):
    url, _, journal = site
    now = datetime.now(timezone.utc)
    tick(journal, now)
    journal.clock_check(now - timedelta(minutes=40), True, ClockCheck(0.02, None))
    assert "Serveur NTP joignable" in fetch(url)[1]
    journal.clock_check(now, False, ClockCheck(None, "délai dépassé"))
    page = fetch(f"{url}/chauffe-eau")[1]
    assert "Heure non vérifiée" in page and "0,02 s" in page and "délai dépassé" in page


def test_heating_time_is_shown_and_its_target_can_be_changed(site):
    url, path, journal = site
    now = datetime.now(timezone.utc)
    day_start, _ = config.load(path).heater.heating_day(now)
    journal.tick(ts=max(day_start, now - timedelta(seconds=90)), pv=None, tempo=Tempo.BLUE, on_wanted=True,
                 reason="soleil", dry_run=True, error=None)
    for panel in ("/", "/chauffe-eau"):
        page = fetch(url + panel)[1]
        assert "Chauffe cumulée depuis 06:00" in page and "sur 6 h 00" in page

    form = {"pin": PIN, "hash": config.load(path).hash, "heating_target_min": "240", "heating_margin_min": "60"}
    status, page = fetch(f"{url}/chauffe-eau/modifier", form)
    assert status == 200 and "sur 4 h 00" in page
    assert config.load(path).heater.heating_target == timedelta(hours=4)
    form |= {"hash": config.load(path).hash, "heating_target_min": "0"}  # plus d'eau chaude
    assert fetch(f"{url}/chauffe-eau/modifier", form)[0] == 400


def test_measured_power_and_energy_are_shown(site):
    url, path, journal = site
    now = datetime.now(timezone.utc)
    tick(journal, now, pv=PvReading(1336, now))
    db = zelec.open_store(estimate.load_config(path.parent / "zelec.toml").zelec_store)
    db.executemany("INSERT INTO sample VALUES (?, 60, ?, ?, ?, 'h')", [
        ((now - timedelta(seconds=61)).isoformat(timespec="milliseconds"), meter, wh, wh)
        for meter, wh in (("consommation", 50), ("production", 20))])
    db.commit()
    db.close()
    page = fetch(f"{url}/suivi")[1]
    if (now - timedelta(seconds=61)).astimezone(config.load(path).heater.timezone).date() == now.astimezone(
            config.load(path).heater.timezone).date():
        assert "3\u202f000\u00a0W" in page and "1\u202f200\u00a0W" in page
    assert "Production Enlighten" in page and "Consommation mesurée" in page


def test_surplus_shown_is_the_one_the_controller_used(site):
    url, path, journal = site
    now = datetime.now(timezone.utc)
    tick(journal, now, pv=PvReading(1700, now))
    zelec.open_store(estimate.load_config(path.parent / "zelec.toml").zelec_store).close()
    assert "Excédent inconnu du contrôleur" in fetch(f"{url}/suivi")[1]
    journal.surplus(now, Surplus(1800, 600, 2442, now), 1113)
    page = fetch(f"{url}/suivi")[1]
    assert "1\u202f200\u00a0W" in page and "1\u202f113\u00a0W" in page and "Excédent suffisant" in page
    assert "1\u202f513\u00a0W" in page and "Seuil de chauffe" in page
    # Trait pointillé sur toute la largeur, à maison + excédent minimal.
    assert 'class="threshold"' in page and "Seuil actuel 1\u202f713\u00a0W" in page
    # Même valeur dans les deux autres panneaux.
    for panel in ("/tarifs", "/chauffe-eau"):
        store_estimate(path, now)
        assert "1\u202f113\u00a0W" in fetch(url + panel)[1]


def test_forecast_history_follows_the_current_prices(site):
    # Une prévision enregistrée avant la prise en compte du rachat ne doit pas garder son ancienne valeur.
    url, path, journal = site
    now = datetime.now(timezone.utc)
    tick(journal, now)
    store_estimate(path, now)
    db = sqlite3.connect(path.parent / "estimate.sqlite")
    db.execute("UPDATE prediction SET required_surplus_blue_w = 477, required_surplus_white_w = 531")
    db.commit()
    db.close()
    page = fetch(f"{url}/chauffe-eau")[1]
    assert "477" not in page and "531" not in page
    assert page.count("1\u202f207\u00a0W") >= 2  # valeur du jour et historique


def test_resale_above_the_night_price_is_shown_as_never_profitable(site):
    url, path, journal = site
    now = datetime.now(timezone.utc)
    path.write_text(path.read_text().replace("resale = 10.00", "resale = 15.00"))
    tick(journal, now)
    store_estimate(path, now)
    journal.surplus(now, Surplus(1800, 600, 2442, now), float("inf"))
    for panel in ("/tarifs", "/chauffe-eau", "/suivi"):
        status, page = fetch(url + panel)
        assert status == 200 and "jamais rentable" in page


def store_estimate(path, now, **changes):
    cfg = estimate.load_config(path.parent / "zelec.toml")
    ctrl = config.load(path)
    today = ctrl.heater.heating_day(now)[0].astimezone(ctrl.heater.timezone).date()
    measured = estimate.HeatingDay(today - timedelta(days=1), timedelta(minutes=95), timedelta(minutes=30),
                                   heater_power_w=2650, house_load_w=210, **changes)
    zelec.open_store(cfg.zelec_store).close()
    estimate._save(cfg, ctrl, now, [measured], estimate.predict(today, [measured], cfg))


def test_forecast_is_shown_next_to_the_settings_in_force(site):
    url, path, journal = site
    now = datetime.now(timezone.utc)
    tick(journal, now)
    assert "Première estimation" in fetch(f"{url}/chauffe-eau")[1] or "illisibles" in fetch(f"{url}/chauffe-eau")[1]
    store_estimate(path, now, full=True, thermostat=now - timedelta(hours=8))
    page = fetch(f"{url}/chauffe-eau")[1]
    assert "1\u202f207\u00a0W" in page and "2\u202f650\u00a0W (réglage 3\u202f000\u00a0W)" in page
    assert "2 h 05" in page and "au moins" not in page
    store_estimate(path, now, full=False)
    assert "au moins 2 h 05" in fetch(f"{url}/chauffe-eau")[1]


@pytest.mark.parametrize("broken", ["config", "samples", "estimates"])
def test_broken_meters_never_hide_the_heater(site, broken):
    url, path, journal = site
    now = datetime.now(timezone.utc)
    tick(journal, now)
    store_estimate(path, now)
    {"config": path.parent / "zelec.toml", "samples": path.parent / "zelec.sqlite",
     "estimates": path.parent / "estimate.sqlite"}[broken].write_text("n'importe quoi" * 100)
    for panel in ("/", "/chauffe-eau", "/suivi"):
        status, page = fetch(url + panel)
        assert status == 200
        assert "production insuffisante" in page or panel == "/suivi"
    assert "illisible" in page  # la dernière page lue : Suivi


@pytest.mark.parametrize(("age_h", "error", "shown"), [
    (5, None, "Réussie"),
    (30, "rclone copy : jeton expiré", "Dernier essai échoué"),
    (72, "rclone copy : jeton expiré", "Aucune sauvegarde depuis 3 j"),
    (72, None, "Aucune sauvegarde depuis 3 j"),  # programme arrêté : aucun essai, donc aucune erreur
])
def test_backup_that_stops_working_is_visible(site, tmp_path, age_h, error, shown):
    url, _, journal = site
    now = datetime.now(timezone.utc)
    tick(journal, now)
    assert "aucune sauvegarde tentée" in fetch(url)[1]
    backup._write_status(tmp_path / "status.json", backup.Status(
        now - timedelta(hours=age_h), 400_000, error, timedelta(hours=48)))
    page = fetch(url)[1]
    assert shown in page and (error or "") in page


def test_target_shown_is_the_one_the_controller_applies(site):
    url, _, journal = site
    now = datetime.now(timezone.utc)
    tick(journal, now)
    journal.heating_target(now, Target(timedelta(minutes=240), timedelta(minutes=180), "prévision et marge"))
    page = fetch(f"{url}/chauffe-eau")[1]
    assert "sur 4 h 00" in page and "prévision et marge" in page
