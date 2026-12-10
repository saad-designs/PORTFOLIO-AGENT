import re
from collections.abc import Sequence
from datetime import datetime, timezone
from decimal import Decimal

import httpx

from pm.prices.models import QuoteParseError, TvQuote

SCAN_URL = "https://scanner.tradingview.com/pakistan/scan"
COLUMNS = ["close", "change", "change_abs", "volume", "update_mode", "time", "open", "high", "low",
           "description", "sector"]
DEFAULT_DELAY_S = 900
_DELAYED = re.compile(r"^delayed_streaming_(\d+)$")


def _delay_seconds(mode: object) -> int:
    if isinstance(mode, str):
        if mode in ("streaming", "realtime"):
            return 0
        m = _DELAYED.match(mode)
        if m:
            return int(m.group(1))
    return DEFAULT_DELAY_S  # unknown mode: assume delayed


def _dec(x: object) -> Decimal | None:
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return None
    d = Decimal(str(x))
    return d if d.is_finite() else None


def parse_scan(payload: dict) -> dict[str, TvQuote]:
    out: dict[str, TvQuote] = {}
    for row in payload.get("data") or []:
        try:
            symbol = str(row["s"]).removeprefix("PSX:").upper()
            d = row["d"]
            price = _dec(d[0])
            ts = d[5]
            if price is None or price <= 0 or isinstance(ts, bool) or not isinstance(ts, (int, float)):
                continue
            vol = d[3]
            volume = int(vol) if isinstance(vol, (int, float)) and not isinstance(vol, bool) and vol >= 0 else None

            def opt(i: int) -> Decimal | None:
                v = _dec(d[i]) if len(d) > i else None
                return v if v is None or i == 2 or v > 0 else None  # change_abs may be <= 0

            def text(i: int) -> str | None:
                v = d[i] if len(d) > i else None
                return v.strip()[:120] or None if isinstance(v, str) else None

            out[symbol] = TvQuote(
                symbol=symbol,
                price=price,
                change_pct=_dec(d[1]),
                volume=volume,
                provider_time=datetime.fromtimestamp(ts, tz=timezone.utc),
                delay_seconds=_delay_seconds(d[4]),
                change_abs=opt(2),
                open=opt(6),
                high=opt(7),
                low=opt(8),
                name=text(9),
                sector=text(10),
            )
        except (KeyError, IndexError, TypeError, ValueError, OverflowError, OSError):
            continue  # a malformed row is dropped; the symbol simply has no TV cross-check
    return out


async def fetch_scan(symbols: Sequence[str], client: httpx.AsyncClient) -> dict[str, TvQuote]:
    body = {
        "symbols": {"tickers": [f"PSX:{s.upper()}" for s in symbols]},
        "columns": COLUMNS,
    }
    resp = await client.post(SCAN_URL, json=body, timeout=8.0)
    resp.raise_for_status()
    try:
        payload = resp.json()
    except ValueError as exc:
        raise QuoteParseError("TradingView scan returned non-JSON") from exc
    if not isinstance(payload, dict):
        raise QuoteParseError("TradingView scan returned unexpected payload")
    return parse_scan(payload)
