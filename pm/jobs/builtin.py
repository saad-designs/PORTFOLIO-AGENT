"""Built-in jobs: end-of-day closes and nightly database backup."""
from __future__ import annotations

import asyncio
import gzip
import os
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Awaitable, Callable
from urllib.parse import parse_qs, unquote, urlsplit

from pm.clock import now_pkt, PKT
from pm.jobs.runner import JobResult, JobRunner, JobSpec, RunContext
from pm.market_calendar import calendar_complete, trading_day
from pm.prices.models import VerifiedQuote

KEEP_BACKUPS = 14


@dataclass
class EodCloseDeps:
    held_symbols: Callable[[], Awaitable[set[str]]]
    latest_quotes: Callable[[], dict[str, VerifiedQuote]]
    save_close: Callable[[str, date, Decimal], Awaitable[None]]
    clock: Callable[[], datetime] = now_pkt
    # Saves the day's net-worth snapshot; returns a short note for the run summary.
    save_snapshot: Callable[[date, dict[str, VerifiedQuote]], Awaitable[str]] | None = None


def _any_dated(quotes: dict[str, VerifiedQuote], symbols: list[str], day: date) -> bool:
    for sym in symbols:
        vq = quotes.get(sym)
        q = vq.quote if vq is not None else None
        if q is not None and q.as_of is not None and q.as_of.astimezone(PKT).date() == day:
            return True
    return False


def eod_close_job(deps: EodCloseDeps):
    async def run(ctx: RunContext) -> JobResult:
        today = deps.clock().astimezone(PKT).date()
        if trading_day(today) is not True:
            return JobResult("skipped", "not a trading day")
        held = sorted(await deps.held_symbols())
        quotes = deps.latest_quotes()
        saved, missing = 0, []
        for sym in held:
            vq = quotes.get(sym)
            if vq is None or vq.quote is None:
                missing.append(f"{sym} (no quote)")
            elif vq.status in ("suspect", "unavailable"):
                missing.append(f"{sym} ({vq.status})")
            elif vq.quote.as_of is None or vq.quote.as_of.astimezone(PKT).date() != today:
                missing.append(f"{sym} (stale)")
            else:
                await deps.save_close(sym, today, vq.quote.price)
                saved += 1
                ctx.log(f"saved {sym} {vq.quote.price}")
        summary = f"saved {saved} closes"
        if missing:
            summary += "; missing: " + ", ".join(missing)
            ctx.log(summary)
        snapshot_failed = False
        if deps.save_snapshot is not None and held and not missing:
            try:
                # value with the exact quote map checked above, not a newer one
                note = await deps.save_snapshot(today, quotes)
            except Exception as e:  # noqa: BLE001 - the closes are saved; flag the gap as partial
                note = f"net-worth snapshot failed ({type(e).__name__}: {e}); re-run to fill it"
                snapshot_failed = True
            ctx.log(note)
            summary += f"; {note}"
        if not held:
            return JobResult("skipped", "no held symbols")
        if not saved and not calendar_complete(today) and not _any_dated(quotes, held, today):
            # this year's holiday list is incomplete: no price dated today most likely
            # means an unlisted holiday, not a broken feed
            return JobResult("skipped", f"possible unlisted holiday: no quote dated {today} "
                                        f"and the {today.year} PSX calendar is incomplete")
        status = "success" if not missing else ("partial" if saved else "failed")
        if status == "success" and snapshot_failed:
            status = "partial"
        return JobResult(status, summary, saved)

    return run


def pg_dump_command(url: str, environ: dict[str, str] | None = None
                    ) -> tuple[list[str], dict[str, str]]:
    """argv without the password, plus the subprocess env carrying PGPASSWORD."""
    u = urlsplit(url)
    argv = ["pg_dump", "--schema=pm", "--no-owner"]
    if u.hostname:
        argv += ["--host", u.hostname]
    if u.port:
        argv += ["--port", str(u.port)]
    if u.username:
        argv += ["--username", unquote(u.username)]
    dbname = unquote(u.path.lstrip("/"))
    if dbname:
        argv += ["--dbname", dbname]
    env = dict(os.environ if environ is None else environ)
    query = parse_qs(u.query)
    for param, var in (("sslmode", "PGSSLMODE"), ("sslrootcert", "PGSSLROOTCERT"),
                       ("connect_timeout", "PGCONNECT_TIMEOUT")):
        if query.get(param):
            env[var] = query[param][0]
    if u.password:
        env["PGPASSWORD"] = unquote(u.password)
    return argv, env


def _scrub(text: str, url: str) -> str:
    text = text.replace(url, "<database-url>")
    pw = urlsplit(url).password
    if pw:
        for secret in {pw, unquote(pw)}:
            if secret:
                text = text.replace(secret, "<redacted>")
    return text


async def _pg_dump_gzip(url: str, dest: Path) -> None:
    argv, env = pg_dump_command(url)
    proc = await asyncio.create_subprocess_exec(
        *argv, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    tmp = dest.with_suffix(dest.suffix + ".part")

    async def pump():
        with gzip.open(tmp, "wb") as out:
            while chunk := await proc.stdout.read(65536):
                out.write(chunk)

    try:
        _, err = await asyncio.gather(pump(), proc.stderr.read())
        code = await proc.wait()
        if code != 0:
            raise RuntimeError(f"pg_dump exited {code}: {err.decode(errors='replace').strip()}")
        tmp.replace(dest)
    finally:
        if proc.returncode is None:
            proc.kill()
        tmp.unlink(missing_ok=True)


@dataclass
class BackupDeps:
    database_url: str
    backup_dir: Path
    dump: Callable[[str, Path], Awaitable[None]] | None = None
    clock: Callable[[], datetime] = now_pkt


def backup_job(deps: BackupDeps):
    async def run(ctx: RunContext) -> JobResult:
        deps.backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = deps.clock().astimezone(PKT).strftime("%Y%m%d")
        dest = deps.backup_dir / f"pm-{stamp}.sql.gz"
        try:
            await (deps.dump or _pg_dump_gzip)(deps.database_url, dest)
        except Exception as e:  # noqa: BLE001
            # the URL carries the DB password: scrub it and drop the chained traceback
            msg = _scrub(str(e), deps.database_url)
            raise RuntimeError(f"backup failed ({type(e).__name__}): {msg}") from None
        size = dest.stat().st_size
        summary = f"wrote {dest.name} ({size} bytes)"
        ctx.log(summary)
        try:
            old = sorted(deps.backup_dir.glob("pm-*.sql.gz"), key=lambda p: p.name, reverse=True)
            for p in old[KEEP_BACKUPS:]:
                if p == dest:
                    continue
                p.unlink(missing_ok=True)
                ctx.log(f"removed {p.name}")
        except Exception as e:  # noqa: BLE001 - the backup itself is good
            ctx.log(f"retention failed: {type(e).__name__}: {e}")
            return JobResult("partial",
                             f"{summary}; retention cleanup failed: {type(e).__name__}", 1)
        return JobResult("success", summary, 1)

    return run


def register_builtin_jobs(runner: JobRunner, eod: EodCloseDeps, backup: BackupDeps) -> None:
    runner.register(JobSpec(
        "eod_close", "End-of-day closes",
        "Saves each held symbol's last PSX price of the day.",
        eod_close_job(eod), "45 16 * * 1-5", 120))
    runner.register(JobSpec(
        "backup", "Nightly database backup",
        "Dumps the pm schema to a gzip file and keeps the 14 newest.",
        backup_job(backup), "30 2 * * *", 600))
