"""Minimal Enable Banking API client (read-only endpoints only).

Reference: https://enablebanking.com/docs/api/reference/
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

import jwt

API_BASE = "https://api.enablebanking.com"
JWT_LIFETIME = 3600  # seconds; the API accepts at most 24 h


class ApiError(Exception):
    def __init__(self, status: int, body: str):
        super().__init__(f"HTTP {status}: {body[:300]}")
        self.status = status
        self.body = body


def make_jwt(application_id: str, private_key_pem: bytes,
             lifetime: int = JWT_LIFETIME, now: float | None = None) -> str:
    iat = int(time.time() if now is None else now)
    payload = {
        "iss": "enablebanking.com",
        "aud": "api.enablebanking.com",
        "iat": iat,
        "exp": iat + lifetime,
    }
    return jwt.encode(payload, private_key_pem, algorithm="RS256",
                      headers={"kid": application_id})


class Client:
    def __init__(self, application_id: str, private_key_path: Path,
                 base: str = API_BASE, opener: Callable | None = None):
        self.application_id = application_id
        self.private_key_path = Path(private_key_path)
        self.base = base.rstrip("/")
        self._opener = opener or urllib.request.urlopen

    def _headers(self) -> dict:
        token = make_jwt(self.application_id, self.private_key_path.read_bytes())
        return {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def _request(self, method: str, path: str, params: dict | None = None,
                 body: dict | None = None) -> dict:
        url = self.base + path
        if params:
            clean = {k: v for k, v in params.items() if v is not None}
            if clean:
                url += "?" + urllib.parse.urlencode(clean)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers=self._headers())
        try:
            with self._opener(req, timeout=60) as resp:
                text = resp.read().decode()
        except urllib.error.HTTPError as exc:
            raise ApiError(exc.code, exc.read().decode(errors="replace")) from None
        return json.loads(text) if text else {}

    # --- discovery -----------------------------------------------------
    def aspsps(self, country: str) -> list[dict]:
        return self._request("GET", "/aspsps", {"country": country}).get("aspsps", [])

    # --- consent -------------------------------------------------------
    def start_auth(self, bank: str, country: str, redirect_url: str,
                   state: str, valid_until: str) -> dict:
        return self._request("POST", "/auth", body={
            "access": {"valid_until": valid_until},
            "aspsp": {"name": bank, "country": country},
            "state": state,
            "redirect_url": redirect_url,
            "psu_type": "personal",
        })

    def create_session(self, code: str) -> dict:
        return self._request("POST", "/sessions", body={"code": code})

    # --- data ----------------------------------------------------------
    def balances(self, account_uid: str) -> list[dict]:
        uid = urllib.parse.quote(account_uid, safe="")
        return self._request("GET", f"/accounts/{uid}/balances").get("balances", [])

    def transactions(self, account_uid: str, date_from: str,
                     date_to: str | None = None) -> list[dict]:
        uid = urllib.parse.quote(account_uid, safe="")
        out: list[dict] = []
        key = None
        while True:
            resp = self._request("GET", f"/accounts/{uid}/transactions", {
                "date_from": date_from, "date_to": date_to, "continuation_key": key,
            })
            out.extend(resp.get("transactions") or [])
            key = resp.get("continuation_key")
            if not key:
                return out
