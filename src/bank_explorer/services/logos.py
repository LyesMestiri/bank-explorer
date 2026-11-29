"""Bank logos, fetched once from the bank list of Enable Banking and kept locally.

Logos are trademarks: they live in the data directory, never in the repository.
The browser only ever loads them from the local app (no third-party request).
Only https URLs on enablebanking.com, a few image types and a size cap are accepted.
"""
from __future__ import annotations

import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

from .accounts import slug

TYPES = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/svg+xml": "svg"}
EXTENSIONS = tuple(TYPES.values())
MAX_BYTES = 256 * 1024
ALLOWED_HOST = "enablebanking.com"


def find(logo_dir: Path, bank: str) -> Path | None:
    for ext in EXTENSIONS:
        path = logo_dir / f"{slug(bank)}.{ext}"
        if path.is_file():
            return path
    return None


def _allowed(url: str) -> bool:
    u = urllib.parse.urlparse(url)
    host = (u.hostname or "").lower()
    return u.scheme == "https" and (host == ALLOWED_HOST or host.endswith("." + ALLOWED_HOST))


def ensure(client, country: str, banks: set[str], logo_dir: Path,
           opener: Callable | None = None) -> int:
    """Download the missing logos of these banks. Returns how many were saved.
    Errors are not fatal: a bank without logo shows its initials."""
    missing = {b for b in banks if b and not find(logo_dir, b)}
    if not missing:
        return 0
    urls = {a.get("name"): a.get("logo") for a in client.aspsps(country)}
    opener = opener or urllib.request.urlopen
    saved = 0
    for bank in sorted(missing):
        url = urls.get(bank)
        if not url or not _allowed(url):
            continue
        try:
            with opener(urllib.request.Request(url, headers={"Accept": "image/*"}), timeout=20) as resp:
                ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                data = resp.read(MAX_BYTES + 1)
        except OSError:
            continue
        if ctype not in TYPES or len(data) > MAX_BYTES or not data:
            continue
        logo_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        (logo_dir / f"{slug(bank)}.{TYPES[ctype]}").write_bytes(data)
        saved += 1
    return saved
