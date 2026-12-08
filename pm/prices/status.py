"""Quote status classification. Pure: no I/O, the caller supplies `now` and the session."""

from datetime import datetime, timedelta
from decimal import Decimal

from pm.clock import PKT
from pm.market_calendar import SessionState
from pm.prices.models import Quote, TvQuote, VerifiedQuote

LIVE_SECONDS = 120
DELAYED_SECONDS = 300
CLOCK_SKEW_SECONDS = 60
TV_MAX_AGE = timedelta(minutes=20)
TV_MAX_DIVERGENCE = Decimal("0.03")


def _fmt_as_of(as_of: datetime, now: datetime) -> str:
    local = as_of.astimezone(PKT)
    if local.date() == now.astimezone(PKT).date():
        return local.strftime("%H:%M")
    return local.strftime("%Y-%m-%d %H:%M")


def _circuit_reason(quote: Quote) -> str | None:
    low, high = quote.circuit_low, quote.circuit_high
    if low is None or high is None:
        return None
    if low <= quote.price <= high:
        return None
    return f"price {quote.price:.2f} outside circuit band {low:.2f}–{high:.2f}"


def _tv_reason(quote: Quote, tv: TvQuote | None, now: datetime) -> str | None:
    if tv is None or tv.price <= 0 or now - tv.provider_time > TV_MAX_AGE:
        return None
    divergence = abs(quote.price - tv.price) / tv.price
    if divergence <= TV_MAX_DIVERGENCE:
        return None
    return (
        f"PSX and TradingView differ by {divergence * 100:.1f}% "
        f"(TradingView {tv.delay_seconds // 60}-min delayed)"
    )


def classify_quote(
    symbol: str,
    quote: Quote | None,
    error: str | None,
    tv: TvQuote | None,
    now: datetime,
    session: SessionState,
) -> VerifiedQuote:
    def result(status, reason):
        return VerifiedQuote(symbol=symbol, status=status, reason=reason, quote=quote, tv=tv)

    if quote is None:
        return result("unavailable", error or "no data")

    reason = _circuit_reason(quote) or _tv_reason(quote, tv, now)
    if reason:
        return result("suspect", reason)

    if session == "unverified":
        return result("delayed", "PSX calendar for this year not loaded")

    if session != "open":
        when = (
            f"last price as of {_fmt_as_of(quote.as_of, now)}"
            if quote.as_of is not None
            else "last price time unknown"
        )
        return result("closed", f"market closed ({session}); {when}")

    if quote.as_of is None:
        return result("stale", "PSX update time unknown")

    age = (now - quote.as_of).total_seconds()
    if age < -CLOCK_SKEW_SECONDS:
        return result("stale", "PSX time is ahead of server clock")
    age = max(age, 0)
    if age <= LIVE_SECONDS:
        return result("live", f"last PSX update {int(age)} s ago")
    if age <= DELAYED_SECONDS:
        return result("delayed", f"last PSX update {int(age // 60)} min ago")
    return result("stale", f"last PSX update {int(age // 60)} min ago")
