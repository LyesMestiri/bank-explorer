"""Accounts: aliases, masking, and the metadata mirrored into the database."""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from .. import store
from ..config import all_accounts, load_state, save_state

ALIAS_RE = re.compile(r"[a-z0-9][a-z0-9-]*")


class AccountError(Exception):
    pass


def mask(iban: str | None) -> str:
    return f"****{iban[-4:]}" if iban and len(iban) >= 4 else "-"


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "compte"


def build_accounts(bank: str, api_accounts: list[dict], taken: set[str]) -> list[dict]:
    """Turn the API's account list into state entries (alias, masked IBAN only)."""
    out = []
    for i, acc in enumerate(api_accounts, start=1):
        alias = f"{slug(bank)}-{i}"
        while alias in taken:
            alias += "b"
        taken.add(alias)
        iban = (acc.get("account_id") or {}).get("iban")
        out.append({
            "uid": acc["uid"],
            "alias": alias,
            # "name" is often the holder's name; the product is more telling.
            "name": acc.get("product") or acc.get("details") or acc.get("name") or "",
            "currency": acc.get("currency", ""),
            "iban_masked": mask(iban),
        })
    return out


def list_accounts(state_file: Path) -> list[dict]:
    return all_accounts(load_state(state_file))


def rename(state_file: Path, conn: sqlite3.Connection, old: str, new: str) -> None:
    if not ALIAS_RE.fullmatch(new):
        raise AccountError("Alias: lowercase letters, digits and dashes only.")
    state = load_state(state_file)
    if any(a["alias"] == new for a in all_accounts(state)):
        raise AccountError(f"Alias already used: {new}")
    for sess in state["sessions"].values():
        for acc in sess["accounts"]:
            if acc["alias"] == old:
                acc["alias"] = new
                save_state(state_file, state)
                store.rename_account(conn, old, new)
                return
    raise AccountError(f"Unknown alias: {old}")


def mirror(conn: sqlite3.Connection, acc: dict) -> None:
    """Copy the non-secret metadata of one account into the database,
    for the viewer (which never reads state.json)."""
    conn.execute(
        """INSERT INTO accounts (alias, bank, name, currency, iban_masked, consent_until)
           VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT(alias) DO UPDATE SET bank = excluded.bank, name = excluded.name,
               currency = excluded.currency, iban_masked = excluded.iban_masked,
               consent_until = excluded.consent_until""",
        (acc["alias"], acc["bank"], acc.get("name", ""), acc.get("currency", ""),
         acc.get("iban_masked", "-"), acc.get("valid_until") or None))
    conn.commit()
