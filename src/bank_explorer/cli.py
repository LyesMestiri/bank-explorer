"""Command-line interface.

Output policy: never print transaction details, balances or full account
numbers. Commands report counts, aliases, masked IBANs and errors only.
"""
from __future__ import annotations

import argparse
import re
import secrets
import sys
import urllib.parse
from collections import Counter
from datetime import date, datetime, timedelta, timezone

from . import store
from .api import ApiError, Client
from .config import all_accounts, load_config, load_state, save_state


def _client(cfg) -> Client:
    return Client(cfg.application_id, cfg.private_key)


def _mask(iban: str | None) -> str:
    return f"****{iban[-4:]}" if iban and len(iban) >= 4 else "-"


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "compte"


def _days_left(valid_until: str) -> int:
    # Drop fractional seconds: Python < 3.11 only parses 3 or 6 digits.
    text = re.sub(r"\.\d+", "", valid_until.replace("Z", "+00:00"))
    end = datetime.fromisoformat(text)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    return (end - datetime.now(timezone.utc)).days


# --- commands ----------------------------------------------------------

def cmd_banks(cfg, args) -> int:
    banks = _client(cfg).aspsps(args.country or cfg.country)
    needle = (args.search or "").lower()
    names = sorted({b.get("name", "") for b in banks if needle in b.get("name", "").lower()})
    print("\n".join(names) if names else "No matching bank.")
    return 0


def cmd_auth_start(cfg, args) -> int:
    state = load_state(cfg.state_file)
    token = secrets.token_urlsafe(24)
    valid_until = (datetime.now(timezone.utc) + timedelta(days=args.days)).isoformat(
        timespec="seconds")
    resp = _client(cfg).start_auth(args.bank, args.country or cfg.country,
                                   cfg.redirect_url, token, valid_until)
    state["pending"][token] = {"bank": args.bank, "country": args.country or cfg.country}
    save_state(cfg.state_file, state)
    print("Open this link, approve access in your bank's app, then run:")
    print('  bank-explorer auth finish "<address you landed on>"\n')
    print(resp["url"])
    return 0


def cmd_auth_finish(cfg, args) -> int:
    state = load_state(cfg.state_file)
    query = urllib.parse.parse_qs(urllib.parse.urlparse(args.redirect).query)
    if "error" in query:
        print(f"Bank returned an error: {query['error'][0]}", file=sys.stderr)
        return 1
    code, token = query.get("code", [None])[0], query.get("state", [None])[0]
    if not code or token not in state["pending"]:
        print("Missing code or unknown state: run 'auth start' again.", file=sys.stderr)
        return 1
    pending = state["pending"].pop(token)
    resp = _client(cfg).create_session(code)

    taken = {a["alias"] for a in all_accounts(state)}
    accounts = []
    for i, acc in enumerate(resp.get("accounts", []), start=1):
        alias = f"{_slug(pending['bank'])}-{i}"
        while alias in taken:
            alias += "b"
        taken.add(alias)
        iban = (acc.get("account_id") or {}).get("iban")
        accounts.append({
            "uid": acc["uid"],
            "alias": alias,
            # "name" is often the holder's name; the product is more telling.
            "name": acc.get("product") or acc.get("details") or acc.get("name") or "",
            "currency": acc.get("currency", ""),
            "iban_masked": _mask(iban),
        })
    state["sessions"][resp["session_id"]] = {
        "bank": pending["bank"],
        "country": pending["country"],
        "valid_until": (resp.get("access") or {}).get("valid_until", ""),
        "accounts": accounts,
    }
    save_state(cfg.state_file, state)
    print(f"Session stored: {len(accounts)} account(s).")
    _print_accounts(accounts)
    return 0


def _print_accounts(accounts) -> None:
    for a in accounts:
        print(f"  {a['alias']:<24} {a['iban_masked']:<10} {a['currency']:<4} {a['name']}")


def cmd_accounts(cfg, args) -> int:
    accounts = all_accounts(load_state(cfg.state_file))
    if not accounts:
        print("No account yet: run 'auth start'.")
    _print_accounts(accounts)
    return 0


def cmd_alias(cfg, args) -> int:
    state = load_state(cfg.state_file)
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", args.new):
        print("Alias: lowercase letters, digits and dashes only.", file=sys.stderr)
        return 1
    if any(a["alias"] == args.new for a in all_accounts(state)):
        print(f"Alias already used: {args.new}", file=sys.stderr)
        return 1
    for sess in state["sessions"].values():
        for acc in sess["accounts"]:
            if acc["alias"] == args.old:
                acc["alias"] = args.new
                save_state(cfg.state_file, state)
                store.rename_account(store.connect(cfg.db_path), args.old, args.new)
                print(f"{args.old} -> {args.new}")
                return 0
    print(f"Unknown alias: {args.old}", file=sys.stderr)
    return 1


def cmd_sync(cfg, args) -> int:
    state = load_state(cfg.state_file)
    client = _client(cfg)
    conn = store.connect(cfg.db_path)
    errors = 0
    accounts = all_accounts(state)
    if args.account:
        accounts = [a for a in accounts if a["alias"] in args.account]
        if not accounts:
            print("No matching account.", file=sys.stderr)
            return 1
    if args.diagnose:
        return _diagnose(cfg, client, accounts, args.since)
    for acc in accounts:
        alias = acc["alias"]
        if acc["valid_until"] and _days_left(acc["valid_until"]) < 0:
            print(f"{alias}: consent expired, run 'auth start --bank \"{acc['bank']}\"'")
            errors += 1
            continue
        try:
            n_bal = store.insert_balances(conn, alias, client.balances(acc["uid"]))
            last = store.last_booking_date(conn, alias)
            if args.since:
                start = args.since
                txs = client.transactions(acc["uid"], start)
            elif last and not args.backfill:
                start = (date.fromisoformat(last) - timedelta(days=cfg.overlap_days)).isoformat()
                txs = client.transactions(acc["uid"], start)
            else:
                start, txs = _fetch_deepest(client, acc["uid"], cfg.initial_history_days)
            n_new = store.insert_transactions(conn, alias, txs)
            print(f"{alias}: {n_new} new operation(s) since {start}, {n_bal} balance(s)")
        except ApiError as exc:
            print(f"{alias}: API error {exc.status}", file=sys.stderr)
            errors += 1
    _warn_expiry(cfg, state)
    return 1 if errors else 0


FALLBACK_DAYS = (548, 455, 395, 365, 270, 180, 89)


def _fetch_deepest(client, uid: str, max_days: int):
    """Ask for the longest history the bank accepts: try max_days, then
    shorter steps on each client error (banks reject too-old date_from)."""
    depths = [max_days] + [d for d in FALLBACK_DAYS if d < max_days]
    for i, days in enumerate(depths):
        start = (date.today() - timedelta(days=days)).isoformat()
        try:
            return start, client.transactions(uid, start)
        except ApiError as exc:
            if not 400 <= exc.status < 500 or i == len(depths) - 1:
                raise
    raise AssertionError("unreachable")


def _diagnose(cfg, client, accounts, since) -> int:
    """Report what the API returns, without storing or printing any content:
    counts per status, returned date range, and how many rows would be kept."""
    start = since or (date.today() - timedelta(days=cfg.initial_history_days)).isoformat()
    for acc in accounts:
        try:
            txs = client.transactions(acc["uid"], start)
        except ApiError as exc:
            print(f"{acc['alias']}: API error {exc.status} for date_from={start}")
            continue
        statuses = Counter(t.get("status") or "none" for t in txs)
        dates = sorted(d for d in (t.get("booking_date") or t.get("value_date") for t in txs) if d)
        kept = sum(1 for t in txs if store.normalize_transaction(t))
        no_ref = sum(1 for t in txs if not (t.get("entry_reference") or t.get("transaction_id")))
        span = f"{dates[0]} .. {dates[-1]}" if dates else "no dated row"
        print(f"{acc['alias']}: asked from {start}, got {len(txs)} row(s), {span}")
        print(f"  statuses: {dict(statuses)}  kept: {kept}  without bank reference: {no_ref}")
    return 0


def _warn_expiry(cfg, state) -> None:
    for sess in state["sessions"].values():
        if sess.get("valid_until"):
            left = _days_left(sess["valid_until"])
            if 0 <= left <= cfg.renew_warning_days:
                print(f"Warning: consent for {sess['bank']} expires in {left} day(s).")


def cmd_status(cfg, args) -> int:
    state = load_state(cfg.state_file)
    if not state["sessions"]:
        print("No session.")
    for sess in state["sessions"].values():
        vu = sess.get("valid_until") or "?"
        left = _days_left(vu) if sess.get("valid_until") else None
        flag = "EXPIRED" if left is not None and left < 0 else (
            "renew soon" if left is not None and left <= cfg.renew_warning_days else "ok")
        print(f"{sess['bank']:<28} {len(sess['accounts'])} account(s)  "
              f"until {vu[:10]}  ({left} days, {flag})")
    return 0


def cmd_export_csv(cfg, args) -> int:
    paths = store.export_csv(store.connect(cfg.db_path), cfg.data_dir / "csv")
    print(f"{len(paths)} CSV file(s) written under {cfg.data_dir / 'csv'}")
    return 0


# --- entry point -------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="bank-explorer", description=__doc__.splitlines()[0])
    p.add_argument("--config", help="path to config.toml")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("banks", help="list covered banks")
    s.add_argument("--country")
    s.add_argument("--search")
    s.set_defaults(func=cmd_banks)

    auth = sub.add_parser("auth", help="grant or renew access to a bank")
    asub = auth.add_subparsers(dest="auth_command", required=True)
    s = asub.add_parser("start", help="get the approval link")
    s.add_argument("--bank", required=True, help="exact name from 'banks'")
    s.add_argument("--country")
    s.add_argument("--days", type=int, default=180, help="consent length (max 180)")
    s.set_defaults(func=cmd_auth_start)
    s = asub.add_parser("finish", help="store the session from the redirect address")
    s.add_argument("redirect", help="full address you landed on after approval")
    s.set_defaults(func=cmd_auth_finish)

    sub.add_parser("accounts", help="list accounts").set_defaults(func=cmd_accounts)

    s = sub.add_parser("alias", help="rename an account")
    s.add_argument("old")
    s.add_argument("new")
    s.set_defaults(func=cmd_alias)

    s = sub.add_parser("sync", help="fetch balances and transactions")
    s.add_argument("--since", help="YYYY-MM-DD, overrides the automatic start date")
    s.add_argument("--account", action="append", help="only this alias (repeatable)")
    s.add_argument("--backfill", action="store_true",
                   help="fetch the longest history the bank accepts, even if already synced")
    s.add_argument("--diagnose", action="store_true",
                   help="count what the API returns, store and print nothing else")
    s.set_defaults(func=cmd_sync)

    sub.add_parser("status", help="consent expiry dates").set_defaults(func=cmd_status)
    sub.add_parser("export-csv", help="write one CSV per account and year").set_defaults(
        func=cmd_export_csv)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = load_config(args.config)
    try:
        return args.func(cfg, args)
    except ApiError as exc:
        print(f"API error {exc.status}: {exc.body[:300]}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
