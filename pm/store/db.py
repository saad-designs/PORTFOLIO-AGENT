"""Postgres access: async pool, migrations, connection helper."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from psycopg import AsyncConnection, OperationalError
from psycopg_pool import AsyncConnectionPool, PoolClosed, PoolTimeout

log = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_MIGRATE_LOCK_KEY = 7_302_001  # arbitrary app-specific advisory lock id


class DatabaseUnavailable(RuntimeError):
    """The database could not be reached (down, wrong URL, out of connections)."""


# Errors that mean "the database is unreachable right now" (as opposed to bad data / bugs).
DB_ERRORS: tuple[type[BaseException], ...] = (DatabaseUnavailable, OperationalError)


class Database:
    def __init__(self, url: str, min_size: int = 1, max_size: int = 4,
                 checkout_timeout: float = 8, timezone: str = "UTC"):
        self._url = url
        self._pool = AsyncConnectionPool(
            url,
            min_size=min_size,
            max_size=max_size,
            open=False,
            timeout=checkout_timeout,  # fail fast instead of the 30s default
            max_idle=120,  # retire idle connections before Supabase drops them
            check=AsyncConnectionPool.check_connection,  # discard dead connections at checkout
            # prepare_threshold=None: compatible with transaction-mode poolers
            kwargs={"prepare_threshold": None, "options": f"-c timezone={timezone}"},
        )

    async def open(self) -> None:
        try:
            await self._pool.open(wait=True, timeout=10)
        except Exception as exc:
            try:
                await self._pool.close(timeout=1)
            except Exception:
                pass
            raise DatabaseUnavailable(f"cannot connect to database: {exc}") from exc

    async def close(self) -> None:
        await self._pool.close()

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[AsyncConnection]:
        """Pooled connection; one transaction, committed on clean exit, rolled back on error."""
        try:
            async with self._pool.connection() as conn:
                yield conn
        except (PoolTimeout, PoolClosed) as exc:
            # pool-level failures (checkout timeout, closed pool) mean the DB is unreachable
            raise DatabaseUnavailable(f"no database connection available: {exc}") from exc

    async def ping(self) -> bool:
        try:
            async with self.connection() as conn:
                cur = await conn.execute("select 1")
                return (await cur.fetchone())[0] == 1
        except Exception:
            return False

    async def migrate(self) -> None:
        files = sorted(MIGRATIONS_DIR.glob("*.sql"), key=lambda p: p.name)
        async with self.connection() as conn:
            await conn.execute("select pg_advisory_xact_lock(%s)", (_MIGRATE_LOCK_KEY,))
            await conn.execute("create schema if not exists pm")
            await conn.execute(
                "create table if not exists pm.schema_migrations ("
                "filename text primary key, applied_at timestamptz not null default now())"
            )
            cur = await conn.execute("select filename from pm.schema_migrations")
            applied = {r[0] for r in await cur.fetchall()}
        for path in files:
            if path.name in applied:
                continue
            sql = path.read_text(encoding="utf-8")
            async with self.connection() as conn:
                # lock is per-transaction, so re-take it and re-check before applying
                await conn.execute("select pg_advisory_xact_lock(%s)", (_MIGRATE_LOCK_KEY,))
                cur = await conn.execute(
                    "select 1 from pm.schema_migrations where filename = %s", (path.name,)
                )
                if await cur.fetchone():
                    continue
                await conn.execute(sql)
                await conn.execute(
                    "insert into pm.schema_migrations (filename) values (%s)", (path.name,)
                )
            log.info("applied migration %s", path.name)
