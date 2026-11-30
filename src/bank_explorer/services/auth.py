"""Bank consent: start (approval link) and finish (store the session).

Shared by the CLI and the web setup pages. Results carry aliases, masked
IBANs and dates only. Session identifiers stay in state.json.

Renewing a bank's consent keeps the existing aliases: the accounts of the new
session are matched to the previous ones of the same bank (masked IBAN,
currency, product name), so the history stays on one alias.
"""
from __future__ import annotations

import secrets
import sqlite3
import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from ..config import Config, all_accounts, load_state, save_state
from . import accounts as accounts_service

PENDING_TTL = 30 * 60  # seconds: an approval link left unused is forgotten after this
MAX_DAYS = 180


class AuthError(Exception):
    """Message is fixed text, safe to show."""


@dataclass
class FinishResult:
    bank: str
    valid_until: str
    accounts: list[dict]  # alias, name, currency, iban_masked
    kept: list[str] = field(default_factory=list)  # aliases carried over from a previous consent
    new: list[str] = field(default_factory=list)


def start(cfg: Config, client, bank: str, country: str | None = None,
          days: int = MAX_DAYS, redirect_url: str | None = None) -> str:
    """Return the approval link. The state token links it to the pending entry."""
    country = country or cfg.country
    days = max(1, min(days, MAX_DAYS))
    state = load_state(cfg.state_file)
    now = time.time()
    state["pending"] = {t: p for t, p in state["pending"].items()
                        if now - p.get("created", now) < PENDING_TTL}
    token = secrets.token_urlsafe(24)
    valid_until = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat(timespec="seconds")
    resp = client.start_auth(bank, country, redirect_url or cfg.redirect_url, token, valid_until)
    state["pending"][token] = {"bank": bank, "country": country, "created": now}
    save_state(cfg.state_file, state)
    return resp["url"]


def parse_redirect(address: str) -> tuple[str, str]:
    """(code, state token) from the address the bank sent the browser to."""
    query = urllib.parse.parse_qs(urllib.parse.urlparse(address.strip()).query)
    if "error" in query:
        raise AuthError("The bank refused or the approval was cancelled.")
    code, token = query.get("code", [""])[0], query.get("state", [""])[0]
    if not code or not token:
        raise AuthError("This address has no approval code: copy the full address bar.")
    return code, token


def _key(acc: dict) -> tuple:
    return (acc.get("iban_masked", "-"), acc.get("currency", ""), acc.get("name", ""))


def finish(cfg: Config, client, code: str, token: str,
           conn: sqlite3.Connection | None = None) -> FinishResult:
    state = load_state(cfg.state_file)
    pending = state["pending"].get(token)
    if pending is None or time.time() - pending.get("created", time.time()) >= PENDING_TTL:
        state["pending"].pop(token, None)
        save_state(cfg.state_file, state)
        raise AuthError("Unknown or expired approval: start again.")
    resp = client.create_session(code)  # an API error leaves the pending entry for a retry
    state["pending"].pop(token)
    bank = pending["bank"]

    # Previous accounts of the same bank, by match key; ambiguous keys are not reused.
    previous: dict[tuple, list[tuple[str, dict]]] = {}
    for sid, sess in state["sessions"].items():
        if sess["bank"] == bank:
            for acc in sess["accounts"]:
                previous.setdefault(_key(acc), []).append((sid, acc))

    fresh = accounts_service.build_accounts(bank, resp.get("accounts", []), set())
    taken = {a["alias"] for a in all_accounts(state)}
    result = FinishResult(bank, (resp.get("access") or {}).get("valid_until", ""), fresh)
    reused: list[tuple[str, dict]] = []
    fresh_keys = [_key(a) for a in fresh]
    for acc in fresh:
        match = previous.get(_key(acc), [])
        if len(match) == 1 and fresh_keys.count(_key(acc)) == 1:
            sid, old = match[0]
            acc["alias"] = old["alias"]
            reused.append((sid, old))
            result.kept.append(acc["alias"])
    for acc in fresh:
        if acc["alias"] in result.kept:
            continue
        base = accounts_service.slug(bank)
        i, alias = 1, f"{base}-1"
        while alias in taken:
            i += 1
            alias = f"{base}-{i}"
        acc["alias"] = alias
        taken.add(alias)
        result.new.append(alias)

    # The old session keeps only the accounts that were not carried over; dropped when empty.
    for sid, old in reused:
        state["sessions"][sid]["accounts"].remove(old)
    state["sessions"] = {sid: s for sid, s in state["sessions"].items() if s["accounts"]}
    state["sessions"][resp["session_id"]] = {
        "bank": bank, "country": pending["country"],
        "valid_until": result.valid_until, "accounts": fresh,
    }
    save_state(cfg.state_file, state)
    if conn is not None:
        for acc in fresh:
            accounts_service.mirror(conn, {**acc, "bank": bank, "valid_until": result.valid_until})
    return result
