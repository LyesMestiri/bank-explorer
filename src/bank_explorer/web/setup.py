"""Setup pages (bank consent, aliases). Off unless the viewer runs with --setup.

This is the only part of the web app that reads the config and state.json and
signs API requests. It never displays the private key, the full application ID
or a session identifier; API errors are reduced to their HTTP status.
"""
from __future__ import annotations

import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from .. import store
from ..api import ApiError
from ..config import Config, all_accounts, load_state
from ..services import accounts as accounts_service
from ..services import auth as auth_service
from ..services import doctor as doctor_service
from ..services import runs as runs_service
from ..services.status import consent_statuses


@dataclass
class SetupOptions:
    cfg: Config
    config_path: Path
    client: object  # api.Client (a fake one in tests)
    auto_callback: bool = False  # the app itself serves the registered redirect URL
    scheduler_active: bool = False  # the daily-sync thread runs in this process
    _banks: list[str] = field(default_factory=list)


def callback_path(redirect_url: str) -> str:
    return urllib.parse.urlparse(redirect_url).path or "/callback"


def serves_redirect(redirect_url: str, tls: bool, port: int) -> bool:
    """True when the registered redirect URL points at this very server."""
    u = urllib.parse.urlparse(redirect_url)
    return (tls and u.scheme == "https" and u.hostname in ("localhost", "127.0.0.1")
            and (u.port or 443) == port)


def _api_call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except ApiError as exc:
        raise HTTPException(502, f"Erreur de l'API (HTTP {exc.status}).") from None
    except OSError:
        raise HTTPException(502, "API injoignable (réseau).") from None
    except auth_service.AuthError:
        raise
    except Exception:  # unreadable key, bad config...: say nothing about why
        raise HTTPException(500, "Requête impossible à signer : lance 'bank-explorer doctor'.") from None


def register(app: FastAPI, templates: Jinja2Templates, opts: SetupOptions | None,
             form_of: Callable[[Request], Awaitable[dict[str, str]]], csrf_token: str) -> None:

    def need() -> SetupOptions:
        if opts is None:
            raise HTTPException(404, "Réglages désactivés")
        return opts

    def bank_names(o: SetupOptions) -> list[str]:
        if not o._banks:
            try:
                o._banks = sorted({b.get("name", "") for b in o.client.aspsps(o.cfg.country)} - {""})
            except Exception:  # the page still works; the field accepts a typed name
                return []
        return o._banks

    def finish(o: SetupOptions, code: str, token: str) -> auth_service.FinishResult:
        conn = store.connect(o.cfg.db_path)
        try:
            return _api_call(auth_service.finish, o.cfg, o.client, code, token, conn)
        finally:
            conn.close()

    def done_page(request: Request, result=None, error: str | None = None):
        return templates.TemplateResponse(request, "setup_done.html",
                                          {"result": result, "error": error},
                                          status_code=400 if error else 200)

    @app.get("/setup", response_class=HTMLResponse)
    def setup_page(request: Request, renamed: str | None = None, saved: str | None = None):
        if opts is None:
            return templates.TemplateResponse(request, "setup.html", {"enabled": False})
        o = opts
        state = load_state(o.cfg.state_file)
        app_id = o.cfg.application_id
        conn = store.connect(o.cfg.db_path)
        try:
            sync_time = runs_service.get_setting(conn, "sync_time")
            recent = runs_service.recent(conn)
        finally:
            conn.close()
        return templates.TemplateResponse(request, "setup.html", {
            "enabled": True, "token": csrf_token, "renamed": renamed, "saved": saved,
            "sync_time": sync_time, "runs": recent, "scheduler": o.scheduler_active,
            "checks": doctor_service.run(o.cfg, o.config_path, None),
            "app_id_tail": app_id[-4:] if len(app_id) > 8 else "",
            "redirect_url": o.cfg.redirect_url, "auto": o.auto_callback,
            "consents": consent_statuses(state, o.cfg.renew_warning_days),
            "accounts": sorted(all_accounts(state), key=lambda a: (a["bank"], a["alias"])),
            "banks": bank_names(o), "country": o.cfg.country,
        })

    @app.post("/setup/check", response_class=HTMLResponse)
    async def setup_check(request: Request):
        o = need()
        await form_of(request)
        check = doctor_service.run(o.cfg, o.config_path, o.client)[-1]
        return templates.TemplateResponse(request, "_setup_check.html", {"c": check})

    @app.post("/setup/link", response_class=HTMLResponse)
    async def setup_link(request: Request):
        o = need()
        data = await form_of(request)
        bank = data.get("bank", "").strip()
        names = bank_names(o)
        if not bank or (names and bank not in names):
            raise HTTPException(400, "Banque inconnue : choisis-la dans la liste.")
        url = _api_call(auth_service.start, o.cfg, o.client, bank)
        return templates.TemplateResponse(request, "_setup_link.html", {
            "bank": bank, "url": url, "auto": o.auto_callback, "token": csrf_token})

    @app.post("/setup/finish", response_class=HTMLResponse)
    async def setup_finish(request: Request):
        o = need()
        data = await form_of(request)
        try:
            code, state_token = auth_service.parse_redirect(data.get("redirect", ""))
            return done_page(request, finish(o, code, state_token))
        except auth_service.AuthError as exc:
            return done_page(request, error=_fr(exc))

    @app.post("/setup/alias")
    async def setup_alias(request: Request):
        o = need()
        data = await form_of(request)
        conn = store.connect(o.cfg.db_path)
        try:
            accounts_service.rename(o.cfg.state_file, conn, data.get("old", ""),
                                    data.get("new", "").strip())
        except accounts_service.AccountError as exc:
            raise HTTPException(400, str(exc)) from None
        finally:
            conn.close()
        return RedirectResponse("/setup?renamed=1", status_code=303)

    def runs_fragment(request: Request, o: SetupOptions, refused: bool = False,
                      just_started: bool = False):
        conn = store.connect(o.cfg.db_path)
        try:
            recent = runs_service.recent(conn)
        finally:
            conn.close()
        return templates.TemplateResponse(request, "_runs.html", {
            "runs": recent, "refused": refused,
            # The run row appears a moment after the thread starts: keep polling once.
            "polling": just_started or any(r.running for r in recent)})

    @app.post("/setup/schedule")
    async def setup_schedule(request: Request):
        o = need()
        data = await form_of(request)
        conn = store.connect(o.cfg.db_path)
        try:
            value = data.get("time", "").strip() if data.get("enabled") else None
            runs_service.set_sync_time(conn, value)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        finally:
            conn.close()
        return RedirectResponse("/setup?saved=1", status_code=303)

    @app.post("/setup/sync-now", response_class=HTMLResponse)
    async def setup_sync_now(request: Request):
        o = need()
        await form_of(request)
        started = runs_service.start_in_background(o.cfg, o.client, "manual")
        return runs_fragment(request, o, refused=not started, just_started=started)

    @app.get("/setup/runs", response_class=HTMLResponse)
    def setup_runs(request: Request):
        return runs_fragment(request, need())

    if opts is not None:
        @app.get(callback_path(opts.cfg.redirect_url), response_class=HTMLResponse)
        def bank_callback(request: Request):
            # Safe as a GET: it only completes an approval this app started (state token,
            # single use, 30 min), and the code is useless without the private key.
            try:
                code, state_token = auth_service.parse_redirect(str(request.url))
                return done_page(request, finish(opts, code, state_token))
            except auth_service.AuthError as exc:
                return done_page(request, error=_fr(exc))


FR = {
    "The bank refused or the approval was cancelled.": "La banque a refusé, ou la validation a été annulée.",
    "This address has no approval code: copy the full address bar.":
        "Cette adresse ne contient pas de code de validation : copie toute la barre d'adresse.",
    "Unknown or expired approval: start again.": "Validation inconnue ou expirée (30 min) : recommence.",
}


def _fr(exc: Exception) -> str:
    return FR.get(str(exc), str(exc))
