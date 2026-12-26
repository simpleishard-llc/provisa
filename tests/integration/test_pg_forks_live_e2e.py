# Copyright (c) 2026 Kenneth Stott
# Canary: 675f2a7b-d9cf-4f66-bce6-1ddbb45131ae
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E (REQ-2488): YugabyteDB and Greenplum are read live, in place, through the PostgreSQL
connectors -- DuckDB's PostgreSQL scanner on the DuckDB engine, postgres_fdw on the PostgreSQL
engine -- against each real database (docker-compose.test.yml).

For each fork, on each engine, through the engine's own runtime and the connector it registers:
the rows read back; a filter reaches the fork (the scanner's own ``Filters:``, postgres_fdw's
``Remote SQL``); a join with a PostgreSQL source answers; and a write, which takes the fork's
native driver as a PostgreSQL write does, is seen by the next read with nothing refreshed -- no
copy is made. One test per fork: each brings up its own heavy database once (conftest).

The PostgreSQL source and the PostgreSQL engine are one embedded PostgreSQL with the FDW bundle
staged (tests/embedded_pg.py); postgres_fdw there reaches the fork at the host's published port.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Iterator
from types import SimpleNamespace

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]

asyncpg = pytest.importorskip("asyncpg")

from provisa.compiler.naming import live_view_schema  # noqa: E402
from provisa.core.models import Source, SourceType  # noqa: E402
from provisa.core.sync_pool import SOURCE_POOL_MAX  # noqa: E402
from provisa.executor.pool import SourcePool  # noqa: E402
from provisa.executor.writable import WritePath, resolve_write_path  # noqa: E402
from provisa.federation.duckdb_runtime import DuckDBFederationRuntime  # noqa: E402
from provisa.federation.engine import build_duckdb_engine, build_pg_engine  # noqa: E402
from provisa.federation.pg_runtime import PgFederationRuntime  # noqa: E402
from provisa.federation.strategy import Strategy, federate  # noqa: E402
from tests.bound_statements import duck, pg  # noqa: E402
from tests.embedded_pg import DATABASE, PASSWORD, ROLE, LocalPostgres, start_local_postgres  # noqa: E402

_WIDGETS = [(1, 10, "bolt"), (2, 20, "nut"), (3, 10, "gear")]
_CUSTOMERS = [(10, "acme"), (20, "globex")]
_JOINED = [(1, "acme"), (2, "globex"), (3, "acme")]
_MANY = 50_000
_MANY_SUM = _MANY * (_MANY + 1) // 2


@pytest.fixture(scope="module")
def local_pg() -> Iterator[LocalPostgres]:
    """The PostgreSQL source (``remote_pg.customers``) and the PostgreSQL engine, in one."""
    server = start_local_postgres(fdws=True)

    async def seed() -> None:
        conn = await asyncpg.connect(dsn=server.dsn())
        try:
            await conn.execute("CREATE SCHEMA IF NOT EXISTS remote_pg")
            await conn.execute("DROP TABLE IF EXISTS remote_pg.customers")
            await conn.execute("CREATE TABLE remote_pg.customers(id int PRIMARY KEY, name text)")
            await conn.executemany("INSERT INTO remote_pg.customers VALUES ($1, $2)", _CUSTOMERS)
        finally:
            await conn.close()

    asyncio.run(seed())
    yield server
    server.stop()


def _fork(stype: str) -> dict:
    """How the test reaches the fork's container, as docker-compose.test.yml publishes it."""
    if stype == "yugabytedb":
        return {
            "host": "127.0.0.1",
            "port": int(os.environ["YUGABYTEDB_PORT"]),
            "database": "yugabyte",
            "username": "yugabyte",
            "password": "yugabyte",
        }
    # Superuser gpadmin, trust auth (no password), default db postgres.
    return {
        "host": "127.0.0.1",
        "port": int(os.environ["GREENPLUM_PORT"]),
        "database": "postgres",
        "username": "gpadmin",
        "password": "",
    }


async def _fork_connect(stype: str) -> asyncpg.Connection:
    # The fork's healthcheck passes before it takes every connection; ride out the warm-up.
    f = _fork(stype)
    last: Exception | None = None
    for _ in range(30):
        try:
            return await asyncpg.connect(
                host=f["host"],
                port=f["port"],
                database=f["database"],
                user=f["username"],
                password=f["password"],
            )
        except (asyncpg.PostgresError, OSError) as e:  # not-ready / connection-refused
            last = e
            await asyncio.sleep(2)
    raise RuntimeError(f"{stype} never accepted a connection: {last!r}")


async def _seed_fork(stype: str) -> None:
    conn = await _fork_connect(stype)
    try:
        await conn.execute("DROP TABLE IF EXISTS public.widgets")
        await conn.execute(
            "CREATE TABLE public.widgets (id int PRIMARY KEY, customer_id int, name text)"
        )
        await conn.executemany("INSERT INTO public.widgets VALUES ($1, $2, $3)", _WIDGETS)
        # Enough rows, analyzed, for the scanner's page-split read and postgres_fdw's sampled
        # ANALYZE at attach: neither runs on a three-row table.
        await conn.execute("DROP TABLE IF EXISTS public.many")
        await conn.execute("CREATE TABLE public.many (id int PRIMARY KEY, label text)")
        await conn.execute(
            f"INSERT INTO public.many SELECT g, 'n' || g FROM generate_series(1, {_MANY}) g"
        )
        await conn.execute("ANALYZE public.many")
    finally:
        await conn.close()


async def _fork_facts(stype: str) -> dict:
    """What the fork reports of itself and of ``public.many``: its version, the pages and rows its
    catalog holds for the table (the scanner splits a read by those pages)."""
    conn = await _fork_connect(stype)
    try:
        row = await conn.fetchrow(
            "SELECT version() AS version, c.relpages, c.reltuples FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE c.relname = 'many' AND n.nspname = 'public'"
        )
        return dict(row)
    finally:
        await conn.close()


async def _ctid_is_not_a_row_address(stype: str) -> None:
    """Why neither connector writes a fork upstream: both update and delete a remote row by its
    ctid. YugabyteDB refuses the column; a Greenplum ctid is its segment's own, so with more than
    one segment the same ctid names a row on each."""
    conn = await _fork_connect(stype)
    try:
        if stype == "yugabytedb":
            with pytest.raises(asyncpg.PostgresError, match="ctid"):
                await conn.fetch("SELECT ctid FROM public.many WHERE id = 1")
            return
        segments = await conn.fetchval(
            "SELECT count(*) FROM gp_segment_configuration WHERE content >= 0 AND role = 'p'"
        )
        repeats = await conn.fetchval(
            "SELECT count(*) - count(DISTINCT ctid::text) FROM public.many"
        )
        assert repeats > 0 or segments == 1, (segments, repeats)
    finally:
        await conn.close()


async def _drop_fork_table(stype: str) -> None:
    conn = await _fork_connect(stype)
    try:
        await conn.execute("DROP TABLE IF EXISTS public.widgets")
        await conn.execute("DROP TABLE IF EXISTS public.many")
    finally:
        await conn.close()


def _duck_source(sid: str, stype: str, conn: dict, schema: str, table: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=sid,
        catalog=sid,
        type=SimpleNamespace(value=stype),
        host=conn["host"],
        port=conn["port"],
        database=conn["database"],
        username=conn["username"],
        password=conn["password"] or None,
        schema_name=schema,
        table_name=table,
        path=None,
        federation_hints={},
        max_live_concurrency=None,  # REQ-1909: a source always carries its cap; none here
        pool_max=SOURCE_POOL_MAX,  # REQ-1909: every Source carries its pool_max (model default)
    )


def _pg_source(sid: str, stype: str, conn: dict, schema: str, table: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=sid,
        catalog=sid,
        type=SimpleNamespace(value=stype),
        host=conn["host"],
        port=conn["port"],
        database=conn["database"],
        username=conn["username"],
        password=conn["password"],
        federation_hints={"schema": schema},
        schema_name=schema,
        table_name=table,
    )


def _local(server: LocalPostgres) -> dict:
    return {
        "host": "127.0.0.1",
        "port": server.port,
        "database": DATABASE,
        "username": ROLE,
        "password": PASSWORD,
    }


async def _write_through_native_driver(stype: str, sql: str) -> None:
    """A write as Provisa makes one to a fork: its native driver, the route a PostgreSQL write
    takes (``resolve_write_path``)."""
    f = _fork(stype)
    pool = SourcePool()
    await pool.add(
        source_id=f"w-{stype}",
        source_type=stype,
        host=f["host"],
        port=f["port"],
        database=f["database"],
        user=f["username"],
        password=f["password"],
        made_at=0,
    )
    try:
        await pool.now("a test").get(f"w-{stype}").execute_in_one_transaction([(sql, {})])
    finally:
        await pool.close_all()


async def _engine_plan(server: LocalPostgres, sql: str) -> str:
    conn = await asyncpg.connect(dsn=server.dsn())
    try:
        return "\n".join(r[0] for r in await conn.fetch(sql))
    finally:
        await conn.close()


def _plan(rows: list) -> str:
    return "\n".join(str(r[-1]) for r in rows)


async def _on_duckdb(stype: str, server: LocalPostgres, tmp_path) -> None:
    engine = build_duckdb_engine()
    fork_src = _duck_source(f"dk-{stype}", stype, _fork(stype), "public", "widgets")
    pg_src = _duck_source("dk-pg", "postgresql", _local(server), "remote_pg", "customers")
    rt = DuckDBFederationRuntime(materialize_dsn=f"duckdb:///{tmp_path / f'{stype}.duckdb'}")
    rt.attach_source(fork_src)
    rt.attach_source(pg_src)
    fork_rel, pg_rel = rt._phys_name(fork_src), rt._phys_name(pg_src)

    # Reads.
    read = rt.run_sync(duck(f"SELECT id, customer_id, name FROM {fork_rel} ORDER BY id"))
    assert [tuple(r) for r in read.rows] == _WIDGETS

    # A filter reaches the fork: the scanner carries it, and no filter runs above the scan.
    explained = _plan(
        rt.run_sync(duck(f"EXPLAIN SELECT id, name FROM {fork_rel} WHERE id = 2")).rows
    )
    assert "Postgres Scan" in explained, explained
    assert "Filters: id = 2" in explained, explained
    assert "─ Filter ─" not in explained, explained
    one = rt.run_sync(duck(f"SELECT id, name FROM {fork_rel} WHERE id = 2"))
    assert [tuple(r) for r in one.rows] == [(2, "nut")]

    # A join with a PostgreSQL source.
    joined = rt.run_sync(
        duck(
            f"SELECT w.id, c.name FROM {fork_rel} w JOIN {pg_rel} c ON w.customer_id = c.id "
            "ORDER BY w.id"
        )
    )
    assert [tuple(r) for r in joined.rows] == _JOINED

    # A write takes the native driver, as PostgreSQL's does, and the next read sees it: no copy.
    assert resolve_write_path(stype, engine) is resolve_write_path("postgresql", engine)
    assert resolve_write_path(stype, engine) is WritePath.NATIVE
    await _write_through_native_driver(stype, "INSERT INTO public.widgets VALUES (4, 20, 'cog')")
    after = rt.run_sync(duck(f"SELECT id, name FROM {fork_rel} WHERE id = 4"))
    assert [tuple(r) for r in after.rows] == [(4, "cog")]
    await _write_through_native_driver(stype, "DELETE FROM public.widgets WHERE id = 4")
    gone = rt.run_sync(duck(f"SELECT count(*) FROM {fork_rel}"))
    assert gone.rows[0][0] == len(_WIDGETS)

    # A large table read as the scanner reads PostgreSQL's: split by pages where the fork's
    # catalog gives pages (one page a task here, the most tasks it makes), whole where it does not.
    facts = await _fork_facts(stype)
    rt.run_sync(duck("SET GLOBAL pg_pages_per_task = 1"))
    many_src = _duck_source(f"dk-{stype}-many", stype, _fork(stype), "public", "many")
    rt.attach_source(many_src)
    many_rel = rt._phys_name(many_src)
    whole = rt.run_sync(duck(f"SELECT count(*), sum(id) FROM {many_rel}"))
    assert tuple(whole.rows[0]) == (_MANY, _MANY_SUM), facts
    part = rt.run_sync(duck(f"SELECT count(*) FROM {many_rel} WHERE id BETWEEN 100 AND 199"))
    assert part.rows[0][0] == 100, facts


async def _on_postgres(stype: str, server: LocalPostgres) -> None:
    engine = build_pg_engine()
    fork_src = _pg_source(f"pg-{stype}", stype, _fork(stype), "public", "widgets")
    pg_src = _pg_source("pg-pg", "postgresql", _local(server), "remote_pg", "customers")
    rt = PgFederationRuntime(engine_dsn=server.dsn())
    try:
        rt.attach_source(fork_src)
        rt.attach_source(pg_src)
        fork_rel = f'"{live_view_schema(fork_src.catalog, fork_src.schema_name)}"."widgets"'
        pg_rel = f'"{live_view_schema(pg_src.catalog, pg_src.schema_name)}"."customers"'

        read = rt.run_sync(pg(f"SELECT id, customer_id, name FROM {fork_rel} ORDER BY id"))
        assert [tuple(r) for r in read.rows] == _WIDGETS

        # A filter reaches the fork: postgres_fdw sends it in the remote statement. Asked of the
        # engine database itself: the runtime reads a statement through a cursor of its own.
        explained = await _engine_plan(
            server, f"EXPLAIN VERBOSE SELECT id, name FROM {fork_rel} WHERE id = 2"
        )
        assert "Remote SQL:" in explained, explained
        assert "WHERE ((id = 2))" in explained, explained
        one = rt.run_sync(pg(f"SELECT id, name FROM {fork_rel} WHERE id = 2"))
        assert [tuple(r) for r in one.rows] == [(2, "nut")]

        joined = rt.run_sync(
            pg(
                f"SELECT w.id, c.name FROM {fork_rel} w JOIN {pg_rel} c ON w.customer_id = c.id "
                "ORDER BY w.id"
            )
        )
        assert [tuple(r) for r in joined.rows] == _JOINED

        assert resolve_write_path(stype, engine) is resolve_write_path("postgresql", engine)
        assert resolve_write_path(stype, engine) is WritePath.NATIVE
        await _write_through_native_driver(
            stype, "INSERT INTO public.widgets VALUES (4, 20, 'cog')"
        )
        after = rt.run_sync(pg(f"SELECT id, name FROM {fork_rel} WHERE id = 4"))
        assert [tuple(r) for r in after.rows] == [(4, "cog")]
        await _write_through_native_driver(stype, "DELETE FROM public.widgets WHERE id = 4")
        gone = rt.run_sync(pg(f"SELECT count(*) FROM {fork_rel}"))
        assert gone.rows[0][0] == len(_WIDGETS)

        # A large table: attaching it ANALYZEs the foreign table, which samples the fork.
        many_src = _pg_source(f"pg-{stype}-many", stype, _fork(stype), "public", "many")
        rt.attach_source(many_src)
        many_rel = f'"{live_view_schema(many_src.catalog, many_src.schema_name)}"."many"'
        whole = rt.run_sync(pg(f"SELECT count(*), sum(id) FROM {many_rel}"))
        assert tuple(whole.rows[0]) == (_MANY, _MANY_SUM)
    finally:
        rt.close()


def _registered(stype: str) -> Source:
    f = _fork(stype)
    return Source(
        id=f"s-{stype}",
        type=SourceType(stype),
        host=f["host"],
        port=f["port"],
        database=f["database"],
        username=f["username"],
        password=f["password"],
    )


async def _read_live_on_both_engines(stype: str, server: LocalPostgres, tmp_path) -> None:
    for build in (build_duckdb_engine, build_pg_engine):
        assert federate(_registered(stype), build()) is Strategy.VIRTUAL
    await _seed_fork(stype)
    try:
        await _ctid_is_not_a_row_address(stype)
        await _on_duckdb(stype, server, tmp_path)
        await _on_postgres(stype, server)
    finally:
        await _drop_fork_table(stype)


@pytest.mark.requires_yugabytedb
async def test_yugabytedb_is_read_live_on_duckdb_and_postgres(local_pg, tmp_path):
    await _read_live_on_both_engines("yugabytedb", local_pg, tmp_path)


@pytest.mark.requires_greenplum
async def test_greenplum_is_read_live_on_duckdb_and_postgres(local_pg, tmp_path):
    await _read_live_on_both_engines("greenplum", local_pg, tmp_path)
