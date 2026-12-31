"""BNP Paribas statement parser (current account, LDD, livret A: same template).

Reads the text layer of the PDF (no OCR). Layout facts it relies on:
- title line near the top of every page, period line below it
  ("du 21 décembre 2025 au 21 janvier 2026");
- a column header line (Date / Nature des opérations / Valeur / Débit / Crédit)
  at the top of the table on every page;
- operations: "dd.mm  label  dd.mm  amount", the amount's right edge being under
  the Débit or the Crédit header; indented lines below belong to the operation;
- "SOLDE CREDITEUR|DEBITEUR AU dd.mm.yyyy amount" opens the table, then
  "TOTAL DES OPERATIONS debit credit" and a closing "SOLDE ... AU" line.
Positions come from the header line, not from constants.

The account number printed on the statement is never read or kept: the account
is chosen by the caller.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date, timedelta
from pathlib import Path

from ..store import to_cents
from .model import Statement, StatementError, StatementOperation, reconcile

# Statements before April 2024 encode "é" as "Ø" (font mapping defect), and any accent
# may come out garbled or missing, so month names are matched loosely at the accented letter.
MONTH_PATTERNS = [("janvier", 1), (r"f.?vrier", 2), ("mars", 3), ("avril", 4), ("mai", 5),
                  ("juin", 6), ("juillet", 7), (r"ao.{0,2}t", 8), ("septembre", 9),
                  ("octobre", 10), ("novembre", 11), (r"d.?cembre", 12)]
DAY_MONTH = re.compile(r"^\d\d\.\d\d$")
AMOUNT_END = re.compile(r"^\d+(?:\.\d{3})*,\d{2}$")  # "1234,56" or "1.234,56" (pre-2016-06 layout)
THOUSANDS = re.compile(r"^\d{1,3}$")
GROUP_GAP = 6  # max points between a thousands group and the rest of the amount
COLUMN_TOL = 8  # an amount belongs to an operation only if its right edge is under Débit/Crédit
DATE_X_MAX = 50  # an operation starts with a date in the left margin; details start further right
BALANCE = re.compile(r"^SOLDE(CREDITEUR|DEBITEUR)AU(\d\d)\.(\d\d)\.(\d{4})")
PERIOD = re.compile(r"du(\d{1,2})([a-z]+?)(\d{4})au(\d{1,2})([a-z]+?)(\d{4})")
FOOTER_Y = 780  # page footers (references, page ids) sit below this line
EARLY_DAYS = 4  # a statement may list operations booked just before the period it prints


def _norm(text: str) -> str:
    """Upper-case, accent-free, space-free: robust to how the PDF spaces words."""
    plain = unicodedata.normalize("NFKD", text.replace("Ø", "E")).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", "", plain).upper()


def _lines(page) -> list[tuple[float, list[dict]]]:
    """Words grouped by visual line, top to bottom."""
    words = page.extract_words(x_tolerance=2, keep_blank_chars=False)
    out: list[tuple[float, list[dict]]] = []
    for w in sorted(words, key=lambda w: (round(w["top"]), w["x0"])):
        if out and abs(out[-1][0] - w["top"]) < 3:
            out[-1][1].append(w)
        else:
            out.append((w["top"], [w]))
    return [(top, sorted(ws, key=lambda w: w["x0"])) for top, ws in out]


def _kind(title: str) -> str:
    t = _norm(title)
    if "LIVRETDEV" in t or "DURABLE" in t:
        return "ldd"
    if "LIVRETA" in t:
        return "lva"
    if "COMPTE" in t and "CHEQUES" in t:
        return "chq"
    raise StatementError("unknown statement type")


def _month(token: str) -> int | None:
    for pattern, number in MONTH_PATTERNS:
        if re.fullmatch(pattern, token):
            return number
    return None


def fix_legacy_accents(text: str) -> str:
    """Restore the "é" the old statements print as "Ø" (upper-case in upper-case words)."""
    return " ".join(w.replace("Ø", "É" if w == w.upper() else "é") for w in text.split(" "))


def _period(lines) -> tuple[date, date]:
    for _, ws in lines[:6]:
        m = PERIOD.search(_norm(" ".join(w["text"] for w in ws)).lower())
        if m and _month(m.group(2)) and _month(m.group(5)):
            d1, mo1, y1, d2, mo2, y2 = m.groups()
            return (date(int(y1), _month(mo1), int(d1)), date(int(y2), _month(mo2), int(d2)))
    raise StatementError("statement period not found")


def _iso_day(dm: str, start: date, end: date) -> str:
    day, month = int(dm[:2]), int(dm[3:])
    earliest = start - timedelta(days=EARLY_DAYS)
    for year in (end.year, start.year, earliest.year):
        try:
            d = date(year, month, day)
        except ValueError:
            continue
        if earliest <= d <= end:
            return d.isoformat()
    raise StatementError("operation date outside the statement period")


def _nearest_day(dm: str, ref_iso: str) -> str | None:
    """Value date (no year printed): the year that puts it closest to the booking date."""
    ref = date.fromisoformat(ref_iso)
    best = None
    for year in (ref.year - 1, ref.year, ref.year + 1):
        try:
            d = date(year, int(dm[3:]), int(dm[:2]))
        except ValueError:
            continue
        if best is None or abs((d - ref).days) < abs((best - ref).days):
            best = d
    return best.isoformat() if best else None


def _trailing_amounts(ws: list[dict]) -> tuple[list[tuple[int, float]], list[dict]]:
    """Split the amounts off the end of a line: ([(cents, right edge x)], remaining words).

    The statement writes thousands with a space ("1 234,56"), which the text
    extraction returns as two words: a digit group close to the rest is rejoined.
    """
    amounts: list[tuple[int, float]] = []
    i = len(ws)
    while i > 0 and AMOUNT_END.match(ws[i - 1]["text"]):
        parts = [ws[i - 1]["text"]]
        j = i - 1
        while (j > 0 and THOUSANDS.match(ws[j - 1]["text"])
               and ws[j]["x0"] - ws[j - 1]["x1"] <= GROUP_GAP):
            parts.insert(0, ws[j - 1]["text"])
            j -= 1
        amounts.insert(0, (to_cents("".join(parts).replace(".", "").replace(",", ".")), ws[i - 1]["x1"]))
        i = j
    return amounts, ws[:i]


def _is_debit(x1: float, columns: tuple[float, float]) -> bool:
    return abs(x1 - columns[0]) <= abs(x1 - columns[1])


def parse(path: Path) -> Statement:
    import pdfplumber  # optional dependency (extra "pdf")

    try:
        pdf = pdfplumber.open(path)
    except Exception:
        raise StatementError("not a readable PDF") from None
    with pdf:
        pages = [_lines(p) for p in pdf.pages]
    if not pages or not pages[0]:
        raise StatementError("no text layer")

    kind = _kind(" ".join(w["text"] for w in pages[0][0][1]))
    start, end = _period(pages[0])

    opening = closing = declared = None
    ops: list[StatementOperation] = []
    in_table = False
    for lines in pages:
        header = None
        for top, ws in lines:
            norm = _norm("".join(w["text"] for w in ws))
            if header is None:
                if "VALEUR" in norm and "DEBIT" in norm and "CREDIT" in norm:
                    cols = {_norm(w["text"]): w["x1"] for w in ws}
                    if "DEBIT" not in cols or "CREDIT" not in cols:
                        raise StatementError("debit/credit columns not found")
                    header = (cols["DEBIT"], cols["CREDIT"])
                continue
            if top > FOOTER_Y:
                continue
            joined = _norm("".join(w["text"] for w in ws))
            amounts, rest = _trailing_amounts(ws)

            bal = BALANCE.match(joined)
            if bal and amounts:
                cents = (1 if bal.group(1) == "CREDITEUR" else -1) * amounts[-1][0]
                if opening is None:
                    opening, in_table = cents, True
                elif declared is not None and closing is None:
                    closing, in_table = cents, False
                continue
            if joined.startswith("TOTAL") and in_table and amounts and not DAY_MONTH.match(ws[0]["text"]):
                sums = [0, 0]  # debit, credit
                for cents, x1 in amounts:
                    sums[0 if _is_debit(x1, header) else 1] += cents
                declared = (sums[0], sums[1])
                in_table = False
                continue
            if not in_table:
                continue
            first = ws[0]
            if DAY_MONTH.match(first["text"]) and first["x0"] < DATE_X_MAX:
                texts = [w["text"] for w in rest]
                tail = 1 if len(texts) > 1 and DAY_MONTH.match(texts[-1]) else 0  # value date
                booked = _iso_day(first["text"], start, end)
                ops.append(StatementOperation(
                    date=booked, value_date=_nearest_day(texts[-1], booked) if tail else None,
                    label=fix_legacy_accents(" ".join(texts[1:len(texts) - tail])),
                    details=[], amount_cents=None))
                line_text = None
            else:
                line_text = " ".join(w["text"] for w in ws)
            # The amount sits under Débit or Crédit, on the operation's first line or a later one.
            in_columns = [(c, x1) for c, x1 in amounts
                          if min(abs(x1 - header[0]), abs(x1 - header[1])) <= COLUMN_TOL]
            if in_columns and ops and ops[-1].amount_cents is None:
                if len(in_columns) > 1:
                    raise StatementError("ambiguous amount on an operation line")
                cents, x1 = in_columns[0]
                ops[-1].amount_cents = -cents if _is_debit(x1, header) else cents
                if line_text is not None:  # amount on a continuation line: keep the rest as detail
                    line_text = " ".join(w["text"] for w in rest) or None
            if line_text and ops:
                ops[-1].details.append(fix_legacy_accents(line_text))

    if opening is None or closing is None or declared is None:
        raise StatementError("opening balance, totals or closing balance not found")
    if any(o.amount_cents is None for o in ops):
        raise StatementError("operation without an amount")
    st = Statement(kind, start.isoformat(), end.isoformat(), opening, closing,
                   declared[0], declared[1], ops)
    reconcile(st)
    return st
