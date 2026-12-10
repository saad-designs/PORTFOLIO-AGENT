from datetime import datetime
from decimal import Decimal as D
from zoneinfo import ZoneInfo

from pm.ledger.models import LedgerState, Position
from pm.portfolio.reconcile import reconcile
from pm.portfolio.valuation import value_portfolio
from pm.prices.models import Quote, VerifiedQuote

PKT = ZoneInfo("Asia/Karachi")
NOW = datetime(2026, 1, 5, 11, 0, tzinfo=PKT)


def vq(symbol, price, status="live", ldcp=None, reason="ok"):
    q = Quote(symbol, D(price), None, None, D(ldcp) if ldcp is not None else None,
              None, None, None, None, None, None, NOW, "psx", NOW)
    return VerifiedQuote(symbol, status, reason, q, None)


def bad(symbol, status, reason="bad"):
    return VerifiedQuote(symbol, status, reason, None, None)


def state(cash="1000"):
    return LedgerState(
        positions={
            "OGDC": Position("OGDC", D(100), D(100)),
            "HUBC": Position("HUBC", D(50), D(200)),
        },
        cash=D(cash),
        realized_pnl=D(500),
    )


def h(res, sym):
    return next(x for x in res["holdings"] if x["symbol"] == sym)


def test_totals_with_all_live():
    r = value_portfolio(state(), {"OGDC": vq("OGDC", "120"), "HUBC": vq("HUBC", "180")})
    t = r["totals"]
    assert t["market_value"] == D(12000) + D(9000)
    assert t["unrealized"] == D(2000) - D(1000)
    assert t["net_worth"] == D(22000)
    assert t["cash"] == D(1000)
    assert t["realized_pnl"] == D(500)
    assert t["partial"] is False and t["excluded"] == []
    assert h(r, "OGDC")["unrealized_pct"] == D(20)
    assert h(r, "OGDC")["weight_pct"] == D(12000) / D(21000) * 100
    assert [x["symbol"] for x in r["holdings"]] == ["OGDC", "HUBC"]
    assert t["price_status_counts"] == {"live": 2}


def test_suspect_excluded_and_net_worth_none():
    r = value_portfolio(state(), {"OGDC": vq("OGDC", "120"), "HUBC": vq("HUBC", "1", "suspect", reason="tv diverges")})
    t = r["totals"]
    assert h(r, "HUBC")["market_value"] is None
    assert h(r, "HUBC")["reason"] == "tv diverges"
    assert t["excluded"] == ["HUBC"] and t["partial"] is True
    assert t["net_worth"] is None
    assert t["market_value"] == D(12000)
    assert h(r, "OGDC")["weight_pct"] == D(100)
    assert r["holdings"][-1]["symbol"] == "HUBC"


def test_day_change_uses_ldcp():
    r = value_portfolio(state(), {"OGDC": vq("OGDC", "120", ldcp="115"), "HUBC": vq("HUBC", "180")})
    assert h(r, "OGDC")["day_change"] == D(500)
    assert h(r, "HUBC")["day_change"] is None
    assert r["totals"]["day_pnl"] == D(500)
    assert r["totals"]["day_pnl_missing"] == ["HUBC"]  # Today is partial


def test_day_pnl_complete_has_no_missing():
    r = value_portfolio(state(), {"OGDC": vq("OGDC", "120", ldcp="115"),
                                  "HUBC": vq("HUBC", "180", ldcp="181")})
    assert r["totals"]["day_pnl"] == D(500) - D(50)
    assert r["totals"]["day_pnl_missing"] == []


def test_day_pnl_none_when_no_ldcp():
    r = value_portfolio(state(), {"OGDC": vq("OGDC", "120"), "HUBC": vq("HUBC", "180")})
    assert r["totals"]["day_pnl"] is None
    assert r["totals"]["day_pnl_missing"] == ["HUBC", "OGDC"]


def test_stale_and_closed_included_and_counted():
    r = value_portfolio(state(), {"OGDC": vq("OGDC", "120", "stale"), "HUBC": vq("HUBC", "180", "closed")})
    assert r["totals"]["net_worth"] == D(22000)
    assert r["totals"]["price_status_counts"] == {"stale": 1, "closed": 1}
    assert h(r, "OGDC")["as_of"] == NOW.isoformat()


def test_missing_quote_is_unavailable():
    r = value_portfolio(state(), {"OGDC": vq("OGDC", "120")})
    x = h(r, "HUBC")
    assert x["status"] == "unavailable" and x["reason"] == "no price yet"
    assert x["market_value"] is None and x["as_of"] is None
    assert r["totals"]["excluded"] == ["HUBC"]
    assert r["totals"]["price_status_counts"] == {"live": 1, "unavailable": 1}


def test_unrealized_pct_none_when_invested_zero():
    s = LedgerState(positions={"X": Position("X", D(10), D(0))})
    r = value_portfolio(s, {"X": vq("X", "5")})
    assert h(r, "X")["unrealized_pct"] is None


def kt(sym, sh, avg):
    return {"symbol": sym, "shares": sh, "avg_cost": avg}


def test_reconcile_all_match():
    r = reconcile(state(), D(1000), [kt("ogdc ", "100", "100.005"), kt("HUBC", 50, D(200))])
    assert r["all_match"] is True and r["cash_diff"] == 0
    assert all(x["match"] for x in r["symbols"])


def test_reconcile_flags_share_mismatch():
    r = reconcile(state(), D(1000), [kt("OGDC", "90", "100"), kt("HUBC", "50", "200")])
    row = next(x for x in r["symbols"] if x["symbol"] == "OGDC")
    assert row["match"] is False and row["app_shares"] == D(100) and row["ktrade_shares"] == D(90)
    assert r["all_match"] is False


def test_reconcile_one_sided_symbol():
    r = reconcile(state(), D(1000), [kt("OGDC", "100", "100"), kt("HUBC", "50", "200"), kt("LUCK", "5", "10")])
    row = next(x for x in r["symbols"] if x["symbol"] == "LUCK")
    assert row["app_shares"] == 0 and row["app_avg_cost"] is None and row["match"] is False
    r2 = reconcile(state(), D(1000), [kt("OGDC", "100", "100")])
    row = next(x for x in r2["symbols"] if x["symbol"] == "HUBC")
    assert row["ktrade_shares"] == 0 and row["ktrade_avg_cost"] is None and row["match"] is False


def test_reconcile_cash_tolerance():
    ok = reconcile(state("1000.80"), D(1000), [kt("OGDC", "100", "100"), kt("HUBC", "50", "200")])
    assert ok["all_match"] is True and ok["cash_diff"] == D("0.80")
    bad_ = reconcile(state("1002"), D(1000), [kt("OGDC", "100", "100"), kt("HUBC", "50", "200")])
    assert bad_["all_match"] is False

def test_suspect_with_populated_quote_still_excluded():
    sus = vq("HUBC", "180", "suspect", reason="tv diverges")
    assert sus.quote is not None
    r = value_portfolio(state(), {"OGDC": vq("OGDC", "120"), "HUBC": sus})
    x = h(r, "HUBC")
    assert x["market_value"] is None and x["price"] is None
    assert r["totals"]["excluded"] == ["HUBC"] and r["totals"]["net_worth"] is None
    assert r["totals"]["market_value"] == D(12000)


def test_reconcile_duplicate_ktrade_symbol_flagged():
    r = reconcile(state(), D(1000), [kt("OGDC", "40", "100"), kt("OGDC", "100", "100"), kt("HUBC", "50", "200")])
    row = next(x for x in r["symbols"] if x["symbol"] == "OGDC")
    assert row["match"] is False and row["note"] == "listed 2 times in KTrade input"
    assert r["all_match"] is False
    assert next(x for x in r["symbols"] if x["symbol"] == "HUBC")["note"] is None


def test_reconcile_duplicate_app_symbol_flagged():
    s = state()
    s.positions["ogdc "] = Position("ogdc ", D(10), D(100))
    r = reconcile(s, D(1000), [kt("OGDC", "100", "100"), kt("HUBC", "50", "200")])
    row = next(x for x in r["symbols"] if x["symbol"] == "OGDC")
    assert row["match"] is False and row["note"] == "duplicate app position after normalizing"
    assert r["all_match"] is False


def test_reconcile_zero_share_ktrade_row_is_absent():
    r = reconcile(state(), D(1000), [kt("OGDC", "100", "100"), kt("HUBC", "50", "200"), kt("LUCK", "0", "10")])
    assert all(x["symbol"] != "LUCK" for x in r["symbols"]) and r["all_match"] is True


def test_reconcile_accepts_float_inputs():
    r = reconcile(state(), 1000.0, [kt("OGDC", 100.0, 100.0), kt("HUBC", 50, 200.5)])
    assert next(x for x in r["symbols"] if x["symbol"] == "OGDC")["match"] is True
    assert next(x for x in r["symbols"] if x["symbol"] == "HUBC")["match"] is False
    assert r["cash_diff"] == D(0)