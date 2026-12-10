"""Portfolio view (ledger + live quotes; never 500s, never guesses a number) and watchlist."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from pm.api.common import SYMBOL_RE, AppDeps, get_deps, require_login, respond
from pm.ledger.compute import compute_ledger
from pm.ledger.models import LedgerError
from pm.market_calendar import session_state
from pm.portfolio.valuation import value_portfolio
from pm.store.db import DB_ERRORS

router = APIRouter(dependencies=[Depends(require_login)])
WATCHLIST_KEY = "watchlist"


async def portfolio_view(deps: AppDeps) -> dict:
    now = deps.clock()
    base = {"as_of": now, "session_state": session_state(now)}

    def empty(status: str, error: str) -> dict:
        return {**base, "data_status": status, "data_error": error, "holdings": [],
                "totals": None, "warnings": []}

    cache = deps.last_known
    status, error, data_as_of = "ok", None, now
    try:
        entries = await deps.repos.ledger.list_entries()
    except DB_ERRORS as e:
        error = str(e) or "database unavailable"
        if cache is None or cache.entries is None:
            return {**empty("unavailable", error), "data_as_of": None}
        # DB down: last known holdings + live quotes, clearly labelled as cached
        entries, status, data_as_of = cache.entries, "cached", cache.entries_at
    else:
        if cache is not None:
            cache.set_entries(entries, now)
    try:
        state = compute_ledger(entries)
    except LedgerError as e:
        return {**empty("error", e.message), "data_as_of": data_as_of}
    view = value_portfolio(state, deps.engine.latest)
    return {**base, **view, "data_status": status, "data_error": error,
            "data_as_of": data_as_of, "warnings": list(state.warnings)}


@router.get("/api/portfolio")
async def get_portfolio(deps: AppDeps = Depends(get_deps)):
    return respond(await portfolio_view(deps))


@router.get("/api/history/networth")
async def get_networth_history(deps: AppDeps = Depends(get_deps)):
    """Daily net-worth points (oldest first) for the Home chart; empty until the first EOD run."""
    if deps.repos.history is None:
        return respond({"points": []})
    try:
        rows = await deps.repos.history.list()
    except DB_ERRORS as e:
        return respond({"points": [], "error": str(e) or "database unavailable"})
    return respond({"points": [
        {"date": r["session_date"].isoformat(), "net_worth": r["net_worth"],
         "market_value": r["market_value"], "cash": r["cash"], "invested": r["invested"]}
        for r in rows]})


class WatchlistIn(BaseModel):
    symbols: list[str] = Field(max_length=200)


@router.get("/api/settings/watchlist")
async def get_watchlist(deps: AppDeps = Depends(get_deps)):
    value = await deps.repos.settings.get(WATCHLIST_KEY, [])
    return respond({"symbols": value if isinstance(value, list) else []})


@router.put("/api/settings/watchlist")
async def put_watchlist(body: WatchlistIn, deps: AppDeps = Depends(get_deps)):
    cleaned = [s.strip().upper() for s in body.symbols]
    bad = [raw for raw, s in zip(body.symbols, cleaned) if not SYMBOL_RE.match(s)]
    if bad:
        raise HTTPException(status_code=422, detail=f"invalid symbols: {', '.join(bad)}")
    symbols = list(dict.fromkeys(cleaned))
    await deps.repos.settings.set(WATCHLIST_KEY, symbols)
    return respond({"symbols": symbols})
