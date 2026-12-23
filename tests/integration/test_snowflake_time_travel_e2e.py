# Copyright (c) 2026 Kenneth Stott
# Canary: 0b8f6e47-52da-4c19-8a3e-d97c14f0b26a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-844, REQ-372 (amended 2026-12-15), against a live Snowflake account: a view materialized on
Snowflake, refreshed twice, is read as recorded at its first refresh, and a source table, changed,
as it was before the change; a time before either's history is refused by name, a view's own before
its last definition's first rows included. A refresh is one version however it lands. The run's own
database holds all of it, and is dropped after and read back gone."""

# Requirements: REQ-372, REQ-844

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from sqlglot import exp

from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.schema_gen import SchemaInput
from provisa.mv.bitemporal import request_as_of
from provisa.mv.models import MVDefinition, MVStatus
from provisa.mv.registry import MVRegistry
from provisa.transpiler.router import Route, RouteDecision
from tests.helpers import build_through_a_stand_in_pipeline, hold_registered_tables
from tests.integration.live_teardown import run_every, run_name
from tests.region_launch import EU_US, region_launch  # noqa: F401

_ENV = ("SNOWFLAKE_ACCOUNT", "SNOWFLAKE_USER", "SNOWFLAKE_PASSWORD")
pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio,
    # A live cloud warehouse: the warehouse lane only, where its credentials load (a missing one
    # fails that lane's credential check). Never a skip in the default lanes.
    pytest.mark.requires_warehouse,
]

_DB = run_name("PROVISA_TIME_TRAVEL").upper()  # the run's own (REQ-254)
_BASE = f'"{_DB}"."src"."orders"'
_LONG_AGO = "2020-01-01T00:00:00"


def _warehouse() -> str:
    return os.environ.get("SNOWFLAKE_WAREHOUSE", "COMPUTE_WH")


@pytest.fixture(scope="module", autouse=True)
def _warehouse_left_as_found():
    """The warehouse is suspended again after the module, unless it was running before (REQ-254)."""
    from tests.integration.snowflake_warehouse import warehouse_in_use

    with warehouse_in_use(_warehouse()):
        yield


@pytest.fixture
def account():
    """A connection to the account, the run's database made on it with one table of two rows."""
    import snowflake.connector as sf

    conn = sf.connect(
        account=os.environ["SNOWFLAKE_ACCOUNT"],
        user=os.environ["SNOWFLAKE_USER"],
        password=os.environ["SNOWFLAKE_PASSWORD"],
        warehouse=_warehouse(),
    )
    try:
        _run(conn, f"CREATE DATABASE {_DB}")
        _run(conn, f'CREATE SCHEMA "{_DB}"."src"')
        _run(conn, f'CREATE TABLE {_BASE} ("id" INT, "amount" INT)')
        _run(conn, f"INSERT INTO {_BASE} VALUES (1, 10), (2, 20)")
        yield conn
    finally:
        from tests.integration.snowflake_warehouse import drop_database

        run_every(
            [
                (f"drop database {_DB}", lambda: drop_database(conn, _DB)),
                ("close the connection", conn.close),
            ]
        )


def _run(conn, sql: str) -> list[tuple]:
    cur = conn.cursor()
    try:
        cur.execute(sql)
        return cur.fetchall()
    finally:
        cur.close()


async def _between(conn) -> str:
    """A time after everything done so far and before everything done next, by Snowflake's clock."""
    await asyncio.sleep(2)
    [(now,)] = _run(conn, "SELECT DATE_PART(EPOCH_MILLISECOND, CURRENT_TIMESTAMP())")
    await asyncio.sleep(2)
    at = datetime.fromtimestamp(int(now) / 1000, timezone.utc)
    return at.replace(tzinfo=None).isoformat(timespec="milliseconds")


def _change(conn) -> None:
    _run(conn, f'UPDATE {_BASE} SET "amount" = 11 WHERE "id" = 1')
    _run(conn, f"INSERT INTO {_BASE} VALUES (3, 30)")


@pytest.fixture
def orders(account, monkeypatch, control_plane, region_launch):  # noqa: F811
    """The view ``sales.orders`` stored on Snowflake: its SELECT (``select[0]``), its refresh, and
    its rows as recorded at a time."""
    from provisa.federation.engine import build_snowflake_engine
    from provisa.federation.execution_auth import run_as_system
    from provisa.federation.runtime import EngineRuntime
    from provisa.mv import refresh as refresh_module
    from provisa.mv.warehouse_travel import read_view_versions, require_view_history

    region_launch(EU_US, requested="eu")
    monkeypatch.setenv(
        "PROVISA_ENGINE_URL",
        f"snowflake://{quote(os.environ['SNOWFLAKE_USER'], safe='')}:"
        f"{quote(os.environ['SNOWFLAKE_PASSWORD'], safe='')}@{os.environ['SNOWFLAKE_ACCOUNT']}"
        f"/{_DB}?warehouse={_warehouse()}",
    )
    select = [f'SELECT "id", "amount" FROM {_BASE}']
    build_through_a_stand_in_pipeline(monkeypatch, lambda _mv: select[0])
    hold_registered_tables(monkeypatch, "base")
    monkeypatch.setattr(refresh_module, "started_definition", lambda mv: mv.definition)
    db = control_plane.org()
    state = SimpleNamespace(
        tenant_db=db,
        view_sql_map={"sales.orders": "SELECT id, amount FROM base"},
        mv_registry=MVRegistry(),
        source_catalogs={},
        source_types={},
        tables=[],
    )
    engine = EngineRuntime(build_snowflake_engine(), state)
    state.federation_engine = engine
    mv = MVDefinition(
        id="view-sales.orders",
        source_tables=[],
        target_catalog=_DB,
        target_schema="mv",
        target_table="orders",
        sql="SELECT id, amount FROM base",
        semantic_sql="SELECT id, amount FROM base",
        view_schema="sales",
        view_table="orders",
    )
    state.mv_registry.register(mv)

    async def read(at: str) -> list[tuple]:
        tree = exp.select("id", "amount").from_(
            exp.table_("orders", db="sales", catalog="__derived__", quoted=True)
        )
        tree = read_view_versions(tree, state, request_as_of(None, at))
        await require_view_history(tree, state)
        result = await run_as_system(engine, engine.physical_tree(tree, generated=False), "t")
        return sorted((int(i), int(a)) for i, a in result.rows)

    async def refresh(*, fails: bool = False) -> None:
        await refresh_module.refresh_mv(engine, mv, state.mv_registry, ledger=db)
        assert mv.status == (MVStatus.STALE if fails else MVStatus.FRESH), mv.last_error

    def redefine(sql: str, build: str) -> None:
        mv.sql = mv.semantic_sql = sql
        mv.settled = None  # as a save registers it
        select[0] = build

    yield SimpleNamespace(refresh=refresh, redefine=redefine, read=read, engine=engine)
    engine.close()


_STORED = f'"{_DB}"."mv"."orders"'
_COLUMNS = [("id", "integer"), ("amount", "integer")]


def _tables(conn) -> list[str]:
    return [t[1] for t in _run(conn, f'SHOW TABLES IN SCHEMA "{_DB}"."mv"')]


async def test_a_view_refreshed_twice_is_read_at_its_first_refresh(account, orders, monkeypatch):
    from provisa.federation import snowflake_store

    read = orders.read
    await orders.refresh()
    first = await _between(account)
    _change(account)
    await orders.refresh()

    stored = f'SELECT "id", "amount" FROM {_STORED} ORDER BY 1'
    assert _run(account, stored) == [(1, 11), (2, 20), (3, 30)]
    types = f'SELECT DISTINCT SYSTEM$TYPEOF("amount") FROM {_STORED}'
    assert "NUMBER" in _run(account, types)[0][0]
    assert await read(first) == [(1, 10), (2, 20)]
    assert await read(await _between(account)) == [(1, 11), (2, 20), (3, 30)]
    with pytest.raises(ValueError, match="orders keeps its history for"):
        await read(_LONG_AGO)

    # As the event loop lands it, rows past one statement's binds: one version still.
    before = await _between(account)
    monkeypatch.setattr(snowflake_store, "_BIND_CAP", 4)
    many = [{"id": i, "amount": i} for i in range(5)]
    await orders.engine.persist_mv_table(
        schema="mv", table="orders", columns=_COLUMNS, rows=many, persist="replace"
    )
    assert await read(await _between(account)) == [(i, i) for i in range(5)]
    assert await read(before) == [(1, 11), (2, 20), (3, 30)]
    assert _tables(account) == ["orders"]


async def test_a_redefined_views_history_begins_with_its_own_first_rows(account, orders):
    """A first build that fails, of a view never built and of a redefinition, leaves no version: a
    time before the first rows of the definition of now is refused, never answered empty or with
    another definition's rows."""
    from provisa.mv.view_rebuild import ViewBeingRebuilt

    _run(account, f"DELETE FROM {_BASE}")
    _run(account, f"INSERT INTO {_BASE} VALUES (3, 30)")
    before: list[str] = []
    for over in (2, 4):
        # The row of id 1 divides by zero: the statement is sound, and its rows fail to fill.
        orders.redefine(
            f"SELECT id, {over} / (id - 1) AS amount FROM base",
            f'SELECT "id", {over} / ("id" - 1) AS "amount" FROM {_BASE}',
        )
        _run(account, f"INSERT INTO {_BASE} VALUES (1, 10)")
        await orders.refresh(fails=True)
        before.append(await _between(account))
        assert _tables(account) == (["orders"] if over == 4 else [])
        for at in before:
            with pytest.raises(ViewBeingRebuilt, match="orders"):
                await orders.read(at)
        _run(account, f'DELETE FROM {_BASE} WHERE "id" = 1')
        await orders.refresh()
        for at in before:
            with pytest.raises(ValueError, match="orders.*redefined"):
                await orders.read(at)
        built = await _between(account)
        assert await orders.read(built) == [(3, over // 2)]
        before.append(built)
    assert _tables(account) == ["orders"]


async def test_an_upsert_and_a_batch_of_changes_are_one_version_each(account, orders):
    engine = orders.engine
    table: dict = {"schema": "mv", "table": "orders", "columns": _COLUMNS}
    await engine.reconcile_mv_table(**table, pk_columns=["id"])
    rows = [{"id": i, "amount": 0} for i in range(5)]
    await engine.persist_mv_table(**table, rows=rows, persist="upsert", pk_columns=["id"])

    async def versions(change) -> list[tuple[int, int]]:
        """The rows and the total of the table at each tenth of a second across ``change``."""
        start = datetime.fromisoformat(await _between(account))
        await change
        end = datetime.fromisoformat(await _between(account))
        reads = []
        while start < end:
            at = f"'{start.isoformat(timespec='milliseconds')}+00:00'::TIMESTAMP_TZ"
            reads.append(
                f"SELECT '{start.isoformat()}' AS t, COUNT(*) AS n, SUM(\"amount\") AS s "
                f"FROM {_STORED} AT (TIMESTAMP => {at})"
            )
            start += timedelta(milliseconds=100)
        seen = _run(account, " UNION ALL ".join(reads) + " ORDER BY t")
        return list(dict.fromkeys((int(n), int(total)) for _, n, total in seen))

    rows = [{"id": i % 5, "amount": 100 + i // 5} for i in range(10)]  # each key twice
    upsert = engine.persist_mv_table(**table, rows=rows, persist="upsert", pk_columns=["id"])
    assert await versions(upsert) == [(5, 0), (5, 505)]

    events = [
        SimpleNamespace(operation="delete", row={"id": 0}),
        SimpleNamespace(operation="update", row={"id": 1, "amount": 200}),
        SimpleNamespace(operation="update", row={"id": 2, "amount": 101}),  # as it is
        SimpleNamespace(operation="insert", row={"id": 7, "amount": 300}),
        SimpleNamespace(operation="insert", row={"id": 8, "amount": 1}),
    ]
    applied: list[dict] = []

    async def apply() -> None:
        applied.append(await engine.apply_cdc_events(**table, pk_columns=["id"], events=events))

    assert await versions(apply()) == [(5, 505), (6, 101 * 3 + 200 + 300 + 1)]
    assert applied == [{"upsert": 3, "delete": 1, "unchanged": [2]}]
    assert _tables(account) == ["orders"]


async def test_a_source_table_is_read_as_it_was_before_a_change(account):
    from provisa.executor.pool import SourcePool
    from provisa.mv.time_travel import read_snapshots
    from provisa.mv.warehouse_travel import settle_sources, source_reads

    ctx = build_context(
        SchemaInput(
            tables=[
                {
                    "id": 1,
                    "source_id": "sf",
                    "domain_id": "sales",
                    "schema_name": "src",
                    "table_name": "orders",
                    "write_ops": [],
                    "write_returns_rows": False,
                    "write_refused_forms": [],
                    "columns": [{"column_name": c, "visible_to": ["r"]} for c in ("id", "amount")],
                }
            ],
            relationships=[],
            column_types={
                1: [
                    ColumnMetadata(c, data_type="integer", is_nullable=True)
                    for c in ("id", "amount")
                ]
            },
            naming_rules=[],
            role={"id": "r", "description": "t", "capabilities": [], "domain_access": ["*"]},
            domains=[{"id": "sales", "description": "Sales"}],
            source_types={"sf": "snowflake"},
        )
    )
    meta = next(iter(ctx.tables.values()))
    pool = SourcePool()
    await pool.add(
        source_id="sf",
        source_type="snowflake",
        host=os.environ["SNOWFLAKE_ACCOUNT"],
        port=443,
        database=_DB,
        user=os.environ["SNOWFLAKE_USER"],
        password=os.environ["SNOWFLAKE_PASSWORD"],
        extra={"account": os.environ["SNOWFLAKE_ACCOUNT"], "warehouse": _warehouse()},
        made_at=0,
    )
    pools = pool.now("a test")
    state = SimpleNamespace(source_pools=pools)
    direct = RouteDecision(route=Route.DIRECT, source_id="sf", dialect="snowflake", reason="t")

    async def read(at: str) -> list[tuple]:
        from provisa.compiler.sql_rewrite import strip_catalog_tree

        table = exp.table_(
            meta.table_name,
            db=meta.schema_name,
            catalog=meta.catalog_name,
            quoted=True,
            alias="o",
        )
        tree = exp.select("id", "amount").from_(table)
        tree = read_snapshots(tree, ctx, request_as_of(None, at))
        before = [(m, t.copy()) for m, t in source_reads(tree, ctx)]
        assert await settle_sources(before, tree, direct, state, ctx)
        result = await pools.execute("sf", pools.bound("sf", strip_catalog_tree(tree), ()))
        return sorted((int(i), int(a)) for i, a in result.rows)

    try:
        first = await _between(account)
        _change(account)
        assert await read(first) == [(1, 10), (2, 20)]
        assert await read(await _between(account)) == [(1, 11), (2, 20), (3, 30)]
        with pytest.raises(ValueError, match=r"src\.orders keeps its history for"):
            await read(_LONG_AGO)
    finally:
        await pool.close_all()
