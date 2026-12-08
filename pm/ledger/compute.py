"""Derive holdings, cash and realized P&L from an append-only list of entries.

Average-cost method, as KTrade reports. Decimal throughout; stored values are
never rounded.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Sequence

from pm.ledger.models import LedgerEntry, LedgerError, LedgerState, Position

ZERO = Decimal(0)
_NEEDS_SYMBOL = {"OPENING_POSITION", "BUY", "SELL", "BONUS_SHARES", "DIVIDEND"}
_TRADES = {"OPENING_POSITION", "BUY", "SELL"}
_CASH_ONLY = {"DEPOSIT", "WITHDRAWAL", "FEE"}


def _norm(symbol: str | None) -> str | None:
    if symbol is None:
        return None
    s = symbol.strip().upper()
    return s or None


def _held(e: LedgerEntry, state: LedgerState) -> Decimal:
    sym = _norm(e.symbol)
    pos = state.positions.get(sym) if sym else None
    return pos.shares if pos else ZERO


def validate_entry(e: LedgerEntry, state: LedgerState) -> None:
    def fail(msg: str):
        raise LedgerError(msg, e.id)

    t = e.entry_type
    sym = _norm(e.symbol)
    if t not in _NEEDS_SYMBOL | _CASH_ONLY | {"ADJUSTMENT"}:
        fail(f"unknown entry type {t!r}")
    if t in _NEEDS_SYMBOL and sym is None:
        fail(f"{t} requires a symbol")
    if e.fees is None or e.fees < 0:
        fail("fees cannot be negative")

    if t in _TRADES:
        if e.quantity is None or e.quantity <= 0:
            fail(f"{t} quantity must be greater than 0")
        if e.price is None or e.price <= 0:
            fail(f"{t} price must be greater than 0")
        if t == "OPENING_POSITION" and _held(e, state) > 0:
            fail(f"opening position for {sym} already exists")
        if t == "SELL":
            held = _held(e, state)
            if e.quantity > held:
                fail(f"cannot sell {e.quantity} {sym}: only {held} held")
            if e.fees > e.quantity * e.price:
                fail(f"sell fees {e.fees} exceed proceeds {e.quantity * e.price}")
    elif t == "BONUS_SHARES":
        if e.quantity is None or e.quantity <= 0:
            fail("BONUS_SHARES quantity must be greater than 0")
        if _held(e, state) <= 0:
            fail(f"cannot add bonus shares: {sym} is not held")
    elif t in _CASH_ONLY:
        if e.amount is None or e.amount <= 0:
            fail(f"{t} amount must be greater than 0")
    elif t == "DIVIDEND":
        if e.amount is None or e.amount <= 0:
            fail("DIVIDEND amount must be greater than 0")
        if e.tax_withheld is None or e.tax_withheld < 0 or e.tax_withheld > e.amount:
            fail("DIVIDEND tax_withheld must be between 0 and the gross amount")
    elif t == "ADJUSTMENT":
        if not (e.note and e.note.strip()):
            fail("ADJUSTMENT requires a note")
        has_amount = e.amount is not None and e.amount != 0
        has_qty = e.quantity is not None and e.quantity != 0
        if not (has_amount or has_qty):
            fail("ADJUSTMENT needs a non-zero amount or quantity")
        if has_qty:
            if sym is None:
                fail("ADJUSTMENT with a quantity requires a symbol")
            held = _held(e, state)
            if held <= 0:
                fail(f"cannot adjust shares: {sym} is not held")
            if held + e.quantity < 0:
                fail(f"adjustment would leave {held + e.quantity} {sym} shares")


def _apply(e: LedgerEntry, state: LedgerState) -> None:
    t = e.entry_type
    sym = _norm(e.symbol)
    pos = state.positions.get(sym) if sym else None

    if t == "OPENING_POSITION":
        state.positions[sym] = Position(sym, e.quantity, e.price)
    elif t == "BUY":
        cost = e.quantity * e.price + e.fees
        if pos is None:
            state.positions[sym] = Position(sym, e.quantity, cost / e.quantity)
        else:
            new_shares = pos.shares + e.quantity
            pos.avg_cost = (pos.invested + cost) / new_shares
            pos.shares = new_shares
        state.cash -= cost
    elif t == "SELL":
        proceeds = e.quantity * e.price - e.fees
        pnl = proceeds - e.quantity * pos.avg_cost
        pos.realized_pnl += pnl
        state.realized_pnl += pnl
        pos.shares -= e.quantity
        state.cash += proceeds
        if pos.shares == 0:
            del state.positions[sym]
    elif t == "BONUS_SHARES":
        invested = pos.invested
        pos.shares += e.quantity
        pos.avg_cost = invested / pos.shares
    elif t == "DIVIDEND":
        net = e.amount - e.tax_withheld
        state.cash += net
        if pos is not None:
            pos.dividends_net += net
    elif t == "DEPOSIT":
        state.cash += e.amount
        state.net_deposits += e.amount
    elif t == "WITHDRAWAL":
        state.cash -= e.amount
        state.net_deposits -= e.amount
    elif t == "FEE":
        state.cash -= e.amount
    elif t == "ADJUSTMENT":
        if e.amount:
            state.cash += e.amount
        if e.quantity:
            invested = pos.invested
            pos.shares += e.quantity
            if pos.shares == 0:
                del state.positions[sym]
            else:
                pos.avg_cost = invested / pos.shares


def compute_ledger(entries: Sequence[LedgerEntry]) -> LedgerState:
    state = LedgerState()
    ordered = sorted(entries, key=lambda x: (x.trade_date, x.id or 0))
    for e in ordered:
        if e.voided:
            continue
        validate_entry(e, state)
        _apply(e, state)
        if state.cash < 0:
            state.warnings.append(
                f"cash negative ({state.cash}) after entry {e.id} on {e.trade_date}"
            )
    return state
