"""Pages HTML. Un sous-système = un `Panel` : son rendu et ses paramètres modifiables."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from html import escape
from zoneinfo import ZoneInfo

from domotic import backup
from domotic.config import Config
from domotic.manual import Manual
from domotic.tempo import season_start
from domotic.water_heater import Tempo
from domotic.web import settings
from domotic.web.chart import Series, line_chart
from domotic.web.readings import BIN, Clock, DayEstimate, Failure, Metering, Snapshot, TempoRow, day_start

HISTORY_PATH = "/historique"  # page à part (`history.py`), liée depuis l'accueil
_MONTHS = ("janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc.")
_DAYS = ("lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim.")
_TEMPO_CLASS = {"bleu": "t-blue", "blanc": "t-white", "rouge": "t-red"}


@dataclass(frozen=True)
class Panel:
    path: str
    title: str
    render: Callable[[Config, Snapshot, datetime], str]
    settings: tuple[settings.Setting, ...] = ()


# --- Mise en forme ----------------------------------------------------------


def _day(d) -> str:
    return f"{_DAYS[d.weekday()]} {d.day} {_MONTHS[d.month - 1]}"


def _when(ts: datetime, now: datetime, tz: ZoneInfo) -> str:
    local = ts.astimezone(tz)
    hour = f"{local:%H:%M}"
    return hour if local.date() == now.astimezone(tz).date() else f"{_day(local)} à {hour}"


def _age(delta: timedelta) -> str:
    s = max(0, int(delta.total_seconds()))
    if s < 60:
        return "moins d'une minute"
    if s < 3600:
        return f"{s // 60} min"
    if s < 86400:
        return f"{s // 3600} h {s % 3600 // 60:02d}"
    return f"{s // 86400} j"


def _watts(w: float) -> str:
    return f"{w:,.0f}".replace(",", "\u202f") + "\u00a0W"


def _note(kind: str, text: str) -> str:
    icon = {"ok": "✓", "warn": "⚠", "bad": "✕", "info": "ℹ"}[kind]
    return f'<p class="note {kind}"><span aria-hidden="true">{icon}</span> <span>{escape(text)}</span></p>'


def _rows(rows: list[tuple[str, str]]) -> str:
    return "<dl>" + "".join(f"<div><dt>{escape(k)}</dt><dd>{escape(v)}</dd></div>" for k, v in rows) + "</dl>"


def _failure_note(f: Failure | None, now: datetime, tz: ZoneInfo) -> str:
    if f is None:
        return _note("ok", "Aucune erreur depuis 24 h")
    return _note("warn", f"Dernière erreur, {_when(f.ts, now, tz)} — {f.message}")


def _price(value: float) -> str:
    return f"{value:.2f}".replace(".", ",")


def _setting_value(setting: settings.Setting, value) -> str:
    if isinstance(setting, settings.PriceSetting):
        return f"{_price(value)} {setting.unit}"
    if isinstance(setting, settings.MonthsSetting):
        return ", ".join(_MONTHS[m - 1] for m in value) or "aucun"
    return f"{value} {setting.unit}"


def _config_card(panel: Panel, cfg: Config, read_only: list[tuple[str, str]]) -> str:
    rows = [(s.label, _setting_value(s, settings.current(cfg.text, s))) for s in panel.settings]
    return (f'<section><h2>Configuration</h2>{_rows(rows + read_only)}'
            f'<a class="button" href="{panel.path}/modifier">Modifier</a></section>')


def _layout(title: str, body: str, active: str = "", live: bool = False) -> str:
    nav = "".join(
        f'<a href="{p.path}"{" aria-current=page" if p.path == active else ""}>{escape(p.title)}</a>' for p in PANELS
    )
    return f"""<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="color-scheme" content="light dark">
<title>{escape(title)} — domotic</title>
<link rel="stylesheet" href="/style.css">
<script src="/app.js" defer></script>
</head>
<body>
<nav>{nav}</nav>
<p id="offline" class="note bad" hidden>Connexion perdue : valeurs non actualisées</p>
<main{" data-live" if live else ""}>
<h1>{escape(title)}</h1>
{body}
</main>
</body>
</html>
"""


# --- État commun ------------------------------------------------------------


def _controller_note(cfg: Config, snap: Snapshot, now: datetime) -> str:
    """Signale des valeurs figées ou une configuration pas encore appliquée."""
    if snap.tick is None:
        return _note("warn", "Le contrôleur n'a encore rien enregistré")
    age = now - snap.tick.ts
    if age > timedelta(seconds=3 * cfg.period_s):
        return _note("bad", f"Contrôleur muet depuis {_age(age)} : valeurs figées")
    if snap.tick.config_hash != cfg.hash:
        return _note("info", "Configuration enregistrée, appliquée au prochain cycle")
    return ""


def _clock_note(cfg: Config, snap: Snapshot, now: datetime) -> str:
    c, tz = snap.clock, cfg.heater.timezone
    if c is None:
        return _note("warn", "Serveur NTP : pas encore interrogé")
    if c.error is None:
        return _note("ok", f"Serveur NTP joignable, contrôlé à {_when(c.checked, now, tz)} (écart {_offset(c)})")
    since = f"dernière réponse : {_when(c.answered, now, tz)} (écart {_offset(c)})" if c.answered else "jamais de réponse"
    if c.ok:
        return _note("warn", f"Serveur NTP injoignable, {since}. Heure encore jugée sûre — {c.error}")
    return _note("bad", f"Heure non vérifiée, heures pleines supposées et chauffe automatique arrêtée. NTP : {since} — {c.error}")


def _offset(clock: Clock) -> str:
    return f"{clock.offset_s:.2f} s".replace(".", ",")


def _manual_note(order: Manual | str | None, now: datetime, tz: ZoneInfo) -> str:
    if order is None:
        return _note("info", "Mode automatique")
    if isinstance(order, str):
        return _note("bad", f"Chauffe arrêtée — {order}. Repasser en automatique pour l'effacer")
    end = f"jusqu'à {_when(order.until, now, tz)}" if order.until else "jusqu'à annulation"
    return _note("warn", f"{'Chauffe forcée' if order.on else 'Arrêt forcé'} {end} (effet en une minute au plus)")


def view(panel: Panel, cfg: Config, snap: Snapshot, now: datetime, order: Manual | str | None) -> str:
    body = _controller_note(cfg, snap, now)
    if panel in (HOME, HEATER):
        body += _heater_state(cfg, snap, now, order, link=panel is HOME)
    return _layout(panel.title, body + panel.render(cfg, snap, now), panel.path, live=True)


def _duration(d: timedelta) -> str:
    minutes = int(d.total_seconds() // 60)
    return f"{minutes // 60} h {minutes % 60:02d}"


def _heating_time(cfg: Config, snap: Snapshot, now: datetime) -> str:
    p, tz = cfg.heater, cfg.heater.timezone
    rows = [(f"Chauffe cumulée depuis {p.heating_day_start:%H:%M}",
             f"{_duration(snap.heated)} sur {_duration(snap.target.heating)}"),
            ("Temps de chauffe visé", snap.target.reason)]
    start = p.night_start(now, snap.heated, snap.target.heating)
    if start is None:
        rows.append(("Complément en heures creuses", "inutile, durée atteinte"))
    elif start > now + timedelta(seconds=2 * cfg.period_s):  # sinon en cours : la décision l'indique déjà
        rows.append(("Complément en heures creuses", f"à partir de {start.astimezone(tz):%H:%M}"))
    return _rows(rows)


def _heater_state(cfg: Config, snap: Snapshot, now: datetime, order: Manual | str | None, link: bool) -> str:
    t, tz = snap.tick, cfg.heater.timezone
    if t is None:
        return ""
    body = (
        f'<h2>Chauffe-eau</h2><p class="hero">{"Marche" if t.on_wanted else "Arrêt"}</p>'
        f'<p class="sub">{escape(t.reason)}</p>{_heating_time(cfg, snap, now)}{_manual_note(order, now, tz)}{_clock_note(cfg, snap, now)}'
        + (_note("info", "Simulation : le Shelly n'est pas commandé") if t.dry_run else "")
        + f'<p class="sub">Dernier cycle : {_when(t.ts, now, tz)}</p>'
    )
    return f'<a class="card" href="{HEATER.path}">{body}</a>' if link else f"<section>{body}</section>"


# --- Accueil ----------------------------------------------------------------


def _home(cfg: Config, snap: Snapshot, now: datetime) -> str:
    history = (f'<a class="card" href="{HISTORY_PATH}"><h2>Historique ›</h2>'
               '<p class="sub">Production, consommation et ballon par jour, semaine, mois ou année</p></a>')
    if snap.tick is None:
        return history
    today = now.astimezone(cfg.heater.timezone).date()
    return (
        f'<a class="card" href="{MONITORING.path}"><h2>Production</h2>{_production(cfg, snap, now)}{_meters_now(cfg, snap, now)}</a>'
        f'<a class="card" href="{TEMPO.path}"><h2>Tempo</h2>{_tempo_pair(snap, today)}</a>'
        + history + _backup_card(snap.backup, now, cfg.heater.timezone)
    )


def _backup_card(state: backup.Status | str | None, now: datetime, tz: ZoneInfo) -> str:
    if state is None:
        return ""
    return f"<section><h2>Sauvegarde</h2>{_backup_note(state, now, tz)}</section>"


def _backup_note(state: backup.Status | str, now: datetime, tz: ZoneInfo) -> str:
    if isinstance(state, str):
        return _note("warn", f"Sauvegarde : {state}")
    reason = f" — {state.error}" if state.error else ""
    if state.last_success is None:
        return _note("bad", f"Jamais réussie{reason}")
    age = now - state.last_success
    if age > state.alert_after:
        return _note("bad", f"Aucune sauvegarde depuis {_age(age)}{reason}")
    if state.error:
        return _note("warn", f"Dernier essai échoué, dernière réussie : {_when(state.last_success, now, tz)}{reason}")
    size = f"{(state.size_bytes or 0) / 1e6:.1f}".replace(".", ",")
    return _note("ok", f"Réussie, {_when(state.last_success, now, tz)} ({size} Mo)")


# --- Chauffe-eau ------------------------------------------------------------


@dataclass(frozen=True)
class Order:
    """Commande manuelle ; `on` vaut None pour le retour en automatique."""

    title: str
    button: str
    help: str
    on: bool | None

    def durations(self, cfg: Config) -> dict[str, str]:
        """Durées proposées : nombre d'heures (vide : jusqu'à annulation) et libellé."""
        if self.on:
            max_h = int(cfg.manual_max_on.total_seconds() // 3600)
            return {str(h): f"{h} h" for h in range(1, max_h + 1)}
        return {"4": "4 h", "12": "12 h", "24": "24 h", "72": "3 jours", "168": "7 jours", "": "Jusqu'à annulation"}


ORDERS = {
    "/chauffe-eau/marche": Order(
        "Forcer la chauffe", "Forcer la chauffe",
        "Chauffe sans attendre le soleil ni les heures creuses, même un jour rouge (heures pleines "
        "au prix fort) et même sans serveur NTP. Le thermostat du ballon coupe quand l'eau est chaude.", True),
    "/chauffe-eau/arret": Order(
        "Forcer l'arrêt", "Forcer l'arrêt",
        "Aucune chauffe, la nuit non plus : il n'y aura plus d'eau chaude une fois le ballon vidé.", False),
    "/chauffe-eau/auto": Order(
        "Revenir en automatique", "Revenir en automatique", "Annule la marche ou l'arrêt forcé.", None),
}


def _heater(cfg: Config, snap: Snapshot, now: datetime) -> str:
    p = cfg.heater
    buttons = "".join(f'<a class="button" href="{path}">{escape(o.button)}</a>' for path, o in ORDERS.items())
    margin = int(p.offpeak_margin.total_seconds() // 60)
    ranges = ", ".join(f"{r.start:%H:%M} – {r.end:%H:%M}" for r in p.offpeak) or "aucune"
    return (
        f"<section><h2>Commande manuelle</h2>{buttons}</section>"
        + _forecast(cfg, snap, now)
        + _config_card(HEATER, cfg, [])
        + "<section><h2>Autres réglages</h2>" + _rows([
            ("Heures creuses", ranges),
            ("Marge au début et à la fin", f"{margin} min"),
            ("Plage solaire", f"{p.window_start:%H:%M} – {p.window_end:%H:%M}"),
            ("Puissance du ballon, avant toute mesure", _watts(p.heater_power_w)),
            ("Écart pour démarrer", _watts(p.hysteresis_w)),
            ("Serveur NTP", cfg.ntp_server),
        ]) + '<p class="sub">Modifiables dans le fichier de configuration.</p></section>'
    )


def _minutes(value: float | None) -> str:
    return "—" if value is None else _duration(timedelta(minutes=round(value)))


def _optional_watts(value: float | None) -> str:
    if value is None:
        return "—"
    return _watts(value) if math.isfinite(value) else "jamais rentable"


def _finite(value: float | None) -> float | None:
    return value if value is not None and math.isfinite(value) else None


def _heater_power(cfg: Config, snap: Snapshot) -> float:
    """Puissance du ballon retenue par le contrôleur."""
    if snap.surplus:
        return snap.surplus[-1][1].heater_power_w
    return snap.metering.heater_power_w if snap.metering else cfg.heater.heater_power_w


def _forecast(cfg: Config, snap: Snapshot, now: datetime) -> str:
    """Prévisions de 6h ; le contrôleur utilise la puissance du ballon et le temps visé, pas le temps prévu."""
    m, p, tz = snap.metering, cfg.heater, cfg.heater.timezone
    if m is None:
        return ""
    title = "<h2>Prévisions d'après les compteurs</h2>"
    if m.error:
        return f"<section>{title}{_meters_note(snap, now, tz)}</section>"
    if not m.estimates:
        return f'<section>{title}<p class="sub">Première estimation demain à 6h.</p></section>'

    today = p.heating_day(now)[0].astimezone(tz).date()
    current = next((e for e in m.estimates if e.day == today), DayEstimate(today))
    late = "" if current.day in {e.day for e in m.estimates if e.heating_min is not None or e.blue_w is not None} \
        else _note("warn", "Pas de prévision aujourd'hui : mesures insuffisantes, ou estimation non lancée")
    at_least = "au moins " if current.at_least else ""

    def points(value: Callable[[DayEstimate], float | None]) -> list[tuple[float, float]]:
        return [((e.day - today).days, v) for e in m.estimates if (v := value(e)) is not None]

    def chart(label: str, series: list[Series], value: Callable[[float], str], min_top: float,
              reference: tuple[float, str] | None) -> str:
        first = min((x for s in series for x, _ in s.points), default=0)
        span = max(7, int(-first))
        ticks = [(x, f"{(d := today + timedelta(days=x)).day}/{d.month}") for x in (-span, -span // 2, 0)]
        return line_chart(label, series, (-span - 0.5, 0.5), ticks,
                          lambda x: _day(today + timedelta(days=round(x))), value, min_top, reference)

    def total_h(e: DayEstimate) -> float | None:
        return None if e.solar_min is None or e.night_min is None else (e.solar_min + e.night_min) / 60

    thresholds = chart(
        "Excédent minimal prévu pour chauffer au soleil, en watts",
        [Series("Jour bleu", "s1", points(lambda e: _finite(e.blue_w)), 1.5),
         Series("Jour blanc", "s2", points(lambda e: _finite(e.white_w)), 1.5)], _watts, 1000, None)
    target_h = p.heating_target / timedelta(hours=1)
    heating = chart(
        "Temps de chauffe par jour, en heures",
        [Series("Visé", "s1", points(lambda e: None if e.target_min is None else e.target_min / 60), 1.5),
         Series("Mesuré", "s2", points(total_h), 1.5, dots=True)],
        lambda h: _minutes(h * 60), 3, (target_h, f"Réglage de départ {_duration(p.heating_target)}"))

    def cut(e: DayEstimate) -> str:
        if e.full:
            return _when(e.thermostat, now, tz) if e.thermostat else "déjà chaud"
        return e.note or ("non atteinte" if total_h(e) is not None else "—")

    history = "".join(
        f"<tr><td>{_day(e.day)}</td><td>{_optional_watts(e.blue_w)}</td><td>{_optional_watts(e.white_w)}</td>"
        f"<td>{_minutes(e.target_min)}</td><td>{_minutes(e.heating_min)}</td><td>{_minutes(e.solar_min)}</td><td>{_minutes(e.night_min)}</td>"
        f"<td>{escape(cut(e))}</td><td>{_optional_watts(e.heater_power_w)}</td><td>{_optional_watts(e.house_load_w)}</td></tr>"
        for e in reversed(m.estimates)
    )
    return (
        f'<section>{title}<p class="sub">Calculées à 6h. Le contrôleur se sert de la puissance du ballon et du temps visé. Le temps prévu, moyenne des dernières mesures, est indicatif. '
        "Excédent minimal : production moins consommation de la maison à partir de laquelle chauffer "
        f"coûte moins cher qu'en heures creuses.</p>{late}"
        + _rows([
            ("Puissance du ballon, médiane des mesures",
             f"{_optional_watts(current.predicted_power_w)} (réglage {_watts(p.heater_power_w)})"),
            ("Excédent minimal, jour bleu", _optional_watts(p.required_surplus_w(Tempo.BLUE, _heater_power(cfg, snap)))),
            ("Excédent minimal, jour blanc", _optional_watts(p.required_surplus_w(Tempo.WHITE, _heater_power(cfg, snap)))),
            ("Temps de chauffe prévu",
             f"{at_least if current.heating_min is not None else ''}{_minutes(current.heating_min)}"
             f" (visé {_duration(snap.target.heating)})"),
        ])
        + (_note("info", "Certains jours, le Shelly s'est ouvert avant la coupure du thermostat : "
                         "le besoin réel peut être plus long") if current.at_least else "")
        + f"</section><section><h2>Démarrage solaire : excédent minimal (W)</h2>{thresholds}<p class='sub'>Selon la puissance du ballon prévue chaque jour, aux prix actuels.</p></section>"
        f"<section><h2>Temps de chauffe (h)</h2>{heating}"
        '<details id="estimates"><summary>Tableau par jour</summary><div class="scroll"><table><thead><tr><th>Jour</th>'
        "<th>Excédent min. bleu</th><th>Excédent min. blanc</th><th>Chauffe visée</th><th>Chauffe prévue</th><th>Soleil mesuré</th>"
        "<th>Nuit mesurée</th><th>Coupure du thermostat</th><th>Ballon</th><th>Maison la nuit</th></tr></thead>"
        f"<tbody>{history}</tbody></table></div></details></section>"
    )


def order_form(order: Order, cfg: Config, error: str | None = None) -> str:
    duration = ""
    if order.on is not None:
        options = "".join(f'<option value="{h}">{escape(label)}</option>' for h, label in order.durations(cfg).items())
        duration = f'<label class="field"><b>Durée</b><select name="hours">{options}</select></label>'
    return _layout(order.title, f"""{_note("bad", error) if error else ""}
<form method="post">
<section><p class="sub">{escape(order.help)}</p></section>
<section>{duration}{_PIN_FIELD}
<button class="button primary">{escape(order.button)}</button>
<a class="button" href="{HEATER.path}">Annuler</a></section>
</form>""", HEATER.path)


# --- Tarifs -----------------------------------------------------------------


def _prices(cfg: Config, snap: Snapshot, now: datetime) -> str:
    p = cfg.heater
    power = _heater_power(cfg, snap)
    rows = "".join(
        f'<tr><td><i class="swatch {_TEMPO_CLASS[color.value]}"></i>{color.value.capitalize()}</td>'
        f"<td>{_price(p.prices[color].offpeak)}</td><td>{_price(p.prices[color].peak)}</td>"
        f"<td>{'pas de chauffe' if color is Tempo.RED else _optional_watts(p.required_surplus_w(color, power))}</td></tr>"
        for color in (Tempo.BLUE, Tempo.WHITE, Tempo.RED)
    )
    return (
        "<section><h2>Prix d'achat (cts € TTC/kWh)</h2><table><thead><tr><th>Jour</th><th>Heures creuses</th>"
        f"<th>Heures pleines</th><th>Excédent minimal</th></tr></thead><tbody>{rows}</tbody></table>"
        + _rows([("Rachat du surplus", f"{_price(p.resale)} cts €/kWh")])
        + '<p class="sub">Excédent : production moins consommation de la maison. Au-dessus du minimum, chauffer en '
        "journée coûte moins cher que de vendre ce surplus et d'attendre les heures creuses, pour un ballon de "
        f"{_watts(power)}. La chauffe démarre {_watts(p.hysteresis_w)} plus haut.</p>"
        f'<a class="button" href="{PRICES.path}/modifier">Modifier les prix</a></section>'
    )


# --- Suivi : production et consommation -------------------------------------


def _production(cfg: Config, snap: Snapshot, now: datetime) -> str:
    t, tz = snap.tick, cfg.heater.timezone
    if t is None or t.pv_w is None or t.pv_report is None:
        return '<p class="hero">—</p><p class="sub">Production indisponible</p>'
    age = now - t.pv_report
    stale = age > cfg.heater.max_report_age
    when = f"Remontée : {_when(t.pv_report, now, tz)}, il y a {_age(age)}"
    if stale:
        # Normal la nuit : les micro-onduleurs ne remontent plus rien.
        return f'<p class="hero muted">{_watts(t.pv_w)}</p><p class="sub">Valeur périmée (normal la nuit). {when}</p>'
    return f'<p class="hero">{_watts(t.pv_w)}</p><p class="sub">{when}</p>'


def _token_note(snap: Snapshot, now: datetime, tz: ZoneInfo) -> str:
    if not snap.token_read:
        return _note("warn", "Jeton jamais lu par le contrôleur")
    if snap.token_expires is None:
        return _note("warn", "Date d'expiration illisible dans le jeton")
    left = snap.token_expires - now
    d = snap.token_expires.astimezone(tz)
    text = f"{d.day} {_MONTHS[d.month - 1]} {d.year}"
    if left <= timedelta(0):
        return _note("bad", f"Expiré depuis le {text} : le renouveler")
    if left < timedelta(days=30):
        return _note("warn", f"Expire le {text}, dans {left.days} j : le renouveler")
    return _note("ok", f"Valable jusqu'au {text} (encore {left.days} j)")


def _meters_note(snap: Snapshot, now: datetime, tz: ZoneInfo) -> str:
    m = snap.metering
    if m is None:
        return _note("info", "Compteurs Zélec non installés, ou configuration illisible")
    if m.error:
        return _note("bad", f"Relevés des compteurs illisibles : {m.error}")
    if m.consumption.last is None:
        return _note("warn", "Aucun relevé des compteurs aujourd'hui")
    if now - m.consumption.last > timedelta(minutes=5):
        return _note("warn", f"Compteurs muets depuis {_age(now - m.consumption.last)}")
    return ""


def _meters_now(cfg: Config, snap: Snapshot, now: datetime) -> str:
    """Puissances mesurées, moyennées sur la dernière tranche de 5 min."""
    m = snap.metering
    if m is None:
        return ""
    fresh = m.consumption.last is not None and now - m.consumption.last <= timedelta(minutes=5)
    rows = [(f"{name} mesurée", _watts(meter.watts[-1][1]) if fresh and meter.watts else "—")
            for name, meter in (("Production", m.production), ("Consommation", m.consumption))]
    return _rows(rows) + _meters_note(snap, now, cfg.heater.timezone)


def _required_surplus(cfg: Config, snap: Snapshot, now: datetime) -> float | None:
    """Excédent minimal du jour ; None si Tempo interdit la chauffe solaire."""
    color = Tempo(snap.tick.tempo) if snap.tick else Tempo.UNKNOWN
    if cfg.heater.is_red(color, now.astimezone(cfg.heater.timezone)):
        return None
    return cfg.heater.required_surplus_w(color, _heater_power(cfg, snap))


def _meters_card(cfg: Config, snap: Snapshot, now: datetime) -> str:
    m = snap.metering
    if m is None:
        return f"<section><h2>Compteurs Zélec</h2>{_meters_note(snap, now, cfg.heater.timezone)}</section>"
    required = _required_surplus(cfg, snap, now)
    start = None if required is None else required + cfg.heater.hysteresis_w
    last = snap.surplus[-1][1] if snap.surplus and now - snap.surplus[-1][0] <= timedelta(minutes=5) else None
    surplus = _rows([
        ("Maison sans le ballon", _watts(last.house_w) if last else "—"),
        ("Excédent (production − maison)", _watts(last.watts) if last else "—"),
        ("Excédent minimal pour chauffer", "pas de chauffe (Tempo)" if required is None else _optional_watts(required)),
        ("Excédent pour démarrer", "—" if start is None else _optional_watts(start)),
    ])
    if last is None:
        surplus += _note("warn", "Excédent inconnu du contrôleur : pas de chauffe solaire")
    elif required is not None:
        surplus += _note("ok", "Excédent suffisant : chauffer coûte moins cher qu'en heures creuses") \
            if last.watts >= required else _note("info", "Excédent insuffisant pour chauffer")
    if not m.power_measured:
        surplus += _note("info", f"Ballon pas encore mesuré : calcul avec le réglage, {_watts(m.heater_power_w)}")
    energy = _rows([("Produit aujourd'hui", _kwh(m.production.kwh)), ("Consommé aujourd'hui", _kwh(m.consumption.kwh))])
    return f"<section><h2>Compteurs Zélec</h2>{_meters_now(cfg, snap, now)}{surplus}{energy}</section>"


def _kwh(value: float) -> str:
    return f"{value:.1f}\u00a0kWh".replace(".", ",")


def _day_chart(cfg: Config, snap: Snapshot, now: datetime) -> str:
    """Productions et consommation du jour, avec la production à partir de laquelle chauffer est rentable."""
    tz = cfg.heater.timezone
    start = day_start(now, tz)

    def hours(points: list[tuple[datetime, float]]) -> list[tuple[float, float]]:
        return [((ts - start).total_seconds() / 3600, w) for ts, w in points]

    m, bin_h = snap.metering, BIN / timedelta(hours=1)
    # Remontées Enphase toutes les 15 min environ : on coupe quand il en manque au moins une.
    series = [Series("Production Enlighten", "s1", hours(snap.pv_today), 0.5)]
    if m is not None:
        series += [Series("Production mesurée", "s3", hours(m.production.watts), 2.5 * bin_h),
                   Series("Consommation mesurée", "s2", hours(m.consumption.watts), 2.5 * bin_h)]
    required = _required_surplus(cfg, snap, now)
    limits, reference = [], None
    if required is not None:
        # Suit la maison : la production doit la couvrir, plus l'excédent minimal.
        limits = [(ts, s.house_w + needed) for ts, s, needed in snap.surplus if math.isfinite(needed)]
        if limits and now - limits[-1][0] <= timedelta(minutes=5):
            reference = (limits[-1][1], f"Seuil actuel {_watts(limits[-1][1])}")
    chart = line_chart(
        "Production et consommation du jour en watts", series, (0, 24), [(h, f"{h} h") for h in range(0, 25, 6)],
        lambda h: f"{(start + timedelta(hours=h)).astimezone(tz):%H:%M}", _watts, 3000, reference)
    if required is not None and math.isfinite(required):
        chart += ('<p class="sub">Seuil actuel (pointillés) : consommation de la maison sans le ballon, moyennée sur 15 min, '
                  f"plus l'excédent minimal de {_watts(required)}. La chauffe démarre "
                  f"{_watts(cfg.heater.hysteresis_w)} au-dessus et s'arrête en dessous. Il varie avec la maison : valeurs passées dans le tableau.</p>")
    if limits:
        series.append(Series("Seuil de chauffe", "limit", hours(limits), 2.5 * bin_h))  # tableau seulement
    by_hour: dict[int, dict[str, list[float]]] = {}
    for s in series:
        for h, w in s.points:
            by_hour.setdefault(int(h), {}).setdefault(s.name, []).append(w)
    if not by_hour:
        return chart
    head = "".join(f"<th>{escape(s.name)}</th>" for s in series)
    body = "".join(
        f"<tr><td>{(start + timedelta(hours=h)).astimezone(tz):%H} h</td>" + "".join(
            f"<td>{_watts(sum(ws) / len(ws)) if (ws := by_hour[h].get(s.name)) else '—'}</td>" for s in series) + "</tr>"
        for h in sorted(by_hour)
    )
    return (chart + '<details id="hours"><summary>Moyenne par heure</summary><div class="scroll">'
            f"<table><thead><tr><th>Heure</th>{head}</tr></thead><tbody>{body}</tbody></table></div></details>")


def _monitoring(cfg: Config, snap: Snapshot, now: datetime) -> str:
    tz = cfg.heater.timezone
    inverters = "".join(
        f"<tr><td>{escape(i.serial)}</td><td>{_watts(i.watts)}</td><td>{_watts(i.max_watts)}</td>"
        f"<td>{_when(i.report, now, tz)}</td></tr>"
        for i in snap.inverters
    )
    return (
        f"<section><h2>Production Enlighten</h2>{_production(cfg, snap, now)}{_failure_note(snap.enphase_failure, now, tz)}</section>"
        f"{_meters_card(cfg, snap, now)}"
        f"<section><h2>Aujourd'hui (W)</h2>{_day_chart(cfg, snap, now)}</section>"
        f"<section><h2>Jeton d'accès</h2>{_token_note(snap, now, tz)}</section>"
        '<section><h2>Micro-onduleurs</h2><div class="scroll"><table><thead><tr><th>N° de série</th><th>Puissance</th>'
        f"<th>Max. observé</th><th>Remontée</th></tr></thead><tbody>{inverters}</tbody></table></div></section>"
        + _config_card(MONITORING, cfg, [("Passerelle", cfg.enphase_host)])
    )


# --- Tempo ------------------------------------------------------------------


def _tempo_tile(label: str, row: TempoRow | None, missing: str) -> str:
    if row is None:
        return f'<div class="tempo t-none"><span>{label}</span><strong>{missing}</strong></div>'
    return (f'<div class="tempo {_TEMPO_CLASS.get(row.color, "t-none")}"><span>{label}</span>'
            f"<strong>{escape(row.color.capitalize())}</strong></div>")


def _tempo_pair(snap: Snapshot, today) -> str:
    days = {r.day: r for r in snap.tempo}
    return ('<div class="pair">' + _tempo_tile("Aujourd'hui", days.get(today), "Inconnue")
            + _tempo_tile("Demain", days.get(today + timedelta(days=1)), "Pas encore publiée") + "</div>")


def _season(cfg: Config, snap: Snapshot, today) -> str:
    count = cfg.tempo_season
    white, red, missing = count.used({r.day: r.color for r in snap.tempo}, today)
    tiles = "".join(
        f'<div class="tempo {css}"><span>{label} passés</span><strong>{used} / {total}</strong>'
        f"<span>reste {max(0, total - used)}</span></div>"
        for label, css, used, total in (("Blancs", "t-white", white, count.white_total),
                                        ("Rouges", "t-red", red, count.red_total))
    )
    start = season_start(today)
    note = _note("warn", f"{missing} jour(s) sans couleur enregistrée : décompte peut-être trop bas") if missing else ""
    return (f'<section><h2>Saison {start.year}-{start.year + 1}</h2><div class="pair">{tiles}</div>{note}'
            '<p class="sub">Aujourd\'hui compris. Remise à zéro le 1er septembre.</p></section>')


def _tempo(cfg: Config, snap: Snapshot, now: datetime) -> str:
    tz = cfg.heater.timezone
    today = now.astimezone(tz).date()
    days = {r.day: r for r in snap.tempo}
    rows = []
    if current := days.get(today):
        rows += [("Saison", current.period), ("Lue (aujourd'hui)", _when(current.read, now, tz))]
    if tomorrow := days.get(today + timedelta(days=1)):
        rows.append(("Lue (demain)", _when(tomorrow.read, now, tz)))
    history = "".join(
        f'<tr><td>{_day(r.day)}</td><td><i class="swatch {_TEMPO_CLASS.get(r.color, "t-none")}"></i>'
        f"{escape(r.color)}</td></tr>"
        for r in snap.tempo if today - timedelta(days=31) <= r.day < today
    )
    return (
        f"<section><h2>Couleurs</h2>{_tempo_pair(snap, today)}{_rows(rows)}"
        f"{_failure_note(snap.tempo_failure, now, tz)}</section>"
        + _season(cfg, snap, today)
        + _config_card(TEMPO, cfg, [
            ("Source", cfg.tempo_url.split("/")[2]),
            ("Couleur de demain", f"demandée dès {cfg.tempo_tomorrow_from:%H:%M}"),
        ])
        + "<section><h2>Jours précédents</h2>"
        + (f"<table><tbody>{history}</tbody></table>" if history else '<p class="sub">Aucun jour enregistré.</p>')
        + "</section>"
    )


# --- Modification -----------------------------------------------------------

_PIN_FIELD = """<label class="field"><b>Code à 6 chiffres</b>
<input type="password" name="pin" inputmode="numeric" pattern="[0-9]{6}" maxlength="6"
 autocomplete="current-password" required></label>"""


def _input(setting: settings.Setting, value) -> str:
    key, label, hint = escape(setting.key), escape(setting.label), escape(setting.help)
    if isinstance(setting, settings.MonthsSetting):
        boxes = "".join(
            f'<label><input type="checkbox" name="{key}" value="{m}"{" checked" if m in value else ""}>'
            f"<span>{_MONTHS[m - 1]}</span></label>"
            for m in range(1, 13)
        )
        return f'<fieldset><legend>{label}</legend><p class="sub">{hint}</p><div class="months">{boxes}</div></fieldset>'
    number = 'inputmode="decimal" step="0.01"' if isinstance(setting, settings.PriceSetting) else 'inputmode="numeric"'
    return (f'<label class="field"><b>{label} ({escape(setting.unit)})</b><span class="sub">{hint}</span>'
            f'<input type="number" {number} name="{key}" value="{value}"'
            f' min="{setting.low}" max="{setting.high}" required></label>')


def edit(panel: Panel, values: dict, config_hash: str, error: str | None = None) -> str:
    fields = "".join(_input(s, values[s]) for s in panel.settings)
    return _layout(f"Modifier — {panel.title}", f"""{_note("bad", error) if error else ""}
<form method="post" action="{panel.path}/modifier">
<section>{fields}</section>
<section>{_PIN_FIELD}
<input type="hidden" name="hash" value="{escape(config_hash)}">
<button class="button primary">Enregistrer</button>
<a class="button" href="{panel.path}">Annuler</a></section>
</form>""", panel.path)


def not_found() -> str:
    return _layout("Page introuvable", "")


def failure(exc: Exception) -> str:
    return _layout("Lecture impossible", _note("bad", f"Journal ou configuration illisible : {exc}"))


HOME = Panel("/", "Accueil", _home)
MONITORING = Panel("/suivi", "Suivi", _monitoring, settings.ENLIGHTEN)
TEMPO = Panel("/tempo", "Tempo", _tempo, settings.TEMPO)
HEATER = Panel("/chauffe-eau", "Chauffe-eau", _heater, settings.HEATER)
PRICES = Panel("/tarifs", "Tarifs", _prices, settings.PRICES)
PANELS = (HOME, HEATER, MONITORING, TEMPO, PRICES)
