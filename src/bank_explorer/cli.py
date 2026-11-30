"""Command-line interface.

Output policy: never print transaction details, balances or full account
numbers. Commands report counts, aliases, masked IBANs and errors only.
"""
from __future__ import annotations

import argparse
import os
import sys

from . import store
from .api import ApiError, Client
from .config import load_config, load_state
from .services import accounts as accounts_service
from .services import auth as auth_service
from .services import demo as demo_service
from .services import doctor as doctor_service
from .services import runs as runs_service
from .services import status as status_service
from .services import sync as sync_service


def _client(cfg) -> Client:
    return Client(cfg.application_id, cfg.private_key)


# --- commands ----------------------------------------------------------

def cmd_banks(cfg, args) -> int:
    banks = _client(cfg).aspsps(args.country or cfg.country)
    needle = (args.search or "").lower()
    names = sorted({b.get("name", "") for b in banks if needle in b.get("name", "").lower()})
    print("\n".join(names) if names else "No matching bank.")
    return 0


def cmd_auth_start(cfg, args) -> int:
    url = auth_service.start(cfg, _client(cfg), args.bank, args.country, args.days)
    print("Open this link, approve access in your bank's app, then run:")
    print('  bank-explorer auth finish "<address you landed on>"\n')
    print(url)
    return 0


def cmd_auth_finish(cfg, args) -> int:
    try:
        code, token = auth_service.parse_redirect(args.redirect)
        conn = store.connect(cfg.db_path)
        try:
            result = auth_service.finish(cfg, _client(cfg), code, token, conn)
        finally:
            conn.close()
    except auth_service.AuthError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"Session stored: {len(result.accounts)} account(s), "
          f"{len(result.kept)} alias(es) kept from the previous consent.")
    _print_accounts(result.accounts)
    return 0


def _print_accounts(accounts) -> None:
    for a in accounts:
        print(f"  {a['alias']:<24} {a['iban_masked']:<10} {a['currency']:<4} {a['name']}")


def cmd_accounts(cfg, args) -> int:
    accounts = accounts_service.list_accounts(cfg.state_file)
    if not accounts:
        print("No account yet: run 'auth start'.")
    _print_accounts(accounts)
    return 0


def cmd_alias(cfg, args) -> int:
    try:
        accounts_service.rename(cfg.state_file, store.connect(cfg.db_path), args.old, args.new)
    except accounts_service.AccountError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"{args.old} -> {args.new}")
    return 0


def cmd_sync(cfg, args) -> int:
    client = _client(cfg)
    try:
        if args.diagnose:
            state = load_state(cfg.state_file)
            accounts = sync_service.select_accounts(state, args.account)
            return _print_diagnosis(sync_service.diagnose(cfg, client, accounts, args.since))
        report = runs_service.run_sync(cfg, client, "cli", args.account, args.since, args.backfill)
    except sync_service.NoMatchingAccount:
        print("No matching account.", file=sys.stderr)
        return 1
    for r in report.accounts:
        if r.error == "consent expired":
            bank = next(a["bank"] for a in accounts_service.list_accounts(cfg.state_file)
                        if a["alias"] == r.alias)
            print(f"{r.alias}: consent expired, run 'auth start --bank \"{bank}\"'")
        elif r.error:
            print(f"{r.alias}: {r.error}", file=sys.stderr)
        else:
            print(f"{r.alias}: {r.new_operations} new operation(s) since {r.since}, "
                  f"{r.balances} balance(s)")
    for bank, left in report.expiring:
        print(f"Warning: consent for {bank} expires in {left} day(s).")
    if report.logos_saved:
        print(f"{report.logos_saved} bank logo(s) saved for the viewer.")
    return 1 if report.errors else 0


def _print_diagnosis(results) -> int:
    for d in results:
        if d.error_status is not None:
            print(f"{d.alias}: API error {d.error_status} for date_from={d.asked_from}")
            continue
        print(f"{d.alias}: asked from {d.asked_from}, got {d.rows} row(s), {d.span}")
        print(f"  statuses: {d.statuses}  kept: {d.kept}  "
              f"without bank reference: {d.without_ref}")
    return 0


def cmd_status(cfg, args) -> int:
    state = load_state(cfg.state_file)
    if not state["sessions"]:
        print("No session.")
    for c in status_service.consent_statuses(state, cfg.renew_warning_days):
        print(f"{c.bank:<28} {c.n_accounts} account(s)  "
              f"until {(c.valid_until or '?')[:10]}  ({c.days_left} days, {c.flag})")
    return 0


def cmd_demo(cfg, args) -> int:
    """Fictitious database in a separate directory. Reads no config, no key, no real data."""
    from pathlib import Path
    target = Path(args.data_dir).expanduser()
    try:
        counts = demo_service.generate(target, seed=args.seed)
    except demo_service.NotADemoDirectory as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"Demo database written in {target}: {len(counts)} account(s), "
          f"{sum(counts.values())} fictitious operation(s).")
    return 0


def cmd_web(cfg, args) -> int:
    """Local viewer, bound to 127.0.0.1 (no --host option; inside the Docker image only, it
    listens on the container interface and the host publishes the port on 127.0.0.1)."""
    from pathlib import Path

    try:
        import uvicorn

        from .web import create_app
        from .web.setup import SetupOptions, serves_redirect
    except ModuleNotFoundError:
        print("The viewer needs the optional web dependencies: uv sync --extra web",
              file=sys.stderr)
        return 1
    setup = None
    if args.setup:
        if args.data_dir:
            print("--setup uses the data directory of the config: drop --data-dir.", file=sys.stderr)
            return 1
        from .config import DEFAULT_CONFIG, _path
        cfg = load_config(args.config)
        config_path = _path(args.config or os.environ.get("BANK_EXPLORER_CONFIG", DEFAULT_CONFIG))
        db_path = cfg.db_path
        if not (args.tls_cert or args.tls_key):  # [web] in the config, unless given here
            args.tls_cert, args.tls_key = cfg.tls_cert, cfg.tls_key
    tls = bool(args.tls_cert or args.tls_key)
    if tls and not (args.tls_cert and args.tls_key):
        print("TLS needs both a certificate and its key (--tls-cert/--tls-key or [web] in the config).",
              file=sys.stderr)
        return 1
    if tls and not all(Path(p).expanduser().is_file() for p in (args.tls_cert, args.tls_key)):
        print("TLS certificate or key file not found.", file=sys.stderr)
        return 1
    elif args.data_dir:
        db_path = Path(args.data_dir).expanduser() / "bank-explorer.db"
    else:
        cfg = load_config(args.config)
        db_path = cfg.db_path
    categories = _categories_path(cfg, args)
    port = args.port
    if port is None:
        port = 8765
        if args.setup and tls:  # serve the registered redirect URL itself when possible
            import urllib.parse
            port = urllib.parse.urlparse(cfg.redirect_url).port or 8443
    if args.setup:
        auto = serves_redirect(cfg.redirect_url, tls, port)
        client = _client(cfg)
        store.connect(db_path).close()  # a first setup may come before any sync
        runs_service.Scheduler(cfg, client).start()  # daily sync, if a time is set on the page
        setup = SetupOptions(cfg, config_path, client, auto_callback=auto, scheduler_active=True)
    if not db_path.exists():
        print("No database in that directory: run 'sync' or 'demo' first.", file=sys.stderr)
        return 1
    statements_dir = Path(args.statements_dir).expanduser() if args.statements_dir else None
    if statements_dir and not statements_dir.is_dir():
        print("--statements-dir is not a directory.", file=sys.stderr)
        return 1
    bind = "127.0.0.1"
    if args.container:
        # Inside a container the app must listen on its own interface for the published
        # port to reach it; the compose file publishes that port on the host's 127.0.0.1.
        if os.environ.get("BANK_EXPLORER_IN_CONTAINER") != "1":
            print("--container is only for the Docker image.", file=sys.stderr)
            return 1
        bind = "0.0.0.0"
    scheme, host = ("https", "localhost") if tls else ("http", "127.0.0.1")
    print(f"Viewer on {scheme}://{host}:{port}  (Ctrl+C to stop)")
    if setup:
        print("Setup pages on: bank consent, aliases, scheduled sync."
              + (" Bank redirect served here." if setup.auto_callback
                 else " Bank redirect not served here: paste the address on the page."))
    ssl = {"ssl_certfile": str(Path(args.tls_cert).expanduser()),
           "ssl_keyfile": str(Path(args.tls_key).expanduser())} if tls else {}
    uvicorn.run(create_app(db_path, statements_dir, setup=setup, categories=categories),
                host=bind, port=port,
                access_log=False, log_level="warning", **ssl)
    return 0


def _categories_path(cfg, args):
    """Rules file for the salary and fee charts: --categories, else next to the database
    given by --data-dir (the demo writes its rules there), else the config's [web]
    categories (default: categories.toml beside config.toml)."""
    from pathlib import Path
    if getattr(args, "categories", None):
        return Path(args.categories).expanduser()
    if getattr(args, "data_dir", None) and not getattr(args, "setup", False):
        return Path(args.data_dir).expanduser() / "categories.toml"
    return (cfg or load_config(args.config)).categories


def cmd_categories_check(cfg, args) -> int:
    """Per rule: how many operations it takes and the years they span. Counts only:
    no label, no amount."""
    from pathlib import Path

    from .categories import RulesError, load
    from .services import charts as charts_service

    path = _categories_path(cfg, args)
    if not path.is_file():
        print("No rules file: see categories.example.toml.", file=sys.stderr)
        return 1
    try:
        rules = load(path)
    except RulesError as exc:
        print(f"Rules file unusable: {exc}", file=sys.stderr)
        return 1
    db_path = (Path(args.data_dir).expanduser() / "bank-explorer.db" if args.data_dir
               else (cfg or load_config(args.config)).db_path)
    if not db_path.exists():
        print("No database: run 'sync' or 'demo' first.", file=sys.stderr)
        return 1
    conn = store.connect_readonly(db_path)
    try:
        stats = charts_service.rule_counts(conn, rules)
        total = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    finally:
        conn.close()
    for s in stats:
        years = f"{s['first']}-{s['last']}" if s["operations"] else "-"
        print(f"rule {s['rule']:>2}  {s['category']:<8} {s['operations']:>5} op.  {years:<9}  {s['series']}")
    unused = [s["rule"] for s in stats if not s["operations"]]
    print(f"{sum(s['operations'] for s in stats)} of {total} operations classified."
          + (f" Unused rule(s): {', '.join(map(str, unused))}." if unused else ""))
    return 0


def cmd_statements_check(cfg, args) -> int:
    """Parse PDF statements and report OK / REJECTED per file. Prints period and counts
    only: no label, no amount, and file names with long digit runs (account numbers) masked."""
    import re
    from pathlib import Path
    try:
        from .statements import bnp
    except ModuleNotFoundError:
        print("PDF support needs the optional dependency: uv sync --extra pdf", file=sys.stderr)
        return 1
    from .statements.model import StatementError

    files: list[Path] = []
    for raw in args.paths:
        p = Path(raw).expanduser()
        files += sorted(p.rglob("*.pdf")) if p.is_dir() else [p]
    from collections import defaultdict

    from .statements.chain import check_chain
    ok = 0
    groups = defaultdict(list)  # (folder, kind) -> statements, for the chain check
    for f in files:
        name = re.sub(r"\d{10,}", "<N>", f.name)
        try:
            st = bnp.parse(f)
        except StatementError as exc:
            print(f"REJECTED  {name}  ({exc})")
            continue
        ok += 1
        groups[(f.parent, st.kind)].append(st)
        print(f"OK        {name}  {st.kind}  {st.period_start}..{st.period_end}  "
              f"{len(st.operations)} operation(s)")
    print(f"{len(files)} file(s): {ok} OK, {len(files) - ok} rejected.")
    issues = 0
    for (folder, kind), sts in groups.items():
        for issue in check_chain(sts):
            issues += 1
            print(f"CHAIN     {kind}: {issue}")
    print(f"Chain between consecutive statements: {issues} issue(s).")
    return 0 if ok == len(files) and not issues else 1


def cmd_statements_plan(cfg, args) -> int:
    """Parse statements and show how overlapping ones would be stitched (dates and counts only)."""
    from collections import defaultdict
    from pathlib import Path
    try:
        from .statements import bnp
    except ModuleNotFoundError:
        print("PDF support needs the optional dependency: uv sync --extra pdf", file=sys.stderr)
        return 1
    from .statements.model import StatementError
    from .statements.timeline import stitch

    files: list[Path] = []
    for raw in args.paths:
        p = Path(raw).expanduser()
        files += sorted(p.rglob("*.pdf")) if p.is_dir() else [p]
    groups, rejected = defaultdict(list), 0
    for f in files:
        try:
            st = bnp.parse(f)
        except StatementError:
            rejected += 1
            continue
        groups[(f.parent.name, st.kind)].append(st)
    problems = rejected
    print(f"{len(files)} file(s), {rejected} rejected by the parser.")
    for (folder, kind), sts in sorted(groups.items()):
        plan = stitch(sts)
        modes = defaultdict(int)
        for piece in plan.pieces:
            modes[piece.mode] += 1
        n_ops = sum(len(p.operations) for p in plan.pieces)
        first, last = plan.pieces[0].statement, plan.pieces[-1].statement
        print(f"[{folder} / {kind}] {len(sts)} statement(s) -> {len(plan.pieces)} kept "
              f"({dict(modes)}), {n_ops} operation(s), {first.period_start}..{last.period_end}")
        for a, b in plan.gaps:
            print(f"  GAP        no statement between {a} and {b}")
        for st in plan.redundant:
            print(f"  REDUNDANT  {st.period_start}..{st.period_end} (already covered)")
        for st, why in plan.unresolved:
            print(f"  UNRESOLVED {st.period_start}..{st.period_end}: {why}")
        problems += len(plan.gaps) + len(plan.unresolved)
    return 1 if problems else 0


def cmd_statements_import(cfg, args) -> int:
    """Import PDF statements into the database (idempotent). Prints counts and dates only."""
    from pathlib import Path
    try:
        from .services import statement_import as si
    except ModuleNotFoundError:
        print("PDF support needs the optional dependency: uv sync --extra pdf", file=sys.stderr)
        return 1
    db_path = (Path(args.data_dir).expanduser() / "bank-explorer.db" if args.data_dir
               else load_config(args.config).db_path)
    loaded, report = si.load([Path(p).expanduser() for p in args.paths])
    conn = store.connect(db_path)
    try:
        si.run(conn, args.account, loaded, report, args.bank, args.name, args.dry_run)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    finally:
        conn.close()
    m = report.merge
    print(f"{'DRY RUN, nothing written. ' if args.dry_run else ''}"
          f"{report.files} file(s): {report.rejected} rejected, {report.same_file} identical copy(ies) skipped.")
    print(f"Statements: {report.statements_imported} imported, {report.already_imported} already imported, "
          f"{report.redundant} redundant.")
    print(f"Operations: {report.operations_read} read, {m.exact + m.near} merged with the API "
          f"({m.exact} same day, {m.near} close day), {report.operations_kept} kept.")
    if m.unmatched_in_api_range:
        print(f"Note: {m.unmatched_in_api_range} statement operation(s) inside the API period have no API twin.")
    for a, b in report.gaps:
        print(f"GAP        no statement between {a} and {b}")
    for a, b, why in report.unresolved:
        print(f"UNRESOLVED {a}..{b}: {why}")
    return 1 if report.rejected or report.unresolved else 0


def cmd_backup(cfg, args) -> int:
    """Consistent copy of the database (safe while the app runs), older copies rotated."""
    from pathlib import Path

    from .services import backup as backup_service
    if args.data_dir:
        db_path = Path(args.data_dir).expanduser() / "bank-explorer.db"
        dest = Path(args.dest).expanduser() if args.dest else db_path.parent / "backups"
        keep = args.keep or backup_service.DEFAULT_KEEP
    else:
        cfg = load_config(args.config)
        db_path, dest = cfg.db_path, Path(args.dest).expanduser() if args.dest else cfg.backups
        keep = args.keep or cfg.backup_keep
    try:
        path = backup_service.backup(db_path, dest, keep)
    except backup_service.BackupError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"Backup written: {path.name} ({len(backup_service.existing(dest))} kept in {dest})")
    return 0


def cmd_doctor(cfg, args) -> int:
    from .config import DEFAULT_CONFIG, _path
    config_path = _path(args.config or os.environ.get("BANK_EXPLORER_CONFIG", DEFAULT_CONFIG))
    checks = doctor_service.run(cfg, config_path, None if args.offline else _client(cfg))
    for c in checks:
        print(f"{'OK     ' if c.ok else 'PROBLEM'}  {c.name}" + ("" if c.ok else f"  -> {c.hint}"))
    problems = sum(1 for c in checks if not c.ok)
    print(f"{len(checks) - problems} OK, {problems} problem(s).")
    return 1 if problems else 0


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

    s = sub.add_parser("demo", help="generate a fictitious database for development")
    s.add_argument("--data-dir", default="~/bank-explorer-demo",
                   help="separate directory (default ~/bank-explorer-demo)")
    s.add_argument("--seed", type=int, default=42)
    s.set_defaults(func=cmd_demo, needs_config=False)

    s = sub.add_parser("web", help="local read-only viewer on 127.0.0.1")
    s.add_argument("--data-dir", help="directory holding the database "
                   "(default: data_dir from the config; use the demo directory to try it)")
    s.add_argument("--port", type=int, help="default 8765; with --setup and TLS, the port of "
                   "the redirect URL, so the bank's redirect lands on this app")
    s.add_argument("--statements-dir", help="enables the import page: only folders under this "
                   "directory can be imported (default: import disabled, viewer stays read-only)")
    s.add_argument("--setup", action="store_true", help="enables the setup pages (bank consent, "
                   "aliases): reads the config and state.json, signs API requests")
    s.add_argument("--tls-cert", help="serve HTTPS with this certificate (e.g. made by mkcert); "
                   "with --setup, defaults to tls_cert in the [web] section of the config")
    s.add_argument("--tls-key", help="private key of that certificate")
    s.add_argument("--container", action="store_true", help=argparse.SUPPRESS)  # Docker image only
    s.add_argument("--categories", help="rules file for the salary and fee charts (default: "
                   "categories.toml next to the config, or in --data-dir)")
    s.set_defaults(func=cmd_web, needs_config=False)

    ct = sub.add_parser("categories", help="salary and fee rules (categories.toml)")
    ctsub = ct.add_subparsers(dest="categories_command", required=True)
    s = ctsub.add_parser("check", help="operations taken by each rule (counts and years only)")
    s.add_argument("--categories", help="rules file (default: next to the config, or in --data-dir)")
    s.add_argument("--data-dir", help="directory holding the database (default: from the config)")
    s.set_defaults(func=cmd_categories_check, needs_config=False)

    st = sub.add_parser("statements", help="PDF bank statements (needs the 'pdf' extra)")
    stsub = st.add_subparsers(dest="statements_command", required=True)
    s = stsub.add_parser("check", help="parse and reconcile PDFs; prints OK / REJECTED only")
    s.add_argument("paths", nargs="+", help="PDF files or directories")
    s.set_defaults(func=cmd_statements_check, needs_config=False)
    s = stsub.add_parser("plan", help="show how overlapping statements are stitched (dates only)")
    s.add_argument("paths", nargs="+", help="PDF files or directories")
    s.set_defaults(func=cmd_statements_plan, needs_config=False)

    s = stsub.add_parser("import", help="import PDF statements into the database (idempotent)")
    s.add_argument("paths", nargs="+", help="PDF files or directories (give the whole folder each time)")
    s.add_argument("--account", required=True, help="account alias in the database")
    s.add_argument("--bank", help="bank name, to create the account if it does not exist")
    s.add_argument("--name", help="account name, when creating it")
    s.add_argument("--data-dir", help="directory holding the database (default: from the config)")
    s.add_argument("--dry-run", action="store_true", help="compute and report, write nothing")
    s.set_defaults(func=cmd_statements_import, needs_config=False)

    s = sub.add_parser("backup", help="consistent copy of the database, older copies rotated")
    s.add_argument("dest", nargs="?", help="directory (default: backup_dir from the config, "
                   "or <data_dir>/backups)")
    s.add_argument("--keep", type=int, help="number of copies kept (default 14)")
    s.add_argument("--data-dir", help="directory holding the database (default: from the config)")
    s.set_defaults(func=cmd_backup, needs_config=False)

    s = sub.add_parser("doctor", help="check config, permissions, database, API (OK/problem only)")
    s.add_argument("--offline", action="store_true", help="skip the API call")
    s.set_defaults(func=cmd_doctor)

    sub.add_parser("status", help="consent expiry dates").set_defaults(func=cmd_status)
    sub.add_parser("export-csv", help="write one CSV per account and year").set_defaults(
        func=cmd_export_csv)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = load_config(args.config) if getattr(args, "needs_config", True) else None
    try:
        return args.func(cfg, args)
    except ApiError as exc:
        print(f"API error {exc.status}: {exc.body[:300]}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
