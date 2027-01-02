"""Boucle complète, équipements simulés sur le portable ou en panne."""

import json
import sqlite3
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

import pytest

from domotic import config, enphase, estimate, main, manual, ntp, tempo
from domotic.journal import Journal

EXAMPLE = Path(__file__).parent.parent / "config" / "config.example.toml"


@pytest.fixture
def config_file(tmp_path, monkeypatch):
    """Commande réelle, mais toutes les adresses mènent au port 1 local : connexion refusée."""
    text = EXAMPLE.read_text()
    for old, new in [
        ("192.168.1.249", "127.0.0.1:1"),
        ("192.168.1.248", "127.0.0.1:1"),
        ("https://www.api-couleur-tempo.fr", "http://127.0.0.1:1"),
        ("/etc/domotic/enphase.token", str(tmp_path / "absent.token")),
        ("/var/lib/domotic", str(tmp_path)),
        ("/etc/domotic/controller/manual.json", str(tmp_path / "manual.json")),
        ("dry_run = true", "dry_run = false"),
        ('tomorrow_from = "11:00"', 'tomorrow_from = "00:00"'),  # quelle que soit l'heure du test
    ]:
        assert old in text
        text = text.replace(old, new)
    path = tmp_path / "config.toml"
    path.write_text(text)
    monkeypatch.setattr(ntp, "query_offset_s", unreachable)
    return path


def unreachable(*_):
    raise OSError("réseau coupé")


def query(config_file, sql):
    db = sqlite3.connect(config_file.parent / "journal.sqlite")
    try:
        return db.execute(sql).fetchall()
    finally:
        db.close()


def test_unreachable_shelly_at_startup_is_journaled_not_fatal(config_file):
    main.run(config.load(config_file), once=True)

    [(on_wanted, dry_run, error)] = query(config_file, "SELECT on_wanted, dry_run, error FROM tick")
    assert (on_wanted, dry_run) == (0, 0)
    for source in ("enphase:", "compteurs:", "tempo:", "tempo demain:", "shelly:", "ntp:"):
        assert source in error


def test_valid_config_change_opens_the_shelly_then_restarts(config_file, monkeypatch):
    commands = []
    monkeypatch.setattr(main, "_actuate", lambda cfg, on: commands.append(on))

    def edit_during_sleep(_):
        config_file.write_text(config_file.read_text().replace("retry_s = 900", "retry_s = 600"))
        commands.clear()

    monkeypatch.setattr(main.time, "sleep", edit_during_sleep)
    new = main.run(config.load(config_file))
    assert new.tempo_retry_s == 600
    assert commands == [False]


def test_invalid_config_change_keeps_the_running_version(config_file):
    watch = main._ConfigWatch(config.load(config_file))
    good = config_file.read_text()

    config_file.write_text(good.replace("hysteresis_w = 400", "hysteresis_w = -1"))
    assert watch.poll() is None
    config_file.write_text(good[: len(good) // 2])  # écriture interrompue
    assert watch.poll() is None
    config_file.unlink()
    assert watch.poll() is None
    config_file.write_text(good.replace("retry_s = 900", "retry_s = 600"))
    assert watch.poll().tempo_retry_s == 600


def test_inverter_reports_are_stored_once(config_file, monkeypatch):
    # L'Envoy relu chaque minute renvoie la même remontée pendant environ 15 min.
    t = datetime.now(timezone.utc)
    reports = [enphase.InverterReport("A", 200, 209, t), enphase.InverterReport("B", 150, 206, t)]
    monkeypatch.setattr(enphase, "read_inverters", lambda *_: reports)
    for _ in range(2):
        main.run(config.load(config_file), once=True)
    assert query(config_file, "SELECT serial, watts FROM inverter ORDER BY serial") == [("A", 200), ("B", 150)]
    assert query(config_file, "SELECT pv_w FROM tick") == [(350,), (350,)]


NOON = time(12)


def test_tomorrow_color_is_retried_until_published(tmp_path, monkeypatch):
    # L'API répond « inconnu » jusqu'à la publication, dans l'après-midi.
    day = date(2026, 12, 21)
    answer = tmp_path / "tomorrow.json"
    clock = [0.0]
    monkeypatch.setattr(tempo._time, "monotonic", lambda: clock[0])
    src = tempo.TempoSource(answer.as_uri(), 900, 1)

    answer.write_text(json.dumps({"dateJour": "2026-12-21", "codeJour": 0}))
    assert src.color(day, NOON) is tempo.Tempo.UNKNOWN
    answer.write_text(json.dumps({"dateJour": "2026-12-21", "codeJour": 3, "periode": "2026-2027"}))
    clock[0] = 60.0
    assert src.color(day, NOON) is tempo.Tempo.UNKNOWN and src.known is None
    clock[0] = 900.0
    assert src.color(day, NOON) is tempo.Tempo.RED
    assert src.known == tempo.TempoDay(day, tempo.Tempo.RED, "2026-2027")
    # Le lendemain, on repart sans couleur connue : la réponse porte sur un autre jour.
    assert src.color(day + timedelta(days=1), NOON) is tempo.Tempo.UNKNOWN


def test_tomorrow_color_is_asked_from_11h_and_checked_at_18h(tmp_path, monkeypatch):
    day, clock = date(2026, 12, 21), [0.0]
    answer = tmp_path / "tomorrow.json"
    monkeypatch.setattr(tempo._time, "monotonic", lambda: clock[0])
    src = tempo.TempoSource(answer.as_uri(), 900, 1, start=time(11), check=time(18))

    def publish(code):
        answer.write_text(json.dumps({"dateJour": "2026-12-21", "codeJour": code}))

    def at(hour, minute=0):
        clock[0] = (hour * 60 + minute) * 60.0
        return src.color(day, time(hour, minute))

    publish(1)
    assert at(10, 59) is tempo.Tempo.UNKNOWN and src.known is None
    assert at(11) is tempo.Tempo.BLUE and src.known
    publish(3)
    assert at(17, 59) is tempo.Tempo.BLUE and src.known is None  # pas relue avant 18h
    answer.unlink()
    assert at(18) is tempo.Tempo.BLUE and src.error  # lecture manquée : couleur gardée, nouvel essai
    publish(0)
    assert at(18, 15) is tempo.Tempo.BLUE and src.known is None
    publish(3)
    assert at(18, 30) is tempo.Tempo.RED
    assert src.known.color is tempo.Tempo.RED
    answer.unlink()
    assert at(20) is tempo.Tempo.RED and src.error is None  # vérifiée : plus aucune demande


def test_clock_is_trusted_for_a_while_after_the_server_disappears(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(ntp.time, "monotonic", lambda: clock[0])
    src = ntp.ClockSource("serveur", period_s=900, max_age_s=1800, max_offset_s=30, timeout_s=1)

    monkeypatch.setattr(ntp, "query_offset_s", unreachable)
    assert not src.ok()  # après une coupure de courant, tant que le serveur n'a pas répondu
    monkeypatch.setattr(ntp, "query_offset_s", lambda *_: 0.1)
    assert src.ok()
    monkeypatch.setattr(ntp, "query_offset_s", unreachable)
    clock[0] = 1700.0
    assert src.ok() and src.last_check.error
    clock[0] = 1800.0
    assert not src.ok()


def test_wrong_clock_is_rejected_at_once(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(ntp.time, "monotonic", lambda: clock[0])
    src = ntp.ClockSource("serveur", period_s=900, max_age_s=1800, max_offset_s=30, timeout_s=1)
    monkeypatch.setattr(ntp, "query_offset_s", lambda *_: 0.0)
    assert src.ok()
    monkeypatch.setattr(ntp, "query_offset_s", lambda *_: -3600.0)  # une heure d'avance
    clock[0] = 900.0
    assert not src.ok()


@pytest.mark.parametrize("command, on_wanted", [
    (manual.Manual(True, None), 0),  # chauffe sans fin : jamais acceptée
    (manual.Manual(False, None), 0),
    ("{ tronqué", 0),
    ("[]", 0),
])
def test_stop_or_doubtful_command_keeps_the_heater_off(config_file, monkeypatch, command, on_wanted):
    cfg = config.load(config_file)
    always_offpeak(cfg, monkeypatch)
    cfg.manual_file.write_text(command if isinstance(command, str) else manual.dumps(command))
    main.run(cfg, once=True)
    assert query(config_file, "SELECT on_wanted, reason FROM tick") == [(on_wanted, "arrêt forcé")]


def test_expired_command_returns_to_automatic(config_file, monkeypatch):
    cfg = config.load(config_file)
    always_offpeak(cfg, monkeypatch)
    past = datetime.now(timezone.utc) - timedelta(minutes=1)
    cfg.manual_file.write_text(manual.dumps(manual.Manual(False, past)))
    main.run(cfg, once=True)
    assert query(config_file, "SELECT on_wanted, reason FROM tick") == [(1, "heures creuses")]


def always_offpeak(cfg, monkeypatch):
    monkeypatch.setattr(ntp, "query_offset_s", lambda *_: 0.0)
    monkeypatch.setattr(type(cfg.heater), "is_offpeak", lambda *_: True)
    monkeypatch.setattr(type(cfg.heater), "night_start", lambda self, now, heated, target: now)


def test_heating_time_counts_only_real_contact_time(tmp_path):
    t0 = datetime(2026, 12, 21, 5, tzinfo=timezone.utc)  # 6h locale
    j = Journal(tmp_path / "j.sqlite", "h", "")
    j.db.execute("PRAGMA synchronous = OFF")  # une écriture par minute simulée : sans attendre le disque

    def ticks(first_min, count, on=True, dry_run=False, error=None):
        for i in range(first_min, first_min + count):
            j.tick(ts=t0 + timedelta(minutes=i), pv=None, tempo=tempo.Tempo.BLUE, on_wanted=on,
                   reason="", dry_run=dry_run, error=error)

    def heated(at_min, dry_run=False):
        return j.heated(t0, t0 + timedelta(minutes=at_min), 60, dry_run) / timedelta(minutes=1)

    ticks(-30, 30)  # la veille : ne compte plus
    ticks(0, 5, on=False)
    ticks(5, 60, error="enphase: muet")
    assert heated(35) == 30 and heated(65) == 60
    ticks(65, 10, error="enphase: muet; shelly: injoignable")  # le contact n'a pas été fermé
    ticks(75, 10, dry_run=True)
    assert heated(85) == 60 and heated(85, dry_run=True) == 10
    ticks(85, 1)  # puis contrôleur arrêté : le Shelly s'est rouvert
    assert heated(300) == 62
    j.close()


def test_controller_stops_night_heating_when_the_journal_shows_enough(config_file, monkeypatch):
    monkeypatch.setattr(ntp, "query_offset_s", lambda *_: 0.0)
    monkeypatch.setattr(main, "_actuate", lambda *_: None)
    night = datetime(2026, 12, 22, 4, tzinfo=timezone.utc)  # 5h locale

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return night

    monkeypatch.setattr(main, "datetime", Clock)
    cfg = config.load(config_file)
    main.run(cfg, once=True)
    j = Journal(cfg.journal_path, cfg.hash, cfg.text)
    j.db.execute("PRAGMA synchronous = OFF")  # une écriture par minute simulée : sans attendre le disque
    for i in range(200):  # chauffe solaire de la veille, avant un redémarrage
        j.tick(ts=night - timedelta(hours=16) + timedelta(minutes=i), pv=None, tempo=tempo.Tempo.BLUE,
               on_wanted=True, reason="soleil", dry_run=False, error=None)
    j.close()
    main.run(cfg, once=True)
    assert query(config_file, "SELECT on_wanted FROM tick WHERE reason != 'soleil' ORDER BY rowid") == [(1,), (0,)]


def test_margin_shorter_than_the_watchdog_is_refused(config_file):
    # Pi en panne à la fin des heures creuses : le Shelly doit se rouvrir avant 6h.
    config_file.write_text(config_file.read_text().replace("offpeak_margin_min = 10", "offpeak_margin_min = 4"))
    with pytest.raises(ValueError, match="offpeak_margin_min"):
        config.load(config_file)


def test_night_starts_at_the_adjusted_time_and_falls_back_to_the_setting(config_file, monkeypatch):
    monkeypatch.setattr(ntp, "query_offset_s", lambda *_: 0.0)
    monkeypatch.setattr(main, "_actuate", lambda *_: None)
    night = datetime(2027, 1, 3, 1, 30, tzinfo=timezone.utc)  # 2h30 locale : 180 min demandent 2h50, 220 min 2h10

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return night

    monkeypatch.setattr(main, "datetime", Clock)
    cfg = config.load(config_file)

    def heats(target=None, setting=180):
        cfg.estimate_store.unlink(missing_ok=True)
        if target is not None:
            db = sqlite3.connect(cfg.estimate_store)
            db.executescript(estimate._SCHEMA)
            db.execute("INSERT INTO heating_target VALUES ('2027-01-02', ?, ?, '', '', '', '')", (target, setting))
            db.commit()
            db.close()
        main.run(cfg, once=True)
        return query(config_file, "SELECT on_wanted FROM tick ORDER BY rowid DESC LIMIT 1") == [(1,)]

    assert heats(220)
    assert not heats(175)
    assert not heats()  # pas de base : réglage, 180 min
    assert not heats(220, setting=240)  # réglage modifié depuis 6h
    assert not heats("illisible")
    cfg.estimate_store.write_text("pas une base SQLite, mais assez longue pour que son en-tête soit lu" * 20)
    main.run(cfg, once=True)  # ne s'arrête pas
