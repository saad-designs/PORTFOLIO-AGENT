"""Glue between the price engine, the ledger, alert rules and the job runner."""
from __future__ import annotations

import asyncio
import logging
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import datetime

from pm.alerts.rules import AlertRule, evaluate_rules
from pm.api.common import SYMBOL_RE, Repos
from pm.clock import PKT
from pm.jobs.runner import JobResult, JobSpec, RunContext
from pm.ledger.compute import compute_ledger
from pm.ledger.models import LedgerError
from pm.prices.models import VerifiedQuote

log = logging.getLogger("pm.api")


def _watchlist(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [s for s in value if isinstance(s, str) and SYMBOL_RE.match(s)]


def make_held_symbols(repos: Repos) -> Callable[[], Awaitable[set[str]]]:
    async def held() -> set[str]:
        entries = await repos.ledger.list_entries()
        try:
            state = compute_ledger(entries)
        except LedgerError as err:
            # bad stored data: keep pricing every symbol the ledger mentions
            log.warning("ledger invalid, pricing all ledger symbols: %s", err.message)
            return {x.symbol.strip().upper() for x in entries if x.symbol and not x.voided}
        return {s for s, p in state.positions.items() if p.shares > 0}

    return held


def make_symbols_provider(repos: Repos) -> Callable[[], Awaitable[set[str]]]:
    """Held symbols, the `watchlist` setting and symbols of active alert rules."""
    held = make_held_symbols(repos)

    async def provide() -> set[str]:
        symbols = set(await held())
        symbols |= set(_watchlist(await repos.settings.get("watchlist", [])))
        for r in await repos.alert_rules.list(active_only=True):
            if r.get("symbol"):
                symbols.add(r["symbol"].strip().upper())
        return symbols

    return provide


def _rule(r: dict) -> AlertRule | None:
    if not r.get("symbol") or r.get("threshold") is None:
        return None
    return AlertRule(r["id"], r["symbol"].strip().upper(), r["kind"], r["threshold"],
                     r["active"], r.get("last_fired_on"))


def make_alert_check(repos: Repos, alert_service, clock: Callable[[], datetime]):
    """Engine on_alert_check: fire matching rules once per day. Never raises."""
    async def check(quotes: dict[str, VerifiedQuote]) -> None:
        try:
            today = clock().astimezone(PKT).date()
            rules = [x for x in map(_rule, await repos.alert_rules.list(active_only=True)) if x]
            for rule, event in evaluate_rules(rules, quotes, today):
                try:
                    await alert_service.notify(event)
                    await repos.alert_rules.mark_fired(rule.id, today)
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - one rule must not stop the rest
                    log.exception("alert rule %s could not be delivered", rule.id)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("alert check failed")

    return check


def prices_job_spec(engine) -> JobSpec:
    """Manual-only job: one engine cycle, summarized by quote status."""
    async def run(ctx: RunContext | None) -> JobResult:
        result = await engine.cycle()
        if not result:
            note = getattr(engine, "last_note", "") or "no symbols to price"
            status = "failed" if note.startswith("symbol list unavailable") else "skipped"
            return JobResult(status, note)
        counts = Counter(v.status for v in result.values())
        per = ", ".join(f"{n} {s}" for s, n in sorted(counts.items()))
        summary = f"{len(result)} symbols: {per}"
        if counts.get("unavailable", 0) == len(result):
            status = "failed"
        elif counts.get("unavailable") or counts.get("suspect"):
            status = "partial"
        else:
            status = "success"
        return JobResult(status, summary, len(result))

    return JobSpec("prices", "Live prices",
                   "Fetches PSX quotes once now (the engine also runs continuously).",
                   run, None, 60)
