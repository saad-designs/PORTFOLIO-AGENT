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
TV_RANGE_LOW = Decimal("0.99")
TV_RANGE_HIGH = Decimal("1.01")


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


def _psx_fresh(quote: Quote, now: datetime) -> bool:
    if quote.as_of is None:
        return False
    return (now - quote.as_of).total_seconds() <= LIVE_SECONDS


def _tv_reason(quote: Quote, tv: TvQuote | None, now: datetime) -> str | None:
    """Ruling R11: TradingView is 15 min delayed, so a fast mover can legitimately diverge
    by more than 3%. Suspect only when the divergence is > 3% AND TradingView's price is
    outside today's PSX range (low x 0.99 .. high x 1.01). Without a day range, the old
    > 3% rule applies only when the PSX quote itself is not fresh."""
    if tv is None or tv.price <= 0 or now - tv.provider_time > TV_MAX_AGE:
        return None
    divergence = abs(quote.price - tv.price) / tv.price
    if divergence <= TV_MAX_DIVERGENCE:
        return None
    if quote.low is not None and quote.high is not None:
        lo, hi = quote.low * TV_RANGE_LOW, quote.high * TV_RANGE_HIGH
        if lo <= tv.price <= hi:
            return None
        return (
            f"PSX and TradingView differ by {divergence * 100:.1f}% and TradingView "
            f"{tv.price:.2f} is outside today's range {quote.low:.2f}–{quote.high:.2f} "
            f"(TradingView {tv.delay_seconds // 60}-min delayed)"
        )
    if _psx_fresh(quote, now):
        return None
    return (
        f"PSX and TradingView differ by {divergence * 100:.1f}% "
        f"(TradingView {tv.delay_seconds // 60}-min delayed)"
    )


def classify_tv_fallback(
    symbol: str,
    tv: TvQuote,
    psx_error: str,
    now: datetime,
    session: SessionState,
) -> VerifiedQuote:
    """PSX could not be fetched (e.g. its site blocks the server's region): price the symbol
    from TradingView instead. Never "live" while TradingView is delayed; the reason says
    where the price came from and how old it is."""
    ldcp = tv.price - tv.change_abs if tv.change_abs is not None else None
    bar_day = tv.provider_time.astimezone(PKT).date()
    # A bar from an earlier session carries that session's date, so the end-of-day job never
    # saves it as today's close.
    as_of = (now - timedelta(seconds=tv.delay_seconds)
             if bar_day == now.astimezone(PKT).date() else tv.provider_time)
    quote = Quote(
        symbol=symbol, price=tv.price, change=tv.change_abs, change_pct=tv.change_pct,
        ldcp=ldcp if ldcp is not None and ldcp > 0 else None,
        open=tv.open, high=tv.high, low=tv.low, volume=tv.volume,
        circuit_low=None, circuit_high=None,
        as_of=as_of, source="tradingview", received_at=now,
    )

    def result(status, reason):
        return VerifiedQuote(symbol=symbol, status=status, reason=reason, quote=quote, tv=tv)

    mins = tv.delay_seconds // 60
    src = f"TradingView price, {mins} min delayed" if mins else "TradingView price"
    why = f"PSX unavailable ({psx_error[:60]})"
    if session in ("open", "unverified"):
        if bar_day != now.astimezone(PKT).date():
            return result("stale", f"{why}; TradingView has no trade today yet "
                                   f"(last session {bar_day:%d %b})")
        if session == "unverified":
            return result("delayed", f"PSX calendar for this year not loaded; {src}; {why}")
        return result("live" if tv.delay_seconds == 0 else "delayed", f"{src}; {why}")
    return result("closed", f"market closed ({session}); closing price of {bar_day:%d %b} "
                            f"from TradingView; {why}")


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
        # holidays unknown: classify by age like an open session, but never "live"
        cal = "PSX calendar for this year not loaded"
        if quote.as_of is None:
            return result("stale", f"{cal}; PSX update time unknown")
        age = (now - quote.as_of).total_seconds()
        if age < -CLOCK_SKEW_SECONDS:
            return result("stale", f"{cal}; PSX time is ahead of server clock")
        age = max(age, 0)
        if age <= DELAYED_SECONDS:
            return result("delayed", f"{cal}; last PSX update {int(age // 60)} min ago")
        return result("stale", f"{cal}; last PSX update {int(age // 60)} min ago")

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
