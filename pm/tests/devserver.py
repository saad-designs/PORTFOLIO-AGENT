"""Dev preview: the real API + web app over in-memory fakes. NOT a test (no test_ prefix).

    python -m pm.tests.devserver        # then open http://127.0.0.1:8765  (password: test)

Seeded data: 3 holdings (SYS live, OGDC stale, HUBC suspect), a cash deposit, two jobs
("prices" success, "backup" failed) with recent runs, and an opening-balance draft.
Nothing here touches a database or the network.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
from decimal import Decimal

import bcrypt

from pm.clock import now_pkt
from pm.jobs.runner import JobResult, JobRunner, JobSpec
from pm.prices.models import Quote, TvQuote, VerifiedQuote
from pm.tests.test_api import (FakeEngine, FakeLedger, FakeRuns, entry, make_deps,
                               make_settings)

D = Decimal
HOST, PORT = "127.0.0.1", 8765
PASSWORD = "test"


class _Cursor:
    def __init__(self, rows):
        self._rows = rows

    async def fetchall(self):
        return self._rows

    async def fetchone(self):
        return self._rows[0] if self._rows else None


class _Conn:
    async def execute(self, sql, *args):
        if "portfolio_holdings" in sql:
            return _Cursor([("SYS", D(100), D("110")), ("OGDC", D(200), D("120")),
                            ("HUBC", D(50), D("150"))])
        if "capital_ledger" in sql:
            return _Cursor([(D(1000000),)])
        return _Cursor([])


class DevDb:
    """Answers the opening-draft read-only queries; everything else is a no-op."""

    async def ping(self) -> bool:
        return True

    async def close(self) -> None:
        pass

    @asynccontextmanager
    async def connection(self):
        yield _Conn()


class _FakeJob:
    def __init__(self, t):
        self.next_run_time = t


class _FakeScheduler:
    def __init__(self, times):
        self._times = times

    def get_job(self, name):
        t = self._times.get(name)
        return _FakeJob(t) if t else None


NAMES = {"SYS": ("Systems Limited", "Technology Services"),
         "OGDC": ("Oil & Gas Development Company", "Energy Minerals"),
         "HUBC": ("The Hub Power Company", "Utilities")}


class DevHistory:
    """Ten days of net-worth points for the Home chart."""

    def __init__(self, today):
        self._today = today

    async def list(self, limit=400):
        base = [D("1000000"), D("1001200"), D("999800"), D("1003400"), D("1002100"),
                D("1005600"), D("1004300"), D("1007900"), D("1006800"), D("1009100")]
        return [{"session_date": self._today - timedelta(days=len(base) - i), "net_worth": v,
                 "market_value": v - D("960000"), "cash": D("960000"), "invested": D("41500")}
                for i, v in enumerate(base)]


def _vq(symbol, price, status, reason, as_of, ldcp):
    name, sector = NAMES[symbol]
    tv = TvQuote(symbol, D(price), None, None, as_of, 900, name=name, sector=sector)
    q = Quote(symbol=symbol, price=D(price), change=None, change_pct=None, ldcp=D(ldcp),
              open=None, high=None, low=None, volume=None, circuit_low=None,
              circuit_high=None, as_of=as_of, source="psx", received_at=as_of)
    return VerifiedQuote(symbol, status, reason, q, tv)


def build_dev_app():
    from pm.api.app import create_app

    now = now_pkt()
    today = now.date()
    ledger = FakeLedger([
        entry(1, "DEPOSIT", today - timedelta(days=30), amount=D(1000000)),
        entry(2, "BUY", today - timedelta(days=20), symbol="SYS", quantity=D(100),
              price=D("110")),
        entry(3, "BUY", today - timedelta(days=20), symbol="OGDC", quantity=D(200),
              price=D("120")),
        entry(4, "BUY", today - timedelta(days=10), symbol="HUBC", quantity=D(50),
              price=D("150")),
    ])
    engine = FakeEngine({
        "SYS": _vq("SYS", "116.98", "live", "", now - timedelta(seconds=18), "115.50"),
        "OGDC": _vq("OGDC", "131.25", "stale", "last update 7 min ago during an open session",
                    now - timedelta(minutes=7), "130.00"),
        "HUBC": _vq("HUBC", "212.40", "suspect",
                    "PSX 212.40 differs from TradingView 198.10 by 7.2% (limit 3%)",
                    now - timedelta(seconds=40), "150.00"),
    })

    runs = FakeRuns()

    def seed(job, status, ago_s, took_s, summary, error=None):
        rid = len(runs.rows) + 1
        start = now - timedelta(seconds=ago_s)
        runs.rows[rid] = dict(id=rid, job=job, trigger="scheduled", status=status,
                              started_at=start, finished_at=start + timedelta(seconds=took_s),
                              summary=summary, items=3, error=error, log=None)

    seed("prices", "success", 3600, 2, "3 of 3 quotes fetched")
    seed("prices", "success", 3000, 2, "3 of 3 quotes fetched")
    seed("backup", "failed", 7200, 1, "pg_dump failed", "pg_dump: connection refused")

    runner = JobRunner(runs, lambda j, e: asyncio.sleep(0))

    async def prices_job(ctx):
        await asyncio.sleep(3)
        return JobResult("success", "3 of 3 quotes fetched (dev fake)", 3)

    async def backup_job(ctx):
        await asyncio.sleep(1)
        raise RuntimeError("pg_dump: connection refused (dev fake)")

    runner.register(JobSpec("prices", "Price refresh", "Fetch PSX quotes", prices_job,
                            "*/1 9-15 * * 1-5", 60))
    runner.register(JobSpec("backup", "Database backup", "Nightly dump", backup_job,
                            "0 3 * * *", 60))
    scheduler = _FakeScheduler({"prices": now + timedelta(minutes=1),
                                "backup": now + timedelta(hours=9)})

    deps = make_deps(ledger=ledger, engine=engine, runs=runs, runner=runner, db=DevDb(),
                     history=DevHistory(today))
    deps.clock = now_pkt
    deps.scheduler = scheduler
    pw_hash = bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt(4)).decode()
    return create_app(make_settings(password_hash=pw_hash), deps)


def main() -> None:
    import uvicorn

    print(f"Dev server on http://{HOST}:{PORT}  (password: {PASSWORD})")
    uvicorn.run(build_dev_app(), host=HOST, port=PORT, log_level="info")


if __name__ == "__main__":
    main()
