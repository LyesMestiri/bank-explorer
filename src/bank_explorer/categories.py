"""Classification rules: which operations are salaries, which are bank fees.

The rules match real labels (employer names, the bank's fee wording), so the file
holding them is personal data: it lives outside the repository, by default
next to the config (~/.config/enablebanking/categories.toml, mode 600). Only
the fictitious example (categories.example.toml) and the demo rules are public.

Rules are tried in file order and the first one that matches wins, so an
`ignorer` rule placed first excludes an operation from every chart (e.g. a
refund of medical "frais", which is not a bank fee).

Nothing is written to the database: operations are classified when a chart is
drawn, so editing the file takes effect on the next page load.
"""
from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from datetime import date
from pathlib import Path

CATEGORIES = ("salaire", "frais", "ignorer")
SIGNS = ("credit", "debit", "any")
PERIODS = ("day", "label", "booking")
DEFAULT_SIGN = {"salaire": "credit", "frais": "any", "ignorer": "any"}
LABEL_WINDOW_MONTHS = 3  # a month read in a label must be at most this far before payment

MONTHS = {"JANVIER": 1, "FEVRIER": 2, "FÉVRIER": 2, "MARS": 3, "AVRIL": 4, "MAI": 5, "JUIN": 6,
          "JUILLET": 7, "AOUT": 8, "AOÛT": 8, "SEPTEMBRE": 9, "OCTOBRE": 10, "NOVEMBRE": 11,
          "DECEMBRE": 12, "DÉCEMBRE": 12}
_NAMED = re.compile(r"\b(" + "|".join(MONTHS) + r")\s+(20\d\d)\b", re.I)
_MM_YYYY = re.compile(r"(?<!\d)(0?[1-9]|1[0-2])\s*[-/.]\s*(20\d\d)(?!\d)")
_YYYY_MM = re.compile(r"(?<!\d)(20\d\d)\s*[-/.]\s*(0[1-9]|1[0-2])(?!\d)")
_AMOUNT = re.compile(r"^\d{1,3}(?:[ .  ]?\d{3})*(?:,\d{1,2})?$|^\d+(?:[.,]\d{1,2})?$")


class RulesError(ValueError):
    """The rules file cannot be used. The message names the rule, never a label."""


@dataclass(frozen=True)
class Rule:
    index: int  # 1-based position in the file, used in messages
    category: str
    series: str
    pattern: re.Pattern
    accounts: frozenset[str] | None = None
    sign: str = "any"
    period: str = "day"  # salaries: how the month a pay belongs to is chosen
    early_day: int = 10  # period "day": paid on or before this day -> previous month
    amount_from: re.Pattern | None = None  # fees: charge read inside the label

    def applies(self, account: str, text: str, cents: int) -> bool:
        if self.accounts is not None and account not in self.accounts:
            return False
        if self.sign == "credit" and cents <= 0 or self.sign == "debit" and cents >= 0:
            return False
        if not self.pattern.search(text):
            return False
        return self.amount_from is None or label_amount(self, text) is not None


def normalise(label: str | None, counterparty: str | None = None) -> str:
    """Text the rules match: PDF line breaks (" | ") and runs of spaces become one space."""
    text = " ".join(p for p in (label, counterparty) if p)
    return re.sub(r"\s+", " ", re.sub(r"\s*\|\s*", " ", text)).strip()


def _regex(value, where: str) -> re.Pattern:
    if not isinstance(value, str) or not value:
        raise RulesError(f"{where}: expected a non-empty regular expression")
    try:
        return re.compile(value, re.I)
    except re.error as exc:
        raise RulesError(f"{where}: invalid regular expression ({exc.msg})") from None


def parse(raw: dict) -> list[Rule]:
    items = raw.get("rule", [])
    if not isinstance(items, list):
        raise RulesError("expected [[rule]] tables")
    unknown = set(raw) - {"rule"}
    if unknown:
        raise RulesError(f"unknown top-level key(s): {', '.join(sorted(unknown))}")
    rules = []
    allowed = {"category", "series", "match", "accounts", "sign", "period", "early_day",
               "amount_from"}
    for i, item in enumerate(items, 1):
        where = f"rule {i}"
        if not isinstance(item, dict):
            raise RulesError(f"{where}: expected a table")
        extra = set(item) - allowed
        if extra:
            raise RulesError(f"{where}: unknown key(s): {', '.join(sorted(extra))}")
        category = item.get("category")
        if category not in CATEGORIES:
            raise RulesError(f"{where}: category must be one of {', '.join(CATEGORIES)}")
        sign = item.get("sign", DEFAULT_SIGN[category])
        if sign not in SIGNS:
            raise RulesError(f"{where}: sign must be one of {', '.join(SIGNS)}")
        period = item.get("period", "day")
        if period not in PERIODS:
            raise RulesError(f"{where}: period must be one of {', '.join(PERIODS)}")
        early_day = item.get("early_day", 10)
        if not isinstance(early_day, int) or not 0 <= early_day <= 31:
            raise RulesError(f"{where}: early_day must be an integer from 0 to 31")
        accounts = item.get("accounts")
        if accounts is not None and (not isinstance(accounts, list)
                                     or not all(isinstance(a, str) for a in accounts)):
            raise RulesError(f"{where}: accounts must be a list of aliases")
        series = item.get("series", category.capitalize())
        if not isinstance(series, str) or not series.strip():
            raise RulesError(f"{where}: series must be a non-empty string")
        amount_from = item.get("amount_from")
        if amount_from is not None:
            amount_from = _regex(amount_from, f"{where}, amount_from")
            if amount_from.groups != 1:
                raise RulesError(f"{where}, amount_from: needs exactly one capture group")
        rules.append(Rule(i, category, series.strip(), _regex(item.get("match"), f"{where}, match"),
                          frozenset(accounts) if accounts is not None else None, sign, period,
                          early_day, amount_from))
    return rules


def load(path: Path) -> list[Rule]:
    try:
        with path.open("rb") as fh:
            raw = tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise RulesError(f"not valid TOML ({exc})") from None
    return parse(raw)


def classify(rules: list[Rule], account: str, text: str, cents: int) -> Rule | None:
    """First matching rule, or None. `text` comes from normalise()."""
    for rule in rules:
        if rule.applies(account, text, cents):
            return rule
    return None


def _cents(value: str) -> int | None:
    value = value.strip()
    if not _AMOUNT.match(value):
        return None
    if "," in value:
        units, frac = value.rsplit(",", 1)
    elif re.search(r"\.\d{1,2}$", value):
        units, frac = value.rsplit(".", 1)
    else:
        units, frac = value, "0"
    units = re.sub(r"\D", "", units)
    return int(units or 0) * 100 + int(frac.ljust(2, "0"))


def label_amount(rule: Rule, text: str) -> int | None:
    """Sum of the amounts the rule's amount_from captures in the label, in cents."""
    found = [_cents(m.group(1)) for m in rule.amount_from.finditer(text)]
    found = [c for c in found if c is not None]
    return sum(found) if found else None


def fee_cents(rule: Rule, text: str, cents: int) -> int:
    """What the operation cost in fees: a debit counts positive, a refund negative;
    with amount_from, only the charge written in the label counts."""
    if rule.amount_from is not None:
        return label_amount(rule, text) or 0
    return -cents


def _shift(month: tuple[int, int], n: int) -> tuple[int, int]:
    y, m = month
    k = y * 12 + (m - 1) + n
    return k // 12, k % 12 + 1


def label_months(text: str) -> list[tuple[int, int]]:
    found = [(int(y), MONTHS[name.upper()]) for name, y in _NAMED.findall(text)]
    found += [(int(y), int(m)) for m, y in _MM_YYYY.findall(text)]
    found += [(int(y), int(m)) for y, m in _YYYY_MM.findall(text)]
    return found


def pay_month(rule: Rule, booking_date: str, text: str) -> str:
    """Month a salary payment belongs to, as YYYY-MM.

    day:     paid on or before `early_day` -> the previous month, else the payment's month.
    label:   a month written in the label ("PAIE MARS 2024", "SALAIRE 2023-03", "03-2024"),
             if it is at most three months before the payment; otherwise as `day`.
    booking: the payment's month.
    """
    d = date.fromisoformat(booking_date[:10])
    booked = (d.year, d.month)
    if rule.period == "label":
        for month in label_months(text):
            if _shift(month, 0) <= booked <= _shift(month, LABEL_WINDOW_MONTHS):
                return f"{month[0]:04d}-{month[1]:02d}"
    if rule.period in ("day", "label") and d.day <= rule.early_day:
        booked = _shift(booked, -1)
    return f"{booked[0]:04d}-{booked[1]:02d}"
