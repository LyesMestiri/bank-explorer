"""Local web viewer: server-rendered, read-only, bound to 127.0.0.1.

It reads the SQLite database through a read-only connection and never touches
the config, the key or state.json. Assets are served from this package.
"""
from __future__ import annotations

import hmac
import re
import secrets
import urllib.parse
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .. import store
from ..services import viewer
from ..services.status import days_left

HERE = Path(__file__).parent
ALLOWED_HOSTS = ["127.0.0.1", "localhost"]
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
       "connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")


def money(cents: int | None, currency: str = "") -> str:
    if cents is None:
        return "-"
    sign = "-" if cents < 0 else ""
    units, frac = divmod(abs(cents), 100)
    return f"{sign}{units:,}".replace(",", " ") + f",{frac:02d} {currency}".rstrip(" ")


ALIAS_RE = re.compile(r"[a-z0-9][a-z0-9-]*")


def list_folders(root: Path, depth: int = 3) -> list[str]:
    """Folders under root that directly contain PDFs, as paths relative to root."""
    found = []

    def walk(folder: Path, level: int) -> None:
        if any(p.suffix.lower() == ".pdf" for p in folder.iterdir() if p.is_file()):
            found.append(folder.relative_to(root).as_posix() or ".")
        if level < depth:
            for child in sorted(p for p in folder.iterdir() if p.is_dir() and not p.name.startswith(".")):
                walk(child, level + 1)

    walk(root, 0)
    return found


def create_app(db_path: Path, statements_dir: Path | None = None) -> FastAPI:
    """statements_dir enables the import page: only folders under it can be imported.
    Without it the app has no write path at all."""
    csrf_token = secrets.token_urlsafe(32)  # new at each start; only pages served by this app know it
    app = FastAPI(title="bank-explorer", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.filters["money"] = money

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        return response

    def conn():
        if not db_path.exists():
            raise HTTPException(503, "No database yet: run 'sync' (or 'demo').")
        return store.connect_readonly(db_path)

    def page(request: Request, account: str | None, n: int, hide: bool):
        db = conn()
        try:
            if account and not viewer.account_exists(db, account):
                raise HTTPException(404, "Unknown account")
            ops, more = viewer.operations(db, account, n, hide_duplicates=hide)
            summaries = viewer.accounts(db)
        finally:
            db.close()
        ctx = {"account": account, "operations": ops, "more": more, "page": n, "hide": hide,
               "accounts": summaries}
        if request.headers.get("HX-Request") and n > 1:
            return templates.TemplateResponse(request, "_rows.html", ctx)
        return templates.TemplateResponse(request, "operations.html", ctx)

    @app.get("/", response_class=HTMLResponse)
    def accounts_page(request: Request):
        db = conn()
        try:
            summaries = viewer.accounts(db)
        finally:
            db.close()
        left = {a.alias: days_left(a.consent_until) if a.consent_until else None
                for a in summaries}
        return templates.TemplateResponse(
            request, "accounts.html", {"accounts": summaries, "days_left": left})

    @app.get("/operations", response_class=HTMLResponse)
    def all_operations(request: Request, page_n: int = 1, hide: bool = False):
        return page(request, None, max(page_n, 1), hide)

    @app.get("/accounts/{alias}", response_class=HTMLResponse)
    def account_operations(request: Request, alias: str, page_n: int = 1, hide: bool = False):
        return page(request, alias, max(page_n, 1), hide)

    # --- import statements (the only write path; off unless statements_dir is set) -------

    async def form_of(request: Request) -> dict[str, str]:
        origin = request.headers.get("origin")
        if origin and urllib.parse.urlparse(origin).hostname not in ALLOWED_HOSTS:
            raise HTTPException(403, "Origin not allowed")
        data = {k: v[0] for k, v in urllib.parse.parse_qs((await request.body()).decode()).items()}
        if not hmac.compare_digest(data.get("token", ""), csrf_token):
            raise HTTPException(403, "Invalid token")
        return data

    @app.get("/imports", response_class=HTMLResponse)
    def imports_page(request: Request):
        history, known = [], []
        if db_path.exists():
            db = conn()
            try:
                if store.current_version_readonly(db) >= 2:
                    known = [r[0] for r in db.execute("SELECT alias FROM accounts ORDER BY alias")]
                    history = db.execute(
                        """SELECT account, period_start, period_end, n_operations, imported_at
                           FROM imports ORDER BY period_end DESC, id DESC LIMIT 200""").fetchall()
            finally:
                db.close()
        folders = list_folders(statements_dir) if statements_dir and statements_dir.is_dir() else []
        return templates.TemplateResponse(request, "imports.html", {
            "enabled": statements_dir is not None, "folders": folders, "accounts": known,
            "history": history, "token": csrf_token})

    def run_import(data: dict[str, str], dry_run: bool):
        if statements_dir is None:
            raise HTTPException(404, "Import disabled")
        try:
            from ..services import statement_import as si
        except ModuleNotFoundError:
            raise HTTPException(501, "PDF support needs: uv sync --extra pdf") from None
        folder = (statements_dir / data.get("folder", "")).resolve()
        if statements_dir.resolve() not in folder.parents and folder != statements_dir.resolve():
            raise HTTPException(400, "Folder outside the statements directory")
        if not folder.is_dir():
            raise HTTPException(400, "Unknown folder")
        alias = data.get("account", "").strip()
        if not ALIAS_RE.fullmatch(alias):
            raise HTTPException(400, "Account alias: lowercase letters, digits and dashes only")
        loaded, report = si.load([folder])
        write = store.connect(db_path)
        try:
            si.run(write, alias, loaded, report, data.get("bank") or None,
                   data.get("name") or None, dry_run)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        finally:
            write.close()
        return report

    def result(request: Request, data: dict[str, str], dry_run: bool):
        report = run_import(data, dry_run)
        return templates.TemplateResponse(request, "_import_result.html", {
            "r": report, "dry_run": dry_run, "token": csrf_token,
            "form": {k: data.get(k, "") for k in ("folder", "account", "bank", "name")}})

    @app.post("/imports/preview", response_class=HTMLResponse)
    async def import_preview(request: Request):
        data = await form_of(request)
        return result(request, data, True)

    @app.post("/imports/run", response_class=HTMLResponse)
    async def import_run(request: Request):
        data = await form_of(request)
        return result(request, data, False)

    return app
