"""Login / logout. Public routes."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from pm.api.common import AppDeps, get_deps
from pm.auth import SESSION_COOKIE, SESSION_MAX_AGE_S, issue_session, verify_password

router = APIRouter()


class LoginIn(BaseModel):
    password: str


def _client_ip(request: Request) -> str:
    # uvicorn --proxy-headers rewrites request.client behind Caddy
    return request.client.host if request.client else "unknown"


@router.post("/api/login")
async def login(body: LoginIn, request: Request, deps: AppDeps = Depends(get_deps)):
    # Deliberately no `await` in this function: the limiter is not thread-safe, and running
    # check -> verify -> record without yielding keeps it consistent on the event loop.
    settings = request.app.state.settings
    if not settings.session_secret or not settings.password_hash:
        return JSONResponse({"detail": "login_not_configured"}, status_code=503)
    ip = _client_ip(request)
    limiter = deps.limiter
    if not limiter.allowed(ip):  # before the password check: blocked IPs learn nothing
        return JSONResponse({"detail": "too_many_attempts"}, status_code=429)
    if not verify_password(body.password, settings.password_hash):
        limiter.record_failure(ip)
        return JSONResponse({"detail": "wrong_password"}, status_code=401)
    limiter.reset(ip)
    resp = JSONResponse({"ok": True})
    resp.set_cookie(
        SESSION_COOKIE, issue_session(settings.session_secret), max_age=SESSION_MAX_AGE_S,
        httponly=True, samesite="strict", secure=request.url.scheme == "https", path="/",
    )
    return resp


@router.post("/api/logout")
async def logout(request: Request):
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(SESSION_COOKIE, path="/", httponly=True, samesite="strict",
                       secure=request.url.scheme == "https")
    return resp
