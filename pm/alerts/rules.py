from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from pm.prices.models import VerifiedQuote

_COUNTED = ("live", "delayed")


@dataclass(frozen=True)
class AlertRule:
    id: int
    symbol: str
    kind: Literal["above", "below", "move_pct"]
    threshold: Decimal
    active: bool
    last_fired_on: date | None


@dataclass(frozen=True)
class AlertEvent:
    kind: str
    severity: Literal["normal", "critical"]
    dedupe_key: str
    title: str
    body: str


def _money(d: Decimal) -> str:
    return f"{d:,.2f}"


def evaluate_rules(rules: list[AlertRule], quotes: dict[str, VerifiedQuote],
                   today: date) -> list[tuple[AlertRule, AlertEvent]]:
    """Pure: which rules fire now. Only live/delayed quotes count; once per rule per day."""
    fired: list[tuple[AlertRule, AlertEvent]] = []
    for rule in rules:
        if not rule.active or rule.last_fired_on == today:
            continue
        vq = quotes.get(rule.symbol)
        if vq is None or vq.status not in _COUNTED or vq.quote is None:
            continue
        q = vq.quote
        if rule.kind == "above" and q.price >= rule.threshold:
            title = f"{rule.symbol} above Rs {_money(rule.threshold)}"
        elif rule.kind == "below" and q.price <= rule.threshold:
            title = f"{rule.symbol} below Rs {_money(rule.threshold)}"
        elif (rule.kind == "move_pct" and q.change_pct is not None
              and abs(q.change_pct) >= rule.threshold):
            title = f"{rule.symbol} moved {q.change_pct:+.2f}% (limit {rule.threshold:.2f}%)"
        else:
            continue
        as_of = q.as_of.isoformat(timespec="minutes") if q.as_of else "unknown time"
        body = f"{rule.symbol} is Rs {_money(q.price)} ({vq.status}, as of {as_of})."
        fired.append((rule, AlertEvent("price", "normal", f"price:{rule.id}:{today.isoformat()}",
                                       title, body)))
    return fired
