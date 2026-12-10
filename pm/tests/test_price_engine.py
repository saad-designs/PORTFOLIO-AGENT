from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from pm.clock import PKT
from pm.prices.engine import PriceEngine
from pm.prices.models import Quote, QuoteParseError, TvQuote

OPEN = datetime(2026, 12, 8, 11, 0, tzinfo=PKT)  # Tuesday, 2026 calendar complete
CLOSED = datetime(2026, 12, 8, 17, 0, tzinfo=PKT)
FRI_BREAK = datetime(2026, 12, 11, 13, 0, tzinfo=PKT)
HOLIDAY_2027 = datetime(2027, 3, 2, 11, 0, tzinfo=PKT)  # Tuesday, 2027 file incomplete


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


def make_quote(symbol, now, age_s=5, price="100"):
    return Quote(
        symbol=symbol, price=Decimal(price), change=None, change_pct=None, ldcp=None,
        open=None, high=None, low=None, volume=None, circuit_low=None, circuit_high=None,
        as_of=now - timedelta(seconds=age_s), source="psx", received_at=now,
    )


class Harness:
    def __init__(self, now=OPEN, symbols=("AAA", "BBB"), quotes="fake", age_s=5):
        self.clock = Clock(now)
        self.symbols = set(symbols)
        self.age_s = age_s
        self.psx_error = None  # Exception applied to every symbol when set
        self.psx_errors_for = set()
        self.tv_error = None
        self.tv = {}
        self.alert_checks = []
        self.failures = []
        self.started = []
        self.finished = []
        self.upserted = []
        self.upsert_error = None
        h = self

        class Runs:
            async def start(self, job, trigger):
                h.started.append((job, trigger))
                return len(h.started)

            async def finish(self, run_id, status, summary, items, error, log):
                h.finished.append(
                    {"id": run_id, "status": status, "summary": summary, "error": error}
                )

        class Quotes:
            async def upsert(self, vq):
                if h.upsert_error:
                    raise h.upsert_error
                h.upserted.append(vq)

        async def fetch_psx(symbols):
            out = {}
            for s in symbols:
                if h.psx_error is not None or s in h.psx_errors_for:
                    out[s] = h.psx_error or QuoteParseError(f"no quote for {s}")
                else:
                    out[s] = make_quote(s, h.clock.now, h.age_s)
            return out

        async def fetch_tv(symbols):
            if h.tv_error:
                raise h.tv_error
            return h.tv

        async def provider():
            return h.symbols

        async def on_alert_check(latest):
            h.alert_checks.append(latest)

        async def on_failure(job, message):
            h.failures.append((job, message))

        self.engine = PriceEngine(
            fetch_psx, fetch_tv, Quotes() if quotes == "fake" else quotes, Runs(),
            symbols_provider=provider, on_alert_check=on_alert_check,
            on_failure=on_failure, clock=self.clock,
        )


async def test_cycle_classifies_and_keeps_latest():
    h = Harness()
    latest = await h.engine.cycle()
    assert set(latest) == {"AAA", "BBB"}
    assert latest["AAA"].status == "live"
    assert h.engine.latest["BBB"].quote.price == Decimal("100")
    assert len(h.upserted) == 2
    assert len(h.alert_checks) == 1
    assert h.engine.health()["state"] == "ok"
    assert h.engine.health()["counts"] == {"live": 2}


def test_interval_20s_open_1800s_closed():
    h = Harness(now=OPEN)
    assert h.engine.interval_seconds() == 20
    h.clock.now = CLOSED
    assert h.engine.interval_seconds() == 1800
    h.clock.now = FRI_BREAK
    assert h.engine.interval_seconds() == 1800


async def test_all_parse_failures_record_failed_run_and_alert():
    h = Harness(symbols=("AAA", "BBB", "CCC", "DDD"))
    h.psx_error = QuoteParseError("maintenance page")
    latest = await h.engine.cycle()
    assert all(v.status == "unavailable" for v in latest.values())
    assert len(h.finished) == 1 and h.finished[0]["status"] == "failed"
    assert "maintenance page" in h.finished[0]["error"] or "maintenance page" in h.finished[0]["summary"]
    assert len(h.failures) == 1
    assert h.failures[0][0] == "prices"
    assert h.failures[0][1].startswith("PSX source down")
    assert h.engine.health()["source_down"] is True
    assert h.engine.health()["state"] == "down"


async def test_source_down_alerts_once_per_outage_and_rearms():
    h = Harness()
    h.psx_error = QuoteParseError("boom")
    await h.engine.cycle()
    await h.engine.cycle()
    await h.engine.cycle()
    assert len(h.failures) == 1 and len(h.finished) == 1
    h.psx_error = None
    await h.engine.cycle()
    assert h.engine.health()["source_down"] is False
    h.psx_error = QuoteParseError("boom again")
    await h.engine.cycle()
    assert len(h.failures) == 2 and len(h.finished) == 2


async def test_partial_psx_failure_is_not_source_down():
    h = Harness()
    h.psx_errors_for = {"BBB"}
    latest = await h.engine.cycle()
    assert latest["BBB"].status == "unavailable"
    assert latest["AAA"].status == "live"
    assert h.failures == [] and h.finished == []
    assert h.engine.health()["state"] == "degraded"


async def test_tradingview_failure_is_not_a_cycle_failure():
    h = Harness()
    h.tv_error = RuntimeError("tv 500")
    latest = await h.engine.cycle()
    assert latest["AAA"].status == "live"
    assert h.failures == [] and h.finished == []
    assert "tradingview" in h.engine.last_note.lower()


async def test_empty_symbols_returns_empty_and_records_nothing():
    h = Harness(symbols=())
    assert await h.engine.cycle() == {}
    assert h.failures == [] and h.finished == [] and h.started == []
    assert h.engine.last_note == "no symbols to price"


async def test_three_stale_cycles_alert_once():
    h = Harness(age_s=900)  # stale while open
    for _ in range(2):
        await h.engine.cycle()
    assert h.failures == []
    await h.engine.cycle()
    assert len(h.failures) == 1
    assert h.failures[0][1].startswith("prices stale during market hours")
    await h.engine.cycle()
    await h.engine.cycle()
    assert len(h.failures) == 1
    # recovery re-arms, then a new streak alerts again
    h.age_s = 5
    await h.engine.cycle()
    h.age_s = 900
    for _ in range(3):
        await h.engine.cycle()
    assert len(h.failures) == 2


async def test_no_stale_alert_during_friday_break():
    h = Harness(now=FRI_BREAK, age_s=3600)
    for _ in range(6):
        await h.engine.cycle()
    assert h.failures == []


async def test_break_resets_consecutive_counter():
    h = Harness(age_s=900)
    await h.engine.cycle()
    await h.engine.cycle()
    h.clock.now = FRI_BREAK
    await h.engine.cycle()
    h.clock.now = OPEN
    await h.engine.cycle()
    await h.engine.cycle()
    assert h.failures == []
    await h.engine.cycle()
    assert len(h.failures) == 1


async def test_stale_alert_suppressed_when_calendar_incomplete_and_nothing_live():
    h = Harness(now=HOLIDAY_2027, age_s=900)
    for _ in range(5):
        await h.engine.cycle()
    assert h.failures == []


async def test_stale_alert_fires_in_incomplete_calendar_if_live_seen_today():
    h = Harness(now=HOLIDAY_2027, age_s=5)
    await h.engine.cycle()  # live today
    h.age_s = 900
    for _ in range(3):
        await h.engine.cycle()
    assert len(h.failures) == 1


async def test_db_failure_keeps_memory_quotes():
    h = Harness()
    h.upsert_error = RuntimeError("db down")
    latest = await h.engine.cycle()
    assert latest["AAA"].status == "live"
    assert h.engine.latest["AAA"].status == "live"
    assert len(h.alert_checks) == 1


async def test_quotes_none_memory_only():
    h = Harness(quotes=None)
    latest = await h.engine.cycle()
    assert latest["AAA"].status == "live"
    assert h.engine.latest["AAA"].status == "live"


async def test_fifteen_minute_summary_run():
    h = Harness()
    await h.engine.cycle()
    h.clock.now = OPEN + timedelta(minutes=5)
    await h.engine.cycle()
    assert h.finished == []
    h.clock.now = OPEN + timedelta(minutes=15)
    await h.engine.cycle()
    assert h.started == [("prices", "scheduled")]
    assert len(h.finished) == 1
    assert h.finished[0]["status"] == "success"
    assert "3 cycles" in h.finished[0]["summary"]
    assert "live" in h.finished[0]["summary"]
    # next window starts fresh
    h.clock.now = OPEN + timedelta(minutes=20)
    await h.engine.cycle()
    assert len(h.finished) == 1


async def test_summary_status_partial_and_failed():
    h = Harness()
    h.psx_errors_for = {"BBB"}
    await h.engine.cycle()
    h.clock.now = OPEN + timedelta(minutes=16)
    await h.engine.cycle()
    assert h.finished[-1]["status"] == "partial"

    h2 = Harness()
    h2.psx_error = QuoteParseError("x")
    await h2.engine.cycle()
    h2.clock.now = OPEN + timedelta(minutes=16)
    await h2.engine.cycle()
    assert h2.finished[-1]["status"] == "failed"


async def test_run_forever_survives_bad_cycle(monkeypatch):
    import asyncio

    h = Harness()
    calls = {"n": 0}
    real = h.engine.cycle

    async def flaky():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("boom")
        return await real()

    sleeps = []

    async def fake_sleep(s):
        sleeps.append(s)
        if len(sleeps) >= 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(h.engine, "cycle", flaky)
    monkeypatch.setattr("pm.prices.engine.asyncio.sleep", fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        await h.engine.run_forever()
    assert calls["n"] == 2
    assert sleeps == [20, 20]


MON_PRE = datetime(2026, 12, 7, 9, 0, tzinfo=PKT)  # Monday 09:00
FRI_1205 = datetime(2026, 12, 11, 12, 5, tzinfo=PKT)


def _walk_sleeps(h, until):
    """Advance the fake clock by each scheduled sleep; return wake times up to `until`."""
    wakes = []
    while h.clock.now < until:
        h.clock.now += timedelta(seconds=h.engine.interval_seconds())
        wakes.append(h.clock.now)
    return wakes


def test_sleep_wakes_at_monday_open():
    h = Harness(now=MON_PRE)
    assert h.engine.interval_seconds() <= 32 * 60 + 1
    wakes = _walk_sleeps(h, datetime(2026, 12, 7, 9, 32, tzinfo=PKT))
    assert datetime(2026, 12, 7, 9, 32, tzinfo=PKT) <= wakes[-1] <= datetime(
        2026, 12, 7, 9, 33, tzinfo=PKT)
    from pm.market_calendar import session_state
    assert session_state(wakes[-1]) == "open"


def test_sleep_wakes_at_friday_second_session():
    h = Harness(now=FRI_1205)
    wakes = _walk_sleeps(h, datetime(2026, 12, 11, 14, 32, tzinfo=PKT))
    assert datetime(2026, 12, 11, 14, 32, tzinfo=PKT) <= wakes[-1] <= datetime(
        2026, 12, 11, 14, 33, tzinfo=PKT)


async def test_health_not_down_while_sleeping_until_open(monkeypatch):
    import asyncio

    h = Harness(now=MON_PRE)
    await h.engine.cycle()

    async def stop(_s):
        raise asyncio.CancelledError

    monkeypatch.setattr("pm.prices.engine.asyncio.sleep", stop)
    with pytest.raises(asyncio.CancelledError):
        await h.engine.run_forever()  # one cycle, schedules the sleep to 09:32
    assert h.engine._scheduled_interval <= 1800
    h.clock.now = datetime(2026, 12, 7, 9, 31, tzinfo=PKT)  # 31 min after, still sleeping
    assert h.engine.health()["state"] != "down"


async def test_health_down_when_provider_raises_forever(monkeypatch):
    import asyncio

    h = Harness(now=OPEN)

    async def broken():
        raise ConnectionError("db unavailable")

    h.engine._symbols = broken
    n = {"i": 0}

    async def stop(_s):
        n["i"] += 1
        if n["i"] >= 2:
            raise asyncio.CancelledError

    monkeypatch.setattr("pm.prices.engine.asyncio.sleep", stop)
    with pytest.raises(asyncio.CancelledError):
        await h.engine.run_forever()
    assert h.engine.cycle_errors == 2
    assert h.engine.health()["state"] == "degraded"  # starting
    h.clock.now = OPEN + timedelta(seconds=61)
    assert h.engine.health()["state"] == "down"


async def test_failed_symbol_keeps_last_good_quote_as_stale():
    h = Harness()
    await h.engine.cycle()
    h.clock.now = OPEN + timedelta(minutes=10)
    h.psx_errors_for = {"BBB"}
    latest = await h.engine.cycle()
    b = latest["BBB"]
    assert b.status == "stale"
    assert b.quote is not None and b.quote.price == Decimal("100")
    assert b.reason.startswith("PSX fetch failed (QuoteParseError")
    assert "showing last price from 10:5" in b.reason  # as_of 10:59:55 PKT
    assert latest["AAA"].status == "live"
    assert h.upserted[-1].symbol == "BBB" and h.upserted[-1].quote is not None


async def test_recent_quote_on_fetch_failure_is_never_live():
    h = Harness()
    await h.engine.cycle()
    h.clock.now = OPEN + timedelta(seconds=20)
    h.psx_errors_for = {"BBB"}
    latest = await h.engine.cycle()
    assert latest["BBB"].status != "live"
    assert latest["BBB"].quote is not None


def tvq(symbol, now, price="576.77", change_abs="-2.71", delay=900, bar_day_offset=0):
    bar = (now - timedelta(days=bar_day_offset)).replace(hour=9, minute=30, second=0, microsecond=0)
    return TvQuote(symbol, Decimal(price), Decimal("-0.47"), 1000, bar, delay,
                   change_abs=Decimal(change_abs), open=Decimal("579"), high=Decimal("580"),
                   low=Decimal("575"))


async def test_psx_blocked_open_session_uses_tradingview_as_delayed():
    """PSX's site answers 462 'Forbidden Region' from the server: TradingView prices everything."""
    h = Harness()
    h.psx_error = QuoteParseError("Client error '462 '")
    h.tv = {s: tvq(s, OPEN) for s in ("AAA", "BBB")}
    latest = await h.engine.cycle()
    a = latest["AAA"]
    assert a.status == "delayed"
    assert a.quote.price == Decimal("576.77") and a.quote.source == "tradingview"
    assert a.quote.ldcp == Decimal("579.48")  # 576.77 - (-2.71): day P&L works
    assert "TradingView price, 15 min delayed" in a.reason and "462" in a.reason
    assert h.failures == [] and h.finished == []  # priced, so no "source down" alert
    health = h.engine.health()
    assert health["source_down"] is False and health["state"] == "ok"
    assert health["tradingview_fallback"] == 2 and health["psx_errors"] == 2


async def test_psx_blocked_after_close_shows_tradingview_closing_price():
    h = Harness(now=CLOSED)
    h.psx_error = QuoteParseError("462")
    h.tv = {s: tvq(s, CLOSED) for s in ("AAA", "BBB")}
    latest = await h.engine.cycle()
    assert latest["AAA"].status == "closed"
    assert latest["AAA"].quote.price == Decimal("576.77")
    assert latest["AAA"].quote.ldcp == Decimal("579.48")
    assert "closing price of 08 Dec from TradingView" in latest["AAA"].reason
    assert latest["AAA"].quote.as_of.date() == CLOSED.date()  # today's close: EOD can save it
    assert h.engine.health()["state"] == "ok"


async def test_tradingview_bar_from_earlier_session_keeps_its_date():
    h = Harness(now=CLOSED)
    h.psx_error = QuoteParseError("462")
    h.tv = {s: tvq(s, CLOSED, bar_day_offset=1) for s in ("AAA", "BBB")}
    latest = await h.engine.cycle()
    assert latest["AAA"].status == "closed"
    assert latest["AAA"].quote.as_of.astimezone(PKT).date() == (CLOSED - timedelta(days=1)).date()


async def test_tradingview_without_todays_bar_is_stale_during_session():
    h = Harness()
    h.psx_error = QuoteParseError("462")
    h.tv = {"AAA": tvq("AAA", OPEN, bar_day_offset=1), "BBB": tvq("BBB", OPEN)}
    latest = await h.engine.cycle()
    assert latest["AAA"].status == "stale" and "no trade today" in latest["AAA"].reason
    assert latest["BBB"].status == "delayed"


async def test_blocked_psx_is_retried_every_10_minutes_not_every_cycle():
    h = Harness()
    calls = []
    orig = h.engine._fetch_psx

    async def counting(symbols):
        calls.append(h.clock.now)
        return await orig(symbols)

    h.engine._fetch_psx = counting
    h.psx_error = QuoteParseError("462")
    h.tv = {s: tvq(s, OPEN) for s in ("AAA", "BBB")}
    await h.engine.cycle()
    h.clock.now = OPEN + timedelta(minutes=5)
    latest = await h.engine.cycle()
    assert len(calls) == 1  # skipped
    assert latest["AAA"].status == "delayed" and "not retried until" in latest["AAA"].reason
    h.clock.now = OPEN + timedelta(minutes=10)
    h.psx_error = None  # PSX reachable again
    latest = await h.engine.cycle()
    assert len(calls) == 2 and latest["AAA"].status == "live"
    h.clock.now = OPEN + timedelta(minutes=10, seconds=20)
    await h.engine.cycle()
    assert len(calls) == 3  # back to every cycle


async def test_psx_retry_window_clears_when_tradingview_stops_covering():
    h = Harness()
    calls = []
    orig = h.engine._fetch_psx

    async def counting(symbols):
        calls.append(h.clock.now)
        return await orig(symbols)

    h.engine._fetch_psx = counting
    h.psx_error = QuoteParseError("462")
    h.tv = {s: tvq(s, OPEN) for s in ("AAA", "BBB")}
    await h.engine.cycle()
    h.clock.now = OPEN + timedelta(minutes=1)
    h.tv = {"AAA": tvq("AAA", OPEN)}  # TradingView lost BBB: PSX must be asked next cycle
    await h.engine.cycle()
    assert len(calls) == 1
    h.clock.now = OPEN + timedelta(minutes=1, seconds=20)
    h.psx_error = None
    latest = await h.engine.cycle()
    assert len(calls) == 2 and latest["BBB"].status == "live"


async def test_future_dated_psx_quote_does_not_block_tradingview():
    h = Harness(age_s=-600)  # PSX clock 10 min ahead
    await h.engine.cycle()
    h.clock.now = OPEN + timedelta(seconds=20)
    h.psx_errors_for = {"BBB"}
    h.tv = {"BBB": tvq("BBB", OPEN)}
    latest = await h.engine.cycle()
    assert latest["BBB"].quote.source == "tradingview"


async def test_psx_and_tradingview_both_down_still_alerts():
    h = Harness()
    h.psx_error = QuoteParseError("462")
    h.tv_error = RuntimeError("tv down")
    latest = await h.engine.cycle()
    assert all(v.status == "unavailable" for v in latest.values())
    assert len(h.failures) == 1 and h.engine.health()["state"] == "down"


async def test_fresher_psx_quote_beats_delayed_tradingview():
    h = Harness()
    await h.engine.cycle()  # live PSX at 10:59:55
    h.clock.now = OPEN + timedelta(minutes=2)
    h.psx_errors_for = {"BBB"}
    h.tv = {"BBB": tvq("BBB", OPEN)}  # 15 min delayed: older than the last PSX quote
    latest = await h.engine.cycle()
    assert latest["BBB"].quote.source == "psx"
    assert latest["BBB"].reason.startswith("PSX fetch failed")


async def test_failed_symbol_without_previous_quote_is_unavailable():
    h = Harness()
    h.psx_errors_for = {"BBB"}
    latest = await h.engine.cycle()
    assert latest["BBB"].status == "unavailable" and latest["BBB"].quote is None


async def test_finish_failure_does_not_orphan_running_row():
    h = Harness()
    calls = []
    orig = h.engine._runs

    class FlakyRuns:
        async def start(self, job, trigger):
            return 7

        async def finish(self, run_id, status, summary, items, error, log):
            calls.append((run_id, status, error))
            if len(calls) == 1:
                raise RuntimeError("db blip")

    h.engine._runs = FlakyRuns()
    h.psx_error = QuoteParseError("down")
    await h.engine.cycle()
    assert len(calls) == 2
    assert calls[1][0] == 7 and calls[1][1] == "failed" and "finish failed" in calls[1][2]
    assert len(h.failures) == 1
