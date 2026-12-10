"""HTTP API tests: FastAPI TestClient over AppDeps fakes (no network, no background loops)."""
from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager
from datetime import date, datetime
from decimal import Decimal

import bcrypt
import psycopg
import pytest
from fastapi.testclient import TestClient

from pm.alerts.rules import AlertEvent
from pm.auth import SESSION_COOKIE, SESSION_MAX_AGE_S, LoginLimiter, issue_session
from pm.clock import PKT
from pm.config import Settings
from pm.jobs.runner import JobResult, JobRunner, JobSpec
from pm.ledger.models import LedgerEntry
from pm.llm.router import LLMUnavailable
from pm.prices.models import Quote, VerifiedQuote
from pm.store.db import DatabaseUnavailable

D = Decimal
SECRET = "s" * 32
PASSWORD = "correct horse"
PW_HASH = bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt(4)).decode()
NOW = datetime(2026, 12, 8, 11, 0, tzinfo=PKT)  # Tuesday, market open


# --------------------------------------------------------------------------- fakes

class FakeDb:
    def __init__(self, up: bool = True, error: str | None = None):
        self.up = up
        self.error = error

    async def ping(self) -> bool:
        return self.up

    async def close(self) -> None:
        pass

    @asynccontextmanager
    async def connection(self):
        raise DatabaseUnavailable(self.error or "down")
        yield  # pragma: no cover


class FakeLedger:
    def __init__(self, entries=None, down: str | None = None):
        self.entries: list[LedgerEntry] = list(entries or [])
        self.down = down
        self.voided: list[tuple[int, str]] = []

    def _check(self):
        if self.down:
            raise DatabaseUnavailable(self.down)

    async def list_entries(self):
        self._check()
        return list(self.entries)

    def _next_id(self):
        return max((e.id for e in self.entries), default=0) + 1

    async def add(self, e):
        self._check()
        from dataclasses import replace
        saved = replace(e, id=self._next_id())
        self.entries.append(saved)
        return saved

    async def add_many(self, es):
        return [await self.add(e) for e in es]

    async def void(self, entry_id, reason):
        self._check()
        from dataclasses import replace
        for i, e in enumerate(self.entries):
            if e.id == entry_id:
                if e.voided:
                    raise ValueError(f"ledger entry {entry_id} is already voided")
                self.entries[i] = replace(e, voided=True)
                self.voided.append((entry_id, reason))
                return
        raise ValueError(f"ledger entry {entry_id} does not exist")


class FakeRuns:
    def __init__(self):
        self.rows: dict[int, dict] = {}

    async def start(self, job, trigger):
        rid = len(self.rows) + 1
        self.rows[rid] = dict(id=rid, job=job, trigger=trigger, status="running",
                              started_at=datetime.now(PKT), finished_at=None, summary=None,
                              items=None, error=None, log=None)
        return rid

    async def finish(self, run_id, status, summary, items, error, log):
        self.rows[run_id].update(status=status, summary=summary, items=items, error=error,
                                 log=log, finished_at=datetime.now(PKT))

    async def get(self, run_id):
        return self.rows.get(run_id)

    async def recent(self, job=None, limit=20):
        rows = [r for r in self.rows.values() if job is None or r["job"] == job]
        return sorted(rows, key=lambda r: r["id"], reverse=True)[:limit]

    async def latest_per_job(self):
        out = {}
        for r in sorted(self.rows.values(), key=lambda r: r["id"]):
            out[r["job"]] = r
        return out

    async def mark_interrupted(self):
        pass


class FakeSettingsRepo:
    def __init__(self):
        self.values: dict = {}

    async def get(self, key, default=None):
        return self.values.get(key, default)

    async def set(self, key, value):
        self.values[key] = value


class FakeChats:
    def __init__(self):
        self.rows: list[dict] = []

    async def add(self, role, content, model=None):
        self.rows.append({"id": len(self.rows) + 1, "role": role, "content": content,
                          "model": model, "created_at": NOW})

    async def recent(self, limit=20):
        return self.rows[-limit:]


class FakeRules:
    def __init__(self):
        self.rows: dict[int, dict] = {}
        self.fired: list[tuple[int, date]] = []

    async def create(self, symbol, kind, threshold, active=True):
        rid = len(self.rows) + 1
        self.rows[rid] = dict(id=rid, symbol=symbol, kind=kind, threshold=threshold,
                              active=active, last_fired_on=None)
        return rid

    async def get(self, rule_id):
        return self.rows.get(rule_id)

    async def list(self, active_only=False):
        return [r for r in self.rows.values() if r["active"] or not active_only]

    async def delete(self, rule_id):
        self.rows.pop(rule_id, None)

    async def mark_fired(self, rule_id, day):
        self.fired.append((rule_id, day))
        self.rows[rule_id]["last_fired_on"] = day


class FakeAlerts:
    def __init__(self):
        self.read_at = None

    async def recent(self, limit=50):
        return [{"id": 1, "kind": "price", "severity": "normal", "dedupe_key": "k",
                 "title": "t", "body": "b", "channels": {}, "created_at": NOW,
                 "read_at": self.read_at}]

    async def unread_count(self):
        return 0 if self.read_at else 1

    async def mark_all_read(self):
        n = 0 if self.read_at else 1
        self.read_at = NOW
        return n


class FakePush:
    def __init__(self):
        self.subs: dict[str, dict] = {}

    async def upsert(self, endpoint, keys):
        self.subs[endpoint] = keys

    async def delete(self, endpoint):
        self.subs.pop(endpoint, None)

    async def all(self):
        return [{"endpoint": e, "keys": k} for e, k in self.subs.items()]


class FakeEngine:
    def __init__(self, latest=None, state="ok"):
        self.latest = dict(latest or {})
        self.state = state
        self.cycles = 0

    def health(self):
        return {"state": self.state, "last_cycle_at": None, "counts": {}, "source_down": False}

    async def cycle(self):
        self.cycles += 1
        return self.latest


class FakeRouter:
    def usage(self):
        return {"models": {}, "cooldowns": {}, "blacklisted": [], "disabled_providers": {}}


class FakeBrain:
    def __init__(self, fail=False):
        self.fail = fail
        self.calls: list[tuple[str, str]] = []

    async def answer(self, question, context):
        self.calls.append((question, context))
        if self.fail:
            raise LLMUnavailable("no LLM provider could answer")
        return {"reply": "ok", "model": "m", "provider": "p", "context_as_of": None}


class FakeAlertService:
    def __init__(self):
        self.notified: list[AlertEvent] = []
        self.failed: list[tuple[str, str]] = []

    async def notify(self, event):
        self.notified.append(event)
        return {}

    async def job_failed(self, job, error):
        self.failed.append((job, error))


def quote(symbol, price, status="live", ldcp=None):
    q = Quote(symbol=symbol, price=D(price), change=None, change_pct=None,
              ldcp=None if ldcp is None else D(ldcp), open=None, high=None, low=None,
              volume=None, circuit_low=None, circuit_high=None, as_of=NOW, source="psx",
              received_at=NOW)
    return VerifiedQuote(symbol, status, "", q, None)


def entry(id, type_, day=date(2026, 12, 1), **kw):
    return LedgerEntry(id, type_, day, **kw)


def make_settings(**kw) -> Settings:
    base = dict(password_hash=PW_HASH, session_secret=SECRET, git_sha="abc123",
                database_url="")
    base.update(kw)
    return Settings(**base)


def make_deps(**over):
    from pm.api.common import AppDeps, Repos

    runs = over.pop("runs", FakeRuns())
    repos = Repos(
        ledger=over.pop("ledger", FakeLedger()),
        quotes=None,
        runs=runs,
        settings=over.pop("settings_repo", FakeSettingsRepo()),
        chats=FakeChats(),
        alert_rules=over.pop("rules", FakeRules()),
        alerts=FakeAlerts(),
        push_subs=FakePush(),
        history=over.pop("history", None),
        reports=over.pop("reports", None),
        knowledge=over.pop("knowledge", None),
        briefings=over.pop("briefings", None),
    )
    runner = over.pop("runner", None)
    if runner is None:
        runner = JobRunner(runs, lambda j, e: asyncio.sleep(0))
    deps = AppDeps(
        db=over.pop("db", FakeDb()),
        repos=repos,
        engine=over.pop("engine", FakeEngine()),
        runner=runner,
        alert_service=FakeAlertService(),
        router=FakeRouter(),
        brain=over.pop("brain", FakeBrain()),
        http=None,
        clock=lambda: NOW,
        limiter=over.pop("limiter", LoginLimiter()),
        scheduler=None,
    )
    assert not over, over
    return deps


def client_for(deps=None, settings=None, login=True, **kw):
    from pm.api.app import create_app

    app = create_app(settings or make_settings(), deps or make_deps())
    c = TestClient(app, **kw)
    if login:
        c.cookies.set(SESSION_COOKIE, issue_session(SECRET))
    return c


# --------------------------------------------------------------------------- brief tests

PROTECTED = [
    ("get", "/api/portfolio"), ("get", "/api/ledger"), ("post", "/api/ledger"),
    ("post", "/api/ledger/1/void"), ("get", "/api/ledger/opening-draft"),
    ("post", "/api/ledger/opening"), ("post", "/api/reconcile"), ("get", "/api/jobs"),
    ("post", "/api/jobs/prices/run"), ("get", "/api/runs/1"), ("get", "/api/jobs/prices/runs"),
    ("post", "/api/chat"), ("get", "/api/chat"), ("get", "/api/settings/watchlist"),
    ("put", "/api/settings/watchlist"), ("get", "/api/alert-rules"),
    ("post", "/api/alert-rules"), ("delete", "/api/alert-rules/1"), ("get", "/api/alerts"),
    ("post", "/api/alerts/test"),
    ("get", "/api/push/vapid-key"), ("post", "/api/push/subscribe"),
    ("post", "/api/push/unsubscribe"), ("get", "/api/history/networth"),
    ("post", "/api/alerts/read"), ("get", "/api/agency"), ("get", "/api/briefings"),
    ("get", "/api/reports"), ("post", "/api/reports"), ("get", "/api/knowledge"),
    ("patch", "/api/knowledge/1"), ("delete", "/api/knowledge/1"),
]


class FakeReportRepo:
    def __init__(self):
        self.rows = []

    async def add(self, agent, title, summary, key, *, url=None, symbols=None, importance=3,
                  published_at=None):
        self.rows.append(dict(id=len(self.rows) + 1, agent=agent, title=title, summary=summary,
                              url=url, symbols=symbols or [], importance=importance,
                              dedupe_key=key, briefing_id=None, created_at=NOW,
                              published_at=None))
        return len(self.rows)

    async def recent(self, agent=None, limit=50):
        return [r for r in self.rows if agent in (None, r["agent"])][:limit]

    async def stats(self):
        out = {}
        for r in self.rows:
            s = out.setdefault(r["agent"], {"agent": r["agent"], "total": 0, "unseen": 0,
                                            "last_24h": 0, "last_at": NOW})
            s["total"] += 1; s["last_24h"] += 1; s["unseen"] += r["briefing_id"] is None
        return out


class FakeKnowledgeRepo:
    def __init__(self):
        self.rows = {1: dict(id=1, kind="rule", symbol=None, title="Cut losers",
                             content="Sell below -20%.", sources=[], active=True)}

    async def list(self, active_only=False, limit=500):
        return [r for r in self.rows.values() if r["active"] or not active_only]

    async def update(self, kid, active=None, content=None):
        if kid not in self.rows:
            return False
        if active is not None:
            self.rows[kid]["active"] = active
        if content is not None:
            self.rows[kid]["content"] = content
        return True

    async def delete(self, kid):
        return self.rows.pop(kid, None) is not None


class FakeBriefingRepo:
    async def recent(self, limit=10):
        return [dict(id=3, created_at=NOW, trigger="scheduled", headline="Quiet day",
                     summary="Nothing new.", recommendations=[], risks=[], report_ids=[],
                     model="m")][:limit]


def agency_client():
    deps = make_deps(reports=FakeReportRepo(), knowledge=FakeKnowledgeRepo(),
                     briefings=FakeBriefingRepo())
    return client_for(deps), deps


def test_agency_overview_lists_agents_ceo_and_counts():
    c, deps = agency_client()
    r = c.post("/api/reports", json={"title": "Heard SYS is bidding", "symbols": ["sys"],
                                     "importance": 4, "url": "https://example.com/a"})
    assert r.status_code == 201
    body = c.get("/api/agency").json()
    agents = {a["id"]: a for a in body["agents"]}
    assert agents["manual"]["live"] is True and agents["manual"]["reports_total"] == 1
    assert agents["news"]["live"] is False and agents["news"]["stage"] == 2
    assert body["ceo"]["briefing"]["headline"] == "Quiet day"
    assert body["ceo"]["unseen_reports"] == 1 and body["ceo"]["lessons"] == 1
    [rep] = c.get("/api/reports?agent=manual").json()["reports"]
    assert rep["symbols"] == ["SYS"] and rep["importance"] == 4
    assert c.get("/api/briefings").json()["briefings"][0]["id"] == 3


def test_manual_report_validation():
    c, _ = agency_client()
    assert c.post("/api/reports", json={"title": "x", "symbols": ["BAD SYM"]}).status_code == 422
    assert c.post("/api/reports", json={"title": "x", "url": "javascript:alert(1)"}).status_code == 422
    assert c.post("/api/reports", json={"title": ""}).status_code == 422


def test_knowledge_can_be_switched_off_edited_and_deleted():
    c, deps = agency_client()
    assert c.patch("/api/knowledge/1", json={"active": False}).status_code == 200
    assert deps.repos.knowledge.rows[1]["active"] is False
    assert c.patch("/api/knowledge/1", json={"content": "Sell below -25%."}).status_code == 200
    assert c.get("/api/knowledge").json()["knowledge"][0]["content"] == "Sell below -25%."
    assert c.patch("/api/knowledge/9", json={"active": True}).status_code == 404
    assert c.delete("/api/knowledge/1").status_code == 200
    assert c.delete("/api/knowledge/1").status_code == 404


def test_agency_without_storage_is_503_not_crash():
    c = client_for()
    assert c.get("/api/agency").status_code == 503


def test_inbox_unread_and_mark_read():
    c = client_for()
    body = c.get("/api/alerts").json()
    assert body["unread"] == 1 and body["alerts"][0]["title"] == "t"
    assert c.post("/api/alerts/read").json()["marked"] == 1
    assert c.get("/api/alerts").json()["unread"] == 0


def test_networth_history_endpoint():
    from datetime import date

    class FakeHistory:
        async def list(self):
            return [{"session_date": date(2026, 12, 10), "net_worth": D("54605.47"),
                     "market_value": D("49712.30"), "cash": D("4893.17"),
                     "invested": D("50919.68")}]

    with client_for(make_deps()) as c:
        assert c.get("/api/history/networth").json() == {"points": []}
    with client_for(make_deps(history=FakeHistory())) as c:
        pts = c.get("/api/history/networth").json()["points"]
        assert pts == [{"date": "2026-12-10", "net_worth": "54605.47", "market_value": "49712.30",
                        "cash": "4893.17", "invested": "50919.68"}]


def test_protected_routes_401_without_session():
    with client_for(login=False) as c:
        for method, path in PROTECTED:
            r = getattr(c, method)(path)
            assert r.status_code == 401, (method, path, r.status_code)
            assert r.json() == {"detail": "login_required"}
        c.cookies.set(SESSION_COOKIE, "tampered.token.value")
        assert c.get("/api/portfolio").status_code == 401


def test_login_sets_cookie_and_rate_limits():
    with client_for(login=False) as c:
        r = c.post("/api/login", json={"password": PASSWORD})
        assert r.status_code == 200
        cookie = r.headers["set-cookie"]
        assert cookie.startswith(f"{SESSION_COOKIE}=")
        low = cookie.lower()
        assert f"max-age={SESSION_MAX_AGE_S}" in low
        assert "httponly" in low
        assert "samesite=strict" in low
        assert "path=/" in low
        assert "secure" not in low  # plain http in the test client
        assert c.get("/api/portfolio").status_code == 200

        c.cookies.clear()
        for _ in range(5):
            r = c.post("/api/login", json={"password": "wrong"})
            assert r.status_code == 401
            assert r.json() == {"detail": "wrong_password"}
        r = c.post("/api/login", json={"password": PASSWORD})
        assert r.status_code == 429
        assert r.json() == {"detail": "too_many_attempts"}
        assert "set-cookie" not in r.headers


def test_portfolio_unavailable_when_db_down():
    deps = make_deps(ledger=FakeLedger(down="no database connection available: timeout"),
                     db=FakeDb(up=False))
    with client_for(deps) as c:
        r = c.get("/api/portfolio")
        assert r.status_code == 200
        body = r.json()
        assert body["data_status"] == "unavailable"
        assert "no database connection available" in body["data_error"]
        assert body["holdings"] == []
        assert body["totals"] is None
        assert body["session_state"] == "open"


def test_ledger_preview_shows_result_without_saving():
    ledger = FakeLedger([entry(1, "BUY", symbol="LUCK", quantity=D(10), price=D(500))])
    with client_for(make_deps(ledger=ledger)) as c:
        r = c.post("/api/ledger/preview", json={"entry_type": "BUY", "trade_date": "2026-12-02",
                                                "symbol": "luck", "quantity": "10",
                                                "price": "600"})
        assert r.status_code == 200, r.text
        b = r.json()
        assert b["symbol"] == "LUCK"
        assert D(b["before"]["shares"]) == 10 and D(b["after"]["shares"]) == 20
        assert D(b["after"]["avg_cost"]) == 550
        assert D(b["cash_after"]) == D(b["cash_before"]) - 6000
        r = c.post("/api/ledger/preview", json={"entry_type": "SELL", "trade_date": "2026-12-02",
                                                "symbol": "LUCK", "quantity": "11",
                                                "price": "510"})
        assert r.status_code == 422
        assert len(ledger.entries) == 1


def test_ledger_rejects_oversell_with_message():
    ledger = FakeLedger([entry(1, "BUY", symbol="LUCK", quantity=D(10), price=D(500))])
    with client_for(make_deps(ledger=ledger)) as c:
        r = c.post("/api/ledger", json={"entry_type": "SELL", "trade_date": "2026-12-02",
                                        "symbol": "luck", "quantity": "11", "price": "510"})
        assert r.status_code == 422
        assert r.json() == {"detail": "cannot sell 11 LUCK: only 10 held"}
        assert len(ledger.entries) == 1

        r = c.post("/api/ledger", json={"entry_type": "SELL", "trade_date": "2026-12-02",
                                        "symbol": "luck", "quantity": "4", "price": "510"})
        assert r.status_code == 201, r.text
        assert r.json()["symbol"] == "LUCK"
        assert len(ledger.entries) == 2


def test_opening_twice_409():
    ledger = FakeLedger()
    body = {"cash": "1500.50", "trade_date": "2026-12-01",
            "holdings": [{"symbol": "luck", "shares": "10", "avg_cost": "500.25"},
                         {"symbol": "MEBL", "shares": "100", "avg_cost": "210"}]}
    with client_for(make_deps(ledger=ledger)) as c:
        r = c.post("/api/ledger/opening", json=body)
        assert r.status_code == 201, r.text
        types = sorted(e.entry_type for e in ledger.entries)
        assert types == ["DEPOSIT", "OPENING_POSITION", "OPENING_POSITION"]
        assert all(e.source == "opening" for e in ledger.entries)
        r = c.post("/api/ledger/opening", json=body)
        assert r.status_code == 409
        assert len(ledger.entries) == 3


def test_job_run_returns_id_then_result():
    runs = FakeRuns()
    runner = JobRunner(runs, lambda j, e: asyncio.sleep(0))

    async def work(ctx):
        await asyncio.sleep(0.05)
        return JobResult("success", "did it", 3)

    runner.register(JobSpec("demo", "Demo", "A demo job", work, None, 5))
    with client_for(make_deps(runs=runs, runner=runner)) as c:
        r = c.post("/api/jobs/demo/run")
        assert r.status_code == 200
        run_id = r.json()["run_id"]
        deadline = time.monotonic() + 5
        while True:
            run = c.get(f"/api/runs/{run_id}").json()
            if run["status"] != "running" or time.monotonic() > deadline:
                break
            time.sleep(0.02)
        assert run["status"] == "success"
        assert run["summary"] == "did it"
        assert run["items"] == 3
        assert c.post("/api/jobs/nope/run").status_code == 404
        assert c.get("/api/runs/999").status_code == 404
        runs_list = c.get("/api/jobs/demo/runs").json()
        assert [x["id"] for x in runs_list["runs"]] == [run_id]
        jobs = c.get("/api/jobs").json()["jobs"]
        demo = next(j for j in jobs if j["name"] == "demo")
        assert demo["title"] == "Demo" and demo["cron"] is None
        assert demo["latest"]["id"] == run_id
        assert demo["next_run_time"] is None


def test_public_health_has_no_details():
    with client_for(login=False) as c:
        r = c.get("/api/health")
        assert r.status_code == 200
        assert r.json() == {"status": "ok"}
        c.cookies.set(SESSION_COOKIE, issue_session(SECRET))
        body = c.get("/api/health").json()
        assert body["status"] == "ok"
        assert {"db", "prices", "jobs", "llm", "version"} <= set(body)
        assert body["version"] == "abc123"


# --------------------------------------------------------------------------- extra tests

def test_login_checks_limiter_before_password(monkeypatch):
    import pm.api.routes_auth as ra

    calls = []
    monkeypatch.setattr(ra, "verify_password", lambda pw, h: calls.append(pw) or True)
    limiter = LoginLimiter()
    for _ in range(5):
        limiter.record_failure("testclient")
    with client_for(make_deps(limiter=limiter), login=False) as c:
        r = c.post("/api/login", json={"password": PASSWORD})
        assert r.status_code == 429
        assert calls == []  # password never checked while blocked


def test_login_success_resets_failures():
    limiter = LoginLimiter()
    with client_for(make_deps(limiter=limiter), login=False) as c:
        for _ in range(4):
            assert c.post("/api/login", json={"password": "nope"}).status_code == 401
        assert c.post("/api/login", json={"password": PASSWORD}).status_code == 200
        assert limiter.allowed("testclient")
        assert c.post("/api/login", json={"password": "nope"}).status_code == 401
        assert c.post("/api/login", json={"password": PASSWORD}).status_code == 200


def test_login_cookie_secure_over_https():
    with client_for(login=False, base_url="https://testserver") as c:
        r = c.post("/api/login", json={"password": PASSWORD})
        assert r.status_code == 200
        assert "secure" in r.headers["set-cookie"].lower()


def test_logout_clears_cookie():
    with client_for() as c:
        r = c.post("/api/logout")
        assert r.status_code == 200
        sc = r.headers["set-cookie"].lower()
        assert sc.startswith(f"{SESSION_COOKIE}=") and ("max-age=0" in sc or "expires=" in sc)


def test_decimal_values_are_exact_strings():
    ledger = FakeLedger([
        entry(1, "DEPOSIT", amount=D("100000.10")),
        entry(2, "BUY", symbol="LUCK", quantity=D(3), price=D("123.4567"), fees=D("0.1")),
    ])
    engine = FakeEngine({"LUCK": quote("LUCK", "130.0001", ldcp="129.9")})
    with client_for(make_deps(ledger=ledger, engine=engine)) as c:
        entries = c.get("/api/ledger").json()["entries"]
        assert entries[1]["price"] == "123.4567"
        assert entries[1]["fees"] == "0.1"
        assert entries[1]["trade_date"] == "2026-12-01"
        p = c.get("/api/portfolio").json()
        assert p["data_status"] == "ok"
        h = p["holdings"][0]
        assert h["shares"] == "3"
        assert h["price"] == "130.0001"
        assert h["market_value"] == "390.0003"
        assert p["totals"]["cash"] == str(D("100000.10") - D(3) * D("123.4567") - D("0.1"))
        assert p["totals"]["net_worth"] == str(
            D("390.0003") + D("100000.10") - D(3) * D("123.4567") - D("0.1"))
        assert h["as_of"] == NOW.isoformat()


def test_portfolio_ledger_error_reports_error_status():
    bad = FakeLedger([entry(1, "SELL", symbol="LUCK", quantity=D(1), price=D(1))])
    with client_for(make_deps(ledger=bad)) as c:
        body = c.get("/api/portfolio").json()
        assert body["data_status"] == "error"
        assert "only 0 held" in body["data_error"]
        assert body["totals"] is None


def test_ledger_void_that_breaks_later_entries_is_rejected():
    ledger = FakeLedger([
        entry(1, "BUY", symbol="LUCK", quantity=D(10), price=D(500)),
        entry(2, "SELL", date(2026, 12, 2), symbol="LUCK", quantity=D(5), price=D(510)),
    ])
    with client_for(make_deps(ledger=ledger)) as c:
        r = c.post("/api/ledger/1/void", json={"reason": "typo"})
        assert r.status_code == 422
        assert "only 0 held" in r.json()["detail"]
        assert ledger.voided == []
        assert c.post("/api/ledger/2/void", json={"reason": "typo"}).status_code == 200
        assert ledger.voided == [(2, "typo")]
        assert c.post("/api/ledger/99/void", json={"reason": "x"}).status_code == 404


def test_ledger_same_day_buy_then_sell_is_accepted():
    ledger = FakeLedger([entry(5, "BUY", symbol="LUCK", quantity=D(10), price=D(500))])
    with client_for(make_deps(ledger=ledger)) as c:
        r = c.post("/api/ledger", json={"entry_type": "SELL", "trade_date": "2026-12-01",
                                        "symbol": "LUCK", "quantity": "10", "price": "1"})
        assert r.status_code == 201, r.text


def test_db_down_on_other_routes_is_503_not_500():
    deps = make_deps(ledger=FakeLedger(down="cannot connect to database: refused"))
    with client_for(deps) as c:
        r = c.get("/api/ledger")
        assert r.status_code == 503
        assert r.json()["data_status"] == "unavailable"


def test_chat_503_when_llm_unavailable():
    brain = FakeBrain(fail=True)
    with client_for(make_deps(brain=brain)) as c:
        r = c.post("/api/chat", json={"question": "How am I doing?"})
        assert r.status_code == 503
        assert r.json() == {"detail": "AI temporarily unavailable"}
        assert brain.calls and "PORTFOLIO CONTEXT" in brain.calls[0][1]


def test_chat_answers_and_history():
    with client_for() as c:
        r = c.post("/api/chat", json={"question": "hi"})
        assert r.status_code == 200
        assert r.json()["reply"] == "ok"
        assert c.get("/api/chat").status_code == 200


def test_watchlist_normalizes_and_validates():
    repo = FakeSettingsRepo()
    with client_for(make_deps(settings_repo=repo)) as c:
        assert c.get("/api/settings/watchlist").json() == {"symbols": []}
        r = c.put("/api/settings/watchlist", json={"symbols": [" luck", "MEBL", "luck"]})
        assert r.status_code == 200
        assert r.json() == {"symbols": ["LUCK", "MEBL"]}
        assert repo.values["watchlist"] == ["LUCK", "MEBL"]
        r = c.put("/api/settings/watchlist", json={"symbols": ["LUCK", "BAD-1"]})
        assert r.status_code == 422
        assert repo.values["watchlist"] == ["LUCK", "MEBL"]


def test_alert_rules_crud_and_push():
    with client_for() as c:
        r = c.post("/api/alert-rules", json={"symbol": "luck", "kind": "above",
                                             "threshold": "550.5"})
        assert r.status_code == 201
        rid = r.json()["id"]
        rules = c.get("/api/alert-rules").json()["rules"]
        assert rules[0]["symbol"] == "LUCK" and rules[0]["threshold"] == "550.5"
        assert c.post("/api/alert-rules", json={"symbol": "LUCK", "kind": "sideways",
                                                "threshold": "1"}).status_code == 422
        assert c.delete(f"/api/alert-rules/{rid}").status_code == 200
        assert c.delete(f"/api/alert-rules/{rid}").status_code == 404
        assert c.get("/api/alerts").json()["alerts"][0]["created_at"] == NOW.isoformat()
        assert c.get("/api/push/vapid-key").json() == {"key": None}
        sub = {"endpoint": "https://push.example/abc", "keys": {"p256dh": "x", "auth": "y"}}
        assert c.post("/api/push/subscribe", json=sub).status_code == 200
        assert c.post("/api/push/unsubscribe",
                      json={"endpoint": sub["endpoint"]}).status_code == 200


def test_reconcile_route():
    ledger = FakeLedger([
        entry(1, "DEPOSIT", amount=D(1000)),
        entry(2, "BUY", symbol="LUCK", quantity=D(1), price=D(500)),
    ])
    with client_for(make_deps(ledger=ledger)) as c:
        r = c.post("/api/reconcile", json={"cash": "500", "holdings": [
            {"symbol": "LUCK", "shares": "1", "avg_cost": "500"}]})
        assert r.status_code == 200
        body = r.json()
        assert body["all_match"] is True
        assert body["cash_diff"] == "0"
        assert body["symbols"][0]["app_avg_cost"] == "500"


def test_health_degraded_and_down():
    runs = FakeRuns()
    asyncio.run(runs.start("backup", "scheduled"))
    asyncio.run(runs.finish(1, "failed", "x", 0, "boom", None))
    with client_for(make_deps(runs=runs), login=False) as c:
        assert c.get("/api/health").json() == {"status": "degraded"}
    deps = make_deps(db=FakeDb(up=False, error="refused"), engine=FakeEngine(state="down"),
                     ledger=FakeLedger(down="refused"))
    with client_for(deps, login=False) as c:
        assert c.get("/api/health").json() == {"status": "down"}


# --------------------------------------------------------------------------- opening draft

class _Cur:
    def __init__(self, rows):
        self.rows = rows

    async def fetchall(self):
        return self.rows

    async def fetchone(self):
        return self.rows[0] if self.rows else None


class DraftConn:
    def __init__(self, log, missing):
        self.log = log
        self.missing = missing

    async def execute(self, sql, params=None):
        self.log.append(sql)
        low = sql.lower()
        for table in self.missing:
            if table in low:
                raise psycopg.errors.UndefinedTable(f'relation "{table}" does not exist')
        if "portfolio_holdings" in low:
            return _Cur([("luck", D("10"), D("500.25")), ("MEBL", D("100"), 210.5)])
        if "capital_ledger" in low:
            return _Cur([(D("1500.50"),)])
        return _Cur([])


class DraftDb(FakeDb):
    def __init__(self, missing=()):
        super().__init__()
        self.log: list[str] = []
        self.missing = missing

    @asynccontextmanager
    async def connection(self):
        yield DraftConn(self.log, self.missing)


def _assert_read_only(log):
    for sql in log:
        first = sql.strip().split()[0].lower()
        assert first in ("select", "set"), sql
        if first == "set":
            assert "read only" in sql.lower()


def test_opening_draft_reads_old_tables_without_writing():
    db = DraftDb()
    with client_for(make_deps(db=db)) as c:
        body = c.get("/api/ledger/opening-draft").json()
    assert body["source"] == "old app (unverified — check against KTrade)"
    assert body["cash"] == "1500.50"
    assert body["holdings"] == [
        {"symbol": "LUCK", "shares": "10", "avg_cost": "500.25"},
        {"symbol": "MEBL", "shares": "100", "avg_cost": "210.5"},
    ]
    assert body["warnings"] == []
    _assert_read_only(db.log)


def test_opening_draft_warns_when_old_table_missing():
    db = DraftDb(missing=("capital_ledger",))
    with client_for(make_deps(db=db)) as c:
        body = c.get("/api/ledger/opening-draft").json()
    assert body["cash"] is None
    assert len(body["holdings"]) == 2
    assert len(body["warnings"]) == 1 and "capital_ledger" in body["warnings"][0]
    _assert_read_only(db.log)


async def test_opening_draft_against_real_db(db):
    from pm.api.routes_ledger import read_opening_draft

    async with db.connection() as conn:
        await conn.execute("drop table if exists public.portfolio_holdings")
        await conn.execute("drop table if exists public.capital_ledger")
        await conn.execute("create table public.portfolio_holdings "
                           "(ticker text, shares numeric, avg_buy_price numeric)")
        await conn.execute("insert into public.portfolio_holdings values "
                           "('LUCK', 10, 500.25), ('OLD', 0, 1)")
    try:
        draft = await read_opening_draft(db)
        assert draft["holdings"] == [{"symbol": "LUCK", "shares": D("10"),
                                      "avg_cost": D("500.25")}]
        assert draft["cash"] is None
        assert any("capital_ledger" in w for w in draft["warnings"])
        async with db.connection() as conn:
            n = (await (await conn.execute(
                "select count(*) from public.portfolio_holdings")).fetchone())[0]
        assert n == 2
    finally:
        async with db.connection() as conn:
            await conn.execute("drop table if exists public.portfolio_holdings")


# --------------------------------------------------------------------------- wiring

async def test_symbols_provider_unions_held_watchlist_and_rules():
    from pm.api.common import Repos
    from pm.api.wiring import make_symbols_provider

    ledger = FakeLedger([
        entry(1, "BUY", symbol="LUCK", quantity=D(10), price=D(500)),
        entry(2, "BUY", symbol="OGDC", quantity=D(1), price=D(100)),
        entry(3, "SELL", symbol="OGDC", quantity=D(1), price=D(100)),
    ])
    settings = FakeSettingsRepo()
    settings.values["watchlist"] = ["MEBL"]
    rules = FakeRules()
    await rules.create("HUBC", "above", D(100))
    await rules.create("ENGRO", "above", D(100), active=False)
    repos = Repos(ledger, None, FakeRuns(), settings, FakeChats(), rules, FakeAlerts(),
                  FakePush())
    assert await make_symbols_provider(repos)() == {"LUCK", "MEBL", "HUBC"}


async def test_alert_check_fires_marks_and_never_raises():
    from pm.api.common import Repos
    from pm.api.wiring import make_alert_check

    rules = FakeRules()
    rid = await rules.create("LUCK", "above", D(500))
    service = FakeAlertService()
    repos = Repos(FakeLedger(), None, FakeRuns(), FakeSettingsRepo(), FakeChats(), rules,
                  FakeAlerts(), FakePush())
    check = make_alert_check(repos, service, lambda: NOW)
    await check({"LUCK": quote("LUCK", "510")})
    assert [e.kind for e in service.notified] == ["price"]
    assert rules.fired == [(rid, NOW.date())]

    class Broken(FakeRules):
        async def list(self, active_only=False):
            raise DatabaseUnavailable("down")

    repos.alert_rules = Broken()
    await check({"LUCK": quote("LUCK", "510")})  # must not raise


async def test_prices_job_summarizes_cycle():
    from pm.api.wiring import prices_job_spec

    engine = FakeEngine({"LUCK": quote("LUCK", "1"), "MEBL": quote("MEBL", "1", "stale"),
                         "OGDC": VerifiedQuote("OGDC", "unavailable", "x", None, None)})
    spec = prices_job_spec(engine)
    assert (spec.name, spec.title, spec.cron, spec.timeout_s) == ("prices", "Live prices", None, 60)
    res = await spec.func(None)
    assert engine.cycles == 1
    assert res.status == "partial" and res.items == 3
    assert "1 live" in res.summary and "1 stale" in res.summary and "1 unavailable" in res.summary


# --------------------------------------------------------------------------- real lifespan

def test_real_app_boots_without_database(monkeypatch):
    """No deps injected, no database: the app starts, answers, and reports unavailable."""
    import pm.api.app as appmod

    app = appmod.create_app(make_settings(database_url=""))
    with TestClient(app) as c:
        assert c.get("/api/health").json()["status"] in ("degraded", "down")
        c.cookies.set(SESSION_COOKIE, issue_session(SECRET))
        body = c.get("/api/portfolio").json()
        assert body["data_status"] == "unavailable"
        assert "PM_DATABASE_URL" in body["data_error"]
        names = {j["name"] for j in c.get("/api/jobs").json()["jobs"]}
        assert names == {"prices", "eod_close", "backup", "ceo_briefing"}


def test_db_retry_connects_later(monkeypatch):
    import pm.api.app as appmod

    attempts = []

    class Prepared(FakeDb):
        migrated = False

        async def migrate(self):
            Prepared.migrated = True

    async def fake_open(settings):
        attempts.append(1)
        if len(attempts) < 3:
            raise DatabaseUnavailable("cannot connect to database: refused")
        return Prepared()

    async def fake_mark(db):
        fake_mark.called = True

    fake_mark.called = False
    monkeypatch.setattr(appmod, "open_database", fake_open)
    monkeypatch.setattr(appmod, "mark_interrupted", fake_mark)
    monkeypatch.setattr(appmod, "DB_RETRY_S", 0.01)
    app = appmod.create_app(make_settings(database_url="postgresql://x@127.0.0.1:1/x"))
    with TestClient(app) as c:
        deadline = time.monotonic() + 5
        while len(attempts) < 3 and time.monotonic() < deadline:
            time.sleep(0.02)
        time.sleep(0.05)
        assert len(attempts) == 3
        assert app.state.deps.db.available
        assert Prepared.migrated and fake_mark.called


def test_test_alert_is_critical_unique_and_passes_result_through():
    deps = make_deps()
    result = {"push_sent": 2, "whatsapp": True, "suppressed": False}

    async def notify(event):
        deps.alert_service.notified.append(event)
        return result

    deps.alert_service.notify = notify
    with client_for(deps) as c:
        r1 = c.post("/api/alerts/test")
        time.sleep(0.01)
        r2 = c.post("/api/alerts/test")
    assert r1.status_code == 200 and r1.json() == result
    e1, e2 = deps.alert_service.notified
    assert e1.severity == "critical" and e1.kind == "test"
    assert e1.title == "Test alert" and e1.body == "If you can read this, alerts work."
    assert e1.dedupe_key.startswith("test:") and e1.dedupe_key != e2.dedupe_key
    with client_for(login=False) as c:
        assert c.post("/api/alerts/test").status_code == 401

# --------------------------------------------------------------------------- DB down: cache

def test_portfolio_serves_cached_holdings_when_db_goes_down():
    from pm.api.wiring import LastKnown

    ledger = FakeLedger([entry(1, "DEPOSIT", amount=D(1000)),
                         entry(2, "BUY", symbol="LUCK", quantity=D(10), price=D(50))])
    deps = make_deps(ledger=ledger, engine=FakeEngine({"LUCK": quote("LUCK", "60")}))
    deps.last_known = LastKnown()
    with client_for(deps) as c:
        ok = c.get("/api/portfolio").json()
        assert ok["data_status"] == "ok" and ok["data_error"] is None
        ledger.down = "no database connection available: timeout"
        r = c.get("/api/portfolio")
    assert r.status_code == 200
    body = r.json()
    assert body["data_status"] == "cached"
    assert "no database connection available" in body["data_error"]
    assert body["data_as_of"] == NOW.isoformat()
    assert [h["symbol"] for h in body["holdings"]] == ["LUCK"]
    assert body["holdings"][0]["price"] == "60" and body["holdings"][0]["status"] == "live"
    assert body["totals"]["market_value"] == "600"


def test_portfolio_operational_error_also_falls_back_to_cache():
    from pm.api.wiring import LastKnown

    class OpLedger(FakeLedger):
        fail = False

        async def list_entries(self):
            if self.fail:
                raise psycopg.OperationalError("server closed the connection unexpectedly")
            return await super().list_entries()

    ledger = OpLedger([entry(1, "BUY", symbol="LUCK", quantity=D(1), price=D(5))])
    deps = make_deps(ledger=ledger, engine=FakeEngine({"LUCK": quote("LUCK", "6")}))
    deps.last_known = LastKnown()
    with client_for(deps) as c:
        c.get("/api/portfolio")
        ledger.fail = True
        body = c.get("/api/portfolio").json()
    assert body["data_status"] == "cached" and "server closed" in body["data_error"]


async def test_symbols_provider_falls_back_to_last_known_set():
    from pm.api.common import Repos
    from pm.api.wiring import LastKnown, make_symbols_provider

    ledger = FakeLedger([entry(1, "BUY", symbol="LUCK", quantity=D(10), price=D(500))])
    settings = FakeSettingsRepo()
    settings.values["watchlist"] = ["MEBL"]
    rules = FakeRules()
    await rules.create("HUBC", "above", D(100))
    repos = Repos(ledger, None, FakeRuns(), settings, FakeChats(), rules, FakeAlerts(),
                  FakePush())
    cache = LastKnown()
    provide = make_symbols_provider(repos, cache, lambda: NOW)
    with pytest.raises(DatabaseUnavailable):  # nothing cached yet: the engine reports it
        ledger.down = "down"
        await provide()
    ledger.down = None
    assert await provide() == {"LUCK", "MEBL", "HUBC"}
    ledger.down = "no database connection available"
    assert await provide() == {"LUCK", "MEBL", "HUBC"}
    assert cache.entries_at == NOW and len(cache.entries) == 1


async def test_held_symbols_fall_back_to_cached_ledger():
    from pm.api.common import Repos
    from pm.api.wiring import LastKnown, make_held_symbols

    ledger = FakeLedger([entry(1, "BUY", symbol="LUCK", quantity=D(10), price=D(500))])
    repos = Repos(ledger, None, FakeRuns(), FakeSettingsRepo(), FakeChats(), FakeRules(),
                  FakeAlerts(), FakePush())
    held = make_held_symbols(repos, LastKnown(), lambda: NOW)
    assert await held() == {"LUCK"}
    ledger.down = "down"
    assert await held() == {"LUCK"}


async def test_engine_keeps_pricing_and_alerting_when_db_goes_down():
    """Whole loop: engine + cached symbols + cached alert rules while the DB is down."""
    from pm.api.common import Repos
    from pm.api.wiring import LastKnown, make_alert_check, make_symbols_provider
    from pm.prices.engine import PriceEngine

    ledger = FakeLedger([entry(1, "BUY", symbol="LUCK", quantity=D(10), price=D(500))])

    class DownRules(FakeRules):
        down = False

        async def list(self, active_only=False):
            if self.down:
                raise DatabaseUnavailable("down")
            return await super().list(active_only)

        async def mark_fired(self, rule_id, day):
            if self.down:
                raise DatabaseUnavailable("down")
            await super().mark_fired(rule_id, day)

    rules = DownRules()
    await rules.create("LUCK", "above", D(600))
    repos = Repos(ledger, None, FakeRuns(), FakeSettingsRepo(), FakeChats(), rules,
                  FakeAlerts(), FakePush())
    cache = LastKnown()
    service = FakeAlertService()
    price = {"v": "550"}

    async def fetch_psx(symbols):
        return {s: quote(s, price["v"]).quote for s in symbols}

    async def fetch_tv(symbols):
        return {}

    engine = PriceEngine(fetch_psx, fetch_tv, None, FakeRuns(),
                         make_symbols_provider(repos, cache, lambda: NOW),
                         make_alert_check(repos, service, lambda: NOW, cache),
                         service.job_failed, clock=lambda: NOW)
    first = await engine.cycle()
    assert set(first) == {"LUCK"} and service.notified == []
    ledger.down = "down"
    rules.down = True
    price["v"] = "610"
    second = await engine.cycle()
    assert set(second) == {"LUCK"} and second["LUCK"].quote.price == D("610")
    assert [e.kind for e in service.notified] == ["price"]
    await engine.cycle()  # marked fired in memory: no second alert today
    assert len(service.notified) == 1


def test_logging_configured_at_startup_not_import(monkeypatch):
    import logging

    import pm.api.app as appmod

    calls = []
    monkeypatch.setattr(logging, "basicConfig", lambda **kw: calls.append(kw))
    monkeypatch.setattr(appmod, "_logging_configured", False)
    app = appmod.create_app(make_settings(database_url=""))
    assert calls == []
    with TestClient(app):
        pass
    with TestClient(app):
        pass
    assert calls == [{"level": logging.INFO,
                      "format": "%(asctime)s %(levelname)s %(name)s: %(message)s"}]

async def test_build_deps_wires_cache_and_db_monitor():
    import httpx

    import pm.api.app as appmod
    from pm.alerts.db_watch import DbOutageMonitor
    from pm.api.wiring import LastKnown

    async with httpx.AsyncClient() as http:
        deps = appmod.build_deps(make_settings(database_url="postgresql://x@127.0.0.1:1/x"),
                                 appmod.DbHandle(), http)
        assert isinstance(deps.last_known, LastKnown)
        assert isinstance(deps.db_monitor, DbOutageMonitor)
        no_db = appmod.build_deps(make_settings(database_url=""), appmod.DbHandle(), http)
        assert no_db.db_monitor is None

def test_add_entry_rejects_opening_position():
    ledger = FakeLedger()
    with client_for(make_deps(ledger=ledger)) as c:
        r = c.post("/api/ledger", json={"entry_type": "OPENING_POSITION",
                                        "trade_date": "2026-12-02", "symbol": "LUCK",
                                        "quantity": "10", "price": "500"})
        assert r.status_code == 422
        assert ledger.entries == []
        # the dedicated route still records opening positions
        r = c.post("/api/ledger/opening", json={
            "cash": "0", "trade_date": "2026-12-01",
            "holdings": [{"symbol": "LUCK", "shares": "10", "avg_cost": "500"}]})
        assert r.status_code == 201
        assert [e.entry_type for e in ledger.entries] == ["OPENING_POSITION"]