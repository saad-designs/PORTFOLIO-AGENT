"""Brain chat: answers owner questions from a deterministic context bundle."""
from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal

SYSTEM_PROMPT = """You are the portfolio brain for a single owner's personal PSX (Pakistan Stock Exchange) portfolio.
You answer questions using ONLY the PORTFOLIO CONTEXT block below. All amounts are in PKR.

Investment rules (always apply): Shariah-compliant only (KMI All-Share / KMI-30); no concentration cap; buy, hold and sell suggestions allowed; dividend yields net of withholding tax (15% standard, 25% where applicable, e.g. IPPs such as HUBC).

How to answer:
- Cite every price together with its as_of time.
- If a price is stale, suspect or unavailable, say so and give the reason instead of using it for conclusions or arithmetic.
- Never invent numbers. If a figure is not in the context, say it is not available. Do not guess prices, dividends, ratios or news.
- If totals are marked partial, say which holdings are excluded.
- KTrade executes trades; this app only advises. Never claim to have placed, or to be able to place, an order.
- Be concise and plain. Suggestions are allowed but are not financial guarantees; state the reasoning and the data it rests on."""

MAX_CONTEXT_CHARS = 12000  # ~3,000 tokens
TRUNCATED_NOTE = "\n\n_(reply was cut short — ask me to continue)_"
HISTORY_LIMIT = 10
_AS_OF = re.compile(r"as_of[= ]([^\s)]+)")


def _money(v) -> str:
    if v is None:
        return "n/a"
    return f"{Decimal(str(v)):,.2f}"


def _plain(v) -> str:
    if v is None:
        return "n/a"
    if isinstance(v, Decimal):
        return f"{v:f}"
    return str(v)


def _holding_line(h: dict) -> str:
    status = h.get("status") or "unknown"
    price = h.get("price")
    if price is None:
        price_txt = "price unavailable"
    else:
        price_txt = f"price {_money(price)}"
    line = (f"- {h.get('symbol')}: {_plain(h.get('shares'))} sh, avg cost {_money(h.get('avg_cost'))}, "
            f"{price_txt} [{status}, as_of {h.get('as_of') or 'n/a'}]")
    if h.get("market_value") is not None:
        line += f", value {_money(h['market_value'])}"
    if h.get("unrealized") is not None:
        pct = f" ({_plain(h.get('unrealized_pct'))}%)" if h.get("unrealized_pct") is not None else ""
        line += f", unrealized {_money(h['unrealized'])}{pct}"
    if h.get("weight_pct") is not None:
        line += f", weight {_plain(h['weight_pct'])}%"
    if status not in ("live", "ok", "delayed", "closed", "eod") and h.get("reason"):
        line += f" -- {status.upper()}: {h['reason']}"
    elif h.get("reason"):
        line += f" -- {h['reason']}"
    return line


def build_context(view: dict, health: dict, now: datetime) -> str:
    view = view or {}
    health = health or {}
    totals = view.get("totals") or {}
    holdings = view.get("holdings") or []

    head = [f"PORTFOLIO CONTEXT (as_of {now.isoformat()})"]
    if view.get("session_state"):
        head.append(f"Market session: {view['session_state']}")
    if view.get("data_status"):
        head.append(f"Data status: {_plain(view['data_status'])}")
    prices = health.get("prices") or {}
    if prices:
        head.append(f"Price feed: {prices.get('state', 'unknown')}"
                    + (" (source down)" if prices.get("source_down") else ""))

    tail = ["TOTALS"]
    tail.append(f"Market value {_money(totals.get('market_value'))}; cash {_money(totals.get('cash'))}; "
                f"net worth {_money(totals.get('net_worth'))}")
    tail.append(f"Unrealized {_money(totals.get('unrealized'))}; day P&L {_money(totals.get('day_pnl'))}; "
                f"realized {_money(totals.get('realized_pnl'))}")
    if totals.get("partial"):
        excl = ", ".join(str(x) for x in (totals.get("excluded") or [])) or "some holdings"
        tail.append(f"partial: excludes {excl} (no verified price).")
    if totals.get("price_status_counts"):
        tail.append("Price status counts: " + ", ".join(
            f"{k}={v}" for k, v in sorted(totals["price_status_counts"].items())))
    failed = [(name, j) for name, j in sorted((health.get("jobs") or {}).items())
              if (j or {}).get("status") not in (None, "ok", "success", "succeeded", "running")]
    if failed:
        tail.append("FAILED JOBS (last run):")
        for name, j in failed:
            tail.append(f"- {name}: {j.get('status')} at {j.get('finished_at') or 'n/a'}: "
                        f"{j.get('error') or j.get('summary') or 'no detail'}")

    lines = [_holding_line(h) for h in holdings]
    fixed = "\n".join(head + tail) + "\n"
    budget = MAX_CONTEXT_CHARS - len(fixed) - len("HOLDINGS (0)\n") - 80
    kept: list[str] = []
    used = 0
    for ln in lines:
        if used + len(ln) + 1 > budget:
            break
        kept.append(ln)
        used += len(ln) + 1
    omitted = len(lines) - len(kept)
    body = [f"HOLDINGS ({len(lines)})"] + kept
    if omitted:
        body.append(f"... {omitted} more holdings omitted to fit the context limit.")
    text = "\n".join(head + [""] + body + [""] + tail)
    return text[:MAX_CONTEXT_CHARS]


class BrainChat:
    def __init__(self, router, chats):
        self._router = router
        self._chats = chats

    async def answer(self, question: str, context: str) -> dict:
        prior = await self._chats.recent(HISTORY_LIMIT)
        history = [{"role": r["role"], "content": r["content"]} for r in prior]
        await self._chats.add("user", question)
        messages = (history + [{"role": "user", "content": question}])[-(HISTORY_LIMIT + 1):]
        system = f"{SYSTEM_PROMPT}\n\n{context}"
        reply = await self._router.complete(system, messages)  # LLMUnavailable propagates
        text = reply.text
        truncated = bool(getattr(reply, "truncated", False))
        if truncated:
            text += TRUNCATED_NOTE
        await self._chats.add("assistant", text, reply.model)
        m = _AS_OF.search(context)
        as_of = m.group(1) if m else None
        return {"reply": text, "model": reply.model, "provider": reply.provider,
                "context_as_of": as_of, "truncated": truncated}