"""Price engine: fetch PSX + TradingView quotes, classify, keep latest in memory, persist,
record `prices` job runs and raise alerts when the feed breaks during market hours."""
import asyncio
import logging
from collections import Counter
from datetime import date, datetime, timedelta
from typing import Awaitable, Callable

from pm.clock import PKT, now_pkt
from pm.market_calendar import calendar_complete, next_session_start, session_state
from pm.prices.models import Quote, TvQuote, VerifiedQuote
from pm.prices.status import classify_quote, classify_tv_fallback

log = logging.getLogger("pm.prices.engine")

OPEN_INTERVAL_S = 20
CLOSED_INTERVAL_S = 1800
SUMMARY_WINDOW = timedelta(minutes=15)
# When PSX failed for every symbol but TradingView priced all of them, PSX is retried only
# this often (its site blocks some server regions outright; no point asking every 20 s).
PSX_RETRY = timedelta(minutes=10)
STALE_CYCLES = 3
_GOOD = ("live", "closed")
_BAD = ("unavailable", "suspect", "stale")


def _err(e: BaseException) -> str:
    return f"{type(e).__name__}: {e}"


class _Window:
    def __init__(self, started: datetime):
        self.started = started
        self.cycles = 0
        self.failed_cycles = 0
        self.counts: Counter[str] = Counter()
        self.symbols: set[str] = set()
        self.last_counts: Counter[str] = Counter()
        self.last_down = False


class PriceEngine:
    def __init__(
        self,
        fetch_psx: Callable[[list[str]], Awaitable[dict[str, Quote | Exception]]],
        fetch_tv: Callable[[list[str]], Awaitable[dict[str, TvQuote]]],
        quotes,
        runs,
        symbols_provider: Callable[[], Awaitable[set[str]]],
        on_alert_check: Callable[[dict[str, VerifiedQuote]], Awaitable[None]],
        on_failure: Callable[[str, str], Awaitable[None]],
        clock: Callable[[], datetime] = now_pkt,
    ):
        self._fetch_psx = fetch_psx
        self._fetch_tv = fetch_tv
        self._quotes = quotes
        self._runs = runs
        self._symbols = symbols_provider
        self._on_alert_check = on_alert_check
        self._on_failure = on_failure
        self._clock = clock
        self._lock = asyncio.Lock()

        self.latest: dict[str, VerifiedQuote] = {}
        self.last_cycle_at: datetime | None = None
        self.last_note: str = ""
        self.source_down = False
        self._counts: dict[str, int] = {}
        self._down_alerted = False
        self._stale_streak = 0
        self._stale_alerted = False
        self._live_date: date | None = None
        self._window: _Window | None = None
        self._started_at: datetime | None = None
        self._scheduled_interval: int | None = None
        self.cycle_errors = 0
        self._psx_retry_at: datetime | None = None
        self._psx_last_error = ""
        self._fallback_count = 0
        self._psx_error_count = 0

    # ------------------------------------------------------------------ public

    def interval_seconds(self) -> int:
        """Seconds to sleep: 20 while open, else 1800 capped to wake at the next session start."""
        now = self._clock()
        if session_state(now) == "open":
            return OPEN_INTERVAL_S
        nxt = next_session_start(now)
        if nxt is None:
            return CLOSED_INTERVAL_S
        until = int((nxt - now).total_seconds()) + 1
        return max(1, min(CLOSED_INTERVAL_S, until))

    async def run_forever(self) -> None:
        self._started_at = self._clock()
        while True:
            try:
                await self.cycle()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("price cycle failed")
            interval = self.interval_seconds()
            self._scheduled_interval = interval
            await asyncio.sleep(interval)

    def health(self) -> dict:
        now = self._clock()
        counts = dict(self._counts)
        if self.source_down:
            state = "down"
        elif self.last_cycle_at is None:
            # starting: degraded until 3x the first interval (min 60 s), then down
            limit = timedelta(seconds=max(60, 3 * self.interval_seconds()))
            if self._started_at is not None and now - self._started_at > limit:
                state = "down"
            else:
                state = "degraded"
        elif now - self.last_cycle_at > timedelta(
            seconds=3 * (self._scheduled_interval or self.interval_seconds())
        ):
            state = "down"
        elif any(counts.get(s) for s in _BAD):
            state = "degraded"
        elif any(counts.get(s) for s in (*_GOOD, "delayed")):
            state = "ok"
        else:
            state = "degraded"
        return {
            "state": state,
            "last_cycle_at": self.last_cycle_at.isoformat() if self.last_cycle_at else None,
            "counts": counts,
            "source_down": self.source_down,
            "psx_errors": self._psx_error_count,
            "tradingview_fallback": self._fallback_count,
        }

    async def cycle(self) -> dict[str, VerifiedQuote]:
        async with self._lock:
            return await self._cycle()

    # ----------------------------------------------------------------- internal

    async def _cycle(self) -> dict[str, VerifiedQuote]:
        now = self._clock()
        session = session_state(now)
        try:
            symbols = sorted(await self._symbols())
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self.cycle_errors += 1
            self.last_note = f"symbol list unavailable ({_err(e)})"
            log.error("price cycle failed: %s", self.last_note)
            return {}
        if not symbols:
            self.last_note = "no symbols to price"
            self.last_cycle_at = now
            return {}

        if self._psx_retry_at is not None and now < self._psx_retry_at:
            skipped = RuntimeError(f"not retried until {self._psx_retry_at:%H:%M}; "
                                   f"last error {self._psx_last_error[:80]}")
            psx = {s: skipped for s in symbols}
        else:
            try:
                psx = await self._fetch_psx(symbols)
            except Exception as e:  # whole fetch blew up: every symbol failed
                psx = {s: e for s in symbols}

        note = ""
        try:
            tv = await self._fetch_tv(symbols)
        except Exception as e:
            log.warning("TradingView fetch failed: %s", _err(e))
            tv = {}
            note = f"TradingView unavailable ({_err(e)})"

        result: dict[str, VerifiedQuote] = {}
        errors: dict[str, str] = {}
        fallback: set[str] = set()
        for s in symbols:
            got = psx.get(s)
            if isinstance(got, Quote):
                result[s] = classify_quote(s, got, None, tv.get(s), now, session)
            else:
                msg = _err(got) if isinstance(got, BaseException) else "no data"
                errors[s] = msg
                prev = self.latest.get(s)
                tvq = tv.get(s)
                prev_psx_newer = (
                    prev is not None and prev.quote is not None and tvq is not None
                    and prev.quote.source != "tradingview"
                    and now - timedelta(seconds=tvq.delay_seconds)
                    < (prev.quote.as_of or prev.quote.received_at)
                    <= now + timedelta(seconds=60)  # a future-dated PSX time is not "newer"
                )
                if tvq is not None and not prev_psx_newer:
                    result[s] = classify_tv_fallback(s, tvq, msg, now, session)
                    fallback.add(s)
                elif prev is not None and prev.quote is not None:
                    vq = classify_quote(s, prev.quote, None, tv.get(s), now, session)
                    status = "delayed" if vq.status == "live" else vq.status
                    when = (prev.quote.as_of or prev.quote.received_at).astimezone(PKT)
                    reason = (
                        f"PSX fetch failed ({msg[:80]}); "
                        f"showing last price from {when:%H:%M} PKT"
                    )
                    result[s] = VerifiedQuote(s, status, reason, prev.quote, vq.tv)
                else:
                    result[s] = classify_quote(s, None, msg, tv.get(s), now, session)

        if len(errors) == len(symbols) and fallback == set(symbols):
            # PSX gave nothing, TradingView covered everything: stop asking PSX every cycle.
            if self._psx_retry_at is None or now >= self._psx_retry_at:
                self._psx_last_error = next(iter(errors.values()))
                self._psx_retry_at = now + PSX_RETRY
        else:
            # PSX answered for some symbols, or TradingView no longer covers everything:
            # ask PSX again on the next cycle.
            self._psx_retry_at = None
        if fallback:
            extra = f"PSX unavailable for {len(fallback)} symbols; priced from TradingView"
            note = f"{note}; {extra}" if note else extra

        self.latest = result
        self.last_cycle_at = now
        self.last_note = note
        counts = Counter(v.status for v in result.values())
        self._counts = dict(counts)
        self._fallback_count = len(fallback)
        self._psx_error_count = len(errors)
        # "Down" means no source could price anything, not merely that PSX failed.
        unserved = {s: m for s, m in errors.items() if s not in fallback}
        down = len(unserved) == len(symbols)
        self.source_down = down

        await self._persist(result)
        await self._guard(self._on_alert_check(result), "alert check")
        await self._track_source(down, unserved, now)
        await self._track_stale(session, result, now, down)
        self._account_window(now, symbols, counts, down)
        await self._maybe_flush_window(now)
        return result

    async def _guard(self, awaitable, what: str) -> None:
        try:
            await awaitable
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("%s failed", what)

    async def _persist(self, result: dict[str, VerifiedQuote]) -> None:
        if self._quotes is None:
            return
        try:
            for vq in result.values():
                await self._quotes.upsert(vq)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.error("could not persist quotes (kept in memory): %s", _err(e))

    async def _track_source(self, down: bool, errors: dict[str, str], now: datetime) -> None:
        if not down:
            self._down_alerted = False
            return
        if self._down_alerted:
            return
        self._down_alerted = True
        first = "; ".join(f"{s}: {m}" for s, m in list(errors.items())[:3])
        message = f"PSX source down: all {len(errors)} symbols failed ({first})"
        await self._guard(self._record_failed_run(message), "failed-run record")
        await self._guard(self._on_failure("prices", message), "failure alert")

    async def _record_failed_run(self, message: str) -> None:
        run_id = await self._runs.start("prices", "scheduled")
        await self._finish(run_id, "failed", message, 0, message)

    async def _finish(self, run_id, status, summary, items, error) -> None:
        """Finish a run; if that fails, try once to mark it failed so no row stays running."""
        try:
            await self._runs.finish(run_id, status, summary, items, error, None)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.error("could not finish run %s: %s", run_id, _err(e))
            try:
                await self._runs.finish(
                    run_id, "failed", summary, items, f"finish failed: {_err(e)}", None
                )
            except Exception:
                log.exception("second attempt to finish run %s failed", run_id)

    async def _track_stale(self, session, result, now: datetime, down: bool) -> None:
        statuses = {v.status for v in result.values()}
        today = now.date()
        if "live" in statuses:
            self._live_date = today
        if statuses & {"live", "delayed"}:
            self._stale_alerted = False
        if session != "open":
            self._stale_streak = 0
            self._stale_alerted = False
            return
        if statuses <= {"stale", "unavailable"}:
            self._stale_streak += 1
        else:
            self._stale_streak = 0
        if down or self._stale_alerted or self._stale_streak < STALE_CYCLES:
            return
        if not (calendar_complete(today) or self._live_date == today):
            return
        self._stale_alerted = True
        counts = ", ".join(f"{n} {s}" for s, n in sorted(Counter(
            v.status for v in result.values()).items()))
        await self._guard(
            self._on_failure(
                "prices",
                f"prices stale during market hours: {self._stale_streak} consecutive "
                f"cycles with no fresh quote ({counts})",
            ),
            "stale alert",
        )

    def _account_window(self, now, symbols, counts: Counter, down: bool) -> None:
        if self._window is None:
            self._window = _Window(now)
        w = self._window
        w.cycles += 1
        if down:
            w.failed_cycles += 1
        w.counts.update(counts)
        w.symbols.update(symbols)
        w.last_counts = counts
        w.last_down = down

    async def _maybe_flush_window(self, now: datetime) -> None:
        w = self._window
        if w is None or now - w.started < SUMMARY_WINDOW:
            return
        self._window = None
        last = w.last_counts
        total = sum(last.values())
        if w.last_down or (total and last.get("unavailable", 0) == total):
            status = "failed"
        elif last.get("unavailable") or last.get("suspect"):
            status = "partial"
        elif any(last.get(s) for s in _GOOD):
            status = "success"
        else:
            status = "partial"
        per_status = ", ".join(f"{n} {s}" for s, n in sorted(w.counts.items()))
        summary = (
            f"{w.cycles} cycles ({w.cycles - w.failed_cycles} ok, {w.failed_cycles} failed); "
            f"{len(w.symbols)} symbols; quotes: {per_status}"
        )
        if self.last_note:
            summary += f"; {self.last_note}"
        error = summary if status == "failed" else None

        async def record():
            run_id = await self._runs.start("prices", "scheduled")
            await self._finish(run_id, status, summary, len(w.symbols), error)

        await self._guard(record(), "summary run record")
