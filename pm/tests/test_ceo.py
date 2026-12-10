"""The CEO briefing: prompt, parsing, rule enforcement, saving, and failure modes."""
from __future__ import annotations

import json

from pm.brain.ceo import Ceo, CeoContext, build_prompt, parse_reply, validate
from pm.jobs.runner import RunContext
from pm.llm.router import LLMReply, LLMUnavailable


def _ctx():
    return CeoContext("PORTFOLIO CONTEXT (as_of now)\nHOLDINGS (2)", {"SYS", "OGDC"}, {"MEBL"})


def _rep(i, agent="news", title="t", importance=3, symbols=("SYS",)):
    return {"id": i, "agent": agent, "title": title, "summary": "s", "url": "https://x/" + str(i),
            "symbols": list(symbols), "importance": importance, "published_at": None,
            "created_at": None}


class FakeRouter:
    def __init__(self, text=None, fail=False):
        self.text, self.fail, self.calls = text, fail, []

    async def complete(self, system, messages, max_output_tokens=1500):
        self.calls.append(messages[0]["content"])
        if self.fail:
            raise LLMUnavailable("none")
        return LLMReply(self.text, "groq", "test-model")


class FakeReports:
    def __init__(self, rows):
        self.rows, self.seen = rows, []

    async def unseen(self, limit=60):
        return list(self.rows)

    async def mark_seen(self, ids, bid):
        self.seen.append((list(ids), bid))


class FakeKnowledge:
    def __init__(self):
        self.saved = []

    async def list(self, active_only=False, limit=500):
        return [{"kind": "rule", "symbol": None, "title": "Cut losers", "content": "Sell below -20%."}]

    async def upsert(self, kind, symbol, title, content, sources):
        self.saved.append((kind, symbol, title, sources))
        return len(self.saved)


class FakeBriefings:
    def __init__(self):
        self.rows = []

    async def add(self, trigger, headline, summary, recs, risks, report_ids, model):
        self.rows.append(dict(trigger=trigger, headline=headline, summary=summary, recs=recs,
                              risks=risks, report_ids=report_ids, model=model))
        return len(self.rows)


def _ceo(router, reports):
    sent = []

    async def context():
        return _ctx()

    async def notify(bid, headline, summary):
        sent.append((bid, headline))

    kn, br = FakeKnowledge(), FakeBriefings()
    return Ceo(router, reports, kn, br, context, notify), kn, br, sent


GOOD = {
    "headline": "SYS margins are shrinking",
    "summary": "Two reports point to lower margins.",
    "recommendations": [
        {"symbol": "SYS", "action": "trim", "reason": "margins", "confidence": "medium", "sources": [1, 99]},
        {"symbol": "LUCK", "action": "buy", "reason": "cheap", "confidence": "high", "sources": [2]},
        {"symbol": "MEBL", "action": "add", "reason": "watchlist", "confidence": "bogus", "sources": []},
        {"symbol": "HUBC", "action": "sell", "reason": "not held", "confidence": "low", "sources": []},
        {"symbol": "bad sym!", "action": "buy"},
    ],
    "learned": [{"kind": "tactic", "symbol": "sys", "title": "Margin first", "content": "Watch margins.",
                 "sources": [1]},
                {"kind": "nonsense", "title": "x", "content": "y"}],
    "risks": ["rupee", ""],
}


def test_prompt_lists_universe_reports_and_knowledge():
    text, included = build_prompt(_ctx(), [_rep(1, title="SYS results"), _rep(2)], [
        {"kind": "rule", "symbol": None, "title": "Cut losers", "content": "Sell below -20%."}])
    assert "BUY UNIVERSE (holdings + watchlist): MEBL, OGDC, SYS" in text
    assert "[#1] (news, importance 3, SYS" in text and "SYS results" in text
    assert "Cut losers" in text and "PORTFOLIO CONTEXT" in text
    assert included == [1, 2]


def test_prompt_without_reports_says_so_and_budget_leaves_rest_unread():
    text, included = build_prompt(_ctx(), [], [])
    assert "none. Base the briefing on the portfolio alone" in text and included == []
    many = [_rep(i, title="x" * 400) for i in range(1, 60)]
    _, included = build_prompt(_ctx(), many, [])
    assert 0 < len(included) < 59  # the rest stay unseen for the next briefing


def test_parse_reply_handles_fences_and_garbage():
    assert parse_reply("```json\n{\"headline\": \"h\"}\n```") == {"headline": "h"}
    assert parse_reply("Sure! {\"a\": 1} hope that helps") == {"a": 1}
    assert parse_reply("no json here") is None
    assert parse_reply("{broken") is None


def test_validate_enforces_owner_rules():
    out, notes = validate(GOOD, {1, 2}, _ctx())
    recs = {r["symbol"]: r for r in out["recommendations"]}
    assert recs["SYS"]["action"] == "trim" and recs["SYS"]["sources"] == [1]  # 99 is not a real report
    assert recs["LUCK"]["action"] == "watch"  # buy outside holdings + watchlist
    assert recs["MEBL"]["action"] == "add" and recs["MEBL"]["confidence"] == "low"
    assert recs["HUBC"]["action"] == "watch"  # can't sell what isn't held
    assert "bad sym!" not in recs and len(recs) == 4
    assert out["learned"] == [{"kind": "tactic", "symbol": "SYS", "title": "Margin first",
                               "content": "Watch margins.", "sources": [1]}]
    assert out["risks"] == ["rupee"]
    assert any("LUCK" in n for n in notes) and any("HUBC" in n for n in notes)


async def test_run_saves_briefing_lessons_marks_seen_and_notifies():
    reports = FakeReports([_rep(1), _rep(2, agent="social")])
    router = FakeRouter(json.dumps(GOOD))
    ceo, kn, br, sent = _ceo(router, reports)
    res = await ceo.run(RunContext(1, "manual"))
    assert res.status == "success" and res.items == 2
    assert br.rows[0]["headline"] == "SYS margins are shrinking" and br.rows[0]["trigger"] == "manual"
    assert br.rows[0]["report_ids"] == [1, 2] and br.rows[0]["model"] == "test-model"
    assert reports.seen == [([1, 2], 1)]
    assert kn.saved == [("tactic", "SYS", "Margin first", [1])]
    assert sent == [(1, "SYS margins are shrinking")]


async def test_unstructured_reply_is_kept_as_partial():
    ceo, kn, br, _ = _ceo(FakeRouter("The market looks calm today."), FakeReports([_rep(1)]))
    res = await ceo.run(RunContext(1, "scheduled"))
    assert res.status == "partial"
    assert br.rows[0]["summary"] == "The market looks calm today." and kn.saved == []


async def test_no_ai_fails_and_leaves_reports_unread():
    reports = FakeReports([_rep(1)])
    ceo, _, br, sent = _ceo(FakeRouter(fail=True), reports)
    res = await ceo.run(RunContext(1, "scheduled"))
    assert res.status == "failed" and "no AI provider" in res.summary
    assert br.rows == [] and reports.seen == [] and sent == []


async def test_notify_failure_does_not_lose_the_briefing():
    reports = FakeReports([])

    async def context():
        return _ctx()

    async def boom(*a):
        raise RuntimeError("push down")

    br = FakeBriefings()
    ceo = Ceo(FakeRouter(json.dumps({"headline": "Quiet day", "summary": "Nothing new."})), reports,
              FakeKnowledge(), br, context, boom)
    res = await ceo.run(RunContext(1, "scheduled"))
    assert res.status == "success" and br.rows[0]["headline"] == "Quiet day"
