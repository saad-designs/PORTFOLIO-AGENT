"""Alert rules, alert history and Web Push subscriptions."""
from __future__ import annotations

import time
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from pm.alerts.rules import AlertEvent
from pm.api.common import AppDeps, get_deps, normalize_symbol, require_login, respond

router = APIRouter(dependencies=[Depends(require_login)])


class RuleIn(BaseModel):
    symbol: str
    kind: Literal["above", "below", "move_pct"]
    threshold: Decimal = Field(gt=0)
    active: bool = True


class PushKeys(BaseModel):
    p256dh: str = Field(min_length=1, max_length=512)
    auth: str = Field(min_length=1, max_length=512)


class SubscribeIn(BaseModel):
    endpoint: str = Field(min_length=1, max_length=2048, pattern=r"^https://")
    keys: PushKeys


class UnsubscribeIn(BaseModel):
    endpoint: str = Field(min_length=1, max_length=2048)


@router.get("/api/alert-rules")
async def list_rules(deps: AppDeps = Depends(get_deps)):
    return respond({"rules": await deps.repos.alert_rules.list()})


@router.post("/api/alert-rules")
async def create_rule(body: RuleIn, deps: AppDeps = Depends(get_deps)):
    symbol = normalize_symbol(body.symbol)
    rule_id = await deps.repos.alert_rules.create(symbol, body.kind, body.threshold, body.active)
    return respond({"id": rule_id}, status_code=201)


@router.delete("/api/alert-rules/{rule_id}")
async def delete_rule(rule_id: int, deps: AppDeps = Depends(get_deps)):
    if await deps.repos.alert_rules.get(rule_id) is None:
        raise HTTPException(status_code=404, detail=f"alert rule {rule_id} does not exist")
    await deps.repos.alert_rules.delete(rule_id)
    return respond({"ok": True, "id": rule_id})


@router.get("/api/alerts")
async def list_alerts(limit: int = Query(50, ge=1, le=200), deps: AppDeps = Depends(get_deps)):
    """The in-app inbox: recent alerts plus how many are unread."""
    alerts = await deps.repos.alerts.recent(limit)
    unread_fn = getattr(deps.repos.alerts, "unread_count", None)
    unread = await unread_fn() if unread_fn else sum(1 for a in alerts if not a.get("read_at"))
    return respond({"alerts": alerts, "unread": unread})


@router.post("/api/alerts/read")
async def mark_alerts_read(deps: AppDeps = Depends(get_deps)):
    return respond({"marked": await deps.repos.alerts.mark_all_read()})


@router.post("/api/alerts/test")
async def test_alert(deps: AppDeps = Depends(get_deps)):
    """Critical, so quiet hours never suppress it and WhatsApp is always attempted."""
    epoch_ms = time.time_ns() // 1_000_000
    event = AlertEvent("test", "critical", f"test:{epoch_ms}", "Test alert",
                       "If you can read this, alerts work.")
    return respond(await deps.alert_service.notify(event))


@router.get("/api/push/vapid-key")
async def vapid_key(request: Request):
    return respond({"key": request.app.state.settings.vapid_public_key or None})


@router.post("/api/push/subscribe")
async def subscribe(body: SubscribeIn, deps: AppDeps = Depends(get_deps)):
    await deps.repos.push_subs.upsert(body.endpoint, body.keys.model_dump())
    return respond({"ok": True})


@router.post("/api/push/unsubscribe")
async def unsubscribe(body: UnsubscribeIn, deps: AppDeps = Depends(get_deps)):
    await deps.repos.push_subs.delete(body.endpoint)
    return respond({"ok": True})
