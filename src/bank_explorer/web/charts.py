"""Chart pages: balance history, salaries, bank fees. Read-only, GET only."""
from __future__ import annotations

from datetime import date
from pathlib import Path

from fastapi import FastAPI, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from .. import categories as cat
from ..services import charts, viewer
from . import svg

SLOTS = 8  # categorical colours; past that, series fold to one neutral colour
PERIOD_LABELS = {"3m": "3 mois", "1y": "1 an", "2y": "2 ans", "5y": "5 ans", "all": "Tout"}
CATEGORY_PAGES = {"salaire": ("salaries", "Salaires"), "frais": ("fees", "Frais bancaires")}


def slot(i: int) -> str:
    return f"s{i + 1}" if i < SLOTS else "s-other"


class Rules:
    """The rules file, re-read when it changes on disk."""

    def __init__(self, path: Path | None):
        self.path = path
        self._stamp = None
        self._rules: list[cat.Rule] = []
        self._error: str | None = None

    def get(self) -> tuple[list[cat.Rule], str | None]:
        if self.path is None or not self.path.is_file():
            return [], None
        st = self.path.stat()
        stamp = (st.st_mtime_ns, st.st_size)
        if stamp != self._stamp:
            try:
                self._rules, self._error = cat.load(self.path), None
            except (cat.RulesError, OSError) as exc:
                self._rules, self._error = [], str(exc)
            self._stamp = stamp
        return self._rules, self._error


def register(app: FastAPI, templates, conn, categories: Path | None) -> None:
    rules_file = Rules(categories)
    templates.env.filters["axis_money"] = svg.axis_money

    @app.get("/charts")
    def charts_home():
        return RedirectResponse("/charts/balances", status_code=303)

    @app.get("/charts/balances", response_class=HTMLResponse)
    def balances_page(request: Request, account: list[str] = Query(default=[]),
                      period: str = "1y", total: bool = False, sel: bool = False):
        period = period if period in charts.PERIODS else "1y"
        db = conn()
        try:
            summaries = viewer.accounts(db)
            known = {a.alias: a for a in summaries}
            chosen = [a for a in account if a in known]
            if not sel:  # first visit: every account of the main currency that has a balance
                chosen = [a.alias for a in summaries if a.unit == "EUR" and a.balance_cents is not None]
                total = True
            built = {alias: charts.balance_series(db, alias) for alias in chosen}
        finally:
            db.close()
        # Colour follows the account (its rank among the accounts of its currency),
        # never its position in the selection.
        colour = {}
        by_currency: dict[str, list[str]] = {}
        for a in sorted(summaries, key=lambda a: a.alias):
            by_currency.setdefault(a.unit, []).append(a.alias)
        for aliases in by_currency.values():
            for i, alias in enumerate(aliases):
                colour[alias] = slot(i)
        groups = []
        missing = [a for a, s in built.items() if s is None]
        for cur in sorted({s.currency for s in built.values() if s}, key=lambda c: (c != "EUR", c)):
            members = [s for s in built.values() if s and s.currency == cur]
            lines = [(s.alias, colour.get(s.alias, "s-other"),
                      charts.thin(charts.clip(s.points, period))) for s in members]
            if total and len(members) > 1:
                lines.append(("Total", "total", charts.thin(charts.clip(charts.total_series(members), period))))
            lines = [ln for ln in lines if ln[2]]
            if not lines:
                continue
            title = f"Solde en {cur}, " + ", ".join(n for n, _, _ in lines)
            # table view: balance at each month end within the period
            month_ends: dict[str, dict[str, int]] = {}
            for name, _, pts in lines:
                for d, v in pts:
                    month_ends.setdefault(d[:7], {})[name] = v
            groups.append({
                "currency": cur, "svg": svg.line_chart(lines, cur, title),
                "legend": [(n, c, pts[-1][1]) for n, c, pts in lines],
                "names": [n for n, _, _ in lines],
                "table": sorted(month_ends.items(), reverse=True),
                "anchors": sum(s.anchors for s in members), "gaps": sum(s.gaps for s in members),
            })
        return templates.TemplateResponse(request, "charts_balances.html", {
            "nav": "charts", "tab": "balances", "accounts": summaries, "chosen": set(chosen),
            "colour": colour, "period": period, "periods": PERIOD_LABELS, "total": total,
            "groups": groups, "missing": missing})

    def category_page(request: Request, category: str, period: str, by: str):
        tab, heading = CATEGORY_PAGES[category]
        period = period if period in charts.PERIODS else "all"
        by = by if by in ("month", "year") else "month"
        rules, error = rules_file.get()
        db = conn()
        try:
            result = charts.breakdown(db, rules, category)
        finally:
            db.close()
        colour = {name: slot(i) for i, name in enumerate(result.series)}
        series = [(n, colour[n]) for n in result.series]
        days = charts.PERIODS[period]
        since = None
        if days is not None:
            since = date.fromordinal(date.today().toordinal() - days).isoformat()[:7]
        groups = []
        for cur in result.currencies():
            monthly = result.monthly[cur]
            months = [m for m in sorted(monthly) if since is None or m >= since]
            if not months:
                continue
            if by == "month":
                buckets = charts.month_range(months[0], max(months[-1], date.today().isoformat()[:7])
                                             if category == "frais" else months[-1])
                values = {m: monthly.get(m, {}) for m in buckets}
                labels = svg.month_labels(buckets)
            else:
                years = sorted({m[:4] for m in months})
                buckets = [str(y) for y in range(int(years[0]), int(years[-1]) + 1)]
                values = {y: {} for y in buckets}
                for m in months:
                    for n, v in monthly[m].items():
                        values[m[:4]][n] = values[m[:4]].get(n, 0) + v
                labels = buckets
            present = [(n, c) for n, c in series if any(values[b].get(n) for b in buckets)]
            title = f"{heading} en {cur}, par {'mois' if by == 'month' else 'année'}"
            groups.append({
                "currency": cur, "legend": present,
                "svg": svg.bar_chart(buckets, labels, present, values, cur, title,
                                     money=templates.env.filters["money"]),
                "table": [(b, values[b], sum(values[b].values())) for b in reversed(buckets)
                          if values[b]],
                "total": sum(sum(values[b].values()) for b in buckets),
            })
        items = [it for it in reversed(result.items) if since is None or it.month >= since]
        repeats = []
        if category == "salaire":  # a month credited twice by one series is worth a look
            seen: dict[tuple[str, str, str], int] = {}
            for it in result.items:
                k = (it.series, it.currency, it.month)
                seen[k] = seen.get(k, 0) + 1
            repeats = sorted((k for k, n in seen.items() if n > 1), key=lambda k: k[2], reverse=True)
        return templates.TemplateResponse(request, "charts_category.html", {
            "nav": "charts", "tab": tab, "heading": heading, "category": category,
            "period": period, "periods": PERIOD_LABELS, "by": by, "groups": groups,
            "items": items, "colour": colour, "rules_path": rules_file.path,
            "rules_error": error, "has_rules": bool(rules), "repeats": repeats,
            "has_series": bool(result.series), "duplicates_skipped": result.duplicates_skipped})

    @app.get("/charts/salaries", response_class=HTMLResponse)
    def salaries_page(request: Request, period: str = "all", by: str = "month"):
        return category_page(request, "salaire", period, by)

    @app.get("/charts/fees", response_class=HTMLResponse)
    def fees_page(request: Request, period: str = "all", by: str = "month"):
        return category_page(request, "frais", period, by)
