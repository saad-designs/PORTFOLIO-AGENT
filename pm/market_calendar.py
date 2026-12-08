"""PSX market calendar: session state, trading days and last session close.

Precedence ruling: a year missing from the holiday file makes every *weekday*
in that year ``unverified`` (holidays are unknown, so we never claim "open").
A *weekend* in a missing year still returns ``weekend``, because weekends are
certain regardless of the holiday list. In a verified year, holiday and
weekend are reported normally.
"""
import json
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Literal

from pm.clock import PKT

SessionState = Literal["pre_open", "open", "break", "closed", "holiday", "weekend", "unverified"]

_HOLIDAY_FILE = Path(__file__).resolve().parent / "data" / "psx_holidays.json"

# (open, close) per session, minutes exact, end-exclusive.
_MON_THU = ((time(9, 32), time(15, 30)),)
_FRI = ((time(9, 17), time(12, 0)), (time(14, 32), time(16, 30)))

_cache: dict[int, frozenset[date]] | None = None


def _load() -> dict[int, frozenset[date]]:
    global _cache
    if _cache is None:
        with open(_HOLIDAY_FILE, encoding="utf-8") as f:
            raw = json.load(f)
        _cache = {
            int(year): frozenset(date.fromisoformat(h["date"]) for h in body.get("holidays", []))
            for year, body in raw.get("years", {}).items()
        }
    return _cache


def _to_pkt(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=PKT)
    return dt.astimezone(PKT)


def _sessions(d: date):
    return _FRI if d.weekday() == 4 else _MON_THU


def _day_kind(d: date) -> Literal["trading", "holiday", "weekend", "unverified"]:
    if d.weekday() >= 5:
        return "weekend"
    holidays = _load().get(d.year)
    if holidays is None:
        return "unverified"
    return "holiday" if d in holidays else "trading"


def trading_day(d: date) -> bool | None:
    """True on a trading day, False on weekend/holiday, None if the year is unverified."""
    kind = _day_kind(d)
    if kind == "unverified":
        return None
    return kind == "trading"


def session_state(dt: datetime) -> SessionState:
    local = _to_pkt(dt)
    kind = _day_kind(local.date())
    if kind != "trading":
        return kind
    t = local.time()
    sessions = _sessions(local.date())
    if t < sessions[0][0]:
        return "pre_open"
    for start, end in sessions:
        if start <= t < end:
            return "open"
    if t >= sessions[-1][1]:
        return "closed"
    return "break"


def is_open(dt: datetime) -> bool | None:
    """True/False, or None when the date's year is unverified."""
    state = session_state(dt)
    if state == "unverified":
        return None
    return state == "open"


def last_session_close(dt: datetime) -> datetime | None:
    """Most recent session end at or before ``dt`` (PKT), or None if the walk
    back crosses a day in an unverified year."""
    local = _to_pkt(dt)
    d = local.date()
    for _ in range(400):
        kind = _day_kind(d)
        if kind == "unverified":
            return None
        if kind == "trading":
            for _start, end in reversed(_sessions(d)):
                candidate = datetime.combine(d, end, tzinfo=PKT)
                if candidate <= local:
                    return candidate
        d -= timedelta(days=1)
    return None
