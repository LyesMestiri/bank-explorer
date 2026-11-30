"""Configuration and local state (sessions, account aliases).

Both files live outside the repository, by default in ~/.config/enablebanking/.
The state file holds API session IDs: it is written with mode 600.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

import tomllib

DEFAULT_CONFIG = "~/.config/enablebanking/config.toml"


@dataclass
class Config:
    application_id: str
    private_key: Path
    redirect_url: str
    country: str
    data_dir: Path
    state_file: Path
    initial_history_days: int = 730
    overlap_days: int = 10
    renew_warning_days: int = 15
    backup_dir: Path | None = None  # default: <data_dir>/backups
    backup_keep: int = 14
    tls_cert: Path | None = None  # [web]: HTTPS for `web --setup` (bank redirect served by the app)
    tls_key: Path | None = None
    categories: Path | None = None  # [web]: salary/fee rules; default: next to the config file

    @property
    def db_path(self) -> Path:
        return self.data_dir / "bank-explorer.db"

    @property
    def backups(self) -> Path:
        return self.backup_dir or self.data_dir / "backups"


def _path(value: str) -> Path:
    return Path(os.path.expandvars(value)).expanduser()


def load_config(path: str | None = None) -> Config:
    cfg_path = _path(path or os.environ.get("BANK_EXPLORER_CONFIG", DEFAULT_CONFIG))
    if not cfg_path.exists():
        raise SystemExit(
            f"Config not found: {cfg_path}\n"
            "Copy config.example.toml there (chmod 600) and fill it in."
        )
    with cfg_path.open("rb") as fh:
        raw = tomllib.load(fh)
    eb, st, sy = raw.get("enablebanking", {}), raw.get("storage", {}), raw.get("sync", {})
    web = raw.get("web", {})
    try:
        return Config(
            application_id=eb["application_id"],
            private_key=_path(eb["private_key"]),
            redirect_url=eb["redirect_url"],
            country=eb.get("country", "FR"),
            data_dir=_path(st["data_dir"]),
            state_file=_path(st.get("state_file", "~/.config/enablebanking/state.json")),
            initial_history_days=int(sy.get("initial_history_days", 730)),
            overlap_days=int(sy.get("overlap_days", 10)),
            renew_warning_days=int(sy.get("renew_warning_days", 15)),
            backup_dir=_path(st["backup_dir"]) if st.get("backup_dir") else None,
            backup_keep=int(st.get("backup_keep", 14)),
            tls_cert=_path(web["tls_cert"]) if web.get("tls_cert") else None,
            tls_key=_path(web["tls_key"]) if web.get("tls_key") else None,
            categories=_path(web["categories"]) if web.get("categories")
            else cfg_path.parent / "categories.toml",
        )
    except KeyError as exc:
        raise SystemExit(f"Missing config key: {exc}") from None


def load_state(path: Path) -> dict:
    if not path.exists():
        return {"pending": {}, "sessions": {}}
    state = json.loads(path.read_text())
    state.setdefault("pending", {})
    state.setdefault("sessions", {})
    return state


def save_state(path: Path, state: dict) -> None:
    """Atomic write, readable by the owner only."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(state, fh, indent=2, sort_keys=True)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def all_accounts(state: dict) -> list[dict]:
    """Accounts across all sessions, each with its session's metadata."""
    out = []
    for sid, sess in state["sessions"].items():
        for acc in sess.get("accounts", []):
            out.append({**acc, "session_id": sid, "bank": sess["bank"],
                        "valid_until": sess["valid_until"]})
    return out
