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
from pm.ledger.models import LedgerEntry, LedgerError
from pm.prices.models import VerifiedQuote
from pm.store.db import DB_ERRORS

log = logging.getLogger("pm.api")


def _watchlist(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [s for s in value if isinstance(s, str) and SYMBOL_RE.match(s)]


class LastKnown:
    """Last successfully loaded database state, kept in memory so prices and alert rules keep
    working (and /api/portfolio can show cached holdings) while the database is unreachable."""

    def __init__(self) -> None:
        self.entries: list[LedgerEntry] | None = None
        self.entries_at: datetime | None = None
        self.symbols: set[str] | None = None
        self.rules: list[dict] | None = None

    def set_entries(self, entries: list[LedgerEntry], at: datetime) -> None:
        self.entries = list(entries)
        self.entries_at = at


def make_ceo(deps):
    """The CEO briefing, wired to the live portfolio view, watchlist and alert service."""
    from pm.alerts.rules import AlertEvent
    from pm.api.routes_portfolio import portfolio_view
    from pm.brain.ceo import Ceo, CeoContext
    from pm.brain.chat import build_context

    async def context() -> CeoContext:
        view = await portfolio_view(deps)
        try:
            jobs = await deps.repos.runs.latest_per_job()
        except DB_ERRORS:
            jobs = {}
        text = build_context(view, {"prices": deps.engine.health(), "jobs": jobs}, deps.clock())
        held = {h["symbol"] for h in view.get("holdings") or []}
        try:
            watch = await deps.repos.settings.get("watchlist", [])
        except DB_ERRORS:
            watch = []
        return CeoContext(text, held, set(watch if isinstance(watch, list) else []))

    async def notify(bid: int, headline: str, summary: str) -> None:
        await deps.alert_service.notify(AlertEvent(
            "briefing", "normal", f"briefing:{bid}", f"CEO briefing: {headline}",
            (summary[:600] + "…") if len(summary) > 600 else summary))

    return Ceo(deps.router, deps.repos.reports, deps.repos.knowledge, deps.repos.briefings,
               context, notify)


def make_networth_snapshot(repos: Repos) -> Callable[[object, dict], Awaitable[str]]:
    """End-of-day net-worth point for the chart. Skipped (not guessed) when a price is missing.
    Valued with the quote map the EOD job already date-checked."""
    from pm.portfolio.valuation import value_portfolio

    async def save(day, quotes) -> str:
        if repos.history is None:
            return "net-worth history not configured"
        state = compute_ledger(await repos.ledger.list_entries())
        totals = value_portfolio(state, quotes)["totals"]
        if totals["partial"] or totals["net_worth"] is None:
            return "net-worth snapshot skipped (some prices missing)"
        invested = sum((p.invested for p in state.positions.values() if p.shares > 0),
                       start=type(totals["cash"])(0))
        await repos.history.upsert(day, totals["net_worth"], totals["market_value"],
                                   totals["cash"], invested)
        return f"net worth {totals['net_worth']:.2f} recorded"

    return save


def make_held_symbols(repos: Repos, cache: LastKnown | None = None,
                      clock: Callable[[], datetime] | None = None
                      ) -> Callable[[], Awaitable[set[str]]]:
    async def held() -> set[str]:
        try:
            entries = await repos.ledger.list_entries()
        except DB_ERRORS as err:
            if cache is None or cache.entries is None:
                raise
            log.warning("database unreachable, using last known ledger: %s", err)
            entries = cache.entries
        else:
            if cache is not None:
                cache.set_entries(entries, (clock or (lambda: datetime.now(PKT)))())
        try:
            state = compute_ledger(entries)
        except LedgerError as err:
            # bad stored data: keep pricing every symbol the ledger mentions
            log.warning("ledger invalid, pricing all ledger symbols: %s", err.message)
            return {x.symbol.strip().upper() for x in entries if x.symbol and not x.voided}
        return {s for s, p in state.positions.items() if p.shares > 0}

    return held


def make_symbols_provider(repos: Repos, cache: LastKnown | None = None,
                          clock: Callable[[], datetime] | None = None
                          ) -> Callable[[], Awaitable[set[str]]]:
    """Held symbols, the `watchlist` setting and symbols of active alert rules.

    With a cache: if the database is unreachable, the last successfully loaded symbol set
    is returned so pricing continues."""
    held = make_held_symbols(repos, cache, clock)

    async def load() -> set[str]:
        symbols = set(await held())
        symbols |= set(_watchlist(await repos.settings.get("watchlist", [])))
        rules = await repos.alert_rules.list(active_only=True)
        if cache is not None:
            cache.rules = list(rules)
        for r in rules:
            if r.get("symbol"):
                symbols.add(r["symbol"].strip().upper())
        return symbols

    async def provide() -> set[str]:
        try:
            symbols = await load()
        except DB_ERRORS as err:
            if cache is None or cache.symbols is None:
                raise
            log.warning("database unreachable, pricing last known %d symbols: %s",
                        len(cache.symbols), err)
            return set(cache.symbols)
        if cache is not None:
            cache.symbols = set(symbols)
        return symbols

    return provide


def _rule(r: dict) -> AlertRule | None:
    if not r.get("symbol") or r.get("threshold") is None:
        return None
    return AlertRule(r["id"], r["symbol"].strip().upper(), r["kind"], r["threshold"],
                     r["active"], r.get("last_fired_on"))


def make_alert_check(repos: Repos, alert_service, clock: Callable[[], datetime],
                     cache: LastKnown | None = None):
    """Engine on_alert_check: fire matching rules once per day. Never raises.

    With a cache: active rules come from their last successful load while the database is
    unreachable; a rule that fired is marked in memory too, so it doesn't fire again."""
    async def load_rules() -> list[dict]:
        try:
            rows = await repos.alert_rules.list(active_only=True)
        except DB_ERRORS as err:
            if cache is None or cache.rules is None:
                raise
            log.warning("database unreachable, using %d cached alert rules: %s",
                        len(cache.rules), err)
            return cache.rules
        if cache is not None:
            cache.rules = list(rows)
        return rows

    async def check(quotes: dict[str, VerifiedQuote]) -> None:
        try:
            today = clock().astimezone(PKT).date()
            rows = await load_rules()
            by_id = {r.get("id"): r for r in rows}
            rules = [x for x in map(_rule, rows) if x]
            for rule, event in evaluate_rules(rules, quotes, today):
                try:
                    await alert_service.notify(event)
                    if rule.id in by_id:
                        by_id[rule.id]["last_fired_on"] = today
                    try:
                        await repos.alert_rules.mark_fired(rule.id, today)
                    except DB_ERRORS as err:
                        log.warning("rule %s fired but not marked (database unreachable): %s",
                                    rule.id, err)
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
