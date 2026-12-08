from __future__ import annotations

import asyncio
import json
import logging
from typing import Callable

import httpx
from pywebpush import WebPushException, webpush

from pm.alerts.rules import AlertEvent
from pm.clock import now_pkt
from pm.config import Settings

log = logging.getLogger("pm.alerts")

_QUIET_START, _QUIET_END = 22, 8  # PKT, start inclusive, end exclusive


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

    def _quiet(self) -> bool:
        h = self._clock().hour
        return h >= _QUIET_START or h < _QUIET_END

    async def _push_all(self, event: AlertEvent) -> int:
        s = self._settings
        if not (s.vapid_public_key and s.vapid_private_key):
            return 0
        payload = json.dumps({"title": event.title, "body": event.body,
                              "kind": event.kind, "severity": event.severity})
        sent = 0
        try:
            subs = await self._subs.all()
        except Exception as exc:  # noqa: BLE001 - DB trouble must not lose the alert
            log.warning("could not load push subscriptions: %s", exc)
            return 0
        for sub in subs:
            try:
                await asyncio.to_thread(self._send_push, sub, payload, s)
                sent += 1
            except WebPushException as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if status in (404, 410):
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

    async def notify(self, event: AlertEvent) -> dict:
        if not await self._alerts.record(event.kind, event.severity, event.dedupe_key,
                                         event.title, event.body, {}):
            return {"push_sent": 0, "whatsapp": False, "suppressed": False, "duplicate": True}
        if event.severity == "normal" and self._quiet():
            result = {"push_sent": 0, "whatsapp": False, "suppressed": True}
        else:
            push_sent = await self._push_all(event)
            whatsapp = False
            if event.severity == "critical" or push_sent == 0:
                whatsapp = await self._whatsapp(event)
            result = {"push_sent": push_sent, "whatsapp": whatsapp, "suppressed": False}
        try:
            await self._alerts.update_channels(event.dedupe_key, result)
        except Exception as exc:  # noqa: BLE001 - delivery already happened
            log.warning("could not record alert channels for %s: %s", event.dedupe_key, exc)
        return result

    async def job_failed(self, job: str, error: str) -> None:
        """Matches the runner's on_failure(job, error); must never raise."""
        try:
            hour = self._clock().strftime("%Y-%m-%dT%H")
            await self.notify(AlertEvent("job_failed", "critical", f"job:{job}:{hour}",
                                         f"{job} failed", (error or "")[:500]))
        except Exception:  # noqa: BLE001
            log.exception("could not raise job_failed alert for %s", job)
