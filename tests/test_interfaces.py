"""Analyse des réponses des équipements (données réelles relevées le 06/12/2026)."""

import base64
import json
import socket
import struct
import threading
import time
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from domotic import config, enphase, ntp, shelly, tempo
from domotic.water_heater import Tempo

# Réponse réelle de l'Envoy (192.168.1.249), 06/12/2026 vers 17h40, panneaux à l'arrêt.
# Numéros de série remplacés par des valeurs fictives : les tests ne s'en servent pas.
ENVOY_INVERTERS = [
    {"serialNumber": "000000000001", "lastReportDate": 1796573164, "devType": 1, "lastReportWatts": 0, "maxReportWatts": 1},
    {"serialNumber": "000000000002", "lastReportDate": 1796573394, "devType": 1, "lastReportWatts": 0, "maxReportWatts": 1},
    {"serialNumber": "000000000003", "lastReportDate": 1796573067, "devType": 1, "lastReportWatts": 0, "maxReportWatts": 3},
    {"serialNumber": "000000000004", "lastReportDate": 1796573152, "devType": 1, "lastReportWatts": 0, "maxReportWatts": 3},
    {"serialNumber": "000000000005", "lastReportDate": 1796573088, "devType": 1, "lastReportWatts": 0, "maxReportWatts": 3},
    {"serialNumber": "000000000006", "lastReportDate": 1796573259, "devType": 1, "lastReportWatts": 0, "maxReportWatts": 2},
    {"serialNumber": "000000000007", "lastReportDate": 1796573244, "devType": 1, "lastReportWatts": 0, "maxReportWatts": 1},
    {"serialNumber": "000000000008", "lastReportDate": 1796573291, "devType": 1, "lastReportWatts": 0, "maxReportWatts": 1},
]


def test_envoy_inverters_are_summed_with_latest_report_time():
    r = enphase.aggregate(enphase.parse_reports(ENVOY_INVERTERS))
    assert r.watts == 0
    assert r.report_time == datetime.fromtimestamp(1796573394, tz=timezone.utc)


def test_envoy_sums_production():
    payload = [dict(inv, lastReportWatts=300) for inv in ENVOY_INVERTERS]
    assert enphase.aggregate(enphase.parse_reports(payload)).watts == 2400


def test_token_expiry_is_read_from_jwt():
    body = base64.urlsafe_b64encode(json.dumps({"exp": 1828111180}).encode()).rstrip(b"=").decode()
    assert enphase.token_expiry(f"xx.{body}.sig") == datetime.fromtimestamp(1828111180, tz=timezone.utc)
    assert enphase.token_expiry("pas-un-jwt") is None


def test_tempo_parsing():
    day = date(2026, 12, 6)
    assert tempo.parse({"dateJour": "2026-12-06", "codeJour": 3}, day) is Tempo.RED
    assert tempo.parse({"dateJour": "2026-12-06", "codeJour": 1}, day) is Tempo.BLUE
    assert tempo.parse({"dateJour": "2026-12-06", "codeJour": 0}, day) is Tempo.UNKNOWN
    # Réponse portant sur la veille : inconnue, pas « bleu ».
    assert tempo.parse({"dateJour": "2026-12-05", "codeJour": 1}, day) is Tempo.UNKNOWN


def test_shelly_watchdog_only_on_closing():
    assert shelly.switch_url("h", 0, True, 300) == "http://h/rpc/Switch.Set?id=0&on=true&toggle_after=300"
    assert shelly.switch_url("h", 0, False, 300) == "http://h/rpc/Switch.Set?id=0&on=false"


def test_example_config_loads():
    cfg = config.load(Path(__file__).parent.parent / "config" / "config.example.toml")
    assert cfg.dry_run is True
    assert [(r.start.hour, r.end.hour) for r in cfg.heater.offpeak] == [(22, 6)]


def fake_ntp(ahead_s=0.0, stratum=2, echo=True):
    """Serveur NTP local d'une seule réponse, dont l'horloge avance de `ahead_s` ; renvoie son port."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    sock.settimeout(5)

    def serve():
        with sock:
            request, client = sock.recvfrom(512)
            t = time.time() + ahead_s + 2_208_988_800
            stamp = struct.pack("!II", int(t) % 2**32, int(t % 1 * 2**32))
            origin = request[40:48] if echo else bytes(8)
            sock.sendto(bytes([0x24, stratum]) + bytes(22) + origin + stamp + stamp, client)

    threading.Thread(target=serve, daemon=True).start()
    return sock.getsockname()[1]


def test_ntp_offset_is_measured():
    assert ntp.query_offset_s("127.0.0.1", 5, fake_ntp(ahead_s=120)) == pytest.approx(120, abs=0.5)


@pytest.mark.parametrize("answer", [{"stratum": 0}, {"echo": False}])
def test_ntp_answer_that_proves_nothing_is_refused(answer):
    with pytest.raises(ValueError):
        ntp.query_offset_s("127.0.0.1", 5, fake_ntp(**answer))


# Relevé du 20/12/2026 : 18 blancs et 4 rouges passés.
SEASON = tempo.SeasonCount(43, 22, date(2026, 12, 20), 18, 4)


def test_season_count_adds_the_days_journaled_after_the_reading():
    colors = {date(2026, 12, 19): "blanc", date(2026, 12, 20): "bleu",  # déjà dans le relevé
              date(2026, 12, 21): "blanc", date(2026, 12, 22): "rouge",
              date(2026, 12, 24): "rouge"}  # couleur du lendemain, pas encore passée
    assert SEASON.used(colors, date(2026, 12, 22)) == (19, 5, 0)
    assert SEASON.used(colors, date(2026, 12, 23)) == (19, 5, 1)  # journée manquante signalée


def test_season_count_restarts_on_september_first():
    colors = {date(2027, 8, 31): "blanc", date(2027, 9, 1): "bleu"}
    assert SEASON.used(colors, date(2027, 8, 31))[:2] == (19, 4)
    assert SEASON.used(colors, date(2027, 9, 1)) == (0, 0, 0)
