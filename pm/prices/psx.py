import asyncio
import re
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal, InvalidOperation

import httpx
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from pm.clock import PKT
from pm.prices.models import Quote, QuoteParseError

BASE_URL = "https://dps.psx.com.pk/company/{symbol}"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
_RANGE_SEP = re.compile(r"\s*[—–-]\s*")
_AS_OF = re.compile(r"As of\s+(.+?)\s*$")

__all__ = ["QuoteParseError", "parse_company_page", "fetch_company_quotes"]


def _dec(text: str | None) -> Decimal | None:
    if text is None:
        return None
    cleaned = text.replace(",", "").replace("Rs.", "").replace("%", "").strip()
    if not cleaned:
        return None
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _text(tree: HTMLParser, selector: str) -> str | None:
    node = tree.css_first(selector)
    return node.text(strip=True) if node is not None else None


def _parse_as_of(raw: str | None) -> datetime | None:
    if not raw:
        return None
    m = _AS_OF.search(raw)
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%a, %b %d, %Y %I:%M %p").replace(tzinfo=PKT)
    except ValueError:
        return None


def _reg_stats(tree: HTMLParser) -> dict[str, str]:
    panel = None
    for p in tree.css("div.tabs__panel"):
        if p.attributes.get("data-name") == "REG":
            panel = p
            break
    if panel is None:
        return {}
    stats: dict[str, str] = {}
    for item in panel.css(".stats_item"):
        label = item.css_first(".stats_label")
        value = item.css_first(".stats_value")
        if label is None or value is None:
            continue
        # Own text only: the value node may hold nested range-bar markup.
        stats.setdefault(label.text(strip=True).upper(), value.text(strip=True))
    return stats


def parse_company_page(symbol: str, html: str, received_at: datetime) -> Quote:
    sym = symbol.upper()
    tree = HTMLParser(html)
    price = _dec(_text(tree, ".quote__close"))
    if price is None or price <= 0:
        raise QuoteParseError(f"{sym}: no valid price on PSX company page")

    change = change_pct = None
    change_box = tree.css_first(".quote__change")
    if change_box is not None:
        cls = change_box.attributes.get("class") or ""
        sign = -1 if "change__text--neg" in cls else 1
        raw_change = _dec(_text(tree, ".change__value"))
        raw_pct = _dec((_text(tree, ".change__percent") or "").strip("() "))
        if raw_change is not None:
            change = abs(raw_change) * sign
        if raw_pct is not None:
            change_pct = abs(raw_pct) * sign

    stats = _reg_stats(tree)
    circuit_low = circuit_high = None
    parts = _RANGE_SEP.split(stats.get("CIRCUIT BREAKER", "").strip())
    if len(parts) == 2:
        lo, hi = _dec(parts[0]), _dec(parts[1])
        if lo is not None and hi is not None and lo <= hi:
            circuit_low, circuit_high = lo, hi

    volume = None
    raw_vol = _dec(stats.get("VOLUME"))
    if raw_vol is not None and raw_vol >= 0 and raw_vol == raw_vol.to_integral_value():
        volume = int(raw_vol)

    return Quote(
        symbol=sym,
        price=price,
        change=change,
        change_pct=change_pct,
        ldcp=_dec(stats.get("LDCP")),
        open=_dec(stats.get("OPEN")),
        high=_dec(stats.get("HIGH")),
        low=_dec(stats.get("LOW")),
        volume=volume,
        circuit_low=circuit_low,
        circuit_high=circuit_high,
        as_of=_parse_as_of(_text(tree, ".quote__date")),
        source="psx",
        received_at=received_at,
    )


async def fetch_company_quotes(
    symbols: Sequence[str],
    client: httpx.AsyncClient,
    concurrency: int = 4,
    timeout_s: float = 8.0,
) -> dict[str, Quote | QuoteParseError | Exception]:
    from pm.clock import now_pkt

    sem = asyncio.Semaphore(concurrency)
    wanted = list(dict.fromkeys(s.upper() for s in symbols))

    async def one(sym: str) -> Quote | QuoteParseError | Exception:
        try:
            async with sem:
                resp = await client.get(
                    BASE_URL.format(symbol=sym),
                    headers={"User-Agent": USER_AGENT},
                    timeout=timeout_s,
                )
            resp.raise_for_status()
            return parse_company_page(sym, resp.text, now_pkt())
        except Exception as exc:  # noqa: BLE001 - per-symbol failure is a value, never raised
            return exc

    results = await asyncio.gather(*(one(s) for s in wanted))
    return dict(zip(wanted, results))
