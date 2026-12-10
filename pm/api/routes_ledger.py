"""Ledger, opening balance (with a read-only draft from the old app) and reconciliation."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from pm.api.common import AppDeps, get_deps, normalize_symbol, require_login, respond
from pm.clock import PKT
from pm.ledger.compute import compute_ledger
from pm.ledger.models import LedgerEntry, LedgerError
from pm.portfolio.reconcile import reconcile
from pm.store.db import DatabaseUnavailable

log = logging.getLogger("pm.api")
router = APIRouter(dependencies=[Depends(require_login)])

DRAFT_SOURCE = "old app (unverified — check against KTrade)"
_HOLDINGS_SQL = (
    "select ticker, shares, avg_buy_price from public.portfolio_holdings where shares > 0"
)
_CASH_SQL = (
    "select coalesce(sum(case "
    "when tx_type in ('DEPOSIT_TO_KTRADE','DEPOSIT_TO_BROKER','DIVIDEND_SENT_TO_KTRADE',"
    "'DIVIDEND_BANK_TO_BROKER') then amount "
    "when tx_type in ('WITHDRAWAL_FROM_KTRADE','WITHDRAWAL_FROM_BROKER') then -amount "
    "when tx_type = 'FEE_ADJUSTMENT' then amount else 0 end),0) from public.capital_ledger"
)
_READ_ONLY = "set transaction read only"
_WRITE_LOCK = asyncio.Lock()


class EntryIn(BaseModel):
    """One ledger entry. OPENING_POSITION is deliberately absent: opening positions are
    recorded only once, through /api/ledger/opening (sending it here is a 422)."""
    model_config = ConfigDict(extra="forbid")
    entry_type: Literal["BUY", "SELL", "DEPOSIT", "WITHDRAWAL", "DIVIDEND", "FEE",
                        "BONUS_SHARES", "ADJUSTMENT"]
    trade_date: date
    symbol: str | None = None
    quantity: Decimal | None = None
    price: Decimal | None = None
    fees: Decimal = Decimal(0)
    amount: Decimal | None = None
    tax_withheld: Decimal = Decimal(0)
    note: str | None = Field(default=None, max_length=500)


class VoidIn(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


class HoldingIn(BaseModel):
    symbol: str
    shares: Decimal
    avg_cost: Decimal


class OpeningIn(BaseModel):
    cash: Decimal
    holdings: list[HoldingIn] = Field(default_factory=list)
    trade_date: date


class ReconcileIn(BaseModel):
    cash: Decimal
    holdings: list[HoldingIn] = Field(default_factory=list)


def _today(deps: AppDeps) -> date:
    return deps.clock().astimezone(PKT).date()


def _check_date(deps: AppDeps, d: date) -> None:
    if d > _today(deps):
        raise HTTPException(status_code=422, detail=f"trade date {d} is in the future")


async def _validate_append(deps: AppDeps, new: list[LedgerEntry]) -> list[LedgerEntry]:
    """Compute the ledger as if `new` were appended; raises 422 on LedgerError."""
    existing = await deps.repos.ledger.list_entries()
    next_id = max((e.id or 0 for e in existing), default=0) + 1
    # temporary ids after every stored id, so same-day entries apply after existing ones
    trial = [replace(e, id=next_id + i) for i, e in enumerate(new)]
    try:
        compute_ledger(existing + trial)
    except LedgerError as e:
        raise HTTPException(status_code=422, detail=e.message) from None
    return existing


@router.get("/api/ledger")
async def list_ledger(deps: AppDeps = Depends(get_deps)):
    return respond({"entries": await deps.repos.ledger.list_entries()})


@router.post("/api/ledger")
async def add_entry(body: EntryIn, deps: AppDeps = Depends(get_deps)):
    _check_date(deps, body.trade_date)
    symbol = normalize_symbol(body.symbol) if body.symbol else None
    entry = LedgerEntry(None, body.entry_type, body.trade_date, symbol, body.quantity,
                        body.price, body.fees, body.amount, body.tax_withheld, body.note)
    # one writer at a time (single app process): validate + insert can't interleave, so two
    # quick sells of the same shares can't both pass the "enough shares" check
    async with _WRITE_LOCK:
        await _validate_append(deps, [entry])
        saved = await deps.repos.ledger.add(entry)
    return respond(saved, status_code=201)


@router.post("/api/ledger/preview")
async def preview_entry(body: EntryIn, deps: AppDeps = Depends(get_deps)):
    """What the ledger would look like after this entry; saves nothing (422 if it's invalid)."""
    _check_date(deps, body.trade_date)
    symbol = normalize_symbol(body.symbol) if body.symbol else None
    entry = LedgerEntry(None, body.entry_type, body.trade_date, symbol, body.quantity,
                        body.price, body.fees, body.amount, body.tax_withheld, body.note)
    existing = await _validate_append(deps, [entry])
    before = compute_ledger(existing)
    next_id = max((e.id or 0 for e in existing), default=0) + 1
    after = compute_ledger(existing + [replace(entry, id=next_id)])

    def pos(state, sym):
        p = state.positions.get(sym) if sym else None
        return None if p is None else {"shares": p.shares, "avg_cost": p.avg_cost,
                                       "invested": p.invested}

    return respond({"symbol": symbol, "before": pos(before, symbol), "after": pos(after, symbol),
                    "cash_before": before.cash, "cash_after": after.cash})


@router.post("/api/ledger/{entry_id}/void")
async def void_entry(entry_id: int, body: VoidIn, deps: AppDeps = Depends(get_deps)):
    entries = await deps.repos.ledger.list_entries()
    target = next((e for e in entries if e.id == entry_id), None)
    if target is None:
        raise HTTPException(status_code=404, detail=f"ledger entry {entry_id} does not exist")
    if target.voided:
        raise HTTPException(status_code=409, detail=f"ledger entry {entry_id} is already voided")
    trial = [replace(e, voided=True) if e.id == entry_id else e for e in entries]
    try:
        compute_ledger(trial)
    except LedgerError as e:
        raise HTTPException(status_code=422,
                            detail=f"voiding entry {entry_id} would break the ledger: "
                                   f"{e.message}") from None
    try:
        await deps.repos.ledger.void(entry_id, body.reason)
    except ValueError as e:
        code = 404 if "does not exist" in str(e) else 409
        raise HTTPException(status_code=code, detail=str(e)) from None
    return respond({"ok": True, "id": entry_id})


def _dec(v) -> Decimal | None:
    if v is None:
        return None
    if isinstance(v, Decimal):
        return v
    try:
        d = Decimal(str(v))
    except InvalidOperation:
        return None
    return d if d.is_finite() else None


def _warn(what: str, exc: Exception) -> str:
    return f"could not read {what}: {type(exc).__name__}: {str(exc).strip()[:200]}"


async def read_opening_draft(db) -> dict:
    """Read-only draft from the old app's tables. Never writes: each query runs in its own
    READ ONLY transaction. A missing/broken table becomes a warning, not an error."""
    warnings: list[str] = []
    holdings: list[dict] = []
    cash: Decimal | None = None
    try:
        async with db.connection() as conn:
            await conn.execute(_READ_ONLY)
            rows = await (await conn.execute(_HOLDINGS_SQL)).fetchall()
        for ticker, shares, avg in rows:
            sym = (ticker or "").strip().upper()
            sh, ac = _dec(shares), _dec(avg)
            if not sym or sh is None or ac is None:
                warnings.append(f"skipped unreadable old holding row {ticker!r}")
                continue
            holdings.append({"symbol": sym, "shares": sh, "avg_cost": ac})
    except DatabaseUnavailable:
        raise
    except Exception as e:  # noqa: BLE001 - missing table, permissions, type errors
        warnings.append(_warn("public.portfolio_holdings", e))
    try:
        async with db.connection() as conn:
            await conn.execute(_READ_ONLY)
            row = await (await conn.execute(_CASH_SQL)).fetchone()
        cash = _dec(row[0]) if row else None
        if cash is None:
            warnings.append("public.capital_ledger cash total was unreadable")
    except DatabaseUnavailable:
        raise
    except Exception as e:  # noqa: BLE001
        warnings.append(_warn("public.capital_ledger", e))
    return {"source": DRAFT_SOURCE, "cash": cash, "holdings": holdings, "warnings": warnings}


@router.get("/api/ledger/opening-draft")
async def opening_draft(deps: AppDeps = Depends(get_deps)):
    return respond(await read_opening_draft(deps.db))


@router.post("/api/ledger/opening")
async def post_opening(body: OpeningIn, deps: AppDeps = Depends(get_deps)):
    _check_date(deps, body.trade_date)
    if body.cash < 0:
        raise HTTPException(status_code=422, detail="opening cash cannot be negative")
    entries: list[LedgerEntry] = []
    for h in body.holdings:
        entries.append(LedgerEntry(None, "OPENING_POSITION", body.trade_date,
                                   normalize_symbol(h.symbol), h.shares, h.avg_cost,
                                   note="opening balance", source="opening"))
    if body.cash > 0:
        entries.append(LedgerEntry(None, "DEPOSIT", body.trade_date, amount=body.cash,
                                   note="opening cash balance", source="opening"))
    if not entries:
        raise HTTPException(status_code=422, detail="opening balance has no cash or holdings")
    existing = await deps.repos.ledger.list_entries()
    if any(not e.voided and (e.entry_type == "OPENING_POSITION" or e.source == "opening")
           for e in existing):
        raise HTTPException(status_code=409, detail="opening balance already recorded")
    await _validate_append(deps, entries)
    saved = await deps.repos.ledger.add_many(entries)
    return respond({"entries": saved}, status_code=201)


@router.post("/api/reconcile")
async def post_reconcile(body: ReconcileIn, deps: AppDeps = Depends(get_deps)):
    try:
        state = compute_ledger(await deps.repos.ledger.list_entries())
    except LedgerError as e:
        raise HTTPException(status_code=409, detail=f"stored ledger is invalid: {e.message}")
    holdings = [{"symbol": h.symbol, "shares": h.shares, "avg_cost": h.avg_cost}
                for h in body.holdings]
    return respond(reconcile(state, body.cash, holdings))
