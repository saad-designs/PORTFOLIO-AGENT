from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from pm.ledger.models import LedgerEntry
from pm.prices.models import Quote, TvQuote, VerifiedQuote
from pm.store.db import Database, DatabaseUnavailable
from pm.store.repos import (
    AlertRepo,
    AlertRuleRepo,
    ChatRepo,
    JobRunRepo,
    LedgerRepo,
    PushSubRepo,
    QuoteRepo,
    SettingsRepo,
)

D = Decimal


def buy(sym="OGDC", qty="10", price="100.5", d=date(2026, 1, 5)):
    return LedgerEntry(None, "BUY", d, symbol=sym, quantity=D(qty), price=D(price), fees=D("1.25"))


async def test_migrate_is_idempotent(db):
    await db.migrate()
    await db.migrate()
    async with db.connection() as conn:
        cur = await conn.execute("select count(*) from pm.schema_migrations")
        from pm.store.db import MIGRATIONS_DIR
        assert (await cur.fetchone())[0] == len(list(MIGRATIONS_DIR.glob("*.sql")))
    assert await db.ping() is True


async def test_open_failure_raises_database_unavailable():
    database = Database("postgresql://nobody:x@127.0.0.1:1/none?connect_timeout=2")
    with pytest.raises(DatabaseUnavailable):
        await database.open()


async def test_checkout_on_closed_pool_fails_fast(db):
    import time

    await db.close()
    t = time.monotonic()
    with pytest.raises(DatabaseUnavailable):
        async with db.connection():
            pass
    assert time.monotonic() - t < 5


async def test_checkout_on_unreachable_db_times_out_quickly():
    import time

    database = Database("postgresql://nobody:x@127.0.0.1:1/none?connect_timeout=1",
                        checkout_timeout=1)
    await database._pool.open(wait=False)
    try:
        t = time.monotonic()
        with pytest.raises(DatabaseUnavailable):
            async with database.connection():
                pass
        assert time.monotonic() - t < 5
    finally:
        await database._pool.close(timeout=1)


async def test_connections_use_utc(db):
    async with db.connection() as conn:
        cur = await conn.execute("show timezone")
        assert (await cur.fetchone())[0] in ("UTC", "GMT")  # GMT only on pgserver (no tzdata)


def test_test_db_guard():
    from pm.tests.dbguard import is_safe_test_url

    assert is_safe_test_url("postgresql://postgres:postgres@localhost:5432/postgres")
    assert is_safe_test_url("postgresql://u:p@127.0.0.1:5432/postgres")
    assert is_safe_test_url("postgresql://u:p@db.example.com:5432/pm_test")
    assert not is_safe_test_url("postgresql://u:p@aws-0.pooler.supabase.com:5432/postgres")
    assert not is_safe_test_url("postgresql://u:p@db.localhost.evil.com:5432/postgres")


async def test_ledger_roundtrip_and_void(db):
    repo = LedgerRepo(db)
    e = await repo.add(buy())
    assert e.id is not None and e.voided is False
    entries = await repo.list_entries()
    assert entries == [e]
    assert entries[0].quantity == D("10") and entries[0].fees == D("1.25")
    await repo.void(e.id, "typo")
    assert (await repo.list_entries())[0].voided is True
    with pytest.raises(ValueError):
        await repo.void(e.id, "again")
    with pytest.raises(ValueError):
        await repo.void(99999, "missing")


async def test_list_entries_ordered_by_date_then_id(db):
    repo = LedgerRepo(db)
    a = await repo.add(buy(d=date(2026, 2, 1)))
    b = await repo.add(buy(d=date(2026, 1, 1)))
    c = await repo.add(buy(d=date(2026, 1, 1)))
    assert [x.id for x in await repo.list_entries()] == [b.id, c.id, a.id]


async def test_add_many_is_atomic(db):
    repo = LedgerRepo(db)
    bad = LedgerEntry(None, "NOPE", date(2026, 1, 6), symbol="X")  # type: ignore[arg-type]
    with pytest.raises(Exception):
        await repo.add_many([buy(), bad])
    assert await repo.list_entries() == []
    out = await repo.add_many([buy(), buy("SYS")])
    assert len(out) == 2 and all(x.id for x in out)


async def test_job_run_lifecycle(db):
    repo = JobRunRepo(db)
    rid = await repo.start("prices", "schedule")
    run = await repo.get(rid)
    assert run["status"] == "running" and run["finished_at"] is None
    await repo.finish(rid, "ok", "3 quotes", 3, None, "log text")
    run = await repo.get(rid)
    assert run["status"] == "ok" and run["items"] == 3 and run["log"] == "log text"
    assert run["finished_at"] is not None and run["summary"] == "3 quotes"
    assert set(run) == {"id", "job", "trigger", "status", "started_at", "finished_at",
                        "summary", "items", "error", "log"}
    assert [r["id"] for r in await repo.recent("prices")] == [rid]
    assert await repo.get(99999) is None


async def test_latest_per_job(db):
    repo = JobRunRepo(db)
    a1 = await repo.start("prices", "schedule")
    a2 = await repo.start("prices", "manual")
    b1 = await repo.start("backup", "schedule")
    latest = await repo.latest_per_job()
    assert set(latest) == {"prices", "backup"}
    assert latest["prices"]["id"] == a2 and latest["backup"]["id"] == b1
    assert a1 != a2


async def test_mark_interrupted(db):
    repo = JobRunRepo(db)
    r1 = await repo.start("prices", "schedule")
    r2 = await repo.start("backup", "schedule")
    await repo.finish(r2, "ok", "", 0, None, "")
    await repo.mark_interrupted()
    a, b = await repo.get(r1), await repo.get(r2)
    assert a["status"] == "failed" and a["error"] == "interrupted by restart"
    assert b["status"] == "ok"


async def test_alert_dedupe_key(db):
    repo = AlertRepo(db)
    assert await repo.record("price", "warn", "k1", "T", "B", {}) is True
    assert await repo.record("price", "warn", "k1", "T2", "B2", {}) is False
    await repo.update_channels("k1", {"push": "sent"})
    rows = await repo.recent()
    assert len(rows) == 1 and rows[0]["channels"] == {"push": "sent"}


def _vq(status="live"):
    t = datetime(2026, 3, 2, 10, 0, tzinfo=timezone.utc)
    q = Quote("OGDC", D("123.45"), D("1.2"), D("0.98"), D("122.25"), D("122"), D("124"),
              D("121.5"), 1000, D("110"), D("134"), t, "psx", t)
    tv = TvQuote("OGDC", D("123.4"), D("0.9"), 900, t, 900,
                 change_abs=D("-1.1"), open=D("124"), high=D("125"), low=D("122.5"),
                 name="Oil & Gas Development Company", sector="Energy Minerals")
    return VerifiedQuote("OGDC", status, "ok", q, tv)


async def test_quotes_roundtrip(db):
    repo = QuoteRepo(db)
    vq = _vq()
    await repo.upsert(vq)
    assert (await repo.latest()) == {"OGDC": vq}
    vq2 = VerifiedQuote("OGDC", "unavailable", "psx down", None, None)
    await repo.upsert(vq2)
    assert (await repo.latest()) == {"OGDC": vq2}
    await repo.upsert(VerifiedQuote("SYS", "live", "ok", _vq().quote, None))
    assert (await repo.latest())["SYS"].tv is None


async def test_networth_history_upsert_and_list(db):
    from datetime import date

    from pm.store.repos import NetWorthRepo
    repo = NetWorthRepo(db)
    await repo.upsert(date(2026, 12, 10), D("54605.47"), D("49712.30"), D("4893.17"), D("50919.68"))
    await repo.upsert(date(2026, 12, 9), D("54000"), D("49100"), D("4900"), D("50919.68"))
    await repo.upsert(date(2026, 12, 10), D("54700"), D("49806.83"), D("4893.17"), D("50919.68"))
    rows = await repo.list()
    assert [r["session_date"] for r in rows] == [date(2026, 12, 9), date(2026, 12, 10)]
    assert rows[-1]["net_worth"] == D("54700")


async def test_agency_reports_dedupe_unseen_and_stats(db):
    from pm.store.repos import ReportRepo
    repo = ReportRepo(db)
    a = await repo.add("news", "SYS wins contract", "big deal", "news:1", url="https://x/1",
                       symbols=["SYS"], importance=4)
    assert a is not None
    assert await repo.add("news", "SYS wins contract", "again", "news:1") is None  # filed once
    b = await repo.add("manual", "My note", "", "manual:1", importance=2)
    unseen = await repo.unseen()
    assert [r["id"] for r in unseen] == [a, b]  # most important first
    assert unseen[0]["symbols"] == ["SYS"]
    await repo.mark_seen([a], 7)
    assert [r["id"] for r in await repo.unseen()] == [b]
    stats = await repo.stats()
    assert stats["news"]["total"] == 1 and stats["news"]["unseen"] == 0
    assert stats["manual"]["unseen"] == 1
    assert [r["id"] for r in await repo.recent("manual")] == [b]


async def test_knowledge_upsert_merges_sources_and_can_be_switched_off(db):
    from pm.store.repos import KnowledgeRepo
    repo = KnowledgeRepo(db)
    k = await repo.upsert("tactic", "SYS", "Margin first", "Watch margins.", [1])
    assert await repo.upsert("tactic", "SYS", "margin FIRST", "Watch margins closely.", [2, 1]) == k
    [row] = await repo.list()
    assert row["content"] == "Watch margins closely." and sorted(row["sources"]) == [1, 2]
    assert await repo.update(k, active=False)
    assert await repo.list(active_only=True) == []
    assert await repo.update(999, active=True) is False
    assert await repo.delete(k) and await repo.list() == []


async def test_briefings_and_inbox_read_state(db):
    from pm.store.repos import AlertRepo, BriefingRepo
    br = BriefingRepo(db)
    bid = await br.add("manual", "Quiet day", "Nothing new.",
                       [{"symbol": "SYS", "action": "hold"}], ["rupee"], [1, 2], "m")
    [row] = await br.recent()
    assert row["id"] == bid and row["recommendations"][0]["action"] == "hold"
    assert row["report_ids"] == [1, 2] and row["risks"] == ["rupee"]
    alerts = AlertRepo(db)
    await alerts.record("briefing", "normal", "b:1", "t", "b", {})
    await alerts.record("test", "normal", "t:1", "t", "b", {})
    assert await alerts.unread_count() == 2
    assert await alerts.mark_all_read() == 2
    assert await alerts.unread_count() == 0
    assert all(a["read_at"] is not None for a in await alerts.recent())


def test_tv_json_without_new_fields_still_loads():
    from pm.store.repos import _tv_from_json
    tv = _tv_from_json({"symbol": "A", "price": "1", "change_pct": None, "volume": None,
                        "provider_time": "2026-03-02T10:00:00+00:00", "delay_seconds": 900})
    assert tv.change_abs is None and tv.low is None


async def test_save_close_upserts(db):
    repo = QuoteRepo(db)
    await repo.save_close("OGDC", date(2026, 3, 2), D("100"))
    await repo.save_close("OGDC", date(2026, 3, 2), D("101"))
    async with db.connection() as conn:
        cur = await conn.execute("select close from pm.price_closes")
        assert [r[0] for r in await cur.fetchall()] == [D("101")]


async def test_settings_chat_rules_push(db):
    s = SettingsRepo(db)
    assert await s.get("x", "dflt") == "dflt"
    await s.set("x", {"a": 1})
    await s.set("x", {"a": 2})
    assert await s.get("x", None) == {"a": 2}

    c = ChatRepo(db)
    await c.add("user", "hi")
    await c.add("assistant", "yo", model="m")
    msgs = await c.recent()
    assert [m["role"] for m in msgs] == ["user", "assistant"] and msgs[1]["model"] == "m"

    r = AlertRuleRepo(db)
    rid = await r.create("OGDC", "price_above", D("150"))
    rule = await r.get(rid)
    assert rule["threshold"] == D("150") and rule["active"] is True
    await r.update(rid, threshold=D("160"), active=False)
    assert (await r.get(rid))["threshold"] == D("160")
    await r.mark_fired(rid, date(2026, 3, 2))
    assert (await r.get(rid))["last_fired_on"] == date(2026, 3, 2)
    assert len(await r.list()) == 1
    await r.delete(rid)
    assert await r.list() == []

    p = PushSubRepo(db)
    await p.upsert("https://e/1", {"p256dh": "a"})
    await p.upsert("https://e/1", {"p256dh": "b"})
    assert await p.all() == [{"endpoint": "https://e/1", "keys": {"p256dh": "b"}}]
    await p.delete("https://e/1")
    assert await p.all() == []
