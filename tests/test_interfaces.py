"""Analyse des réponses des équipements (données réelles relevées le 06/12/2026)."""

import base64
import hashlib
import json
import re
import socket
import struct
import threading
import time
from datetime import date, datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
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


def test_digest_matches_the_rfc_7616_example():
    # Exemple SHA-256 du RFC 7616, §3.9.1.
    header = shelly.digest_header(
        'Digest realm="http-auth@example.org", qop="auth, auth-int", algorithm=SHA-256, '
        'nonce="7ypf/xlj9XXwfDPEoM4URrv/xwf94BcCAzFZH4GiTo0v", opaque="FQhe/qaU925kfnzjCev0ciny7QMkPqMAFRtzCUYo5tdS"',
        "Mufasa", "Circle of Life", "GET", "/dir/index.html", "f2/wE4q74E6zIJEtWaHKaf5wv/H5QzzpXusqGemxURZJ")
    assert 'response="753927fa0e85d155564e2e272a28d1802ca10daf4496794697cf8db5856cb6c1"' in header


@pytest.fixture
def locked_shelly():
    """Shelly protégé par le mot de passe « secret » ; donne son adresse et les commandes exécutées."""
    executed = []

    def sha256(text):
        return hashlib.sha256(text.encode()).hexdigest()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            sent = dict(re.findall(r'(\w+)="?([^",]+)"?', self.headers.get("Authorization", "")))
            ha1, ha2 = sha256("admin:shellypro1-test:secret"), sha256(f"GET:{self.path}")
            expected = sha256(f"{ha1}:n0nce:{sent.get('nc')}:{sent.get('cnonce')}:auth:{ha2}")
            ok = sent.get("response") == expected
            self.send_response(200 if ok else 401)
            if ok:
                executed.append(self.path)
            else:
                self.send_header("WWW-Authenticate",
                                 'Digest qop="auth", realm="shellypro1-test", nonce="n0nce", algorithm=SHA-256')
            self.end_headers()
            self.wfile.write(b'{"was_on": false}' if ok else b"")

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"127.0.0.1:{server.server_port}", executed
    server.shutdown()
    server.server_close()


def test_locked_shelly_closes_with_its_watchdog(locked_shelly, tmp_path):
    host, executed = locked_shelly
    password = tmp_path / "shelly.password"
    password.write_text("secret\n")
    assert shelly.set_switch(host, 0, True, 300, 5, password) == {"was_on": False}
    assert executed == ["/rpc/Switch.Set?id=0&on=true&toggle_after=300"]


def test_locked_shelly_refuses_a_wrong_or_missing_password(locked_shelly, tmp_path):
    host, executed = locked_shelly
    password = tmp_path / "shelly.password"
    with pytest.raises(PermissionError, match="password_file"):
        shelly.set_switch(host, 0, True, 300, 5)
    with pytest.raises(FileNotFoundError):
        shelly.set_switch(host, 0, True, 300, 5, password)
    password.write_text("faux")
    with pytest.raises(PermissionError, match="refusé"):
        shelly.set_switch(host, 0, True, 300, 5, password)
    assert executed == []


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
