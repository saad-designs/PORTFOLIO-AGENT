from datetime import date
from decimal import Decimal as D

import pytest

from pm.ledger.compute import compute_ledger, validate_entry
from pm.ledger.models import LedgerEntry, LedgerError, LedgerState

DAY = date(2026, 1, 5)


def e(entry_type, id=None, d=DAY, **kw):
    return LedgerEntry(id=id, entry_type=entry_type, trade_date=d, **kw)


def buy100():
    return e("BUY", 1, symbol="ENGRO", quantity=D(100), price=D(10), fees=D(5))


def sell40():
    return e("SELL", 2, symbol="ENGRO", quantity=D(40), price=D(12), fees=D(2))


def test_buy_then_sell_average_cost():
    st = compute_ledger([buy100()])
    assert st.positions["ENGRO"].avg_cost == D("10.05")
    assert st.cash == D(-1005)
    st = compute_ledger([buy100(), sell40()])
    p = st.positions["ENGRO"]
    assert p.shares == D(60)
    assert p.avg_cost == D("10.05")
    assert p.realized_pnl == D("76.00")
    assert st.realized_pnl == D("76.00")
    assert st.cash == D(-527)


def test_bonus_shares_lower_avg_cost():
    bonus = e("BONUS_SHARES", 3, symbol="ENGRO", quantity=D(6))
    st = compute_ledger([buy100(), sell40(), bonus])
    p = st.positions["ENGRO"]
    assert p.shares == D(66)
    assert p.avg_cost == D(603) / D(66)
    assert st.cash == D(-527)


def test_dividend_net_of_tax():
    div = e("DIVIDEND", 3, symbol="ENGRO", amount=D(150), tax_withheld=D("22.50"))
    st = compute_ledger([buy100(), div])
    assert st.cash == D(-1005) + D("127.50")
    assert st.positions["ENGRO"].dividends_net == D("127.50")


def test_dividend_on_unheld_symbol_adds_cash_only():
    div = e("DIVIDEND", 1, symbol="HUBC", amount=D(100), tax_withheld=D(25))
    st = compute_ledger([div])
    assert st.cash == D(75)
    assert st.positions == {}


def test_dividend_tax_exceeding_amount_rejected():
    div = e("DIVIDEND", 1, symbol="HUBC", amount=D(100), tax_withheld=D(101))
    with pytest.raises(LedgerError):
        compute_ledger([div])


def test_sell_more_than_held_raises():
    bad = e("SELL", 3, symbol="ENGRO", quantity=D(61), price=D(12))
    with pytest.raises(LedgerError) as ei:
        compute_ledger([buy100(), sell40(), bad])
    assert "only 60 held" in str(ei.value)
    assert ei.value.entry_id == 3


def test_sell_unheld_symbol_raises():
    with pytest.raises(LedgerError) as ei:
        compute_ledger([e("SELL", 1, symbol="OGDC", quantity=D(1), price=D(1))])
    assert "only 0 held" in str(ei.value)


def test_sell_fees_exceeding_proceeds_rejected():
    bad = e("SELL", 3, symbol="ENGRO", quantity=D(1), price=D(1), fees=D(2))
    with pytest.raises(LedgerError):
        compute_ledger([buy100(), bad])


def test_negative_quantity_rejected():
    with pytest.raises(LedgerError):
        compute_ledger([e("BUY", 1, symbol="ENGRO", quantity=D(-5), price=D(10))])
    with pytest.raises(LedgerError):
        compute_ledger([e("BUY", 1, symbol="ENGRO", quantity=D(0), price=D(10))])
    with pytest.raises(LedgerError):
        compute_ledger([e("BUY", 1, symbol="ENGRO", quantity=D(5), price=D(0))])


def test_bonus_on_unheld_symbol_rejected():
    with pytest.raises(LedgerError):
        compute_ledger([e("BONUS_SHARES", 1, symbol="ENGRO", quantity=D(6))])


def test_missing_symbol_rejected():
    with pytest.raises(LedgerError):
        compute_ledger([e("BUY", 1, quantity=D(1), price=D(1))])
    with pytest.raises(LedgerError):
        compute_ledger([e("DIVIDEND", 1, symbol="  ", amount=D(1))])


def test_symbol_normalized():
    st = compute_ledger([e("BUY", 1, symbol=" engro ", quantity=D(1), price=D(10))])
    assert "ENGRO" in st.positions


def test_voided_entry_ignored():
    voided = e("BUY", 1, symbol="ENGRO", quantity=D(-1), price=D(10), voided=True)
    st = compute_ledger([voided, e("DEPOSIT", 2, amount=D(50))])
    assert st.positions == {}
    assert st.cash == D(50)


def test_adjustment_requires_note():
    with pytest.raises(LedgerError):
        compute_ledger([e("ADJUSTMENT", 1, amount=D(10))])
    st = compute_ledger([e("ADJUSTMENT", 1, amount=D(10), note="rounding")])
    assert st.cash == D(10)


def test_adjustment_quantity_keeps_invested_value():
    adj = e("ADJUSTMENT", 3, symbol="ENGRO", quantity=D(-50), note="transfer out")
    st = compute_ledger([buy100(), adj])
    p = st.positions["ENGRO"]
    assert p.shares == D(50)
    assert p.invested == D(1005)
    assert st.cash == D(-1005)


def test_adjustment_cannot_make_shares_negative():
    adj = e("ADJUSTMENT", 3, symbol="ENGRO", quantity=D(-101), note="x")
    with pytest.raises(LedgerError):
        compute_ledger([buy100(), adj])


def test_negative_cash_is_warning_not_error():
    st = compute_ledger([e("BUY", 1, symbol="ENGRO", quantity=D(10), price=D(10))])
    assert st.cash == D(-100)
    assert st.warnings


def test_opening_position_no_cash_effect():
    op = e("OPENING_POSITION", 1, symbol="LUCK", quantity=D(10), price=D(500))
    st = compute_ledger([op])
    assert st.cash == D(0)
    assert st.positions["LUCK"].avg_cost == D(500)
    assert st.warnings == []


def test_opening_position_twice_rejected():
    op = e("OPENING_POSITION", 1, symbol="LUCK", quantity=D(10), price=D(500))
    op2 = e("OPENING_POSITION", 2, symbol="LUCK", quantity=D(5), price=D(400))
    with pytest.raises(LedgerError):
        compute_ledger([op, op2])


def test_deposit_withdrawal_fee_and_net_deposits():
    st = compute_ledger([
        e("DEPOSIT", 1, amount=D(1000)),
        e("WITHDRAWAL", 2, amount=D(300)),
        e("FEE", 3, amount=D(20)),
    ])
    assert st.cash == D(680)
    assert st.net_deposits == D(700)
    with pytest.raises(LedgerError):
        compute_ledger([e("DEPOSIT", 1, amount=D(0))])
    with pytest.raises(LedgerError):
        compute_ledger([e("FEE", 1, amount=D(-1))])


def test_full_sale_drops_position_keeps_realized():
    st = compute_ledger([
        e("BUY", 1, symbol="A", quantity=D(10), price=D(10)),
        e("SELL", 2, symbol="A", quantity=D(10), price=D(15)),
    ])
    assert st.positions == {}
    assert st.realized_pnl == D(50)


def test_sorted_by_date_then_id():
    later_sell = e("SELL", 1, d=date(2026, 1, 9), symbol="A", quantity=D(5), price=D(10))
    earlier_buy = e("BUY", 2, d=date(2026, 1, 2), symbol="A", quantity=D(5), price=D(10))
    st = compute_ledger([later_sell, earlier_buy])
    assert st.positions == {}


def test_validate_entry_standalone():
    st = LedgerState(positions={}, cash=D(0), realized_pnl=D(0), net_deposits=D(0), warnings=[])
    with pytest.raises(LedgerError):
        validate_entry(e("BONUS_SHARES", 9, symbol="X", quantity=D(1)), st)


def test_multi_buy_averages_cost_including_fees():
    st = compute_ledger([
        e("BUY", 1, symbol="ENGRO", quantity=D(100), price=D(10), fees=D(5)),
        e("BUY", 2, symbol="ENGRO", quantity=D(50), price=D(13), fees=D(3)),
    ])
    p = st.positions["ENGRO"]
    assert p.shares == D(150)
    assert p.avg_cost == (D(1005) + D(653)) / D(150)
    assert p.invested == D(1658)
    assert st.cash == D(-1658)


def test_positive_adjustment_quantity_keeps_invested_value():
    adj = e("ADJUSTMENT", 3, symbol="ENGRO", quantity=D(25), note="transfer in from CDC")
    st = compute_ledger([buy100(), adj])
    p = st.positions["ENGRO"]
    assert p.shares == D(125)
    assert p.avg_cost == D(1005) / D(125)
    assert p.invested == D(1005)
    assert st.cash == D(-1005)


def test_bonus_after_opening_position():
    op = e("OPENING_POSITION", 1, symbol="LUCK", quantity=D(10), price=D(500))
    bonus = e("BONUS_SHARES", 2, symbol="LUCK", quantity=D(2))
    st = compute_ledger([op, bonus])
    p = st.positions["LUCK"]
    assert p.shares == D(12)
    assert p.avg_cost == D(5000) / D(12)
    assert st.cash == D(0)


def test_sell_after_opening_position_realizes_against_opening_cost():
    op = e("OPENING_POSITION", 1, symbol="LUCK", quantity=D(10), price=D(500))
    sell = e("SELL", 2, symbol="LUCK", quantity=D(4), price=D(550), fees=D(10))
    st = compute_ledger([op, sell])
    p = st.positions["LUCK"]
    assert p.shares == D(6) and p.avg_cost == D(500)
    assert st.realized_pnl == D(2200) - D(10) - D(2000)
    assert st.cash == D(2190)
    with pytest.raises(LedgerError):
        compute_ledger([op, e("SELL", 2, symbol="LUCK", quantity=D(11), price=D(550))])