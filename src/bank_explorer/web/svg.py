"""Server-side SVG charts: no chart library, no inline style (the CSP forbids it).

Colours come from CSS classes (`s1`..`s8`, `total`) defined in app.css for the light
and the dark scheme. Line charts carry their data in a JSON block that
static/charts.js reads for the crosshair tooltip; bar charts use native <title>
tooltips. Every chart has a table view next to it in the page.
"""
from __future__ import annotations

import json
import math
from datetime import date
from html import escape

W, H = 900, 300
LEFT, RIGHT, TOP, BOTTOM = 72, 12, 12, 28
MONTHS_SHORT = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.",
                "nov.", "déc."]
SYMBOLS = {"EUR": "€"}


def nice_ticks(lo: float, hi: float, n: int = 5) -> list[float]:
    if hi == lo:
        hi, lo = hi + 1, lo - 1
    raw = (hi - lo) / n
    mag = 10 ** math.floor(math.log10(raw))
    step = next(s * mag for s in (1, 2, 2.5, 5, 10) if s * mag >= raw)
    start = math.floor(lo / step) * step
    ticks = []
    v = start
    while v < hi + step * 0.999:
        ticks.append(round(v, 6))
        v += step
    return ticks


def axis_money(cents: float, currency: str) -> str:
    """Compact tick label: 1 200 €, 12 k€, 1,2 M€."""
    units = cents / 100
    unit = SYMBOLS.get(currency, currency)
    a = abs(units)
    sign = "−" if units < 0 else ""
    if a >= 1_000_000:
        text = f"{a / 1_000_000:.1f}".rstrip("0").rstrip(".").replace(".", ",") + " M"
    elif a >= 10_000:
        text = f"{a / 1000:.0f} k"
    else:
        text = f"{a:,.0f}".replace(",", " ")
    return f"{sign}{text} {unit}"


def _frame(ticks: list[float], y) -> list[str]:
    out = []
    for t in ticks:
        yy = y(t)
        out.append(f'<line class="grid{" zero" if t == 0 else ""}" x1="{LEFT}" x2="{W - RIGHT}" '
                   f'y1="{yy:.1f}" y2="{yy:.1f}"/>')
    return out


def _ylabels(ticks: list[float], y, currency: str) -> list[str]:
    return [f'<text class="tick" x="{LEFT - 8}" y="{y(t) + 4:.1f}" text-anchor="end">'
            f'{escape(axis_money(t, currency))}</text>' for t in ticks]


def _scale_y(lo: float, hi: float):
    ticks = nice_ticks(lo, hi)
    t0, t1 = ticks[0], ticks[-1]
    span = (t1 - t0) or 1
    return ticks, lambda v: TOP + (t1 - v) / span * (H - TOP - BOTTOM)


def _date_ticks(d0: date, d1: date) -> list[tuple[date, str]]:
    span = (d1 - d0).days
    out = []
    if span > 3 * 366:
        every = 1 if span <= 8 * 366 else 2
        for yr in range(d0.year + 1, d1.year + 1):
            if (yr - d0.year - 1) % every == 0:
                out.append((date(yr, 1, 1), str(yr)))
    else:
        every = 1 if span <= 200 else 3 if span <= 800 else 6
        y, m = d0.year, d0.month
        while True:
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
            d = date(y, m, 1)
            if d > d1:
                break
            if (m - 1) % every == 0:
                out.append((d, f"{MONTHS_SHORT[m - 1]} {y}" if m == 1 or not out
                            else MONTHS_SHORT[m - 1]))
    return out


def line_chart(series: list[tuple[str, str, list[tuple[str, int]]]], currency: str,
               title: str) -> str:
    """series: (name, css class, [(ISO day, cents)]) all on the same days or subsets of them."""
    days = sorted({d for _, _, pts in series for d, _ in pts})
    if not days:
        return ""
    values = [v for _, _, pts in series for _, v in pts]
    lo, hi = min(values), max(values)
    ticks, y = _scale_y(min(lo, 0) if lo > 0 and lo < (hi - lo) * 0.5 else lo, hi)
    d0, d1 = date.fromisoformat(days[0]), date.fromisoformat(days[-1])
    span = max((d1 - d0).days, 1)

    def x(day: str | date) -> float:
        d = date.fromisoformat(day) if isinstance(day, str) else day
        return LEFT + (d - d0).days / span * (W - LEFT - RIGHT)

    parts = _frame(ticks, y) + _ylabels(ticks, y, currency)
    for d, label in _date_ticks(d0, d1):
        parts.append(f'<text class="tick" x="{x(d):.1f}" y="{H - 8}" text-anchor="middle">'
                     f'{escape(label)}</text>')
    for _, cls, pts in series:
        path = " ".join(f"{'M' if i == 0 else 'L'}{x(d):.1f},{y(v):.1f}" for i, (d, v) in enumerate(pts))
        parts.append(f'<path class="line {cls}" d="{path}"/>')
    for _, cls, pts in series:  # end markers, drawn last so that they sit on every line
        if pts:
            parts.append(f'<circle class="dot {cls}" cx="{x(pts[-1][0]):.1f}" '
                         f'cy="{y(pts[-1][1]):.1f}" r="4"/>')
    parts.append(f'<line class="cross" x1="0" x2="0" y1="{TOP}" y2="{H - BOTTOM}"/>')
    data = {
        "days": days, "currency": currency,
        "x0": LEFT, "x1": W - RIGHT, "w": W,
        "series": [{"name": n, "cls": c, "values": [dict(pts).get(d) for d in days]}
                   for n, c, pts in series],
    }
    # "</" cannot appear in the JSON (names are escaped below): the block cannot close early.
    blob = json.dumps(data, ensure_ascii=True).replace("</", "<\\/")
    return (f'<figure class="chart line-chart" data-kind="line">'
            f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="{escape(title)}">'
            + "".join(parts) + "</svg>"
            f'<div class="tip" hidden></div>'
            f'<script type="application/json" class="chart-data">{blob}</script></figure>')


def _bar_path(x0: float, w: float, ya: float, yb: float, round_end: str | None) -> str:
    """Rectangle from ya to yb (ya < yb); round_end 'top' or 'bottom' gets 4px corners."""
    h = yb - ya
    r = min(4.0, h, w / 2)
    if not round_end or r <= 0.5:
        return f"M{x0:.1f},{ya:.1f}h{w:.1f}v{h:.1f}h{-w:.1f}Z"
    if round_end == "top":
        return (f"M{x0:.1f},{yb:.1f}V{ya + r:.1f}Q{x0:.1f},{ya:.1f} {x0 + r:.1f},{ya:.1f}"
                f"H{x0 + w - r:.1f}Q{x0 + w:.1f},{ya:.1f} {x0 + w:.1f},{ya + r:.1f}V{yb:.1f}Z")
    return (f"M{x0:.1f},{ya:.1f}V{yb - r:.1f}Q{x0:.1f},{yb:.1f} {x0 + r:.1f},{yb:.1f}"
            f"H{x0 + w - r:.1f}Q{x0 + w:.1f},{yb:.1f} {x0 + w:.1f},{yb - r:.1f}V{ya:.1f}Z")


def bar_chart(buckets: list[str], labels: list[str], series: list[tuple[str, str]],
              values: dict[str, dict[str, int]], currency: str, title: str,
              money) -> str:
    """Stacked columns. buckets: keys of `values` in order; labels: their axis text (""
    to skip); series: (name, css class); money: formatter for tooltips."""
    if not buckets:
        return ""
    pos_tot = [sum(v for v in values.get(b, {}).values() if v > 0) for b in buckets]
    neg_tot = [sum(v for v in values.get(b, {}).values() if v < 0) for b in buckets]
    ticks, y = _scale_y(min(0, min(neg_tot)), max(0, max(pos_tot)))
    slot = (W - LEFT - RIGHT) / len(buckets)
    bw = max(1.0, min(24.0, slot - 2))
    parts = _frame(ticks, y) + _ylabels(ticks, y, currency)
    for i, (b, lab) in enumerate(zip(buckets, labels)):
        cx = LEFT + slot * (i + 0.5)
        x0 = cx - bw / 2
        row = values.get(b, {})
        segs = [(n, c, row[n]) for n, c in series if row.get(n)]
        tip = [lab or b] + [f"{n} : {money(v, currency)}" for n, _, v in segs]
        if len(segs) > 1:
            tip.append(f"Total : {money(sum(v for *_, v in segs), currency)}")
        g = [f'<g class="bar"><title>{escape(chr(10).join(tip))}</title>'
             f'<rect class="hit" x="{cx - slot / 2:.1f}" y="{TOP}" width="{slot:.1f}" '
             f'height="{H - TOP - BOTTOM}"/>']
        up, down = 0, 0
        pos = [s for s in segs if s[2] > 0]
        neg = [s for s in segs if s[2] < 0]
        for k, (n, c, v) in enumerate(pos):
            ya, yb = y(up + v), y(up)
            g.append(f'<path class="seg {c}" d="{_bar_path(x0, bw, ya, yb, "top" if k == len(pos) - 1 else None)}"/>')
            up += v
        for k, (n, c, v) in enumerate(neg):
            ya, yb = y(down), y(down + v)
            g.append(f'<path class="seg {c}" d="{_bar_path(x0, bw, ya, yb, "bottom" if k == len(neg) - 1 else None)}"/>')
            down += v
        g.append("</g>")
        parts += g
        if lab:
            parts.append(f'<text class="tick" x="{cx:.1f}" y="{H - 8}" text-anchor="middle">'
                         f'{escape(lab)}</text>')
    return (f'<figure class="chart bar-chart"><svg viewBox="0 0 {W} {H}" role="img" '
            f'aria-label="{escape(title)}">' + "".join(parts) + "</svg></figure>")


def month_labels(months: list[str]) -> list[str]:
    """Axis text for a run of YYYY-MM buckets: one label every 1, 3, 6 or 12 months,
    aligned on calendar quarters/years, the year written on January (or on the first
    label when no January is shown)."""
    n = len(months)
    every = 1 if n <= 14 else 3 if n <= 40 else 6 if n <= 80 else 12
    out = []
    for m in months:
        mm = int(m[5:7])
        if (mm - 1) % every:
            out.append("")
        elif every == 12 or mm == 1 or not any(out):
            out.append(m[:4] if every == 12 else f"{MONTHS_SHORT[mm - 1]} {m[:4]}")
        else:
            out.append(MONTHS_SHORT[mm - 1])
    return out
