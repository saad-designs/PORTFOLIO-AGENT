"""Built-in jobs: end-of-day closes and nightly database backup."""
from __future__ import annotations

import asyncio
import gzip
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Awaitable, Callable

from pm.clock import now_pkt, PKT
from pm.jobs.runner import JobResult, JobRunner, JobSpec, RunContext
from pm.market_calendar import trading_day
from pm.prices.models import VerifiedQuote

KEEP_BACKUPS = 14


@dataclass
class EodCloseDeps:
    held_symbols: Callable[[], Awaitable[set[str]]]
    latest_quotes: Callable[[], dict[str, VerifiedQuote]]
    save_close: Callable[[str, date, Decimal], Awaitable[None]]
    clock: Callable[[], datetime] = now_pkt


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
        if not held:
            return JobResult("skipped", "no held symbols")
        status = "success" if not missing else ("partial" if saved else "failed")
        return JobResult(status, summary, saved)

    return run


async def _pg_dump_gzip(url: str, dest: Path) -> None:
    proc = await asyncio.create_subprocess_exec(
        "pg_dump", "--schema=pm", "--no-owner", url,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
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
            msg = str(e).replace(deps.database_url, "<database-url>")
            raise RuntimeError(f"backup failed ({type(e).__name__}): {msg}") from None
        old = sorted(deps.backup_dir.glob("pm-*.sql.gz"), key=lambda p: p.name, reverse=True)
        for p in old[KEEP_BACKUPS:]:
            p.unlink(missing_ok=True)
            ctx.log(f"removed {p.name}")
        size = dest.stat().st_size
        ctx.log(f"wrote {dest.name} ({size} bytes)")
        return JobResult("success", f"wrote {dest.name} ({size} bytes)", 1)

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
