from datetime import datetime
from decimal import Decimal

import pytest

from pm.brain.chat import SYSTEM_PROMPT, BrainChat, build_context
from pm.clock import PKT
from pm.llm.router import LLMReply, LLMUnavailable

NOW = datetime(2026, 12, 8, 11, 0, tzinfo=PKT)


def holding(symbol, price, status, reason=None, as_of="2026-12-08T10:59:00+05:00", **kw):
    h = dict(symbol=symbol, shares=Decimal("100"), avg_cost=Decimal("50"), invested=Decimal("5000"),
             price=price, status=status, reason=reason, as_of=as_of,
             market_value=None if price is None else price * 100, unrealized=None, unrealized_pct=None,
             day_change=None, weight_pct=None)
    h.update(kw)
    return h


def view(**kw):
    v = {
        "holdings": [
            holding("HUBC", Decimal("120.5"), "live"),
            holding("LUCK", Decimal("800"), "stale", reason="last tick 3 days ago", as_of="2026-12-05T15:30:00+05:00"),
            holding("OGDC", None, "unavailable", reason="no source returned a price", as_of=None),
        ],
        "totals": {"market_value": Decimal("12050"), "cash": Decimal("2500.5"), "net_worth": Decimal("14550.5"),
                   "unrealized": Decimal("100"), "day_pnl": Decimal("5"), "realized_pnl": Decimal("0"),
                   "partial": True, "excluded": ["LUCK", "OGDC"], "price_status_counts": {"live": 1}},
        "session_state": "open",
    }
    v.update(kw)
    return v


def health():
    return {"prices": {"state": "degraded", "source_down": False},
            "jobs": {"eod_sync": {"status": "failed", "finished_at": "2026-12-08T05:00:00", "summary": None,
                                  "error": "psx timeout"},
                     "backup": {"status": "ok", "finished_at": "2026-12-08T02:00:00", "summary": "ok", "error": None}}}


def test_context_marks_stale_prices():
    ctx = build_context(view(), health(), NOW)
    assert "HUBC" in ctx and "120.50" in ctx and "live" in ctx
    assert "LUCK" in ctx and "stale" in ctx and "last tick 3 days ago" in ctx and "2026-12-05" in ctx
    assert "OGDC" in ctx and "unavailable" in ctx and "no source returned a price" in ctx
    assert "partial" in ctx.lower() and "LUCK" in ctx.split("partial", 1)[1]
    assert "2,500.50" in ctx or "2500.50" in ctx
    assert "open" in ctx
    assert "eod_sync" in ctx and "psx timeout" in ctx
    assert "backup" not in ctx  # healthy jobs are not listed as failures
    assert NOW.isoformat() in ctx


def test_context_tolerates_missing_keys():
    ctx = build_context({"holdings": [], "totals": {}}, {}, NOW)
    assert isinstance(ctx, str) and ctx


def test_context_truncates_large_holdings():
    hs = [holding(f"SYM{i}", Decimal("10"), "live") for i in range(400)]
    ctx = build_context(view(holdings=hs), health(), NOW)
    assert len(ctx) <= 12000
    assert "more holdings omitted" in ctx


def test_system_prompt_contains_rules():
    assert ("Shariah-compliant only (KMI All-Share / KMI-30); no concentration cap; buy, hold and sell "
            "suggestions allowed; dividend yields net of withholding tax (15% standard, 25% where "
            "applicable, e.g. IPPs such as HUBC)") in SYSTEM_PROMPT
    low = SYSTEM_PROMPT.lower()
    assert "as_of" in low and "never invent" in low and "ktrade" in low


class FakeChats:
    def __init__(self, rows=None):
        self.rows = list(rows or [])

    async def add(self, role, content, model=None):
        self.rows.append({"role": role, "content": content, "model": model})

    async def recent(self, limit=20):
        return self.rows[-limit:]


class FakeRouter:
    def __init__(self, fail=False, truncated=False):
        self.fail = fail
        self.truncated = truncated
        self.calls = []

    async def complete(self, system, messages, max_output_tokens=1500):
        self.calls.append((system, messages, chats_snapshot(self.chats)))
        if self.fail:
            raise LLMUnavailable("down")
        return LLMReply(text="answer", provider="groq", model="m1", truncated=self.truncated)


def chats_snapshot(chats):
    return [dict(r) for r in chats.rows]


async def test_answer_persists_messages():
    chats = FakeChats([{"role": "user", "content": f"q{i}", "model": None} for i in range(15)])
    router = FakeRouter()
    router.chats = chats
    out = await BrainChat(router, chats).answer("what now?", "CTX as_of=2026-12-08T11:00:00+05:00")
    assert out == {"reply": "answer", "model": "m1", "provider": "groq",
                   "context_as_of": "2026-12-08T11:00:00+05:00", "truncated": False}
    assert chats.rows[-2]["role"] == "user" and chats.rows[-2]["content"] == "what now?"
    assert chats.rows[-1] == {"role": "assistant", "content": "answer", "model": "m1"}
    system, messages, seen = router.calls[0]
    assert "CTX as_of" in system and system.startswith(SYSTEM_PROMPT)
    assert len(messages) == 11 and messages[-1] == {"role": "user", "content": "what now?"}
    assert messages[0]["content"] == "q5"
    assert seen[-1]["content"] == "what now?"  # user message stored before the model call


async def test_llm_unavailable_stores_no_assistant_message():
    chats = FakeChats()
    router = FakeRouter(fail=True)
    router.chats = chats
    with pytest.raises(LLMUnavailable):
        await BrainChat(router, chats).answer("hi", "ctx")
    assert [r["role"] for r in chats.rows] == ["user"]

async def test_truncated_reply_gets_continue_note():
    chats = FakeChats()
    router = FakeRouter(truncated=True)
    router.chats = chats
    out = await BrainChat(router, chats).answer("long one", "ctx")
    assert out["truncated"] is True
    assert out["reply"] == "answer\n\n_(reply was cut short — ask me to continue)_"
    assert chats.rows[-1]["content"] == out["reply"]