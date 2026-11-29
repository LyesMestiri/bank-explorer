"""Local web viewer: server-rendered, read-only, bound to 127.0.0.1.

It reads the SQLite database through a read-only connection and never touches
the config, the key or state.json. Assets are served from this package.
"""
from __future__ import annotations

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


def create_app(db_path: Path) -> FastAPI:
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

    return app
