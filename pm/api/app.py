"""FastAPI app: wires ledger, prices, jobs, alerts, brain and auth into one process.

Run with `uvicorn pm.api.app:app --proxy-headers`. Importing this module connects to
nothing: the database, price engine and scheduler only start inside the lifespan.

The app keeps running when the database is down: routes answer with
`data_status: "unavailable"` (portfolio) or 503 (everything else), the price engine keeps
quotes in memory, and a background task retries the connection every DB_RETRY_S seconds.

All JSON goes through pm.api.common.respond: Decimal values are exact strings, dates and
datetimes are ISO-8601 strings.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import psycopg
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from pm.alerts.service import AlertService
from pm.api import (routes_agency, routes_alerts, routes_auth, routes_chat, routes_health,
                    routes_jobs, routes_ledger, routes_portfolio)
from pm.api.common import AppDeps, Repos
from pm.alerts.db_watch import DbOutageMonitor
from pm.api.wiring import (LastKnown, make_alert_check, make_held_symbols,
                           make_networth_snapshot, make_symbols_provider, prices_job_spec)
from pm.auth import LoginLimiter
from pm.brain.chat import BrainChat
from pm.clock import PKT, now_pkt
from pm.config import Settings, get_settings
from pm.jobs.builtin import BackupDeps, EodCloseDeps, register_builtin_jobs
from pm.jobs.runner import JobRunner
from pm.llm.router import LLMRouter
from pm.prices.engine import PriceEngine
from pm.prices.psx import fetch_company_quotes
from pm.prices.tradingview import fetch_scan
from pm.store.db import Database, DatabaseUnavailable
from pm.store.repos import (AlertRepo, AlertRuleRepo, BriefingRepo, ChatRepo, JobRunRepo,
                            KnowledgeRepo, LedgerRepo, NetWorthRepo, PushSubRepo, QuoteRepo,
                            ReportRepo, SettingsRepo)
from pm.brain.ceo import ceo_job_spec
from pm.api.wiring import make_ceo

log = logging.getLogger("pm.api")

DB_RETRY_S = 60
WEB_DIR = Path(__file__).resolve().parent.parent / "web"
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
_logging_configured = False


def configure_logging() -> None:
    """Root logging to stderr at INFO, once per process (called at app startup, never at
    import, so tests keep pytest's own logging setup)."""
    global _logging_configured
    if _logging_configured:
        return
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)
    _logging_configured = True


class DbHandle:
    """Stable stand-in for the Database the repos hold, so the real one can arrive later.

    Raises DatabaseUnavailable (with the last connection error) while no database is set,
    and turns psycopg OperationalError (connection lost mid-query) into DatabaseUnavailable.
    """

    def __init__(self) -> None:
        self._db: Database | None = None
        self.error: str | None = "database not connected yet"

    @property
    def available(self) -> bool:
        return self._db is not None

    def set(self, db) -> None:
        self._db = db
        self.error = None

    @asynccontextmanager
    async def connection(self):
        db = self._db
        if db is None:
            raise DatabaseUnavailable(self.error or "database not connected")
        try:
            async with db.connection() as conn:
                yield conn
        except psycopg.OperationalError as e:
            raise DatabaseUnavailable(f"database error: {e}") from e

    async def ping(self) -> bool:
        db = self._db
        return db is not None and await db.ping()

    async def close(self) -> None:
        db, self._db = self._db, None
        if db is not None:
            await db.close()


async def open_database(settings: Settings):
    if not settings.database_url:
        raise DatabaseUnavailable("PM_DATABASE_URL is not set")
    db = Database(settings.database_url)
    await db.open()
    return db


async def mark_interrupted(db) -> None:
    await JobRunRepo(db).mark_interrupted()


async def connect(handle: DbHandle, settings: Settings) -> None:
    """One attempt: open, migrate, mark interrupted runs, then make the DB visible."""
    db = await open_database(settings)
    try:
        await db.migrate()
        await mark_interrupted(db)
    except BaseException:
        with contextlib.suppress(Exception):
            await db.close()
        raise
    handle.set(db)


def _describe(e: BaseException) -> str:
    if isinstance(e, DatabaseUnavailable):
        return str(e)
    return f"database setup failed: {type(e).__name__}: {e}"


async def _retry_connect(handle: DbHandle, settings: Settings) -> None:
    while not handle.available:
        await asyncio.sleep(DB_RETRY_S)
        try:
            await connect(handle, settings)
            log.info("database connected after retry")
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - keep retrying, never crash the app
            handle.error = _describe(e)
            log.warning("database still unavailable: %s", handle.error)


def build_deps(settings: Settings, handle: DbHandle, http: httpx.AsyncClient) -> AppDeps:
    repos = Repos(
        ledger=LedgerRepo(handle), quotes=QuoteRepo(handle), runs=JobRunRepo(handle),
        settings=SettingsRepo(handle), chats=ChatRepo(handle),
        alert_rules=AlertRuleRepo(handle), alerts=AlertRepo(handle),
        push_subs=PushSubRepo(handle), history=NetWorthRepo(handle),
        reports=ReportRepo(handle), knowledge=KnowledgeRepo(handle),
        briefings=BriefingRepo(handle),
    )
    alert_service = AlertService(repos.alerts, repos.push_subs, settings, http)
    router = LLMRouter(settings, http)
    last_known = LastKnown()

    async def fetch_psx(symbols):
        return await fetch_company_quotes(symbols, http)

    async def fetch_tv(symbols):
        return await fetch_scan(symbols, http)

    engine = PriceEngine(
        fetch_psx=fetch_psx, fetch_tv=fetch_tv, quotes=repos.quotes, runs=repos.runs,
        symbols_provider=make_symbols_provider(repos, last_known, now_pkt),
        on_alert_check=make_alert_check(repos, alert_service, now_pkt, last_known),
        on_failure=alert_service.job_failed, clock=now_pkt,
    )
    runner = JobRunner(repos.runs, alert_service.job_failed)
    runner.register(prices_job_spec(engine))
    register_builtin_jobs(
        runner,
        EodCloseDeps(held_symbols=make_held_symbols(repos, last_known, now_pkt),
                     latest_quotes=lambda: engine.latest,
                     save_close=repos.quotes.save_close,
                     save_snapshot=make_networth_snapshot(repos)),
        BackupDeps(database_url=settings.database_url, backup_dir=Path(settings.backup_dir)),
    )
    deps = AppDeps(
        db=handle, repos=repos, engine=engine, runner=runner, alert_service=alert_service,
        router=router, brain=BrainChat(router, repos.chats), http=http, clock=now_pkt,
        limiter=LoginLimiter(), scheduler=AsyncIOScheduler(timezone=PKT),
        start_background=True, last_known=last_known,
        db_monitor=(DbOutageMonitor(handle.ping, lambda: handle.error, alert_service, now_pkt)
                    if settings.database_url else None),
    )
    runner.register(ceo_job_spec(make_ceo(deps)))
    return deps


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings: Settings = app.state.settings
    owned = app.state.deps is None  # we build (and must close) the real collaborators
    if owned:
        configure_logging()
    tasks: list[asyncio.Task] = []
    if owned:
        http = httpx.AsyncClient(timeout=10, follow_redirects=True)
        handle = DbHandle()
        try:
            await connect(handle, settings)
        except Exception as e:  # noqa: BLE001 - start anyway, data marked unavailable
            handle.error = _describe(e)
            log.error("database unavailable at startup: %s", handle.error)
        app.state.deps = build_deps(settings, handle, http)
        if not handle.available and settings.database_url:
            tasks.append(asyncio.create_task(_retry_connect(handle, settings), name="db-retry"))
    deps: AppDeps = app.state.deps
    if deps.start_background:
        if deps.scheduler is not None:
            deps.runner.schedule_all(deps.scheduler)
            deps.scheduler.start()
        tasks.append(asyncio.create_task(deps.engine.run_forever(), name="price-engine"))
        if deps.db_monitor is not None:
            tasks.append(asyncio.create_task(deps.db_monitor.run_forever(), name="db-monitor"))
    try:
        yield
    finally:
        for t in tasks:
            t.cancel()
        for t in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        if deps.scheduler is not None and getattr(deps.scheduler, "running", False):
            deps.scheduler.shutdown(wait=False)
        if owned:
            with contextlib.suppress(Exception):
                await deps.http.aclose()
            with contextlib.suppress(Exception):
                await deps.db.close()


def create_app(settings: Settings, deps: AppDeps | None = None) -> FastAPI:
    app = FastAPI(title="Portfolio Manager", lifespan=lifespan, docs_url=None, redoc_url=None,
                  openapi_url=None)
    app.state.settings = settings
    app.state.deps = deps

    @app.exception_handler(DatabaseUnavailable)
    async def _db_unavailable(request: Request, exc: DatabaseUnavailable):
        return JSONResponse({"detail": "database unavailable", "data_status": "unavailable",
                             "data_error": str(exc)}, status_code=503)

    for module in (routes_auth, routes_health, routes_portfolio, routes_ledger, routes_jobs,
                   routes_chat, routes_alerts, routes_agency):
        app.include_router(module.router)
    if WEB_DIR.is_dir():
        app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
    return app


app = create_app(get_settings())
