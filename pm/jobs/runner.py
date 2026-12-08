"""Job runner: every run (manual or scheduled) is recorded with status, summary, error and log."""
from __future__ import annotations

import asyncio
import logging
import traceback
from dataclasses import dataclass
from typing import Awaitable, Callable, Literal, Protocol

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from pm.clock import PKT

logger = logging.getLogger(__name__)

LOG_LIMIT = 8192


class RunStore(Protocol):
    async def start(self, job: str, trigger: str) -> int: ...
    async def finish(self, run_id: int, status: str, summary: str | None, items: int | None,
                     error: str | None, log: str | None) -> None: ...
    async def get(self, run_id: int) -> dict | None: ...


@dataclass(frozen=True)
class JobResult:
    status: Literal["success", "partial", "failed", "skipped"]
    summary: str
    items: int = 0


class RunContext:
    def __init__(self, run_id: int, trigger: str):
        self.run_id = run_id
        self.trigger = trigger
        self._buf = ""

    def log(self, msg: str) -> None:
        self._buf = (self._buf + msg + "\n") if self._buf else msg + "\n"
        if len(self._buf) > LOG_LIMIT:
            self._buf = self._buf[-LOG_LIMIT:]

    @property
    def text(self) -> str:
        return self._buf.rstrip("\n")[-LOG_LIMIT:]


@dataclass(frozen=True)
class JobSpec:
    name: str
    title: str
    description: str
    func: Callable[[RunContext], Awaitable[JobResult]]
    cron: str | None
    timeout_s: float


class JobRunner:
    def __init__(self, runs: RunStore, on_failure: Callable[[str, str], Awaitable[None]]):
        self._runs = runs
        self._on_failure = on_failure
        self._specs: dict[str, JobSpec] = {}
        self._running: dict[str, tuple[int, asyncio.Task]] = {}
        self._tasks: dict[int, asyncio.Task] = {}
        self._start_lock = asyncio.Lock()
        self.finish_retry_delay_s = 1.0
        self.notify_timeout_s = 30.0

    def register(self, spec: JobSpec) -> None:
        self._specs[spec.name] = spec

    def specs(self) -> list[JobSpec]:
        return list(self._specs.values())

    async def start(self, name: str, trigger: str) -> int:
        spec = self._specs[name]  # KeyError for unknown jobs
        async with self._start_lock:
            running = self._running.get(name)
            if running is not None:
                return running[0]
            run_id = await self._runs.start(name, trigger)
            task = asyncio.create_task(self._execute(spec, run_id, trigger))
            self._running[name] = (run_id, task)
            self._tasks[run_id] = task
            return run_id

    async def wait(self, run_id: int) -> None:
        task = self._tasks.get(run_id)
        if task is not None:
            await asyncio.shield(task)

    async def run_and_wait(self, name: str, trigger: str) -> dict:
        run_id = await self.start(name, trigger)
        await self.wait(run_id)
        return await self._runs.get(run_id)

    def schedule_all(self, scheduler: AsyncIOScheduler) -> None:
        for spec in self._specs.values():
            if not spec.cron:
                continue
            scheduler.add_job(
                self._scheduled_start, CronTrigger.from_crontab(spec.cron, timezone=PKT),
                args=[spec.name], id=spec.name, replace_existing=True,
                max_instances=1, coalesce=True, misfire_grace_time=300,
            )

    async def _scheduled_start(self, name: str) -> None:
        try:
            await self.start(name, "scheduled")
        except Exception as e:  # noqa: BLE001 - e.g. database down: no run row exists
            logger.exception("scheduled start of %s failed", name)
            await self._notify(name, f"could not start run: {type(e).__name__}: {e}")

    async def _notify(self, name: str, error: str) -> None:
        try:
            await asyncio.wait_for(self._on_failure(name, error), self.notify_timeout_s)
        except asyncio.TimeoutError:
            logger.error("on_failure handler timed out for job %s", name)
        except Exception:  # noqa: BLE001
            logger.exception("on_failure handler raised for job %s", name)

    async def _record(self, run_id, name, status, summary, items, error, log) -> str | None:
        """Write the result; retry once. Returns an error text if it could not be recorded."""
        err = None
        for attempt in (1, 2):
            try:
                await self._runs.finish(run_id, status, summary, items, error, log)
                return None
            except Exception as e:  # noqa: BLE001
                err = f"{type(e).__name__}: {e}"
                logger.exception("could not record result of job %s run %s (attempt %s)",
                                 name, run_id, attempt)
                if attempt == 1:
                    await asyncio.sleep(self.finish_retry_delay_s)
        return err

    async def _execute(self, spec: JobSpec, run_id: int, trigger: str) -> None:
        ctx = RunContext(run_id, trigger)
        status, summary, items, error = "failed", None, 0, None
        notify: str | None = None
        try:
            try:
                result = await asyncio.wait_for(spec.func(ctx), spec.timeout_s)
                status, summary, items = result.status, result.summary, result.items
                if status == "failed":
                    error = summary
            except asyncio.TimeoutError:
                error = f"timed out after {spec.timeout_s}s"
            except Exception as e:  # noqa: BLE001 - every failure must be recorded
                error = f"{type(e).__name__}: {e}"
                frames = traceback.format_tb(e.__traceback__)[-3:]
                ctx.log("".join(frames).rstrip())
                logger.exception("job %s failed", spec.name)
            rec_err = await self._record(run_id, spec.name, status, summary, items, error,
                                         ctx.text)
            if rec_err is not None:
                notify = f"could not record run result: {rec_err}"
            elif status == "failed":
                notify = error or "failed"
        finally:
            # free the slot before notifying so a slow notifier can never block later runs
            self._running.pop(spec.name, None)
            self._tasks.pop(run_id, None)
        if notify is not None:
            await self._notify(spec.name, notify)
