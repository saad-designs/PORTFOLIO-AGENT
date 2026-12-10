from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal


class QuoteParseError(ValueError):
    """A source answered but its payload did not contain a trustworthy quote."""


@dataclass(frozen=True)
class Quote:
    symbol: str
    price: Decimal
    change: Decimal | None
    change_pct: Decimal | None
    ldcp: Decimal | None
    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    volume: int | None
    circuit_low: Decimal | None
    circuit_high: Decimal | None
    as_of: datetime | None
    source: str
    received_at: datetime


@dataclass(frozen=True)
class TvQuote:
    symbol: str
    price: Decimal
    change_pct: Decimal | None
    volume: int | None
    provider_time: datetime  # start of TradingView's current daily bar, not the last-trade time
    delay_seconds: int
    change_abs: Decimal | None = None
    open: Decimal | None = None
    high: Decimal | None = None
    low: Decimal | None = None
    name: str | None = None    # company name ("Systems Limited")
    sector: str | None = None  # TradingView sector ("Technology Services")


QuoteStatus = Literal["live", "delayed", "stale", "closed", "suspect", "unavailable"]


@dataclass(frozen=True)
class VerifiedQuote:
    symbol: str
    status: QuoteStatus
    reason: str
    quote: Quote | None
    tv: TvQuote | None
