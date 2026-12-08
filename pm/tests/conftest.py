"""DB test fixtures.

Uses PM_TEST_DATABASE_URL when set (CI); otherwise starts a throwaway Postgres via
`pgserver` (dev-only, not in requirements) when importable; otherwise DB tests skip.
"""
from __future__ import annotations

import os
import shutil
import tempfile
import uuid

import asyncio
import sys

import pytest
import pytest_asyncio

if sys.platform == "win32":  # psycopg async cannot use the default ProactorEventLoop
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


@pytest.fixture(scope="session")
def pm_db_url():
    url = os.environ.get("PM_TEST_DATABASE_URL")
    if url:
        from pm.tests.dbguard import is_safe_test_url

        if not is_safe_test_url(url):
            pytest.skip("PM_TEST_DATABASE_URL is neither local nor a '*test*' database; "
                        "refusing to drop schema pm")
        yield url
        return
    try:
        import pgserver  # type: ignore
    except ImportError:
        pytest.skip("no PM_TEST_DATABASE_URL and pgserver not installed")
    # initdb on Windows fails if the data dir's parent was just created; use a fresh child of TEMP
    tmp = os.path.join(tempfile.gettempdir(), f"pm_pg_{uuid.uuid4().hex[:8]}")
    try:
        server = pgserver.get_server(tmp, cleanup_mode="stop")
    except Exception as exc:  # pragma: no cover
        pytest.skip(f"pgserver could not start: {exc}")
    try:
        yield server.get_uri()
    finally:
        server.cleanup()
        shutil.rmtree(tmp, ignore_errors=True)


@pytest_asyncio.fixture
async def db(pm_db_url):
    import psycopg

    from pm.store.db import Database

    async with await psycopg.AsyncConnection.connect(pm_db_url, autocommit=True) as conn:
        await conn.execute("drop schema if exists pm cascade")
    # the pgserver Windows build ships no tz database, so only the built-in "GMT" is valid there
    tz = "UTC" if os.environ.get("PM_TEST_DATABASE_URL") else "GMT"
    database = Database(pm_db_url, timezone=tz)
    await database.open()
    await database.migrate()
    try:
        yield database
    finally:
        await database.close()
