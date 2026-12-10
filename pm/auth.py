"""Single-owner password login: bcrypt hash, signed 30-day session token, login rate limit."""
from __future__ import annotations

import getpass
import sys
import time
from collections.abc import Callable

import bcrypt
from fastapi import HTTPException, Request
from itsdangerous import BadData, TimestampSigner, URLSafeTimedSerializer

SESSION_COOKIE = "pm_session"
SESSION_MAX_AGE_S = 30 * 86400
_SALT = "pm-session"
_BCRYPT_MAX_BYTES = 72


def hash_password(pw: str) -> str:
    raw = pw.encode("utf-8")
    if len(raw) > _BCRYPT_MAX_BYTES:
        raise ValueError(
            f"password is {len(raw)} bytes; bcrypt only uses the first {_BCRYPT_MAX_BYTES}, "
            "so choose a shorter one"
        )
    return bcrypt.hashpw(raw, bcrypt.gensalt()).decode("ascii")


def verify_password(pw: str, hashed: str) -> bool:
    """True only for a matching password. Never raises (bad/empty hash -> False)."""
    try:
        raw = pw.encode("utf-8")
        if not hashed or len(raw) > _BCRYPT_MAX_BYTES:
            return False
        return bcrypt.checkpw(raw, hashed.encode("ascii"))
    except (ValueError, TypeError, UnicodeError):
        return False


def _serializer(secret: str, now: Callable[[], float]) -> URLSafeTimedSerializer:
    if not secret:
        raise ValueError("session secret is empty")

    class _ClockSigner(TimestampSigner):
        def get_timestamp(self) -> int:
            return int(now())

    return URLSafeTimedSerializer(secret, salt=_SALT, signer=_ClockSigner)


def issue_session(secret: str, now: Callable[[], float] = time.time) -> str:
    return _serializer(secret, now).dumps({"v": 1})


def session_valid(
    token: str,
    secret: str,
    max_age_s: int = SESSION_MAX_AGE_S,
    now: Callable[[], float] = time.time,
) -> bool:
    """False for empty/tampered/expired tokens or an empty secret. Never raises."""
    if not token or not secret:
        return False
    try:
        data = _serializer(secret, now).loads(token, max_age=max_age_s)
    except BadData:
        return False
    return isinstance(data, dict) and data.get("v") == 1


class LoginLimiter:
    """Per-IP failed-login limiter over a rolling window (in memory, single process)."""

    def __init__(
        self,
        max_failures: int = 5,
        window_s: float = 900,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.max_failures = max_failures
        self.window_s = window_s
        self._clock = clock
        self._failures: dict[str, list[float]] = {}

    def _prune(self) -> None:
        cutoff = self._clock() - self.window_s
        for ip in list(self._failures):
            recent = [t for t in self._failures[ip] if t > cutoff]
            if recent:
                self._failures[ip] = recent
            else:
                del self._failures[ip]

    def allowed(self, ip: str) -> bool:
        self._prune()
        return len(self._failures.get(ip, ())) < self.max_failures

    def record_failure(self, ip: str) -> None:
        self._prune()
        self._failures.setdefault(ip, []).append(self._clock())

    def reset(self, ip: str) -> None:
        self._failures.pop(ip, None)


def require_session(request: Request) -> None:
    """FastAPI dependency: 401 `login_required` unless a valid session cookie is present."""
    from pm.config import get_settings

    token = request.cookies.get(SESSION_COOKIE, "")
    if not session_valid(token, get_settings().session_secret):
        raise HTTPException(status_code=401, detail="login_required")


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args != ["hash"]:
        print("usage: python -m pm.auth hash", file=sys.stderr)
        return 2
    first = getpass.getpass("Password: ")
    if first != getpass.getpass("Repeat password: "):
        print("passwords do not match", file=sys.stderr)
        return 1
    try:
        print(hash_password(first))
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
