"""Courbes en SVG, sans dépendance : lignes, points, seuil de référence, lecture au doigt."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from html import escape

_W, _H, _LEFT, _RIGHT, _TOP, _BOTTOM = 360, 190, 40, 14, 14, 22


@dataclass(frozen=True)
class Series:
    name: str
    css: str  # s1 à s4 : une couleur par grandeur, la même sur tous les graphiques
    points: list[tuple[float, float]]
    max_gap: float  # au-delà, le trait est coupé : un trou de mesure reste un trou
    dots: bool = False  # points isolés plutôt qu'un trait
    exact: bool = False  # une abscisse sans mesure n'affiche pas la valeur précédente


def _step(top: float) -> float:
    """Pas de graduation 1, 2 ou 5 × 10^n donnant au plus cinq intervalles."""
    step = 10.0 ** (len(str(int(top))) - 2)
    while True:
        for factor in (1, 2, 5):
            if top <= 5 * factor * step:
                return factor * step
        step *= 10


def _value_at(series: Series, x: float) -> float | None:
    """Dernière valeur connue à l'abscisse x."""
    before = [(px, y) for px, y in series.points if px <= x + 1e-9]
    if not before or x - before[-1][0] > (0 if series.dots or series.exact else series.max_gap):
        return None
    return before[-1][1]


def line_chart(label: str, series: list[Series], x_range: tuple[float, float], x_ticks: list[tuple[float, str]],
               x_label: Callable[[float], str], value: Callable[[float], str], min_top: float,
               reference: tuple[float, str] | None = None) -> str:
    series = [s for s in series if s.points]
    if not series:
        return '<p class="sub">Pas encore de mesure.</p>'
    highest = max(min_top, reference[0] if reference else 0, *(y for s in series for _, y in s.points))
    step = _step(highest)
    top = -(-highest // step) * step
    x_min, x_max = x_range

    def x(v: float) -> float:
        return _LEFT + (v - x_min) / (x_max - x_min) * (_W - _LEFT - _RIGHT)

    def y(v: float) -> float:
        return _H - _BOTTOM - v / top * (_H - _TOP - _BOTTOM)

    grid = "".join(
        f'<line class="grid" x1="{_LEFT}" x2="{_W - _RIGHT}" y1="{y(v):.1f}" y2="{y(v):.1f}"/>'
        f'<text x="{_LEFT - 6}" y="{y(v) + 4:.1f}" text-anchor="end">{v:g}</text>'
        for v in (i * step for i in range(round(top / step) + 1))
    ) + "".join(f'<text x="{x(v):.1f}" y="{_H - 5}" text-anchor="middle">{escape(t)}</text>' for v, t in x_ticks)

    marks = []
    for s in series:
        if s.dots:
            marks += [f'<circle class="dot {s.css}" cx="{x(a):.1f}" cy="{y(b):.1f}" r="4"/>' for a, b in s.points]
            continue
        runs: list[list[tuple[float, float]]] = []
        for i, (a, b) in enumerate(s.points):
            if i == 0 or a - s.points[i - 1][0] > s.max_gap:
                runs.append([])
            runs[-1].append((x(a), y(b)))
        path = "".join("M" + "L".join(f"{a:.1f} {b:.1f}" for a, b in run) for run in runs)
        marks.append(f'<path class="line {s.css}" d="{path}"/>')
        # Un point sans voisin n'a pas de trait : le montrer, comme la dernière valeur.
        marks += [f'<circle class="dot {s.css}" cx="{run[-1][0]:.1f}" cy="{run[-1][1]:.1f}" r="4"/>'
                  for run in runs if len(run) == 1 or run is runs[-1]]
    if reference:
        level, text = reference
        marks.append(
            f'<line class="threshold" x1="{_LEFT}" x2="{_W - _RIGHT}" y1="{y(level):.1f}" y2="{y(level):.1f}"/>'
            f'<text class="halo" x="{_LEFT + 4}" y="{y(level) - 5:.1f}">{escape(text)}</text>')

    tips = []
    for v in sorted({px for s in series for px, _ in s.points}):
        values = [[s.name, value(shown)] for s in series if (shown := _value_at(s, v)) is not None]
        tips.append([round(x(v), 1), x_label(v), values])
    data = json.dumps(tips).replace("<", "\\u003c")
    legend = "" if len(series) < 2 else '<p class="legend">' + "".join(
        f'<span><i class="key {s.css}{" round" if s.dots else ""}"></i>{escape(s.name)}</span>' for s in series) + "</p>"
    return f"""<div class="chart">{legend}
<svg viewBox="0 0 {_W} {_H}" role="img" aria-label="{escape(label)}, détail dans le tableau">
{grid}
{"".join(marks)}
<line class="cross" y1="{_TOP}" y2="{_H - _BOTTOM}" visibility="hidden"/>
</svg>
<p class="tip" aria-live="polite">Toucher le graphique pour lire les valeurs</p>
<script type="application/json">{data}</script>
</div>"""
