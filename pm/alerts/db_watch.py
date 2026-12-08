"""Database outage alerts: one critical alert after 10 continuous minutes unreachable, one
normal "reachable again" alert when it comes back (only if the outage alert was sent)."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta

from pm.alerts.rules import AlertEvent
from pm.clock import PKT

log = logging.getLogger("pm.alerts.db_watch")

OUTAGE_ALERT_AFTER = timedelta(minutes=10)
CHECK_INTERVAL_S = 30


class DbOutageMonitor:
    def __init__(self, ping: Callable[[], Awaitable[bool]], error: Callable[[], str | None],
                 alert_service, clock: Callable[[], datetime],
                 after: timedelta = OUTAGE_ALERT_AFTER):
        self._ping = ping
        self._error = error
        self._alerts = alert_service
        self._clock = clock
        self._after = after
        self.down_since: datetime | None = None
        self.alerted = False

    async def check(self) -> None:
        """One observation. Never raises."""
        try:
            ok = bool(await self._ping())
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a failing ping is just "down"
            ok = False
        now = self._clock()
        try:
            if ok:
                await self._up(now)
            else:
                await self._down(now)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("database outage alert failed")

    async def _down(self, now: datetime) -> None:
        if self.down_since is None:
            self.down_since = now
            log.warning("database unreachable: %s", self._error() or "ping failed")
        if self.alerted or now - self.down_since < self._after:
            return
        self.alerted = True
        since = self.down_since.astimezone(PKT)
        minutes = int((now - self.down_since).total_seconds() // 60)
        body = (f"The database has been unreachable since {since:%H:%M} PKT ({minutes} min). "
                f"Prices and alerts continue from memory; ledger changes are not possible. "
                f"Error: {(self._error() or 'ping failed')[:300]}")
        await self._alerts.notify(AlertEvent(
            "db_down", "critical", f"db_down:{self.down_since.isoformat()}",
            "Database unreachable", body))

    async def _up(self, now: datetime) -> None:
        if self.down_since is None:
            return
        started, alerted = self.down_since, self.alerted
        self.down_since, self.alerted = None, False
        log.info("database reachable again")
        if not alerted:
            return
        minutes = int((now - started).total_seconds() // 60)
        await self._alerts.notify(AlertEvent(
            "db_up", "normal", f"db_up:{started.isoformat()}", "Database reachable again",
            f"The database is back after about {minutes} min."))

    async def run_forever(self, interval_s: float = CHECK_INTERVAL_S) -> None:
        while True:
            await self.check()
            await asyncio.sleep(interval_s)
