from datetime import date, datetime, timezone

import pytest

from pm.clock import PKT
from pm import market_calendar
from pm.market_calendar import (
    CalendarDataError,
    calendar_complete,
    is_open,
    last_session_close,
    session_state,
    trading_day,
)


def pkt(y, m, d, hh=0, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=PKT)


@pytest.mark.parametrize(
    "dt,expected",
    [
        (pkt(2026, 11, 23, 9, 31), "pre_open"),
        (pkt(2026, 11, 23, 9, 32), "open"),
        (pkt(2026, 11, 23, 15, 29), "open"),
        (pkt(2026, 11, 23, 15, 30), "closed"),
        (pkt(2026, 11, 27, 9, 16), "pre_open"),
        (pkt(2026, 11, 27, 9, 17), "open"),
        (pkt(2026, 11, 27, 11, 59), "open"),
        (pkt(2026, 11, 27, 12, 0), "break"),
        (pkt(2026, 11, 27, 14, 31), "break"),
        (pkt(2026, 11, 27, 14, 32), "open"),
        (pkt(2026, 11, 27, 16, 30), "closed"),
        (pkt(2026, 2, 5, 10, 0), "holiday"),
        (pkt(2026, 11, 21, 10, 0), "weekend"),
        (pkt(2028, 1, 4, 10, 0), "unverified"),
        (pkt(2027, 3, 23, 10, 0), "holiday"),
        # weekend in a missing year: weekends are certain, so weekend wins
        (pkt(2028, 1, 1, 10, 0), "weekend"),
        (pkt(2028, 1, 2, 10, 0), "weekend"),
    ],
)
def test_session_state(dt, expected):
    assert session_state(dt) == expected


def test_aware_utc_is_converted():
    assert session_state(datetime(2026, 11, 23, 4, 32, tzinfo=timezone.utc)) == "open"


def test_naive_is_pkt():
    assert session_state(datetime(2026, 11, 23, 9, 32)) == "open"


def test_is_open():
    assert is_open(pkt(2026, 11, 23, 10)) is True
    assert is_open(pkt(2026, 11, 23, 16)) is False
    assert is_open(pkt(2028, 1, 4, 10)) is None
    assert is_open(pkt(2028, 1, 1, 10)) is False


def test_trading_day():
    assert trading_day(date(2026, 11, 23)) is True
    assert trading_day(date(2026, 11, 21)) is False
    assert trading_day(date(2026, 2, 5)) is False
    assert trading_day(date(2028, 1, 4)) is None
    assert trading_day(date(2028, 1, 1)) is False


def test_last_session_close_friday_break():
    assert last_session_close(pkt(2026, 11, 27, 13)) == pkt(2026, 11, 27, 12)


def test_last_session_close_over_weekend():
    assert last_session_close(pkt(2026, 11, 30, 8)) == pkt(2026, 11, 27, 16, 30)


def test_last_session_close_after_close_same_day():
    assert last_session_close(pkt(2026, 11, 23, 16)) == pkt(2026, 11, 23, 15, 30)


def test_last_session_close_skips_holiday():
    # 2026-02-05 (Thu) is a holiday; from Fri 06 morning back to Wed 04 15:30
    assert last_session_close(pkt(2026, 2, 6, 8)) == pkt(2026, 2, 4, 15, 30)


def test_last_session_close_unverified_year_is_none():
    assert last_session_close(pkt(2028, 1, 4, 10)) is None
    # Mon 2028-01-03 is itself a weekday in a year missing from the file
    assert last_session_close(pkt(2028, 1, 3, 8)) is None


def test_calendar_complete():
    assert calendar_complete(date(2026, 6, 1)) is True
    assert calendar_complete(date(2027, 6, 1)) is False
    assert calendar_complete(date(2028, 6, 1)) is False


def test_2027_state_unchanged():
    assert session_state(pkt(2027, 3, 23, 10)) == "holiday"
    assert session_state(pkt(2027, 6, 1, 10)) == "open"


@pytest.mark.parametrize("content", [None, "{not json", '{"nope": 1}'])
def test_bad_holiday_file(tmp_path, content):
    p = tmp_path / "h.json"
    if content is not None:
        p.write_text(content, encoding="utf-8")
    with pytest.raises(CalendarDataError, match="h.json"):
        market_calendar._load(p)
    market_calendar._reset_cache()

def test_next_session_start():
    from pm.market_calendar import next_session_start

    assert next_session_start(pkt(2026, 11, 23, 9, 0)) == pkt(2026, 11, 23, 9, 32)
    assert next_session_start(pkt(2026, 11, 27, 12, 5)) == pkt(2026, 11, 27, 14, 32)  # Friday
    assert next_session_start(pkt(2026, 11, 27, 17, 0)) == pkt(2026, 11, 30, 9, 32)  # weekend skip
    assert next_session_start(pkt(2026, 11, 23, 9, 32)) == pkt(2026, 11, 24, 9, 32)  # strictly after
    assert next_session_start(pkt(2035, 3, 5, 9, 0)) is None  # unverified year


def test_holiday_file_with_bom_loads(tmp_path):
    p = tmp_path / "h.json"
    body = '{"years": {"2030": {"holidays": [{"date": "2030-01-07", "name": "x"}]}}}'
    p.write_bytes(b"\xef\xbb\xbf" + body.encode("utf-8"))
    data = market_calendar._load(p)
    assert data[2030][0] == frozenset({date(2030, 1, 7)}) and data[2030][1] is True