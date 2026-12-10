"""The CEO: the agency's central brain.

Reads the reports the worker agents filed since the last briefing, the knowledge base it has
built up, and the live portfolio (with honest price statuses). Writes a briefing:
- a headline and summary
- recommendations
- lessons learned, saved to the knowledge base
- risks
It never trades: KTrade executes, the owner decides.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Awaitable, Callable

from pm.jobs.runner import JobResult, JobSpec, RunContext
from pm.llm.router import LLMUnavailable

log = logging.getLogger("pm.brain")

ACTIONS = ("buy", "add", "hold", "trim", "sell", "watch")
KINDS = ("rule", "tactic", "company", "fact")
CONFIDENCE = ("low", "medium", "high")
MAX_RECS, MAX_LEARNED, MAX_RISKS = 8, 6, 5
REPORTS_BUDGET, KNOWLEDGE_BUDGET = 9000, 3500
_SYMBOL = re.compile(r"^[A-Z0-9]{1,10}$")

SYSTEM_PROMPT = """You are the CEO of a one-person investment agency that works for a single owner and their personal PSX (Pakistan Stock Exchange) portfolio, held at KTrade.
Worker agents (news, social media, business/financials, email, WhatsApp, and the owner's own notes) file REPORTS. You read them together with the KNOWLEDGE you have learned before and the live PORTFOLIO, then brief the owner like a sharp, honest chief investment officer.

The owner's rules (always apply):
- Shariah-compliant stocks only. Recommend "buy" or "add" ONLY for symbols listed in BUY UNIVERSE (the owner's holdings and watchlist, already screened by the owner). For anything else that looks interesting, use "watch".
- No concentration cap. Sell and trim suggestions are allowed and welcome when the evidence supports them.
- Dividend yields are judged net of withholding tax (15% standard, 25% for e.g. IPPs such as HUBC).
- KTrade executes trades; you only advise. Never claim to have placed an order.

How to think:
- Use ONLY the facts in the blocks below. Never invent prices, numbers, dates or news. If evidence is thin, say so and lower your confidence.
- Weigh sources: official company results and filings > reputable news > analysts on social media > rumours. Note when sources disagree.
- Prices marked stale, suspect or unavailable must not drive conclusions.
- Cite the report ids (the numbers in [#...]) that support each recommendation and lesson.
- "learned" is your long-term memory: only durable lessons (a rule of thumb, a tactic an analyst uses, a lasting fact about a company). Not today's price moves. Update an existing lesson by reusing its exact title.

Reply with ONLY one JSON object, no markdown fences, exactly this shape:
{"headline": "<= 120 chars, the one thing the owner must know",
 "summary": "3-8 plain sentences: what happened, what it means for this portfolio",
 "recommendations": [{"symbol": "PSX symbol", "action": "buy|add|hold|trim|sell|watch", "reason": "1-3 sentences with the evidence", "confidence": "low|medium|high", "sources": [report ids]}],
 "learned": [{"kind": "rule|tactic|company|fact", "symbol": "PSX symbol or null", "title": "short unique title", "content": "1-3 sentences", "sources": [report ids]}],
 "risks": ["short risk to watch"]}
At most 8 recommendations, 6 lessons, 5 risks. Empty lists are fine when there is nothing worth saying."""


@dataclass
class CeoContext:
    portfolio: str           # build_context() text
    held: set[str]
    watchlist: set[str]


def _report_line(r: dict) -> str:
    syms = ",".join(r.get("symbols") or []) or "market"
    when = r.get("published_at") or r.get("created_at")
    when_txt = when.isoformat() if hasattr(when, "isoformat") else (when or "")
    line = (f"[#{r['id']}] ({r['agent']}, importance {r.get('importance', 3)}, {syms}, {when_txt}) "
            f"{r['title']}")
    if r.get("summary"):
        line += f" — {r['summary'][:500]}"
    if r.get("url"):
        line += f" ({r['url']})"
    return line


def _knowledge_line(k: dict) -> str:
    sym = f" [{k['symbol']}]" if k.get("symbol") else ""
    return f"- ({k['kind']}{sym}) {k['title']}: {k['content'][:300]}"


def _fit(lines: list[str], budget: int) -> tuple[list[str], int]:
    kept, used = [], 0
    for ln in lines:
        if used + len(ln) + 1 > budget:
            break
        kept.append(ln)
        used += len(ln) + 1
    return kept, len(lines) - len(kept)


def build_prompt(ctx: CeoContext, reports: list[dict], knowledge: list[dict]) -> tuple[str, list[int]]:
    """User message for the LLM, plus the ids of the reports actually included."""
    rep_lines, rep_omitted = _fit([_report_line(r) for r in reports], REPORTS_BUDGET)
    included = [r["id"] for r in reports[:len(rep_lines)]]
    know_lines, know_omitted = _fit([_knowledge_line(k) for k in knowledge], KNOWLEDGE_BUDGET)
    universe = sorted(ctx.held | ctx.watchlist)
    parts = [
        f"BUY UNIVERSE (holdings + watchlist): {', '.join(universe) or 'none'}",
        "",
        f"REPORTS since the last briefing ({len(reports)})" + ("" if reports else ": none. Base the "
                                                                "briefing on the portfolio alone and say so."),
        *rep_lines,
    ]
    if rep_omitted:
        parts.append(f"... {rep_omitted} lower-priority reports omitted (they stay unread for next time).")
    parts += ["", f"KNOWLEDGE learned so far ({len(knowledge)})", *(know_lines or ["- nothing yet"])]
    if know_omitted:
        parts.append(f"... {know_omitted} older lessons omitted.")
    parts += ["", ctx.portfolio]
    return "\n".join(parts), included


def parse_reply(text: str) -> dict | None:
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    start, end = t.find("{"), t.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(t[start:end + 1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _ids(v, valid: set[int]) -> list[int]:
    out = []
    for x in v if isinstance(v, list) else []:
        try:
            i = int(str(x).lstrip("#"))
        except ValueError:
            continue
        if i in valid and i not in out:
            out.append(i)
    return out


def _text(v, limit: int) -> str:
    return v.strip()[:limit] if isinstance(v, str) else ""


def validate(data: dict, report_ids: set[int], ctx: CeoContext) -> tuple[dict, list[str]]:
    """Keep only well-formed output that respects the owner's rules; say what was dropped."""
    notes: list[str] = []
    universe = ctx.held | ctx.watchlist
    recs = []
    for r in data.get("recommendations") or []:
        if not isinstance(r, dict):
            continue
        sym = _text(r.get("symbol"), 10).upper()
        action = _text(r.get("action"), 10).lower()
        if not _SYMBOL.match(sym) or action not in ACTIONS:
            notes.append(f"dropped a malformed recommendation ({sym or '?'} {action or '?'})")
            continue
        if action in ("buy", "add") and sym not in universe:
            notes.append(f"{sym}: '{action}' changed to 'watch' (not in holdings or watchlist)")
            action = "watch"
        if action in ("trim", "sell", "hold") and sym not in ctx.held:
            notes.append(f"{sym}: '{action}' changed to 'watch' (not held)")
            action = "watch"
        conf = _text(r.get("confidence"), 10).lower()
        recs.append({"symbol": sym, "action": action, "reason": _text(r.get("reason"), 600),
                     "confidence": conf if conf in CONFIDENCE else "low",
                     "sources": _ids(r.get("sources"), report_ids)})
        if len(recs) >= MAX_RECS:
            break
    learned = []
    for k in data.get("learned") or []:
        if not isinstance(k, dict):
            continue
        kind = _text(k.get("kind"), 10).lower()
        title, content = _text(k.get("title"), 200), _text(k.get("content"), 1000)
        if kind not in KINDS or not title or not content:
            continue
        sym = _text(k.get("symbol"), 10).upper() or None
        if sym and not _SYMBOL.match(sym):
            sym = None
        learned.append({"kind": kind, "symbol": sym, "title": title, "content": content,
                        "sources": _ids(k.get("sources"), report_ids)})
        if len(learned) >= MAX_LEARNED:
            break
    risks = [_text(x, 300) for x in (data.get("risks") or []) if _text(x, 300)][:MAX_RISKS]
    out = {"headline": _text(data.get("headline"), 160) or "Briefing",
           "summary": _text(data.get("summary"), 4000),
           "recommendations": recs, "learned": learned, "risks": risks}
    return out, notes


class Ceo:
    def __init__(self, router, reports, knowledge, briefings,
                 context: Callable[[], Awaitable[CeoContext]],
                 notify: Callable[[int, str, str], Awaitable[None]]):
        self._router = router
        self._reports = reports
        self._knowledge = knowledge
        self._briefings = briefings
        self._context = context
        self._notify = notify

    async def run(self, ctx: RunContext) -> JobResult:
        reports = await self._reports.unseen()
        knowledge = await self._knowledge.list(active_only=True, limit=120)
        cctx = await self._context()
        prompt, included = build_prompt(cctx, reports, knowledge)
        ctx.log(f"{len(reports)} unread reports ({len(included)} in the prompt), "
                f"{len(knowledge)} lessons, {len(cctx.held)} holdings")
        try:
            reply = await self._router.complete(SYSTEM_PROMPT, [{"role": "user", "content": prompt}],
                                                max_output_tokens=2500)
        except LLMUnavailable:
            return JobResult("failed", "no AI provider answered (check the Groq / Gemini keys and "
                                       "free-tier limits); reports stay unread for the next run")
        data = parse_reply(reply.text)
        status = "success"
        if data is None:
            ctx.log("the AI did not return valid JSON; saving its text as the summary")
            brief = {"headline": "Briefing (unstructured: the AI did not follow the format)",
                     "summary": reply.text.strip()[:4000], "recommendations": [], "learned": [],
                     "risks": []}
            notes: list[str] = []
            status = "partial"
        else:
            brief, notes = validate(data, set(included), cctx)
        for n in notes:
            ctx.log(n)
        bid = await self._briefings.add(ctx.trigger, brief["headline"], brief["summary"],
                                        brief["recommendations"], brief["risks"], included,
                                        reply.model)
        await self._reports.mark_seen(included, bid)
        for k in brief["learned"]:
            await self._knowledge.upsert(k["kind"], k["symbol"], k["title"], k["content"],
                                         k["sources"])
        try:
            await self._notify(bid, brief["headline"], brief["summary"])
        except Exception as e:  # noqa: BLE001 - the briefing is saved; delivery is best effort
            ctx.log(f"could not send the briefing alert: {e}")
        summary = (f"briefing #{bid}: {len(brief['recommendations'])} recommendations, "
                   f"{len(brief['learned'])} lessons from {len(included)} reports ({reply.model})")
        return JobResult(status, summary, len(included))


def ceo_job_spec(ceo: Ceo) -> JobSpec:
    return JobSpec("ceo_briefing", "CEO briefing",
                   "The central brain reads every agent's reports and writes your briefing",
                   ceo.run, "30 8,17 * * 1-5", 240)
