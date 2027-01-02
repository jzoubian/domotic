"""Page Historique : énergie et chauffe-eau par jour, semaine, mois ou année."""

from __future__ import annotations

import sqlite3
import statistics
from collections.abc import Callable, Iterable
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from html import escape
from urllib.parse import parse_qs

from domotic import energy
from domotic.config import Config
from domotic.energy import DayEnergy
from domotic.estimate import EstimateConfig, read_only
from domotic.web import pages
from domotic.web.chart import Series, line_chart

_FEWEST = 5  # périodes affichées au moins, même sans mesure
_COMPLETE = 0.95  # part du temps couverte en dessous de laquelle un total est signalé incomplet


@dataclass(frozen=True)
class History:
    """Une valeur par jour, du plus ancien au plus récent."""

    energy: list[DayEnergy]
    power_w: dict[date, float]  # puissance du ballon mesurée
    heating_min: dict[date, float]  # temps de chauffe prévu

    @property
    def first(self) -> date | None:
        return min((*(e.day for e in self.energy), *self.power_w, *self.heating_min), default=None)


@dataclass(frozen=True)
class Scale:
    key: str  # dans l'adresse
    title: str
    count: int  # périodes par page
    start: Callable[[date], date]  # début de la période contenant ce jour
    shift: Callable[[date, int], date]  # n périodes plus loin
    label: Callable[[date], str]
    tick: Callable[[date], str]
    each: str


def _shift_months(d: date, n: int) -> date:
    months = d.year * 12 + d.month - 1 + n
    return date(months // 12, months % 12 + 1, 1)


SCALES = (
    Scale("jours", "Jours", 31, lambda d: d, lambda d, n: d + timedelta(days=n),
          lambda d: f"{pages._day(d)} {d.year}", lambda d: f"{d.day}/{d.month}", "par jour"),
    Scale("semaines", "Semaines", 26, lambda d: d - timedelta(days=d.weekday()), lambda d, n: d + timedelta(weeks=n),
          lambda d: f"semaine du {d.day} {pages._MONTHS[d.month - 1]} {d.year}", lambda d: f"{d.day}/{d.month}",
          "par semaine"),
    Scale("mois", "Mois", 24, lambda d: d.replace(day=1), _shift_months,
          lambda d: f"{pages._MONTHS[d.month - 1]} {d.year}", lambda d: f"{d:%m/%y}", "par mois"),
    Scale("annees", "Années", 10, lambda d: date(d.year, 1, 1), lambda d, n: date(d.year + n, 1, 1),
          lambda d: str(d.year), lambda d: str(d.year), "par année"),
)


@dataclass(frozen=True)
class Period:
    """Une période du graphique ; None : aucune mesure."""

    label: str
    tick: str
    covered: float  # part du temps écoulé couverte par les relevés des compteurs
    enlighten_kwh: float | None
    production_kwh: float | None
    consumption_kwh: float | None
    power_w: float | None
    heating_min: float | None


def parse_query(query: str) -> tuple[Scale, int] | None:
    """Échelle et nombre de pages en arrière ; None si l'adresse n'existe pas."""
    form = parse_qs(query)
    key, page = form.get("echelle", ["jours"])[0], form.get("page", ["0"])[0]
    scale = next((s for s in SCALES if s.key == key), None)
    if scale is None or not (page.isascii() and page.isdigit() and len(page) <= 3):
        return None
    return scale, int(page)


def read(cfg: Config, meters: EstimateConfig, now: datetime) -> History:
    """Bilans enregistrés à 6h, complétés par les jours qui suivent, calculés ici."""
    tz = cfg.heater.timezone
    days: list[DayEnergy] = []
    power: dict[date, float] = {}
    heating: dict[date, float] = {}
    if meters.store.exists():
        with closing(read_only(meters.store)) as db:
            days = energy.stored(db)
            power, heating = (
                {date.fromisoformat(day): value for day, value in db.execute(query)} for query in (
                    "SELECT day, heater_power_w FROM heating_day WHERE heater_power_w IS NOT NULL",
                    "SELECT day, heating_min FROM prediction WHERE heating_min IS NOT NULL"))
    since = days[-1].day + timedelta(days=1) if days else None
    with closing(read_only(meters.zelec_store)) as samples, closing(read_only(cfg.journal_path)) as journal:
        days += energy.measure_since(samples, journal, since, now.astimezone(tz).date() + timedelta(days=1), tz)
    return History(days, power, heating)


def _reduce(how: Callable[[list[float]], float], values: Iterable[float | None]) -> float | None:
    known = [v for v in values if v is not None]
    return how(known) if known else None


def periods(h: History, scale: Scale, page: int, now: datetime, tz) -> tuple[list[Period], bool]:
    """Périodes d'une page, et s'il en existe de plus anciennes."""
    today = now.astimezone(tz).date()
    last = scale.shift(scale.start(today), -page * scale.count)
    starts = [scale.shift(last, i) for i in range(1 - scale.count, 1)]
    oldest = scale.start(h.first or today)
    older = starts[0] > oldest
    while len(starts) > _FEWEST and starts[0] < oldest:
        starts.pop(0)

    found = []
    for start in starts:
        end = scale.shift(start, 1)
        days = [e for e in h.energy if start <= e.day < end]
        elapsed = (min(energy.midnight(end, tz), now) - energy.midnight(start, tz)).total_seconds()
        found.append(Period(
            label=scale.label(start) + (" (en cours)" if start <= today < end else ""),
            tick=scale.tick(start),
            covered=min(1, sum(e.covered_s for e in days) / elapsed) if elapsed > 0 else 0,
            enlighten_kwh=_reduce(sum, (e.enlighten_kwh for e in days)),
            production_kwh=_reduce(sum, (e.production_kwh for e in days)),
            consumption_kwh=_reduce(sum, (e.consumption_kwh for e in days)),
            # Médiane, comme la puissance retenue par le contrôleur : une mesure fausse n'y pèse pas.
            power_w=_reduce(statistics.median, (v for d, v in h.power_w.items() if start <= d < end)),
            heating_min=_reduce(statistics.mean, (v for d, v in h.heating_min.items() if start <= d < end)),
        ))
    return found, older


# --- Rendu ------------------------------------------------------------------


def _kwh(value: float | None) -> str:
    if value is None:
        return "—"
    text = f"{value:,.1f}" if value < 100 else f"{value:,.0f}"
    return text.replace(",", "\u202f").replace(".", ",") + "\u00a0kWh"


def _share(covered: float) -> str:
    return f"{100 * covered:.0f}\u00a0%"


def _chart(label: str, shown: list[Period], series: list[tuple[str, str, Callable[[Period], float | None]]],
           value: Callable[[float], str], min_top: float, dots: bool = False, note_gaps: bool = False) -> str:
    n = len(shown)
    every = -(-n // 5)
    ticks = [(i, shown[i].tick) for i in range(n - 1, -1, -every)]

    def name(x: float) -> str:
        p = shown[round(x)]
        gap = f" (compteurs\u00a0: {_share(p.covered)} du temps)" if note_gaps and p.covered < _COMPLETE else ""
        return p.label + gap

    lines = [Series(title, css, [(i, v) for i, p in enumerate(shown) if (v := get(p)) is not None], 1, dots, exact=True)
             for title, css, get in series]
    return line_chart(label, lines, (-0.5, n - 0.5), ticks, name, value, min_top)


def _tabs(current: Scale) -> str:
    return '<div class="tabs" role="navigation" aria-label="Échelle de temps">' + "".join(
        f'<a href="{pages.HISTORY_PATH}?echelle={s.key}"{" aria-current=page" if s is current else ""}>{s.title}</a>'
        for s in SCALES) + "</div>"


def _pager(scale: Scale, page: int, older: bool, shown: list[Period]) -> str:
    def link(target: int, text: str, enabled: bool) -> str:
        return f'<a href="{pages.HISTORY_PATH}?echelle={scale.key}&amp;page={target}">{text}</a>' if enabled else "<span></span>"

    return (f'<div class="pager">{link(page + 1, "‹ Avant", older)}'
            f"<p>{escape(shown[0].label)} – {escape(shown[-1].label)}</p>{link(page - 1, 'Après ›', page > 0)}</div>")


def view(cfg: Config, meters: EstimateConfig | None, scale: Scale, page: int, now: datetime) -> str:
    def layout(body: str) -> str:
        return pages._layout("Historique", _tabs(scale) + body, live=True)

    if meters is None:
        return layout(pages._note("info", "Compteurs Zélec non installés, ou configuration illisible"))
    try:
        history = read(cfg, meters, now)
    except sqlite3.Error as exc:  # le reste de l'interface n'en dépend pas
        return layout(pages._note("bad", f"Mesures illisibles : {exc}"))

    shown, older = periods(history, scale, page, now, cfg.heater.timezone)
    energy_chart = _chart(
        f"Énergie produite et consommée {scale.each}, en kilowattheures", shown,
        [("Production Enlighten", "s1", lambda p: p.enlighten_kwh),
         ("Production mesurée", "s3", lambda p: p.production_kwh),
         ("Consommation mesurée", "s2", lambda p: p.consumption_kwh)], _kwh, 5, note_gaps=True)
    power_chart = _chart(f"Puissance du ballon mesurée {scale.each}, en watts", shown,
                         [("Ballon", "s4", lambda p: p.power_w)], pages._watts, 3000, dots=True)
    heating_chart = _chart(f"Temps de chauffe prévu {scale.each}, en heures", shown,
                           [("Prévu", "s4", lambda p: p.heating_min and p.heating_min / 60)],
                           lambda h: pages._minutes(h * 60), 3)
    daily = scale is SCALES[0]
    rows = "".join(
        f"<tr><td>{escape(p.label)}</td><td>{_kwh(p.enlighten_kwh)}</td><td>{_kwh(p.production_kwh)}</td>"
        f"<td>{_kwh(p.consumption_kwh)}</td><td>{_share(p.covered)}</td>"
        f"<td>{pages._optional_watts(p.power_w)}</td><td>{pages._minutes(p.heating_min)}</td></tr>"
        for p in reversed(shown))
    return layout(
        _pager(scale, page, older, shown)
        + f"<section><h2>Énergie {scale.each} (kWh)</h2>{energy_chart}"
        '<p class="sub">Une période en cours, ou mesurée en partie, donne un total trop bas.</p></section>'
        f"<section><h2>Puissance du ballon mesurée (W)</h2>{power_chart}"
        f'<p class="sub">{"Une mesure par jour au plus." if daily else f"Médiane des mesures {scale.each}."}</p></section>'
        f"<section><h2>Temps de chauffe prévu (h)</h2>{heating_chart}"
        f'<p class="sub">{"Prévision de 6h." if daily else f"Moyenne des prévisions quotidiennes, {scale.each}."}</p></section>'
        '<section><details id="periods"><summary>Tableau</summary><div class="scroll"><table><thead><tr><th>Période</th>'
        "<th>Production Enlighten</th><th>Production mesurée</th><th>Consommation mesurée</th>"
        "<th>Temps couvert par les compteurs</th><th>Ballon</th><th>Chauffe prévue</th></tr></thead>"
        f"<tbody>{rows}</tbody></table></div></details></section>")
