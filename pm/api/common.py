"""Shared API pieces: the collaborator bundle, JSON encoding and the session check.

JSON encoding (every route uses `respond`): Decimal values -- money, shares, prices,
percentages -- are sent as exact decimal *strings* (e.g. "123.4567", never a float and never
exponent notation), and date/datetime values as ISO-8601 strings. The UI parses and formats
them. FastAPI's own encoder would turn Decimal into float, so routes return `respond(...)`
instead of plain dicts.
"""
from __future__ import annotations

import dataclasses
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from pm.auth import SESSION_COOKIE, session_valid

SYMBOL_RE = re.compile(r"^[A-Z0-9]{2,10}$")


@dataclass
class Repos:
    ledger: Any
    quotes: Any
    runs: Any
    settings: Any
    chats: Any
    alert_rules: Any
    alerts: Any
    push_subs: Any
    history: Any = None  # pm.store.repos.NetWorthRepo; None in tests that don't need it
    reports: Any = None  # pm.store.repos.ReportRepo (agency)
    knowledge: Any = None  # pm.store.repos.KnowledgeRepo
    briefings: Any = None  # pm.store.repos.BriefingRepo


@dataclass
class AppDeps:
    """Everything the routes talk to. Tests build this from fakes."""
    db: Any  # connection(), ping(), close(); `available`/`error` when it is the app's DbHandle
    repos: Repos
    engine: Any
    runner: Any
    alert_service: Any
    router: Any
    brain: Any
    http: Any
    clock: Callable[[], datetime]
    limiter: Any
    scheduler: Any = None
    start_background: bool = False  # injected deps: no engine loop / scheduler unless True
    last_known: Any = None  # pm.api.wiring.LastKnown: cached ledger etc. for DB outages
    db_monitor: Any = None  # pm.alerts.db_watch.DbOutageMonitor, run with the background tasks


def to_jsonable(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return format(obj, "f")
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [to_jsonable(v) for v in obj]
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return to_jsonable(dataclasses.asdict(obj))
    return obj


def respond(obj: Any, status_code: int = 200) -> JSONResponse:
    return JSONResponse(to_jsonable(obj), status_code=status_code)


def get_deps(request: Request) -> AppDeps:
    return request.app.state.deps


def has_session(request: Request) -> bool:
    token = request.cookies.get(SESSION_COOKIE, "")
    return session_valid(token, request.app.state.settings.session_secret)


def require_login(request: Request) -> None:
    """Like pm.auth.require_session, but against the settings this app was built with."""
    if not has_session(request):
        raise HTTPException(status_code=401, detail="login_required")


def normalize_symbol(raw: str) -> str:
    sym = (raw or "").strip().upper()
    if not SYMBOL_RE.match(sym):
        raise HTTPException(status_code=422, detail=f"invalid symbol {raw!r}")
    return sym
