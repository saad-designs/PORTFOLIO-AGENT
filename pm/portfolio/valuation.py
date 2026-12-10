"""Portfolio valuation. Pure, Decimal only, no I/O.

Suspect and unavailable prices are excluded from every total; stale, closed and
delayed prices are real prices with an honest label and are included. Net worth
is only reported when nothing is excluded, so a partial sum never looks whole.
"""
from __future__ import annotations

from decimal import Decimal

from pm.ledger.models import LedgerState
from pm.prices.models import VerifiedQuote

EXCLUDED_STATUSES = ("suspect", "unavailable")


def value_portfolio(state: LedgerState, quotes: dict[str, VerifiedQuote]) -> dict:
    holdings: list[dict] = []
    excluded: list[str] = []
    counts: dict[str, int] = {}

    for symbol, pos in state.positions.items():
        if pos.shares <= 0:
            continue
        vq = quotes.get(symbol)
        if vq is None:
            status, reason, quote = "unavailable", "no price yet", None
        else:
            status, reason, quote = vq.status, vq.reason, vq.quote
        counts[status] = counts.get(status, 0) + 1

        invested = pos.invested
        tv = vq.tv if vq is not None else None
        row = {
            "symbol": symbol,
            "name": tv.name if tv is not None else None,
            "sector": tv.sector if tv is not None else None,
            "shares": pos.shares,
            "avg_cost": pos.avg_cost,
            "invested": invested,
            "price": None,
            "status": status,
            "reason": reason,
            "as_of": None,
            "market_value": None,
            "unrealized": None,
            "unrealized_pct": None,
            "day_change": None,
            "day_change_pct": None,
            "weight_pct": None,
        }
        if status in EXCLUDED_STATUSES or quote is None:
            excluded.append(symbol)
        else:
            mv = pos.shares * quote.price
            row["price"] = quote.price
            row["as_of"] = quote.as_of.isoformat() if quote.as_of else None
            row["market_value"] = mv
            row["unrealized"] = mv - invested
            if invested != 0:
                row["unrealized_pct"] = (mv - invested) / invested * 100
            if quote.ldcp is not None:
                row["day_change"] = pos.shares * (quote.price - quote.ldcp)
                if quote.ldcp > 0:
                    row["day_change_pct"] = (quote.price - quote.ldcp) / quote.ldcp * 100
        holdings.append(row)

    priced = [r for r in holdings if r["market_value"] is not None]
    total_mv = sum((r["market_value"] for r in priced), Decimal(0))
    for r in priced:
        r["weight_pct"] = r["market_value"] / total_mv * 100 if total_mv else None

    day = [r["day_change"] for r in holdings if r["day_change"] is not None]
    day_missing = sorted(r["symbol"] for r in holdings if r["day_change"] is None)
    holdings.sort(key=lambda r: (r["market_value"] is None,
                                 -(r["market_value"] or Decimal(0)), r["symbol"]))
    partial = bool(excluded)
    return {
        "holdings": holdings,
        "totals": {
            "market_value": total_mv,
            "cash": state.cash,
            "net_worth": None if partial else total_mv + state.cash,
            "unrealized": sum((r["unrealized"] for r in priced), Decimal(0)),
            "day_pnl": sum(day, Decimal(0)) if day else None,
            # holdings whose day change is unknown (no price or no prior close): Today is
            # then a partial sum and the UI labels it so
            "day_pnl_missing": day_missing,
            "realized_pnl": state.realized_pnl,
            "partial": partial,
            "excluded": sorted(excluded),
            "price_status_counts": counts,
        },
    }