"""Builds fictitious BNP-style statement PDFs for tests (invented names, labels, amounts).

Reproduces the layout facts the parser relies on, not any real document.
"""
from __future__ import annotations

from pathlib import Path

from reportlab.pdfgen import canvas

H = 842
DEBIT_X, CREDIT_X = 445, 544
TITLES = {"chq": "RELEVE DE COMPTE CHEQUES", "ldd": "RELEVE LIVRET DEV. DURABLE ET SOLIDAIRE",
          "lva": "RELEVE DE LIVRET A"}
MONTHS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août",
          "septembre", "octobre", "novembre", "décembre"]


def fmt(cents: int, thousands: str = " ") -> str:
    units = f"{abs(cents) // 100:,}".replace(",", thousands)  # thousands: space (current) or dot (legacy)
    return f"{units},{abs(cents) % 100:02d}"


def build(path: Path, ops, opening: int, kind: str = "chq", period=((2025, 12, 21), (2026, 1, 21)),
          closing: int | None = None, per_page: int = 12, totals: tuple[int, int] | None = None,
          legacy_accents: bool = False, legacy_layout: bool = False):
    """ops: list of (day_month "dd.mm", label, value "dd.mm", cents, [detail lines])."""
    debits = -sum(o[3] for o in ops if o[3] < 0)
    credits = sum(o[3] for o in ops if o[3] > 0)
    if closing is None:
        closing = opening + credits - debits
    tdeb, tcred = totals or (debits, credits)
    # Layout before 2016-06: date in the left margin, amount on a continuation line,
    # other column positions, dot as thousands separator, "TOTAL DES MOUVEMENTS".
    dx, cx = (489, 561) if legacy_layout else (DEBIT_X, CREDIT_X)
    date_x, label_x, value_x = (20, 56, 389) if legacy_layout else (28, 68, 370)
    sep = "." if legacy_layout else " "
    amount = lambda cents: fmt(cents, sep)
    (y1, m1, d1), (y2, m2, d2) = period
    c = canvas.Canvas(str(path), pagesize=(595, H))

    def text(x, top, s, right=False):
        if legacy_accents:  # pre-2024 statements print "é" as "Ø"
            s = s.replace("é", "Ø").replace("É", "Ø")
        (c.drawRightString if right else c.drawString)(x, H - top - 8, s)

    def balance(top, cents, y, m, d):
        word = "CREDITEUR" if cents >= 0 else "DEBITEUR"
        text(label_x, top, f"SOLDE {word} AU {d:02d}.{m:02d}.{y}")
        text(cx if cents >= 0 else dx, top, amount(cents), right=True)

    pages = [ops[i:i + per_page] for i in range(0, len(ops), per_page)] or [[]]
    for n, chunk in enumerate(pages, 1):
        c.setFont("Helvetica", 8)
        text(209, 20, f"{TITLES[kind]}  P. {n}/{len(pages)}")
        text(270, 34, f"du {d1} {MONTHS[m1 - 1]} {y1} au {d2} {MONTHS[m2 - 1]} {y2}")
        if n == 1:
            text(65, 77, "M EXEMPLE FICTIF")
            text(65, 150, "RIB : 00000 00000 00000000000 00")  # fictitious, all zeros
        else:
            text(345, 69, "M EXEMPLE FICTIF")
        top = 431 if n == 1 else 113
        text(date_x, top, "Date  Nature des opérations")
        text(value_x, top, "Valeur")
        text(dx + 1, top, "Débit", right=True)
        text(cx + 1, top, "Crédit", right=True)
        top += 20
        if n == 1:
            balance(top, opening, y1, m1, d1)
            top += 18
        for dm, label, value, cents, details in chunk:
            text(date_x, top, dm)
            text(label_x, top, label)
            text(value_x, top, value)
            if not legacy_layout:
                text(DEBIT_X if cents < 0 else CREDIT_X, top, amount(cents), right=True)
            top += 11
            for line in details:
                text(label_x, top, line)
                top += 11
            if legacy_layout:  # the amount closes the operation, on its own line
                text(label_x, top, "REF 000 99,99 EUR")  # an amount-looking detail, not in a column
                text(dx if cents < 0 else cx, top, amount(cents), right=True)
                top += 11
            top += 4
        if n == len(pages):
            top += 10
            text(label_x, top, "TOTAL DES MOUVEMENTS" if legacy_layout else "TOTAL DES OPERATIONS")
            text(dx, top, amount(tdeb), right=True)
            text(cx + 1, top, amount(tcred), right=True)
            top += 16
            balance(top, closing, y2, m2, d2)
            text(28, top + 15, "* Commissions sur services et opérations bancaires. Total : +0,00")
        text(501, 787, "000000000000")
        c.showPage()
    c.save()
    return path
