"""Pages HTML. Un sous-système = un `Panel` : son rendu et ses paramètres modifiables."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from html import escape
from zoneinfo import ZoneInfo

from domotic.config import Config
from domotic.manual import Manual
from domotic.tempo import season_start
from domotic.water_heater import Tempo
from domotic.web import settings
from domotic.web.readings import Clock, Failure, Snapshot, TempoRow, day_start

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
             f"{_duration(snap.heated)} sur {_duration(p.heating_target)}")]
    start = p.night_start(now, snap.heated)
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
    if snap.tick is None:
        return ""
    today = now.astimezone(cfg.heater.timezone).date()
    return (
        f'<a class="card" href="{ENLIGHTEN.path}"><h2>Enlighten</h2>{_production(cfg, snap, now)}</a>'
        f'<a class="card" href="{TEMPO.path}"><h2>Tempo</h2>{_tempo_pair(snap, today)}</a>'
    )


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
        + _config_card(HEATER, cfg, [])
        + "<section><h2>Autres réglages</h2>" + _rows([
            ("Heures creuses", ranges),
            ("Marge au début et à la fin", f"{margin} min"),
            ("Plage solaire", f"{p.window_start:%H:%M} – {p.window_end:%H:%M}"),
            ("Puissance du ballon", _watts(p.heater_power_w)),
            ("Consommation supposée de la maison", _watts(p.house_load_w)),
            ("Serveur NTP", cfg.ntp_server),
        ]) + '<p class="sub">Modifiables dans le fichier de configuration.</p></section>'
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
    rows = "".join(
        f'<tr><td><i class="swatch {_TEMPO_CLASS[color.value]}"></i>{color.value.capitalize()}</td>'
        f"<td>{_price(p.prices[color].offpeak)}</td><td>{_price(p.prices[color].peak)}</td>"
        f"<td>{'pas de chauffe' if color is Tempo.RED else _watts(p.off_threshold_w(color))}</td></tr>"
        for color in (Tempo.BLUE, Tempo.WHITE, Tempo.RED)
    )
    return (
        "<section><h2>Prix d'achat (cts € TTC/kWh)</h2><table><thead><tr><th>Jour</th><th>Heures creuses</th>"
        f"<th>Heures pleines</th><th>Production rentable</th></tr></thead><tbody>{rows}</tbody></table>"
        '<p class="sub">Au-dessus de la production rentable, chauffer en journée coûte moins cher que d\'attendre '
        f"les heures creuses, pour un ballon de {_watts(p.heater_power_w)} et une maison qui consomme "
        f"{_watts(p.house_load_w)}. La chauffe démarre {_watts(p.hysteresis_w)} plus haut.</p>"
        f'<a class="button" href="{PRICES.path}/modifier">Modifier les prix</a></section>'
    )


# --- Enlighten --------------------------------------------------------------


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


_W, _H, _LEFT, _RIGHT, _TOP, _BOTTOM = 360, 190, 40, 8, 14, 22
_HOUR_MIN, _HOUR_MAX = 5, 22  # du lever au coucher du soleil en juin, en heure légale


def _chart(cfg: Config, snap: Snapshot, now: datetime) -> str:
    tz = cfg.heater.timezone
    start = day_start(now, tz)
    points = []
    for ts, w in snap.pv_today:
        hour = (ts - start).total_seconds() / 3600
        if _HOUR_MIN <= hour <= _HOUR_MAX:
            points.append((hour, w, f"{ts.astimezone(tz):%H:%M}"))
    if not points:
        return '<p class="sub">Pas encore de mesure aujourd\'hui.</p>'

    color = Tempo(snap.tick.tempo) if snap.tick else Tempo.UNKNOWN
    threshold = None if cfg.heater.is_red(color, now.astimezone(tz)) else cfg.heater.on_threshold_w(color)
    top = max(3000, threshold or 0, *(w for _, w, _ in points))
    top = -(-top // 1000) * 1000

    def x(h: float) -> float:
        return _LEFT + (h - _HOUR_MIN) / (_HOUR_MAX - _HOUR_MIN) * (_W - _LEFT - _RIGHT)

    def y(w: float) -> float:
        return _H - _BOTTOM - w / top * (_H - _TOP - _BOTTOM)

    grid = "".join(
        f'<line class="grid" x1="{_LEFT}" x2="{_W - _RIGHT}" y1="{y(v):.1f}" y2="{y(v):.1f}"/>'
        f'<text x="{_LEFT - 6}" y="{y(v) + 4:.1f}" text-anchor="end">{v}</text>'
        for v in range(0, int(top) + 1, 1000)
    ) + "".join(
        f'<text x="{x(h):.1f}" y="{_H - 5}" text-anchor="middle">{h} h</text>' for h in (6, 9, 12, 15, 18, 21)
    )
    # Un trou de mesure reste un trou : pas de trait qui invente une production.
    # Remontées espacées d'environ 15 min : on coupe quand il en manque au moins une.
    max_gap_h = 0.5
    runs: list[list[tuple[float, float]]] = []
    previous = None
    for h, w, _ in points:
        if previous is None or h - previous > max_gap_h:
            runs.append([])
        runs[-1].append((x(h), y(w)))
        previous = h
    line = "".join("M" + "L".join(f"{a:.1f} {b:.1f}" for a, b in run) for run in runs)
    area = "".join(
        f"M{run[0][0]:.1f} {y(0):.1f}L" + "L".join(f"{a:.1f} {b:.1f}" for a, b in run) + f"L{run[-1][0]:.1f} {y(0):.1f}Z"
        for run in runs
    )
    end_x, end_y = runs[-1][-1]
    threshold_mark = "" if threshold is None else (  # jour rouge : aucune production ne lance la chauffe
        f'<line class="threshold" x1="{_LEFT}" x2="{_W - _RIGHT}" y1="{y(threshold):.1f}" y2="{y(threshold):.1f}"/>'
        f'<text x="{_LEFT + 4}" y="{y(threshold) - 5:.1f}">Seuil de chauffe {_watts(threshold)}</text>'
    )
    data = json.dumps([[round(x(h), 1), round(y(w), 1), label, _watts(w)] for h, w, label in points])
    data = data.replace("<", "\\u003c")

    hours: dict[int, list[float]] = {}
    for h, w, _ in points:
        hours.setdefault(int(h), []).append(w)
    table = "".join(
        f"<tr><td>{h} h – {h + 1} h</td><td>{_watts(sum(ws) / len(ws))}</td><td>{_watts(max(ws))}</td></tr>"
        for h, ws in hours.items()
    )
    return f"""<div class="chart">
<svg viewBox="0 0 {_W} {_H}" role="img" aria-label="Production du jour en watts, détail dans le tableau">
{grid}
<path class="area" d="{area}"/>
{threshold_mark}
<path class="line" d="{line}"/>
<circle class="dot" cx="{end_x:.1f}" cy="{end_y:.1f}" r="4"/>
<line class="cross" y1="{_TOP}" y2="{_H - _BOTTOM}" visibility="hidden"/>
</svg>
<p class="tip" aria-live="polite">Toucher la courbe pour lire une valeur</p>
<script type="application/json">{data}</script>
</div>
<details id="hours"><summary>Tableau par heure</summary>
<table><thead><tr><th>Heure</th><th>Moyenne</th><th>Maximum</th></tr></thead><tbody>{table}</tbody></table></details>"""


def _enlighten(cfg: Config, snap: Snapshot, now: datetime) -> str:
    tz = cfg.heater.timezone
    inverters = "".join(
        f"<tr><td>{escape(i.serial)}</td><td>{_watts(i.watts)}</td><td>{_watts(i.max_watts)}</td>"
        f"<td>{_when(i.report, now, tz)}</td></tr>"
        for i in snap.inverters
    )
    return (
        f"<section><h2>Production</h2>{_production(cfg, snap, now)}{_failure_note(snap.enphase_failure, now, tz)}</section>"
        f"<section><h2>Aujourd'hui (W)</h2>{_chart(cfg, snap, now)}</section>"
        f"<section><h2>Jeton d'accès</h2>{_token_note(snap, now, tz)}</section>"
        '<section><h2>Micro-onduleurs</h2><div class="scroll"><table><thead><tr><th>N° de série</th><th>Puissance</th>'
        f"<th>Max. observé</th><th>Remontée</th></tr></thead><tbody>{inverters}</tbody></table></div></section>"
        + _config_card(ENLIGHTEN, cfg, [("Passerelle", cfg.enphase_host)])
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
        + _config_card(TEMPO, cfg, [("Source", cfg.tempo_url.split("/")[2])])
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
ENLIGHTEN = Panel("/enlighten", "Enlighten", _enlighten, settings.ENLIGHTEN)
TEMPO = Panel("/tempo", "Tempo", _tempo, settings.TEMPO)
HEATER = Panel("/chauffe-eau", "Chauffe-eau", _heater, settings.HEATER)
PRICES = Panel("/tarifs", "Tarifs", _prices, settings.PRICES)
PANELS = (HOME, HEATER, ENLIGHTEN, TEMPO, PRICES)
