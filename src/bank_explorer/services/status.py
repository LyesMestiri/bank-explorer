"""Consent status."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone


def days_left(valid_until: str) -> int:
    end = datetime.fromisoformat(valid_until)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    return (end - datetime.now(timezone.utc)).days


@dataclass
class ConsentStatus:
    bank: str
    n_accounts: int
    valid_until: str
    days_left: int | None
    flag: str  # "ok" | "renew soon" | "EXPIRED"


def consent_statuses(state: dict, warning_days: int) -> list[ConsentStatus]:
    out = []
    for sess in state["sessions"].values():
        vu = sess.get("valid_until") or ""
        left = days_left(vu) if vu else None
        flag = "EXPIRED" if left is not None and left < 0 else (
            "renew soon" if left is not None and left <= warning_days else "ok")
        out.append(ConsentStatus(sess["bank"], len(sess["accounts"]), vu, left, flag))
    return out
