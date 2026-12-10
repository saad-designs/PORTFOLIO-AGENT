"""Health. Public callers get only {"status"}; a logged-in owner gets the details."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from pm.api.common import AppDeps, get_deps, has_session, respond
from pm.store.db import DatabaseUnavailable

router = APIRouter()


@router.get("/api/health")
async def health(request: Request, deps: AppDeps = Depends(get_deps)):
    db_ok = False
    try:
        db_ok = bool(await deps.db.ping())
    except Exception:  # noqa: BLE001 - health must answer
        db_ok = False
    db_error = None if db_ok else (getattr(deps.db, "error", None) or "database unavailable")

    prices = deps.engine.health()
    jobs: dict = {}
    if db_ok:
        try:
            jobs = await deps.repos.runs.latest_per_job()
        except DatabaseUnavailable as e:
            db_ok, db_error = False, str(e)
    any_failed = any((r or {}).get("status") == "failed" for r in jobs.values())

    engine_state = prices.get("state")
    if not db_ok and engine_state == "down":
        status = "down"
    elif not db_ok or engine_state != "ok" or any_failed:
        status = "degraded"
    else:
        status = "ok"

    if not has_session(request):
        return respond({"status": status})
    return respond({
        "status": status,
        "db": {"status": "ok" if db_ok else "unavailable", "error": db_error},
        "prices": prices,
        "jobs": jobs,
        "llm": deps.router.usage(),
        "version": request.app.state.settings.git_sha,
    })
