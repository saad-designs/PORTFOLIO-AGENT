"""Repositories over the `pm` schema. All money/quantity values are Decimal."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from pm.ledger.models import LedgerEntry
from pm.prices.models import Quote, TvQuote, VerifiedQuote
from pm.store.db import Database

_LEDGER_COLS = (
    "id, entry_type, trade_date, symbol, quantity, price, fees, amount, "
    "tax_withheld, note, source, (voided_at is not null) as voided"
)


def _entry(row: tuple) -> LedgerEntry:
    return LedgerEntry(*row)


class LedgerRepo:
    def __init__(self, db: Database):
        self._db = db

    async def list_entries(self) -> list[LedgerEntry]:
        async with self._db.connection() as conn:
            cur = await conn.execute(
                f"select {_LEDGER_COLS} from pm.ledger_entries order by trade_date, id"
            )
            return [_entry(r) for r in await cur.fetchall()]

    @staticmethod
    async def _insert(conn, e: LedgerEntry) -> LedgerEntry:
        cur = await conn.execute(
            "insert into pm.ledger_entries (entry_type, trade_date, symbol, quantity, price, "
            "fees, amount, tax_withheld, note, source) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
            f"returning {_LEDGER_COLS}",
            (e.entry_type, e.trade_date, e.symbol, e.quantity, e.price, e.fees, e.amount,
             e.tax_withheld, e.note, e.source),
        )
        return _entry(await cur.fetchone())

    async def add(self, entry: LedgerEntry) -> LedgerEntry:
        async with self._db.connection() as conn:
            return await self._insert(conn, entry)

    async def add_many(self, entries: list[LedgerEntry]) -> list[LedgerEntry]:
        async with self._db.connection() as conn:  # single transaction: all or nothing
            return [await self._insert(conn, e) for e in entries]

    async def void(self, entry_id: int, reason: str) -> None:
        async with self._db.connection() as conn:
            cur = await conn.execute(
                "update pm.ledger_entries set voided_at = now(), void_reason = %s "
                "where id = %s and voided_at is null returning id",
                (reason, entry_id),
            )
            if await cur.fetchone() is None:
                exists = await (
                    await conn.execute("select 1 from pm.ledger_entries where id = %s", (entry_id,))
                ).fetchone()
                if exists:
                    raise ValueError(f"ledger entry {entry_id} is already voided")
                raise ValueError(f"ledger entry {entry_id} does not exist")


_QUOTE_COLS = ("price", "change", "change_pct", "ldcp", "open", "high", "low", "volume",
               "circuit_low", "circuit_high", "as_of", "source", "received_at")


_TV_EXTRA = ("change_abs", "open", "high", "low")


def _tv_to_json(tv: TvQuote | None) -> dict | None:
    if tv is None:
        return None
    return {
        "symbol": tv.symbol,
        "price": str(tv.price),
        "change_pct": None if tv.change_pct is None else str(tv.change_pct),
        "volume": tv.volume,
        "provider_time": tv.provider_time.isoformat(),
        "delay_seconds": tv.delay_seconds,
        **{k: None if getattr(tv, k) is None else str(getattr(tv, k)) for k in _TV_EXTRA},
        "name": tv.name,
        "sector": tv.sector,
    }


def _tv_from_json(d: dict | None) -> TvQuote | None:
    if d is None:
        return None
    return TvQuote(
        symbol=d["symbol"],
        price=Decimal(d["price"]),
        change_pct=None if d["change_pct"] is None else Decimal(d["change_pct"]),
        volume=d["volume"],
        provider_time=datetime.fromisoformat(d["provider_time"]),
        delay_seconds=d["delay_seconds"],
        # rows written before these fields existed simply lack them
        **{k: None if d.get(k) is None else Decimal(d[k]) for k in _TV_EXTRA},
        name=d.get("name"),
        sector=d.get("sector"),
    )


class QuoteRepo:
    def __init__(self, db: Database):
        self._db = db

    async def upsert(self, vq: VerifiedQuote) -> None:
        q = vq.quote
        qvals = [getattr(q, c) if q else None for c in _QUOTE_COLS]
        cols = ", ".join(_QUOTE_COLS)
        ph = ", ".join(["%s"] * len(_QUOTE_COLS))
        sets = ", ".join(f"{c} = excluded.{c}" for c in _QUOTE_COLS)
        async with self._db.connection() as conn:
            await conn.execute(
                f"insert into pm.quotes_latest (symbol, status, reason, {cols}, tv, updated_at) "
                f"values (%s, %s, %s, {ph}, %s, now()) "
                "on conflict (symbol) do update set status = excluded.status, "
                f"reason = excluded.reason, {sets}, tv = excluded.tv, updated_at = now()",
                (vq.symbol, vq.status, vq.reason, *qvals,
                 None if vq.tv is None else Jsonb(_tv_to_json(vq.tv))),
            )

    async def latest(self) -> dict[str, VerifiedQuote]:
        cols = ", ".join(_QUOTE_COLS)
        async with self._db.connection() as conn:
            cur = await conn.execute(
                f"select symbol, status, reason, tv, {cols} from pm.quotes_latest"
            )
            rows = await cur.fetchall()
        out: dict[str, VerifiedQuote] = {}
        for symbol, status, reason, tv, *vals in rows:
            data = dict(zip(_QUOTE_COLS, vals))
            quote = Quote(symbol=symbol, **data) if data["price"] is not None else None
            out[symbol] = VerifiedQuote(symbol, status, reason, quote, _tv_from_json(tv))
        return out

    async def save_close(self, symbol: str, session_date: date, close: Decimal) -> None:
        async with self._db.connection() as conn:
            await conn.execute(
                "insert into pm.price_closes (symbol, session_date, close) values (%s,%s,%s) "
                "on conflict (symbol, session_date) do update set close = excluded.close",
                (symbol, session_date, close),
            )


class NetWorthRepo:
    """Daily net-worth snapshots (one per session date; a re-run overwrites that day)."""

    def __init__(self, db: Database):
        self._db = db

    async def upsert(self, session_date: date, net_worth: Decimal, market_value: Decimal,
                     cash: Decimal, invested: Decimal) -> None:
        async with self._db.connection() as conn:
            await conn.execute(
                "insert into pm.networth_daily (session_date, net_worth, market_value, cash, "
                "invested) values (%s,%s,%s,%s,%s) on conflict (session_date) do update set "
                "net_worth = excluded.net_worth, market_value = excluded.market_value, "
                "cash = excluded.cash, invested = excluded.invested, recorded_at = now()",
                (session_date, net_worth, market_value, cash, invested),
            )

    async def list(self, limit: int = 10000) -> list[dict]:  # ~40 years of trading days
        async with self._db.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(
                    "select session_date, net_worth, market_value, cash, invested "
                    "from pm.networth_daily order by session_date desc limit %s", (limit,))
                rows = await cur.fetchall()
        return list(reversed(rows))


_JOB_COLS = "id, job, trigger, status, started_at, finished_at, summary, items, error, log"


class JobRunRepo:
    def __init__(self, db: Database):
        self._db = db

    async def start(self, job: str, trigger: str) -> int:
        async with self._db.connection() as conn:
            cur = await conn.execute(
                "insert into pm.job_runs (job, trigger, status) values (%s, %s, 'running') "
                "returning id",
                (job, trigger),
            )
            return (await cur.fetchone())[0]

    async def finish(self, run_id: int, status: str, summary: str | None, items: int | None,
                     error: str | None, log: str | None) -> None:
        async with self._db.connection() as conn:
            await conn.execute(
                "update pm.job_runs set status = %s, summary = %s, items = %s, error = %s, "
                "log = %s, finished_at = now() where id = %s",
                (status, summary, items, error, log, run_id),
            )

    async def _rows(self, sql: str, params: tuple = ()) -> list[dict]:
        async with self._db.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(sql, params)
                return await cur.fetchall()

    async def get(self, run_id: int) -> dict | None:
        rows = await self._rows(f"select {_JOB_COLS} from pm.job_runs where id = %s", (run_id,))
        return rows[0] if rows else None

    async def recent(self, job: str | None = None, limit: int = 20) -> list[dict]:
        if job is None:
            return await self._rows(
                f"select {_JOB_COLS} from pm.job_runs order by started_at desc, id desc limit %s",
                (limit,),
            )
        return await self._rows(
            f"select {_JOB_COLS} from pm.job_runs where job = %s "
            "order by started_at desc, id desc limit %s",
            (job, limit),
        )

    async def latest_per_job(self) -> dict[str, dict]:
        rows = await self._rows(
            f"select distinct on (job) {_JOB_COLS} from pm.job_runs "
            "order by job, started_at desc, id desc"
        )
        return {r["job"]: r for r in rows}

    async def mark_interrupted(self) -> None:
        async with self._db.connection() as conn:
            await conn.execute(
                "update pm.job_runs set status = 'failed', error = 'interrupted by restart', "
                "finished_at = now() where status = 'running'"
            )


class SettingsRepo:
    def __init__(self, db: Database):
        self._db = db

    async def get(self, key: str, default: Any = None) -> Any:
        async with self._db.connection() as conn:
            cur = await conn.execute("select value from pm.settings where key = %s", (key,))
            row = await cur.fetchone()
        return default if row is None else row[0]

    async def set(self, key: str, value: Any) -> None:
        async with self._db.connection() as conn:
            await conn.execute(
                "insert into pm.settings (key, value) values (%s, %s) "
                "on conflict (key) do update set value = excluded.value",
                (key, Jsonb(value)),
            )


class ChatRepo:
    def __init__(self, db: Database):
        self._db = db

    async def add(self, role: str, content: str, model: str | None = None) -> None:
        async with self._db.connection() as conn:
            await conn.execute(
                "insert into pm.chat_messages (role, content, model) values (%s, %s, %s)",
                (role, content, model),
            )

    async def recent(self, limit: int = 20) -> list[dict]:
        """Last `limit` messages, oldest first."""
        async with self._db.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(
                    "select * from (select id, role, content, model, created_at "
                    "from pm.chat_messages order by id desc limit %s) t order by id",
                    (limit,),
                )
                return await cur.fetchall()


_RULE_COLS = "id, symbol, kind, threshold, active, last_fired_on"


class AlertRuleRepo:
    _UPDATABLE = ("symbol", "kind", "threshold", "active")

    def __init__(self, db: Database):
        self._db = db

    async def create(self, symbol: str | None, kind: str, threshold: Decimal | None,
                     active: bool = True) -> int:
        async with self._db.connection() as conn:
            cur = await conn.execute(
                "insert into pm.alert_rules (symbol, kind, threshold, active) "
                "values (%s, %s, %s, %s) returning id",
                (symbol, kind, threshold, active),
            )
            return (await cur.fetchone())[0]

    async def get(self, rule_id: int) -> dict | None:
        async with self._db.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(
                    f"select {_RULE_COLS} from pm.alert_rules where id = %s", (rule_id,)
                )
                return await cur.fetchone()

    async def list(self, active_only: bool = False) -> list[dict]:
        where = "where active" if active_only else ""
        async with self._db.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(f"select {_RULE_COLS} from pm.alert_rules {where} order by id")
                return await cur.fetchall()

    async def update(self, rule_id: int, **fields: Any) -> None:
        bad = set(fields) - set(self._UPDATABLE)
        if bad:
            raise ValueError(f"cannot update alert rule fields: {sorted(bad)}")
        if not fields:
            return
        sets = ", ".join(f"{k} = %s" for k in fields)
        async with self._db.connection() as conn:
            await conn.execute(
                f"update pm.alert_rules set {sets} where id = %s", (*fields.values(), rule_id)
            )

    async def delete(self, rule_id: int) -> None:
        async with self._db.connection() as conn:
            await conn.execute("delete from pm.alert_rules where id = %s", (rule_id,))

    async def mark_fired(self, rule_id: int, day: date) -> None:
        async with self._db.connection() as conn:
            await conn.execute(
                "update pm.alert_rules set last_fired_on = %s where id = %s", (day, rule_id)
            )


class AlertRepo:
    def __init__(self, db: Database):
        self._db = db

    async def record(self, kind: str, severity: str, dedupe_key: str, title: str, body: str,
                     channels: dict) -> bool:
        """True if newly recorded, False if this dedupe_key already exists."""
        async with self._db.connection() as conn:
            cur = await conn.execute(
                "insert into pm.alerts (kind, severity, dedupe_key, title, body, channels) "
                "values (%s,%s,%s,%s,%s,%s) on conflict (dedupe_key) do nothing returning id",
                (kind, severity, dedupe_key, title, body, Jsonb(channels)),
            )
            return await cur.fetchone() is not None

    async def update_channels(self, dedupe_key: str, channels: dict) -> None:
        async with self._db.connection() as conn:
            await conn.execute(
                "update pm.alerts set channels = %s where dedupe_key = %s",
                (Jsonb(channels), dedupe_key),
            )

    async def recent(self, limit: int = 50) -> list[dict]:
        async with self._db.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(
                    "select id, kind, severity, dedupe_key, title, body, channels, created_at, "
                    "read_at from pm.alerts order by created_at desc, id desc limit %s",
                    (limit,),
                )
                return await cur.fetchall()

    async def unread_count(self) -> int:
        async with self._db.connection() as conn:
            cur = await conn.execute("select count(*) from pm.alerts where read_at is null")
            return (await cur.fetchone())[0]

    async def mark_all_read(self) -> int:
        async with self._db.connection() as conn:
            cur = await conn.execute(
                "update pm.alerts set read_at = now() where read_at is null returning id")
            return len(await cur.fetchall())


_REPORT_COLS = ("id, agent, title, summary, url, symbols, importance, published_at, created_at, "
                "dedupe_key, briefing_id")


class ReportRepo:
    """Worker agents' findings. A report is filed once (dedupe_key) and seen by one briefing."""

    def __init__(self, db: Database):
        self._db = db

    async def add(self, agent: str, title: str, summary: str, dedupe_key: str, *,
                  url: str | None = None, symbols: list[str] | None = None, importance: int = 3,
                  published_at: datetime | None = None) -> int | None:
        """New report id, or None when this dedupe_key was already filed."""
        async with self._db.connection() as conn:
            cur = await conn.execute(
                "insert into pm.agent_reports (agent, title, summary, url, symbols, importance, "
                "published_at, dedupe_key) values (%s,%s,%s,%s,%s,%s,%s,%s) "
                "on conflict (dedupe_key) do nothing returning id",
                (agent, title[:300], summary[:2000], url, list(symbols or []), importance,
                 published_at, dedupe_key[:300]),
            )
            row = await cur.fetchone()
            return row[0] if row else None

    async def _rows(self, sql: str, params: tuple = ()) -> list[dict]:
        async with self._db.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(sql, params)
                return await cur.fetchall()

    async def recent(self, agent: str | None = None, limit: int = 50) -> list[dict]:
        if agent:
            return await self._rows(f"select {_REPORT_COLS} from pm.agent_reports where agent = %s "
                                    "order by created_at desc, id desc limit %s", (agent, limit))
        return await self._rows(f"select {_REPORT_COLS} from pm.agent_reports "
                                "order by created_at desc, id desc limit %s", (limit,))

    async def unseen(self, limit: int = 60) -> list[dict]:
        """Not yet read by a briefing: most important first, then newest."""
        return await self._rows(f"select {_REPORT_COLS} from pm.agent_reports "
                                "where briefing_id is null "
                                "order by importance desc, created_at desc limit %s", (limit,))

    async def mark_seen(self, ids: list[int], briefing_id: int) -> None:
        if not ids:
            return
        async with self._db.connection() as conn:
            await conn.execute("update pm.agent_reports set briefing_id = %s where id = any(%s)",
                               (briefing_id, list(ids)))

    async def stats(self) -> dict[str, dict]:
        rows = await self._rows(
            "select agent, count(*) as total, max(created_at) as last_at, "
            "count(*) filter (where briefing_id is null) as unseen, "
            "count(*) filter (where created_at > now() - interval '24 hours') as last_24h "
            "from pm.agent_reports group by agent")
        return {r["agent"]: r for r in rows}


_KNOW_COLS = "id, kind, symbol, title, content, sources, active, created_at, updated_at"


class KnowledgeRepo:
    """What the CEO has learned. One row per (kind, symbol, title); re-learning updates it."""

    def __init__(self, db: Database):
        self._db = db

    async def _rows(self, sql: str, params: tuple = ()) -> list[dict]:
        async with self._db.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(sql, params)
                return await cur.fetchall()

    async def list(self, active_only: bool = False, limit: int = 500) -> list[dict]:
        where = "where active" if active_only else ""
        return await self._rows(f"select {_KNOW_COLS} from pm.knowledge {where} "
                                "order by updated_at desc, id desc limit %s", (limit,))

    async def upsert(self, kind: str, symbol: str | None, title: str, content: str,
                     sources: list[int]) -> int:
        async with self._db.connection() as conn:
            cur = await conn.execute(
                "insert into pm.knowledge (kind, symbol, title, content, sources) "
                "values (%s,%s,%s,%s,%s) "
                "on conflict (kind, coalesce(symbol, ''), lower(title)) do update set "
                "content = excluded.content, updated_at = now(), "
                "sources = (select array(select distinct unnest(pm.knowledge.sources || excluded.sources))) "
                "returning id",
                (kind, symbol, title[:200], content[:2000], list(sources)),
            )
            return (await cur.fetchone())[0]

    async def update(self, kid: int, *, active: bool | None = None,
                     content: str | None = None) -> bool:
        sets, params = [], []
        if active is not None:
            sets.append("active = %s"); params.append(active)
        if content is not None:
            sets.append("content = %s"); params.append(content[:2000])
        if not sets:
            return True
        async with self._db.connection() as conn:
            cur = await conn.execute(
                f"update pm.knowledge set {', '.join(sets)}, updated_at = now() where id = %s "
                "returning id", (*params, kid))
            return await cur.fetchone() is not None

    async def delete(self, kid: int) -> bool:
        async with self._db.connection() as conn:
            cur = await conn.execute("delete from pm.knowledge where id = %s returning id", (kid,))
            return await cur.fetchone() is not None


_BRIEF_COLS = "id, created_at, trigger, headline, summary, recommendations, risks, report_ids, model"


class BriefingRepo:
    def __init__(self, db: Database):
        self._db = db

    async def add(self, trigger: str, headline: str, summary: str, recommendations: list,
                  risks: list, report_ids: list[int], model: str | None) -> int:
        async with self._db.connection() as conn:
            cur = await conn.execute(
                "insert into pm.briefings (trigger, headline, summary, recommendations, risks, "
                "report_ids, model) values (%s,%s,%s,%s,%s,%s,%s) returning id",
                (trigger, headline[:300], summary[:6000], Jsonb(recommendations), Jsonb(risks),
                 list(report_ids), model),
            )
            return (await cur.fetchone())[0]

    async def recent(self, limit: int = 10) -> list[dict]:
        async with self._db.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(f"select {_BRIEF_COLS} from pm.briefings "
                                  "order by created_at desc, id desc limit %s", (limit,))
                return await cur.fetchall()


class PushSubRepo:
    def __init__(self, db: Database):
        self._db = db

    async def upsert(self, endpoint: str, keys: dict) -> None:
        async with self._db.connection() as conn:
            await conn.execute(
                "insert into pm.push_subscriptions (endpoint, keys) values (%s, %s) "
                "on conflict (endpoint) do update set keys = excluded.keys",
                (endpoint, Jsonb(keys)),
            )

    async def delete(self, endpoint: str) -> None:
        async with self._db.connection() as conn:
            await conn.execute("delete from pm.push_subscriptions where endpoint = %s", (endpoint,))

    async def all(self) -> list[dict]:
        async with self._db.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(
                    "select endpoint, keys from pm.push_subscriptions order by created_at, endpoint"
                )
                return await cur.fetchall()
