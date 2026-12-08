"""Compare the app's holdings with numbers read from KTrade. Pure."""
from __future__ import annotations

from decimal import Decimal

from pm.ledger.models import LedgerState

AVG_COST_TOLERANCE = Decimal("0.01")
CASH_TOLERANCE = Decimal(1)  # rupee rounding


def _d(x) -> Decimal:
    return x if isinstance(x, Decimal) else Decimal(str(x))


def reconcile(state: LedgerState, ktrade_cash, ktrade_holdings: list[dict]) -> dict:
    app: dict[str, object] = {}
    app_dupes: set[str] = set()
    for s, p in state.positions.items():
        if p.shares <= 0:
            continue
        key = s.strip().upper()
        if key in app:
            app_dupes.add(key)
        app[key] = p
    kt: dict[str, dict] = {}
    kt_counts: dict[str, int] = {}
    for h in ktrade_holdings:
        if _d(h["shares"]) == 0:  # a zero-share row is the same as absent
            continue
        key = h["symbol"].strip().upper()
        kt_counts[key] = kt_counts.get(key, 0) + 1
        kt.setdefault(key, h)

    rows = []
    for sym in sorted(set(app) | set(kt)):
        p = app.get(sym)
        k = kt.get(sym)
        app_shares = p.shares if p else Decimal(0)
        app_avg = p.avg_cost if p else None
        kt_shares = _d(k["shares"]) if k else Decimal(0)
        kt_avg = _d(k["avg_cost"]) if k else None
        notes = []
        if kt_counts.get(sym, 0) > 1:
            notes.append(f"listed {kt_counts[sym]} times in KTrade input")
        if sym in app_dupes:
            notes.append("duplicate app position after normalizing")
        match = (
            not notes
            and p is not None and k is not None
            and app_shares == kt_shares
            and abs(app_avg - kt_avg) <= AVG_COST_TOLERANCE
        )
        rows.append({
            "symbol": sym,
            "app_shares": app_shares,
            "ktrade_shares": kt_shares,
            "app_avg_cost": app_avg,
            "ktrade_avg_cost": kt_avg,
            "match": match,
            "note": "; ".join(notes) or None,
        })

    cash_diff = state.cash - _d(ktrade_cash)
    return {
        "symbols": rows,
        "cash_diff": cash_diff,
        "all_match": all(r["match"] for r in rows) and abs(cash_diff) <= CASH_TOLERANCE,
    }