"""Ledger domain types. Pure Python, Decimal only, no I/O."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Literal

EntryType = Literal[
    "OPENING_POSITION",
    "BUY",
    "SELL",
    "DEPOSIT",
    "WITHDRAWAL",
    "DIVIDEND",
    "FEE",
    "BONUS_SHARES",
    "ADJUSTMENT",
]


@dataclass(frozen=True)
class LedgerEntry:
    id: int | None
    entry_type: EntryType
    trade_date: date
    symbol: str | None = None
    quantity: Decimal | None = None
    price: Decimal | None = None
    fees: Decimal = Decimal(0)
    amount: Decimal | None = None  # cash for DEPOSIT/WITHDRAWAL/FEE, gross for DIVIDEND, signed for ADJUSTMENT
    tax_withheld: Decimal = Decimal(0)
    note: str | None = None
    source: str = "manual"
    voided: bool = False


@dataclass
class Position:
    symbol: str
    shares: Decimal
    avg_cost: Decimal
    realized_pnl: Decimal = Decimal(0)
    dividends_net: Decimal = Decimal(0)

    @property
    def invested(self) -> Decimal:
        return self.shares * self.avg_cost


@dataclass
class LedgerState:
    positions: dict[str, Position] = field(default_factory=dict)
    cash: Decimal = Decimal(0)
    realized_pnl: Decimal = Decimal(0)
    net_deposits: Decimal = Decimal(0)
    warnings: list[str] = field(default_factory=list)


class LedgerError(ValueError):
    def __init__(self, message: str, entry_id: int | None = None):
        super().__init__(message)
        self.entry_id = entry_id
        self.message = message
