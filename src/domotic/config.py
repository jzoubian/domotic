"""Chargement de la configuration TOML (versionnée à côté des résultats)."""

from __future__ import annotations

import hashlib
import tomllib
from dataclasses import dataclass
from datetime import date, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from domotic.tempo import SeasonCount
from domotic.water_heater import OffPeakRange, Params, Tariff, Tempo


@dataclass(frozen=True)
class Config:
    path: Path
    text: str
    hash: str
    enphase_host: str
    enphase_token_file: Path
    tempo_url: str
    tempo_tomorrow_url: str
    tempo_tomorrow_from: time  # heure locale
    tempo_tomorrow_check: time
    tempo_retry_s: float
    tempo_season: SeasonCount
    ntp_server: str
    ntp_period_s: float
    ntp_max_age_s: float
    ntp_max_offset_s: float
    manual_file: Path
    manual_max_on: timedelta
    shelly_host: str
    shelly_channel: int
    shelly_watchdog_s: int
    heater: Params
    dry_run: bool
    period_s: float
    http_timeout_s: float
    journal_path: Path
    meter_store: Path  # relevés des compteurs Zélec
    estimate_store: Path  # puissance du ballon et temps de chauffe visé, calculés à 6h
    surplus_window: timedelta
    surplus_min_coverage: float
    surplus_max_age: timedelta


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def _hhmm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


def _range(s: str) -> OffPeakRange:
    start, end = s.split("-")
    return OffPeakRange(_hhmm(start), _hhmm(end))


def _date(value) -> date:
    if type(value) is not date:
        raise ValueError("tempo.count_date : date attendue, ex. 2026-12-20 sans guillemets")
    return value


def load(path: Path) -> Config:
    return parse(path.read_text(), path)


def parse(text: str, path: Path) -> Config:
    """Analyse et valide un contenu, sans l'écrire ni le lire sur disque."""
    raw = tomllib.loads(text)
    wh = raw["water_heater"]
    run = raw["run"]
    shelly = raw["shelly"]
    tempo, ntp, prices, surplus = raw["tempo"], raw["ntp"], raw["prices"], raw["surplus"]
    cfg = Config(
        path=path,
        text=text,
        hash=text_hash(text),
        enphase_host=raw["enphase"]["host"],
        enphase_token_file=Path(raw["enphase"]["token_file"]),
        tempo_url=raw["tempo"]["url"],
        tempo_tomorrow_url=raw["tempo"]["tomorrow_url"],
        tempo_tomorrow_from=_hhmm(tempo["tomorrow_from"]),
        tempo_tomorrow_check=_hhmm(tempo["tomorrow_check"]),
        tempo_retry_s=float(tempo["retry_s"]),
        tempo_season=SeasonCount(
            white_total=int(tempo["white_days_total"]),
            red_total=int(tempo["red_days_total"]),
            count_date=_date(tempo["count_date"]),
            white_at_count=int(tempo["white_days_at_count"]),
            red_at_count=int(tempo["red_days_at_count"]),
        ),
        ntp_server=ntp["server"],
        ntp_period_s=float(ntp["period_s"]),
        ntp_max_age_s=float(ntp["max_age_min"]) * 60,
        ntp_max_offset_s=float(ntp["max_offset_s"]),
        manual_file=Path(raw["manual"]["file"]),
        manual_max_on=timedelta(hours=raw["manual"]["max_on_h"]),
        shelly_host=shelly["host"],
        shelly_channel=int(shelly["channel"]),
        shelly_watchdog_s=int(shelly["watchdog_s"]),
        heater=Params(
            heater_power_w=float(wh["heater_power_w"]),
            hysteresis_w=float(wh["hysteresis_w"]),
            prices={
                color: Tariff(float(prices[f"{key}_offpeak"]), float(prices[f"{key}_peak"]))
                for color, key in ((Tempo.BLUE, "blue"), (Tempo.WHITE, "white"), (Tempo.RED, "red"))
            },
            resale=float(prices["resale"]),
            offpeak=tuple(_range(r) for r in wh["offpeak_ranges"]),
            offpeak_margin=timedelta(minutes=wh["offpeak_margin_min"]),
            heating_target=timedelta(minutes=wh["heating_target_min"]),
            heating_step=timedelta(minutes=wh["heating_step_min"]),
            heating_floor=timedelta(minutes=wh["heating_floor_min"]),
            heating_day_start=_hhmm(wh["heating_day_start"]),
            change_interval=timedelta(minutes=wh["change_interval_min"]),
            max_report_age=timedelta(minutes=wh["max_report_age_min"]),
            window_start=_hhmm(wh["window_start"]),
            window_end=_hhmm(wh["window_end"]),
            unknown_tempo_is_red_months=frozenset(wh["unknown_tempo_is_red_months"]),
            timezone=ZoneInfo(raw["site"]["timezone"]),
        ),
        dry_run=bool(run["dry_run"]),
        period_s=float(run["period_s"]),
        http_timeout_s=float(run["http_timeout_s"]),
        journal_path=Path(run["journal"]),
        meter_store=Path(surplus["meter_store"]),
        estimate_store=Path(surplus["estimate_store"]),
        surplus_window=timedelta(minutes=surplus["window_min"]),
        surplus_min_coverage=float(surplus["min_coverage"]),
        surplus_max_age=timedelta(minutes=surplus["max_age_min"]),
    )
    # Le chien de garde doit laisser passer plusieurs cycles manqués, mais pas trop.
    if not 2 * cfg.period_s <= cfg.shelly_watchdog_s <= 15 * 60:
        raise ValueError("shelly.watchdog_s doit être entre 2 cycles et 15 min")
    # Si le contrôleur s'arrête juste avant la fin des heures creuses, le Shelly
    # doit s'être rouvert avant le passage en heures pleines.
    if cfg.heater.offpeak_margin.total_seconds() < cfg.shelly_watchdog_s:
        raise ValueError("water_heater.offpeak_margin_min doit couvrir shelly.watchdog_s")
    if cfg.tempo_tomorrow_check < cfg.tempo_tomorrow_from:
        raise ValueError("tempo.tomorrow_check ne doit pas précéder tempo.tomorrow_from")
    if cfg.ntp_max_age_s <= cfg.ntp_period_s:
        raise ValueError("ntp.max_age_min doit dépasser ntp.period_s")
    if not (cfg.surplus_window > timedelta(0) and cfg.surplus_max_age > timedelta(0)
            and 0 < cfg.surplus_min_coverage <= 1):
        raise ValueError("surplus : window_min et max_age_min > 0, min_coverage entre 0 et 1")
    return cfg
