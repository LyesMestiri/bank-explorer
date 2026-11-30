"""Health checks. Each check yields OK or a problem with a fixed hint.

Never reports a value: no path content, no identifier, no error text coming
from the key, the config or the API. Only file metadata (existence, mode) and
counts are inspected; the private key's content is read only by the API
client when it signs a request.
"""
from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .. import store
from ..api import ApiError
from ..config import Config, load_state
from .status import consent_statuses


@dataclass
class Check:
    name: str
    ok: bool
    hint: str = ""  # fixed text, shown only when the check fails


def _private(path: Path, what: str, mode_hint: str) -> list[Check]:
    if not path.exists():
        return [Check(f"{what} exists", False, "file not found")]
    loose = path.stat().st_mode & 0o077
    return [Check(f"{what} exists", True), Check(f"{what} is private", not loose, mode_hint)]


def _inside_git_tree(path: Path) -> bool:
    return any((p / ".git").exists() for p in [path, *path.parents])


def run(cfg: Config, config_path: Path, client=None) -> list[Check]:
    """`client` is None for an offline run (no API call)."""
    checks = [Check("config directory is private (700)",
                    not (config_path.parent.stat().st_mode & 0o077),
                    "run: chmod 700 on the config directory")]
    checks += _private(config_path, "config file", "run: chmod 600 on the config file")
    checks += _private(cfg.private_key, "private key", "run: chmod 600 on the key")
    if cfg.state_file.exists():
        checks += _private(cfg.state_file, "state file", "run: chmod 600 on the state file")
    checks.append(Check("data directory is outside any git working tree",
                        not _inside_git_tree(cfg.data_dir.resolve()),
                        "move data_dir out of the repository"))

    if cfg.categories and cfg.categories.exists():  # optional: salary and fee rules
        checks += _private(cfg.categories, "rules file (categories)",
                           "run: chmod 600 on the rules file")
        try:
            from ..categories import RulesError, load
            load(cfg.categories)
            checks.append(Check("rules file is valid", True))
        except (RulesError, OSError):
            checks.append(Check("rules file is valid", False,
                                "run 'bank-explorer categories check' for the details"))

    if cfg.db_path.exists():
        checks += _private(cfg.db_path, "database file", "run: chmod 600 on the database file")
        try:
            conn = store.connect_readonly(cfg.db_path)
            version = store.current_version_readonly(conn)
            latest = store.latest_version()
            checks.append(Check("database schema is up to date", version == latest,
                                "run any command (sync, export-csv) to migrate"))
        except sqlite3.Error:
            checks.append(Check("database opens", False, "file unreadable or corrupted"))
    else:
        checks.append(Check("database exists", False, "not created yet: run 'sync'"))

    state = load_state(cfg.state_file)
    statuses = consent_statuses(state, cfg.renew_warning_days)
    checks.append(Check("at least one bank is linked", bool(statuses), "run 'auth start'"))
    for flag, label in (("EXPIRED", "no consent has expired"),
                        ("renew soon", "no consent expires soon")):
        n = sum(1 for s in statuses if s.flag == flag)
        checks.append(Check(label, n == 0, f"{n} bank(s): see 'status'"))

    if client is not None:
        try:
            client.aspsps(cfg.country)
            checks.append(Check("API reachable and request signature accepted", True))
        except ApiError as exc:
            hint = ("application id or key rejected" if exc.status in (401, 403)
                    else f"API answered an error (HTTP {exc.status})")
            checks.append(Check("API reachable and request signature accepted", False, hint))
        except OSError:
            checks.append(Check("API reachable and request signature accepted", False,
                                "network unreachable"))
        except Exception:  # unreadable or invalid key, etc.: say nothing about why
            checks.append(Check("API reachable and request signature accepted", False,
                                "could not sign the request: check the key file"))
    return checks
