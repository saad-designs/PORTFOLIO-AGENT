"""Guard: the DB fixtures drop schema pm, so only ever run against a test database."""
from __future__ import annotations

from urllib.parse import urlparse

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def is_safe_test_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
    except ValueError:
        return False
    dbname = parsed.path.lstrip("/").lower()
    return host in _LOCAL_HOSTS or "test" in dbname
