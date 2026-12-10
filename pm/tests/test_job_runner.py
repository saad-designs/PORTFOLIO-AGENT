import asyncio
import logging
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from pm.clock import PKT
from pm.jobs.builtin import BackupDeps, EodCloseDeps, register_builtin_jobs
from pm.jobs.runner import JobResult, JobRunner, JobSpec, RunContext
from pm.prices.models import Quote, VerifiedQuote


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


def make(func, timeout_s=5, on_failure=None):
    runs = FakeRuns()
    failures: list[tuple[str, str]] = []

    async def default_on_failure(name, error):
        failures.append((name, error))

    runner = JobRunner(runs, on_failure or default_on_failure)
    runner.finish_retry_delay_s = 0
    runner.register(JobSpec("j", "J", "desc", func, None, timeout_s))
    return runner, runs, failures


async def test_success_recorded():
    async def job(ctx: RunContext):
        ctx.log("hello")
        return JobResult("success", "did it", 3)

    runner, runs, failures = make(job)
    run = await runner.run_and_wait("j", "manual")
    assert run["status"] == "success" and run["summary"] == "did it" and run["items"] == 3
    assert "hello" in run["log"] and run["trigger"] == "manual" and run["finished_at"]
    assert failures == []


async def test_exception_records_failed_and_calls_on_failure():
    async def job(ctx):
        raise RuntimeError("boom")

    runner, runs, failures = make(job)
    run = await runner.run_and_wait("j", "scheduled")
    assert run["status"] == "failed" and run["error"] == "RuntimeError: boom"
    assert "RuntimeError" in run["log"]
    assert failures == [("j", "RuntimeError: boom")]


async def test_returned_failed_result_calls_on_failure():
    async def job(ctx):
        return JobResult("failed", "all symbols failed")

    runner, runs, failures = make(job)
    run = await runner.run_and_wait("j", "manual")
    assert run["status"] == "failed"
    assert failures == [("j", "all symbols failed")]


async def test_on_failure_exception_is_swallowed(caplog):
    async def job(ctx):
        raise ValueError("x")

    async def bad(name, error):
        raise RuntimeError("notifier down")

    runner, runs, _ = make(job, on_failure=bad)
    with caplog.at_level(logging.ERROR):
        run = await runner.run_and_wait("j", "manual")
    assert run["status"] == "failed" and run["error"] == "ValueError: x"
    assert "notifier down" in caplog.text


async def test_timeout_records_failed():
    async def job(ctx):
        await asyncio.sleep(10)
        return JobResult("success", "never")

    runner, runs, failures = make(job, timeout_s=0.05)
    run = await runner.run_and_wait("j", "manual")
    assert run["status"] == "failed" and run["error"] == "timed out after 0.05s"
    assert failures and failures[0][0] == "j"


async def test_start_returns_before_job_finishes():
    gate = asyncio.Event()

    async def job(ctx):
        await gate.wait()
        return JobResult("success", "ok")

    runner, runs, _ = make(job)
    rid = await runner.start("j", "manual")
    assert runs.rows[rid]["status"] == "running"
    gate.set()
    await runner.wait(rid)
    assert runs.rows[rid]["status"] == "success"


async def test_concurrent_start_returns_same_run():
    gate = asyncio.Event()
    calls = 0

    async def job(ctx):
        nonlocal calls
        calls += 1
        await gate.wait()
        return JobResult("success", "ok")

    runner, runs, _ = make(job)
    a, b = await asyncio.gather(runner.start("j", "manual"), runner.start("j", "scheduled"))
    assert a == b and len(runs.rows) == 1
    gate.set()
    await runner.wait(a)
    assert calls == 1
    c = await runner.start("j", "manual")  # finished, so a new run is allowed
    assert c != a
    await runner.wait(c)


async def test_unknown_job_raises():
    runner, _, _ = make(lambda ctx: None)
    with pytest.raises(KeyError):
        await runner.start("nope", "manual")


async def test_log_capped_at_8192_chars():
    async def job(ctx):
        for i in range(2000):
            ctx.log(f"line {i:05d} " + "x" * 20)
        return JobResult("success", "ok")

    runner, runs, _ = make(job)
    run = await runner.run_and_wait("j", "manual")
    assert len(run["log"]) <= 8192
    assert "line 01999" in run["log"] and "line 00000" not in run["log"]


def test_schedule_all_adds_cron_jobs():
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    async def job(ctx):
        return JobResult("success", "ok")

    runner, _, _ = make(job)
    runner.register(JobSpec("cronned", "C", "d", job, "45 16 * * 1-5", 10))
    sched = AsyncIOScheduler()
    runner.schedule_all(sched)
    jobs = sched.get_jobs()
    assert [j.id for j in jobs] == ["cronned"]
    assert jobs[0].max_instances == 1 and jobs[0].coalesce is True
    assert jobs[0].misfire_grace_time == 300


# ---- built-ins ----

def _vq(symbol, status="live", as_of=None):
    q = None
    if as_of is not None or status != "unavailable":
        q = Quote(symbol=symbol, price=Decimal("10.5"), change=None, change_pct=None, ldcp=None,
                  open=None, high=None, low=None, volume=None, circuit_low=None,
                  circuit_high=None, as_of=as_of, source="psx", received_at=as_of)
    return VerifiedQuote(symbol, status, "r", q, None)


def _eod(day, held, quotes, saved):
    async def held_symbols():
        return held

    async def save_close(sym, d, close):
        saved.append((sym, d, close))

    return EodCloseDeps(held_symbols, lambda: quotes, save_close,
                        clock=lambda: datetime(day.year, day.month, day.day, 16, 45, tzinfo=PKT))


async def test_eod_close_skips_holiday():
    saved = []
    deps = _eod(date(2026, 12, 25), {"OGDC"}, {}, saved)
    from pm.jobs.builtin import eod_close_job
    res = await eod_close_job(deps)(RunContext(1, "scheduled"))
    assert res.status == "skipped" and res.summary == "not a trading day" and saved == []


async def test_eod_close_records_networth_snapshot_only_when_complete():
    from pm.jobs.builtin import eod_close_job
    day = date(2026, 12, 8)
    today = datetime(2026, 12, 8, 16, 30, tzinfo=PKT)
    snaps = []

    async def snap(d, quotes):
        assert "OGDC" in quotes  # valued with the quote map the job checked
        snaps.append(d)
        return "net worth 100.00 recorded"

    deps = _eod(day, {"OGDC"}, {"OGDC": _vq("OGDC", as_of=today)}, [])
    deps.save_snapshot = snap
    res = await eod_close_job(deps)(RunContext(1, "m"))
    assert snaps == [day] and "net worth 100.00 recorded" in res.summary

    deps = _eod(day, {"OGDC", "SYS"}, {"OGDC": _vq("OGDC", as_of=today)}, [])
    deps.save_snapshot = snap
    await eod_close_job(deps)(RunContext(1, "m"))
    assert snaps == [day]  # SYS missing: no half-priced chart point

    async def boom(d, quotes):
        raise RuntimeError("db down")

    deps = _eod(day, {"OGDC"}, {"OGDC": _vq("OGDC", as_of=today)}, [])
    deps.save_snapshot = boom
    res = await eod_close_job(deps)(RunContext(1, "m"))
    assert res.status == "partial" and "net-worth snapshot failed" in res.summary


async def test_eod_close_all_partial_none():
    from pm.jobs.builtin import eod_close_job
    day = date(2026, 12, 8)
    today = datetime(2026, 12, 8, 16, 30, tzinfo=PKT)
    yesterday = datetime(2026, 12, 7, 16, 30, tzinfo=PKT)
    saved = []
    quotes = {"OGDC": _vq("OGDC", as_of=today), "SYS": _vq("SYS", as_of=yesterday),
              "HUBC": _vq("HUBC", "suspect", today)}
    res = await eod_close_job(_eod(day, {"OGDC"}, quotes, saved))(RunContext(1, "m"))
    assert res.status == "success" and res.items == 1
    assert saved == [("OGDC", day, Decimal("10.5"))]

    saved.clear()
    res = await eod_close_job(_eod(day, {"OGDC", "SYS", "HUBC", "GONE"}, quotes, saved))(
        RunContext(1, "m"))
    assert res.status == "partial" and res.items == 1
    assert "saved 1 closes" in res.summary and "SYS (stale)" in res.summary
    assert "GONE" in res.summary

    saved.clear()
    res = await eod_close_job(_eod(day, {"SYS"}, quotes, saved))(RunContext(1, "m"))
    assert res.status == "failed" and saved == []


async def test_eod_close_incomplete_calendar_no_quote_today_is_possible_holiday():
    from pm.jobs.builtin import eod_close_job
    day = date(2027, 3, 10)  # Wednesday in 2027, whose holiday list is incomplete
    earlier = datetime(2027, 3, 9, 15, 29, tzinfo=PKT)
    saved = []
    quotes = {"OGDC": _vq("OGDC", "stale", earlier), "SYS": _vq("SYS", "unavailable")}
    res = await eod_close_job(_eod(day, {"OGDC", "SYS"}, quotes, saved))(RunContext(1, "m"))
    assert res.status == "skipped" and "possible unlisted holiday" in res.summary
    assert saved == []


async def test_eod_close_incomplete_calendar_with_quote_today_still_fails_when_unusable():
    from pm.jobs.builtin import eod_close_job
    day = date(2027, 3, 10)
    today = datetime(2027, 3, 10, 15, 29, tzinfo=PKT)
    saved = []
    quotes = {"OGDC": _vq("OGDC", "suspect", today)}
    res = await eod_close_job(_eod(day, {"OGDC"}, quotes, saved))(RunContext(1, "m"))
    assert res.status == "failed"
    quotes = {"OGDC": _vq("OGDC", "closed", today)}
    res = await eod_close_job(_eod(day, {"OGDC"}, quotes, saved))(RunContext(1, "m"))
    assert res.status == "success" and saved == [("OGDC", day, Decimal("10.5"))]


async def test_eod_close_complete_calendar_no_quote_today_still_fails():
    from pm.jobs.builtin import eod_close_job
    day = date(2026, 12, 8)
    saved = []
    quotes = {"SYS": _vq("SYS", as_of=datetime(2026, 12, 7, 15, 0, tzinfo=PKT))}
    res = await eod_close_job(_eod(day, {"SYS"}, quotes, saved))(RunContext(1, "m"))
    assert res.status == "failed"


def _fake_dump(content=b"sql"):
    async def dump(url, dest: Path):
        dest.write_bytes(content)
    return dump


async def test_backup_keeps_14_files(tmp_path):
    from pm.jobs.builtin import backup_job
    for i in range(1, 19):
        (tmp_path / f"pm-202601{i:02d}.sql.gz").write_bytes(b"old")
    (tmp_path / "other.txt").write_text("keep")
    deps = BackupDeps("postgresql://u:secret@h/db", tmp_path, _fake_dump(),
                      clock=lambda: datetime(2026, 12, 8, 2, 30, tzinfo=PKT))
    res = await backup_job(deps)(RunContext(1, "scheduled"))
    assert res.status == "success"
    files = sorted(p.name for p in tmp_path.glob("pm-*.sql.gz"))
    assert len(files) == 14 and "pm-20261208.sql.gz" in files
    assert "pm-20260101.sql.gz" not in files and (tmp_path / "other.txt").exists()
    assert "secret" not in res.summary


async def test_backup_error_never_contains_url(tmp_path):
    from pm.jobs.builtin import backup_job
    url = "postgresql://u:hunter2@h/db"

    async def dump(u, dest):
        raise RuntimeError(f"connection to {u} failed")

    deps = BackupDeps(url, tmp_path, dump)
    runs = FakeRuns()
    failures = []

    async def on_failure(n, e):
        failures.append(e)

    runner = JobRunner(runs, on_failure)
    register_builtin_jobs(runner, EodCloseDeps(None, None, None), deps)
    run = await runner.run_and_wait("backup", "manual")
    assert run["status"] == "failed"
    assert "hunter2" not in (run["error"] or "") + (run["log"] or "") + "".join(failures)


def test_register_builtin_jobs():
    runner = JobRunner(FakeRuns(), None)
    register_builtin_jobs(runner, EodCloseDeps(None, None, None),
                          BackupDeps("u", Path("."), _fake_dump()))
    s = {x.name: x for x in runner.specs()}
    assert s["eod_close"].cron == "45 16 * * 1-5" and s["eod_close"].timeout_s == 120
    assert s["backup"].cron == "30 2 * * *" and s["backup"].timeout_s == 600
    assert s["eod_close"].title == "End-of-day closes"
    assert s["backup"].title == "Nightly database backup"


async def test_finish_retried_once_then_notifies():
    async def job(ctx):
        return JobResult("success", "ok")

    runner, runs, failures = make(job)
    calls = 0
    real = runs.finish

    async def flaky(*a):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ConnectionError("db blip")
        await real(*a)

    runs.finish = flaky
    run = await runner.run_and_wait("j", "manual")
    assert calls == 2 and run["status"] == "success" and failures == []


async def test_finish_failing_twice_calls_on_failure():
    async def job(ctx):
        return JobResult("success", "ok")

    runner, runs, failures = make(job)

    async def broken(*a):
        raise ConnectionError("db down")

    runs.finish = broken
    await runner.run_and_wait("j", "manual")
    assert failures == [("j", "could not record run result: ConnectionError: db down")]


async def test_scheduled_start_failure_notifies_manual_raises():
    async def job(ctx):
        return JobResult("success", "ok")

    runner, runs, failures = make(job)

    async def broken(*a):
        raise ConnectionError("db down")

    runs.start = broken
    await runner._scheduled_start("j")
    assert failures == [("j", "could not start run: ConnectionError: db down")]
    with pytest.raises(ConnectionError):
        await runner.start("j", "manual")


async def test_hanging_on_failure_does_not_block_next_start():
    async def job(ctx):
        raise RuntimeError("x")

    async def hang(name, error):
        await asyncio.sleep(30)

    runner, runs, _ = make(job, on_failure=hang)
    runner.notify_timeout_s = 0.2
    a = await runner.start("j", "manual")
    for _ in range(50):
        if runs.rows[a]["status"] == "failed":
            break
        await asyncio.sleep(0.01)
    b = await runner.start("j", "manual")
    assert b != a
    await runner.wait(a)
    await runner.wait(b)


def test_pg_dump_command_keeps_password_out_of_argv():
    from pm.jobs.builtin import pg_dump_command
    argv, env = pg_dump_command("postgresql://pm.user:p%40ss@db.example.com:6543/postgres",
                                {"PATH": "x"})
    joined = " ".join(argv)
    assert "p@ss" not in joined and "p%40ss" not in joined
    assert env["PGPASSWORD"] == "p@ss" and env["PATH"] == "x"
    assert argv[:3] == ["pg_dump", "--schema=pm", "--no-owner"]
    i = argv.index("--host")
    assert argv[i:i + 2] == ["--host", "db.example.com"]
    assert "6543" in argv and "pm.user" in argv and "postgres" in argv


async def test_backup_error_scrubs_bare_password(tmp_path):
    from pm.jobs.builtin import backup_job

    async def dump(u, dest):
        raise RuntimeError("auth failed for password hunter2")

    deps = BackupDeps("postgresql://u:hunter2@h/db", tmp_path, dump)
    with pytest.raises(RuntimeError) as ei:
        await backup_job(deps)(RunContext(1, "m"))
    assert "hunter2" not in str(ei.value)


async def test_backup_retention_failure_is_partial_and_keeps_new_file(tmp_path, monkeypatch):
    from pm.jobs.builtin import backup_job
    for i in range(1, 19):
        (tmp_path / f"pm-202601{i:02d}.sql.gz").write_bytes(b"old")

    def boom(self, missing_ok=False):
        raise PermissionError("locked")

    monkeypatch.setattr(Path, "unlink", boom)
    deps = BackupDeps("postgresql://u:s@h/db", tmp_path, _fake_dump(),
                      clock=lambda: datetime(2026, 12, 8, 2, 30, tzinfo=PKT))
    res = await backup_job(deps)(RunContext(1, "m"))
    assert res.status == "partial" and "retention" in res.summary
    assert (tmp_path / "pm-20261208.sql.gz").exists()


def test_pg_dump_command_maps_ssl_query_params_to_env():
    from pm.jobs.builtin import pg_dump_command
    base, _ = pg_dump_command("postgresql://u:pw@h:5432/db", {})
    argv, env = pg_dump_command(
        "postgresql://u:pw@h:5432/db?sslmode=require&sslrootcert=/c/ca.pem"
        "&connect_timeout=10&application_name=x", {})
    assert argv == base
    assert env["PGSSLMODE"] == "require" and env["PGSSLROOTCERT"] == "/c/ca.pem"
    assert env["PGCONNECT_TIMEOUT"] == "10"
    assert "application_name" not in " ".join(argv)


def test_pg_dump_command_without_path_has_no_dbname():
    from pm.jobs.builtin import pg_dump_command
    argv, env = pg_dump_command("postgresql://u:pw@h:5432", {})
    assert "--dbname" not in argv and "PGSSLMODE" not in env
