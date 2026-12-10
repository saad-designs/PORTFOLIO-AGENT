import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
import respx

from pm.clock import PKT
from pm.prices.models import Quote, TvQuote
from pm.prices.psx import QuoteParseError, fetch_company_quotes, parse_company_page
from pm.prices.tradingview import fetch_scan, parse_scan

FIX = Path(__file__).parent / "fixtures"
RECEIVED = datetime(2026, 12, 8, 10, 5, tzinfo=timezone.utc)


def _html(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


def _scan() -> dict:
    return json.loads((FIX / "tradingview_scan.json").read_text(encoding="utf-8"))


def test_parse_sys_fixture():
    q = parse_company_page("SYS", _html("psx_company_SYS.html"), RECEIVED)
    assert q.symbol == "SYS"
    assert q.price == Decimal("116.98")
    assert q.change == Decimal("0.32")
    assert q.change_pct == Decimal("0.27")
    assert q.ldcp == Decimal("116.66")
    assert q.open == Decimal("117.50")
    assert q.high == Decimal("118.00")
    assert q.low == Decimal("116.51")
    assert q.volume == 1339574
    assert q.circuit_low == Decimal("104.99")
    assert q.circuit_high == Decimal("128.33")
    assert q.as_of == datetime(2026, 12, 8, 15, 3, tzinfo=PKT)
    assert q.source == "psx"
    assert q.received_at == RECEIVED


def test_parse_ogdc_fixture():
    q = parse_company_page("OGDC", _html("psx_company_OGDC.html"), RECEIVED)
    assert q.price > 0
    assert q.ldcp is not None
    assert q.as_of is not None


def test_parse_page_without_quote_raises():
    with pytest.raises(QuoteParseError):
        parse_company_page("SYS", "<html><body>Maintenance</body></html>", RECEIVED)


def _page(close: str, change_cls: str = "change__text--pos") -> str:
    return (
        f'<div class="quote__close">{close}</div>'
        f'<div class="quote__change {change_cls}"><div class="change__value">0.50</div>'
        '<div class="change__percent">  (0.40%)</div></div>'
    )


def test_parse_zero_price_raises():
    with pytest.raises(QuoteParseError):
        parse_company_page("SYS", _page("Rs.0.00"), RECEIVED)


def test_parse_unparsable_price_raises():
    with pytest.raises(QuoteParseError):
        parse_company_page("SYS", _page("Rs.N/A"), RECEIVED)


def test_parse_negative_change_sign():
    q = parse_company_page("SYS", _page("Rs.1,100.50", "change__text--neg"), RECEIVED)
    assert q.price == Decimal("1100.50")
    assert q.change == Decimal("-0.50")
    assert q.change_pct == Decimal("-0.40")


@pytest.mark.parametrize("sep", ["—", "–", "-"])
def test_circuit_breaker_separators(sep):
    html = _page("Rs.10.00") + (
        '<div class="tabs__panel" data-name="REG"><div class="stats_item">'
        f'<div class="stats_label">CIRCUIT BREAKER</div><div class="stats_value">9.50 {sep} 10.50</div>'
        "</div></div>"
    )
    q = parse_company_page("X", html, RECEIVED)
    assert (q.circuit_low, q.circuit_high) == (Decimal("9.50"), Decimal("10.50"))


def test_stats_only_from_reg_panel():
    html = _page("Rs.10.00") + (
        '<div class="tabs__panel" data-name="FUT"><div class="stats_item">'
        '<div class="stats_label">Volume</div><div class="stats_value">999</div></div></div>'
    )
    assert parse_company_page("X", html, RECEIVED).volume is None


def test_parse_scan_fixture():
    out = parse_scan(_scan())
    assert set(out) == {"SYS", "OGDC"}
    sys_q = out["SYS"]
    assert sys_q.price == Decimal("116.99")
    assert sys_q.change_pct == Decimal(str(0.28287330704611546))
    assert sys_q.volume == 1312563
    assert sys_q.delay_seconds == 900
    assert sys_q.provider_time == datetime.fromtimestamp(1796704200, tz=timezone.utc)
    assert sys_q.provider_time.utcoffset().total_seconds() == 0
    assert out["OGDC"].change_pct < 0


def test_parse_scan_update_modes():
    def row(mode):
        return {"data": [{"s": "PSX:AAA", "d": [1.5, 0.1, 0.0, 10, mode, 1796704200]}]}

    assert parse_scan(row("streaming"))["AAA"].delay_seconds == 0
    assert parse_scan(row("realtime"))["AAA"].delay_seconds == 0
    assert parse_scan(row("delayed_streaming_600"))["AAA"].delay_seconds == 600
    assert parse_scan(row("weird"))["AAA"].delay_seconds == 900


def test_parse_scan_skips_bad_rows_and_null_price():
    payload = {"data": [{"s": "PSX:AAA", "d": [None, 0, 0, 1, "streaming", 1796704200]}]}
    assert parse_scan(payload) == {}


@respx.mock
async def test_fetch_company_quotes_mixed_results():
    good = _html("psx_company_SYS.html")
    respx.get("https://dps.psx.com.pk/company/SYS").mock(return_value=httpx.Response(200, text=good))
    respx.get("https://dps.psx.com.pk/company/BAD").mock(
        return_value=httpx.Response(200, text="<html>Maintenance</html>")
    )
    respx.get("https://dps.psx.com.pk/company/ERR").mock(return_value=httpx.Response(500))
    async with httpx.AsyncClient() as client:
        out = await fetch_company_quotes(["sys", "BAD", "ERR"], client)
    assert set(out) == {"SYS", "BAD", "ERR"}
    assert isinstance(out["SYS"], Quote) and out["SYS"].price == Decimal("116.98")
    assert isinstance(out["BAD"], QuoteParseError)
    assert isinstance(out["ERR"], httpx.HTTPStatusError)
    assert "Mozilla" in respx.calls[0].request.headers["user-agent"]


@respx.mock
async def test_fetch_scan_posts_body_and_parses():
    route = respx.post("https://scanner.tradingview.com/pakistan/scan").mock(
        return_value=httpx.Response(200, json=_scan())
    )
    async with httpx.AsyncClient() as client:
        out = await fetch_scan(["SYS", "OGDC"], client)
    assert out["SYS"].price == Decimal("116.99")
    body = json.loads(route.calls[0].request.content)
    assert body["symbols"]["tickers"] == ["PSX:SYS", "PSX:OGDC"]
    assert body["columns"] == ["close", "change", "change_abs", "volume", "update_mode", "time",
                               "open", "high", "low", "description", "sector"]


def test_parse_scan_reads_company_name_and_sector():
    payload = {"data": [{"s": "PSX:SYS", "d": [118.86, -1.0, -1.22, 1, "delayed_streaming_900",
                                               1796877000, 120.75, 121.24, 118.2,
                                               "Systems Limited", "Technology Services"]}]}
    q = parse_scan(payload)["SYS"]
    assert q.name == "Systems Limited" and q.sector == "Technology Services"


def test_parse_scan_reads_change_abs_and_day_range():
    # Real shape from the TradingView scanner (FFC, 10 Dec 2026, after the close).
    payload = {"data": [{"s": "PSX:FFC", "d": [576.77, -0.4676, -2.71, 319861,
                                               "delayed_streaming_900", 1796877000,
                                               579.48, 580.48, 575.3]}]}
    q = parse_scan(payload)["FFC"]
    assert q.price == Decimal("576.77") and q.change_abs == Decimal("-2.71")
    assert (q.open, q.high, q.low) == (Decimal("579.48"), Decimal("580.48"), Decimal("575.3"))
    assert q.delay_seconds == 900


def test_parse_scan_old_six_column_rows_still_parse():
    payload = {"data": [{"s": "PSX:FFC", "d": [576.77, -0.4676, -2.71, 1, "delayed_streaming_900",
                                               1796877000]}]}
    q = parse_scan(payload)["FFC"]
    assert q.change_abs == Decimal("-2.71") and q.open is None and q.high is None


@respx.mock
async def test_fetch_scan_http_error_raises():
    respx.post("https://scanner.tradingview.com/pakistan/scan").mock(return_value=httpx.Response(503))
    async with httpx.AsyncClient() as client:
        with pytest.raises(httpx.HTTPStatusError):
            await fetch_scan(["SYS"], client)


def test_tvquote_is_frozen():
    t = TvQuote("A", Decimal(1), None, None, RECEIVED, 0)
    with pytest.raises(Exception):
        t.symbol = "B"  # type: ignore[misc]
