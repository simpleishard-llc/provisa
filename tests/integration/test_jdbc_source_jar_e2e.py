# Copyright (c) 2026 Kenneth Stott
# Canary: 581b2a26-ee68-45cf-8edd-b6d15a98fd36
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E: a JDBC source with a jdbc: URL, a driver jar and its class (REQ-2191, amended
2026-11-01), on a self-hosted install: the real sqlite-jdbc driver opened through JPype in
Provisa's JVM -- no Calcite -- read and written in the source's SQL dialect, listed through the
driver's metadata, and checked by Detect, which offers no attach for it."""

# Requirements: REQ-2191

from __future__ import annotations

import asyncio
import sqlite3

import pytest

import provisa.core.settings_catalog  # noqa: F401 -- declares the settings read here
from provisa.core import secrets_providers
from provisa.executor.pool import SourcePool
from provisa.jdbc_source import detect
from tests import maven_jars

# A JVM per process, started once: run in its own pytest process (scripts/test-all).
pytestmark = [pytest.mark.integration, pytest.mark.isolated, pytest.mark.asyncio]


@pytest.fixture(scope="module")
def jar() -> str:
    return str(maven_jars.jar(maven_jars.SQLITE_JDBC))


@pytest.fixture
def hints(jar, tmp_path, monkeypatch) -> dict[str, str]:
    monkeypatch.setattr(secrets_providers, "_many_organisations", lambda: False)
    monkeypatch.setattr("provisa.security.sandbox_egress.held", lambda _org: False)
    db = tmp_path / "shop.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, region TEXT)")
    con.execute("INSERT INTO orders VALUES (1, 'east'), (2, 'west'), (3, 'east')")
    con.commit()
    con.close()
    return {
        "url": f"jdbc:sqlite:{db}",
        "sql_dialect": "sqlite",
        "jdbc_driver_jar": jar,
        "jdbc_driver_class": "org.sqlite.JDBC",
    }


async def test_a_jdbc_url_reads_lists_and_writes_through_the_customers_driver(hints):
    pool = SourcePool()
    await pool.add("shop", "jdbc", "", 0, "", "", "", extra=hints, made_at=0)
    try:
        assert pool.dialect_for("shop") == "sqlite"
        result = await pool.now("a test").execute(
            "shop",
            pool.bound("shop", "SELECT id FROM orders WHERE region = $1 ORDER BY id", ["east"]),
        )
        assert result.rows == [(1,), (3,)]
        driver = pool.now("a test").get("shop")
        assert await driver.table_names("main") == [("orders", None)]
        assert await driver.column_types("main", "orders") == [
            ("id", "INTEGER"),
            ("region", "TEXT"),
        ]
        stream = await driver.open_stream(
            pool.bound("shop", "SELECT id FROM orders ORDER BY id", ())
        )
        assert [await stream.fetch(2), await stream.fetch(2), await stream.fetch(2)] == [
            [(1,), (2,)],
            [(3,)],
            [],
        ]
        insert = pool.bound("shop", "INSERT INTO orders VALUES (4, 'north')", ())
        assert (await pool.now("a test").execute("shop", insert)).rowcount == 1
    finally:
        await pool.close_all()


@pytest.mark.parametrize("run", ["execute", "open_stream"])
async def test_each_write_is_saved_as_it_ends(hints, run):
    """An insert, an update and a delete are each read back from a second connection while the
    source's own is still open."""
    writes = [
        ("INSERT INTO orders VALUES (4, 'north')", (4, "north"), True),
        ("UPDATE orders SET region = 'south' WHERE id = 1", (1, "south"), True),
        ("DELETE FROM orders WHERE id = 2", (2, "west"), False),
    ]
    pool = SourcePool()
    await pool.add("shop", "jdbc", "", 0, "", "", "", extra=hints, made_at=0)
    other = sqlite3.connect(hints["url"].removeprefix("jdbc:sqlite:"))
    try:
        driver = pool.now("a test").get("shop")
        for text, row, there in writes:
            await getattr(driver, run)(pool.bound("shop", text, ()))
            assert (row in other.execute("SELECT id, region FROM orders").fetchall()) is there, text
    finally:
        other.close()
        await pool.close_all()


async def test_a_row_another_connection_adds_is_in_the_next_read(hints):
    """In WAL mode a transaction reads from the snapshot its first read took, so a source that
    kept one open would never see the row."""
    pool = SourcePool()
    other = sqlite3.connect(hints["url"].removeprefix("jdbc:sqlite:"))
    try:
        assert other.execute("PRAGMA journal_mode = WAL").fetchone() == ("wal",)
        await pool.add("shop", "jdbc", "", 0, "", "", "", extra=hints, made_at=0)
        handles = pool.now("a test")
        count = pool.bound("shop", "SELECT count(*) FROM orders", ())
        assert (await handles.execute("shop", count)).rows == [(3,)]
        other.execute("INSERT INTO orders VALUES (4, 'north')")
        other.commit()
        assert (await handles.execute("shop", count)).rows == [(4,)]
    finally:
        other.close()
        await pool.close_all()


async def test_detect_runs_through_the_driver_and_offers_no_attach(hints):
    from provisa.federation.engine import build_duckdb_engine

    engine = build_duckdb_engine().complete_reach()
    checks = {c.capability: c for c in await detect.detect(hints, "", "", engine)}
    assert not checks["attach"].passed
    assert checks["attach"].reason == "a jdbc URL never attaches"
    for capability in ("predicate", "join", "aggregate", "key_range"):
        assert checks[capability].passed, checks[capability].reason


async def test_a_bulk_load_through_the_driver_is_whole_or_not_at_all(hints):  # REQ-586
    from tests.integration.bulk_load_checks import load_and_fail

    pool = SourcePool()
    await pool.add("shop", "jdbc", "", 0, "", "", "", extra=hints, made_at=0)
    try:
        # A key the load holds twice.
        await load_and_fail(pool, "shop", "main", "orders", ("id", "region"), ["100", "x"])
    finally:
        await pool.close_all()


@pytest.mark.parametrize("run", ["execute", "open_stream"])
async def test_an_error_of_the_customers_driver_is_told_without_the_value(hints, run):
    """REQ-2087: what the driver raises is a Java class; it is told as any database's error is."""
    from jpype import dbapi2

    pool = SourcePool()
    await pool.add("shop", "jdbc", "", 0, "", "", "", extra=hints, made_at=0)
    try:
        driver = pool.now("a test").get("shop")
        insert = pool.bound("shop", "INSERT INTO orders SELECT id, region FROM orders", ())
        with pytest.raises(dbapi2.Error) as raised:
            await getattr(driver, run)(insert)
        assert str(raised.value) == (
            'duplicate key value violates a unique constraint of relation "orders"'
        )
    finally:
        await pool.close_all()


@pytest.mark.parametrize("read", ["execute", "open_stream"])
async def test_a_request_that_ends_early_cancels_its_statement(hints, read):
    """REQ-2282, REQ-1905: the customer's driver is told to cancel, so the statement is over, and
    the source's one connection is free for the next, long before it would have finished."""
    from provisa.core.connection_loop import connection_loop

    counting = (
        "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 2000000000) "
        "SELECT count(*) FROM n"
    )
    pool = SourcePool()
    await pool.add("shop", "jdbc", "", 0, "", "", "", extra=hints, made_at=0)
    handles = pool.now("a test")
    driver = handles.get("shop")
    try:

        def cut() -> None:
            with connection_loop() as loop, pytest.raises(TimeoutError):
                loop.run(getattr(driver, read)(pool.bound("shop", counting, ())), timeout=2)

        await asyncio.wait_for(asyncio.to_thread(cut), 20)
        rows = await asyncio.wait_for(
            handles.execute("shop", pool.bound("shop", "SELECT count(*) FROM orders", ())), 20
        )
        assert rows.rows == [(3,)]
    finally:
        await pool.close_all()
