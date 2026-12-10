from __future__ import annotations

import asyncio
import json
import logging
from collections import OrderedDict
from typing import Callable

import httpx
from pywebpush import WebPushException, webpush

from pm.alerts.rules import AlertEvent
from pm.clock import now_pkt
from pm.config import Settings
from pm.market_calendar import session_state
from pm.store.db import DB_ERRORS

log = logging.getLogger("pm.alerts")

_QUIET_START, _QUIET_END = 22, 8  # PKT, start inclusive, end exclusive
MEMORY_DEDUPE_SIZE = 500  # dedupe keys remembered in memory for when the DB is down


def _default_send_push(sub: dict, payload: str, settings: Settings) -> None:
    webpush(
        subscription_info={"endpoint": sub["endpoint"], "keys": sub["keys"]},
        data=payload,
        vapid_private_key=settings.vapid_private_key,
        vapid_claims={"sub": settings.vapid_subject},
        ttl=3600,
    )


class AlertService:
    def __init__(self, alerts, subs, settings: Settings, http: httpx.AsyncClient,
                 clock: Callable = now_pkt, send_push: Callable = _default_send_push):
        self._alerts = alerts
        self._subs = subs
        self._settings = settings
        self._http = http
        self._clock = clock
        self._send_push = send_push
        # last successfully loaded push subscriptions: used while the DB is unreachable
        self._subs_cache: list[dict] = []
        # dedupe keys of alerts already delivered (bounded): the DB-down fallback dedupe
        self._sent_keys: OrderedDict[str, None] = OrderedDict()

    def _quiet(self) -> bool:
        h = self._clock().hour
        return h >= _QUIET_START or h < _QUIET_END

    def _remember(self, key: str) -> None:
        self._sent_keys[key] = None
        self._sent_keys.move_to_end(key)
        while len(self._sent_keys) > MEMORY_DEDUPE_SIZE:
            self._sent_keys.popitem(last=False)

    async def _load_subs(self) -> list[dict]:
        try:
            subs = list(await self._subs.all())
        except Exception as exc:  # noqa: BLE001 - DB trouble must not lose the alert
            log.warning("could not load push subscriptions, using last known %d: %s",
                        len(self._subs_cache), exc)
            return list(self._subs_cache)
        self._subs_cache = list(subs)
        return subs

    async def _push_all(self, event: AlertEvent) -> int:
        s = self._settings
        if not (s.vapid_public_key and s.vapid_private_key):
            return 0
        payload = json.dumps({"title": event.title, "body": event.body,
                              "kind": event.kind, "severity": event.severity})
        sent = 0
        for sub in await self._load_subs():
            try:
                await asyncio.to_thread(self._send_push, sub, payload, s)
                sent += 1
            except WebPushException as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if status in (404, 410):
                    self._subs_cache = [x for x in self._subs_cache
                                        if x.get("endpoint") != sub["endpoint"]]
                    try:
                        await self._subs.delete(sub["endpoint"])
                    except Exception as dexc:  # noqa: BLE001
                        log.warning("could not delete dead subscription: %s", dexc)
                else:
                    log.warning("web push failed for %s: %s", sub["endpoint"][:40], exc)
            except Exception as exc:  # noqa: BLE001 - one bad subscription must not stop the rest
                log.warning("web push error for %s: %s", sub["endpoint"][:40], exc)
        return sent

    async def _whatsapp(self, event: AlertEvent) -> bool:
        try:
            headers = ({"x-alert-token": self._settings.ingest_token}
                       if self._settings.ingest_token else {})
            r = await self._http.post(
                f"{self._settings.whatsapp_bridge_url}/api/send-alert",
                json={"text": f"{event.title}\n{event.body}"}, headers=headers, timeout=10.0)
            r.raise_for_status()
            return True
        except Exception as exc:  # noqa: BLE001
            log.warning("whatsapp alert failed: %s", exc)
            return False

    async def _discord(self, event: AlertEvent) -> bool | None:
        """Post to the owner's private Discord channel (webhook). None when not configured."""
        url = getattr(self._settings, "discord_webhook_url", "")
        if not url:
            return None
        icon = "🔴" if event.severity == "critical" else "🧠" if event.kind == "briefing" else "🔔"
        try:
            r = await self._http.post(url, json={
                "username": "Portfolio Brain",
                "content": f"{icon} **{event.title}**\n{event.body}"[:1990],
                "allowed_mentions": {"parse": []},
            }, timeout=10.0)
            r.raise_for_status()
            return True
        except Exception as exc:  # noqa: BLE001 - never log the webhook URL (it is a secret)
            log.warning("discord alert failed: %s", type(exc).__name__)
            return False

    async def notify(self, event: AlertEvent) -> dict:
        """Record, then deliver once per dedupe key.

        When the database is unreachable the alert is still delivered (push to the last
        known subscriptions, WhatsApp as usual), deduplicated by an in-memory set of
        recent keys, and the result says "recorded": False.
        """
        key = event.dedupe_key
        recorded = True
        try:
            fresh = await self._alerts.record(event.kind, event.severity, key,
                                              event.title, event.body, {})
        except DB_ERRORS as exc:
            recorded = False
            fresh = key not in self._sent_keys
            log.warning("alert %s not recorded (database unreachable: %s); delivering anyway",
                        key, exc)
        if not fresh:
            return {"push_sent": 0, "whatsapp": False, "suppressed": False, "duplicate": True,
                    "recorded": recorded}
        self._remember(key)
        if event.severity == "normal" and self._quiet():
            result = {"push_sent": 0, "whatsapp": False, "suppressed": True}
        else:
            push_sent = await self._push_all(event)
            discord = await self._discord(event)
            whatsapp = False
            if event.severity == "critical" or (push_sent == 0 and not discord):
                whatsapp = await self._whatsapp(event)
            result = {"push_sent": push_sent, "whatsapp": whatsapp, "suppressed": False}
            if discord is not None:
                result["discord"] = discord
        result["recorded"] = recorded
        if recorded:
            try:
                await self._alerts.update_channels(key, result)
            except Exception as exc:  # noqa: BLE001 - delivery already happened
                log.warning("could not record alert channels for %s: %s", key, exc)
        return result

    async def job_failed(self, job: str, error: str) -> None:
        """Matches the runner's on_failure(job, error); must never raise.

        Ruling R12: critical (bypasses quiet hours, always tries WhatsApp) only for the
        price job while the PSX session is open; every other failure is normal.
        """
        try:
            now = self._clock()
            severity = ("critical" if job == "prices" and session_state(now) == "open"
                        else "normal")
            hour = now.strftime("%Y-%m-%dT%H")
            await self.notify(AlertEvent("job_failed", severity, f"job:{job}:{hour}",
                                         f"{job} failed", (error or "")[:500]))
        except Exception:  # noqa: BLE001
            log.exception("could not raise job_failed alert for %s", job)
