from datetime import datetime, timedelta, timezone
from decimal import Decimal

from pm.prices.models import Quote, TvQuote
from pm.prices.status import classify_quote

NOW = datetime(2026, 12, 8, 7, 0, 0, tzinfo=timezone.utc)  # 12:00 PKT


def make_quote(price="120.00", as_of=NOW - timedelta(seconds=30), low="104.99", high="128.33"):
    return Quote(
        symbol="HUBC",
        price=Decimal(price),
        change=None,
        change_pct=None,
        ldcp=None,
        open=None,
        high=None,
        low=None,
        volume=None,
        circuit_low=Decimal(low) if low is not None else None,
        circuit_high=Decimal(high) if high is not None else None,
        as_of=as_of,
        source="psx",
        received_at=NOW,
    )


def make_tv(price="120.00", age=timedelta(minutes=2)):
    return TvQuote(
        symbol="HUBC",
        price=Decimal(price),
        change_pct=None,
        volume=None,
        provider_time=NOW - age,
        delay_seconds=900,
    )


def run(quote, session="open", tv=None, error=None):
    return classify_quote("HUBC", quote, error, tv, NOW, session)


def test_no_quote_is_unavailable_with_error_reason():
    v = run(None, error="PSX returned a maintenance page")
    assert v.status == "unavailable"
    assert v.reason == "PSX returned a maintenance page"
    assert v.quote is None


def test_no_quote_no_error_says_no_data():
    v = run(None)
    assert v.status == "unavailable"
    assert v.reason == "no data"


def test_price_above_circuit_is_suspect():
    v = run(make_quote(price="140.00"))
    assert v.status == "suspect"
    assert v.reason == "price 140.00 outside circuit band 104.99–128.33"


def test_price_below_circuit_is_suspect():
    assert run(make_quote(price="100.00")).status == "suspect"


def test_circuit_check_skipped_unless_both_limits_present():
    v = run(make_quote(price="140.00", low=None, high="128.33"))
    assert v.status == "live"


def test_price_on_circuit_boundary_is_ok():
    assert run(make_quote(price="128.33")).status == "live"


def test_tv_divergence_over_3pct_is_suspect():
    v = run(make_quote(price="125.00"), tv=make_tv(price="120.00"))
    assert v.status == "suspect"
    assert v.reason == "PSX and TradingView differ by 4.2% (TradingView 15-min delayed)"


def test_tv_divergence_within_3pct_is_fine():
    v = run(make_quote(price="122.00"), tv=make_tv(price="120.00"))
    assert v.status == "live"


def test_tv_divergence_ignored_when_tv_older_than_20min():
    v = run(make_quote(price="125.00"), tv=make_tv(price="120.00", age=timedelta(minutes=21)))
    assert v.status == "live"


def test_tv_zero_price_is_ignored():
    v = run(make_quote(price="125.00"), tv=make_tv(price="0"))
    assert v.status == "live"


def test_open_session_fresh_is_live():
    v = run(make_quote(as_of=NOW - timedelta(seconds=120)))
    assert v.status == "live"


def test_open_session_up_to_300s_is_delayed():
    v = run(make_quote(as_of=NOW - timedelta(seconds=121)))
    assert v.status == "delayed"
    assert run(make_quote(as_of=NOW - timedelta(seconds=300))).status == "delayed"


def test_open_session_older_than_300s_is_stale():
    v = run(make_quote(as_of=NOW - timedelta(minutes=7)))
    assert v.status == "stale"
    assert v.reason == "last PSX update 7 min ago"


def test_open_session_as_of_none_is_stale_never_live():
    v = run(make_quote(as_of=None))
    assert v.status == "stale"
    assert "unknown" in v.reason


def test_as_of_far_in_future_is_stale():
    v = run(make_quote(as_of=NOW + timedelta(minutes=5)))
    assert v.status == "stale"
    assert v.reason == "PSX time is ahead of server clock"


def test_as_of_slightly_in_future_counts_as_age_zero():
    v = run(make_quote(as_of=NOW + timedelta(seconds=45)))
    assert v.status == "live"


def test_friday_break_is_closed_not_stale():
    v = run(make_quote(as_of=NOW - timedelta(minutes=60)), session="break")
    assert v.status == "closed"
    assert v.reason == "market closed (break); last price as of 11:00"


def test_closed_states_all_closed():
    for s in ("pre_open", "break", "closed", "holiday", "weekend"):
        v = run(make_quote(as_of=NOW - timedelta(hours=20)), session=s)
        assert v.status == "closed"
        assert s in v.reason


def test_closed_with_as_of_none_says_time_unknown():
    v = run(make_quote(as_of=None), session="closed")
    assert v.status == "closed"
    assert "unknown" in v.reason


def test_closed_on_earlier_day_includes_date():
    v = run(make_quote(as_of=NOW - timedelta(days=3)), session="weekend")
    assert "2026-12-05" in v.reason


def test_unverified_calendar_is_delayed():
    v = run(make_quote(), session="unverified")
    assert v.status == "delayed"
    assert v.reason == "PSX calendar for this year not loaded"


def test_suspect_takes_precedence_over_closed():
    v = run(make_quote(price="140.00"), session="closed")
    assert v.status == "suspect"
