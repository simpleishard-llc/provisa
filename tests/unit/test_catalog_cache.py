# Copyright (c) 2026 Kenneth Stott
# Canary: 8c1d0f2a-6b4e-4a71-9f3c-2d5e7a9b1c04
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-464: source catalog cache read/write, migrated to SQLAlchemy Core."""

from __future__ import annotations

import types
from unittest.mock import AsyncMock, MagicMock

import pytest

from provisa.core.schema_org import source_catalog_cache
from provisa.discovery.catalog_cache import (
    CachedTable,
    invalidate_source,
    read_cache,
    write_cache,
)
from provisa.transpiler.bind_style import BoundStatement
from tests.bound_statements import Binds, handed
from tests.helpers import RendersTrees
from tests.bound_statements import held_remote


def _pool_with_conn(conn) -> MagicMock:
    """A pool whose acquire() yields the given (async) conn, and conn.transaction() is an async CM."""
    conn.transaction = MagicMock(
        return_value=AsyncMock(
            __aenter__=AsyncMock(return_value=None), __aexit__=AsyncMock(return_value=False)
        )
    )
    pool = MagicMock()
    pool.acquire = MagicMock(
        return_value=AsyncMock(
            __aenter__=AsyncMock(return_value=conn), __aexit__=AsyncMock(return_value=False)
        )
    )
    return pool


def _result(rows) -> MagicMock:
    result = MagicMock()
    result.fetchall.return_value = [MagicMock(_mapping=r) for r in rows]
    return result


# ---------------------------------------------------------------------------
# schema (metadata-authoritative — no raw DDL string)
# ---------------------------------------------------------------------------


class TestSchema:
    def test_table_name(self):
        assert source_catalog_cache.name == "source_catalog_cache"

    def test_primary_key(self):
        pk = {c.name for c in source_catalog_cache.primary_key.columns}
        assert pk == {"source_id", "schema_name", "table_name"}


# ---------------------------------------------------------------------------
# read_cache
# ---------------------------------------------------------------------------


class TestReadCache:
    @pytest.mark.asyncio
    async def test_returns_none_on_empty(self):
        conn = AsyncMock()
        conn.execute_core = AsyncMock(return_value=_result([]))
        result = await read_cache(_pool_with_conn(conn), "src1", "public")
        assert result is None

    @pytest.mark.asyncio
    async def test_returns_cached_tables(self):
        conn = AsyncMock()
        conn.execute_core = AsyncMock(
            return_value=_result(
                [
                    {
                        "source_id": "src1",
                        "schema_name": "public",
                        "table_name": "orders",
                        "column_names": ["id", "amount"],
                        "comment": "All orders",
                        "group_name": None,
                        "indexed_at": None,
                    },
                    {
                        "source_id": "src1",
                        "schema_name": "public",
                        "table_name": "products",
                        "column_names": ["id", "sku"],
                        "comment": None,
                        "group_name": None,
                        "indexed_at": None,
                    },
                ]
            )
        )
        result = await read_cache(_pool_with_conn(conn), "src1", "public")
        assert result is not None
        assert len(result) == 2
        assert result[0].table_name == "orders"
        assert result[0].column_names == ["id", "amount"]
        assert result[0].comment == "All orders"
        assert result[1].comment is None

    @pytest.mark.asyncio
    async def test_filters_by_source_and_schema(self):
        conn = AsyncMock()
        conn.execute_core = AsyncMock(return_value=_result([]))
        await read_cache(_pool_with_conn(conn), "my-source", "sales")
        stmt = conn.execute_core.await_args.args[0]
        compiled = str(stmt.compile(compile_kwargs={"literal_binds": True}))
        assert "my-source" in compiled
        assert "sales" in compiled


# ---------------------------------------------------------------------------
# write_cache
# ---------------------------------------------------------------------------


class TestWriteCache:
    @pytest.mark.asyncio
    async def test_no_op_on_empty(self):
        pool = MagicMock()
        await write_cache(pool, "src1", "public", [])
        assert pool.acquire.call_count == 0

    @pytest.mark.asyncio
    async def test_upserts_each_table(self):
        conn = AsyncMock()
        conn.upsert = AsyncMock()
        tables = [
            CachedTable(
                schema_name="public", table_name="orders", column_names=["id"], comment=None
            ),
            CachedTable(
                schema_name="public",
                table_name="products",
                column_names=["id", "sku"],
                comment="Products",
            ),
        ]
        await write_cache(_pool_with_conn(conn), "src1", "public", tables)
        assert conn.upsert.await_count == 2
        upserted = [c.args[1]["table_name"] for c in conn.upsert.await_args_list]
        assert upserted == ["orders", "products"]


# ---------------------------------------------------------------------------
# invalidate_source
# ---------------------------------------------------------------------------


class TestInvalidateSource:
    @pytest.mark.asyncio
    async def test_executes_delete(self):
        conn = AsyncMock()
        conn.execute_core = AsyncMock()
        await invalidate_source(_pool_with_conn(conn), "src-to-delete")
        conn.execute_core.assert_awaited_once()
        stmt = conn.execute_core.await_args.args[0]
        compiled = str(stmt.compile(compile_kwargs={"literal_binds": True}))
        assert "DELETE" in compiled.upper()
        assert "src-to-delete" in compiled


# ---------------------------------------------------------------------------
# The cache is a state table: written and read through the org's state store
# ---------------------------------------------------------------------------


@pytest.fixture
def stores(control_plane):
    """The org's model store and state store as the product hands them out: one database here,
    two handles, each refusing the other's tables (``core.store_sides``, REQ-1922)."""
    return control_plane.org(holds="model"), control_plane.org(holds="state")


@pytest.mark.asyncio
async def test_indexing_a_source_writes_its_catalog_where_the_search_reads_it(
    stores, monkeypatch, caplog
):
    """Indexing lists a source through the model store and keeps the result in the state store.
    Handed the model store for both, every write was refused -- `source_catalog_cache is a
    state table, use the org's tenant_db` -- logged, and the cache stayed empty for every
    source of every type."""
    import logging
    from types import SimpleNamespace

    from provisa.api.admin import introspect
    from provisa.api.admin.table_search_router import _candidates_from_cache
    from provisa.discovery.catalog_cache import index_source

    model_db, tenant_db = stores

    async def _schemas(source_id, source_type, pools, conn):
        return ["sec"]

    async def _tables(source_id, source_type, schema, pools, conn, state):
        return [SimpleNamespace(name="financial_facts", comment="facts", group=None)]

    async def _columns(source_id, source_type, schema, table, pools, conn):
        return [("cik", "varchar"), ("value", "double")]

    async def _attached(state, source_id):
        return None

    monkeypatch.setattr(introspect, "native_schemas", _schemas)
    monkeypatch.setattr(introspect, "native_tables", _tables)
    monkeypatch.setattr(introspect, "native_columns", _columns)
    monkeypatch.setattr(introspect, "unattached_source", _attached)
    state = SimpleNamespace(tenant_db=tenant_db, model_db=model_db)

    with caplog.at_level(logging.WARNING):
        await index_source("src", model_db, None, None, {"src": "postgresql"}, state)

    assert "write failed" not in caplog.text
    found = await _candidates_from_cache("src", "sec", state)
    assert found is not None
    # REQ-464: the index records the tables; their column names are loaded on first search.
    assert [(c.name, c.columns) for c in found] == [("financial_facts", [])]


@pytest.mark.asyncio
async def test_invalidating_a_source_empties_its_catalog_in_the_state_store(stores):
    from provisa.discovery.catalog_cache import invalidate_source, read_cache, write_cache

    _, tenant_db = stores
    await write_cache(
        tenant_db,
        "src",
        "sec",
        [CachedTable(schema_name="sec", table_name="t", column_names=["a"], comment=None)],
    )
    assert await read_cache(tenant_db, "src", "sec")
    await invalidate_source(tenant_db, "src")
    assert await read_cache(tenant_db, "src", "sec") is None


# ---------------------------------------------------------------------------
# A source the engine attaches is listed through the attach seam, as the form lists it
# ---------------------------------------------------------------------------


class _AttachingEngine(RendersTrees):
    """An engine that lists an attached source through its attach seam (the Register Table
    form's path) and holds NO catalog named after the source: asked for one in SQL, it answers
    as DuckDB did -- `Binder Error: Catalog "test" does not exist!`."""

    dialect = "duckdb"

    def __init__(self, tables_of, *, starting_for: int = 0) -> None:
        self._tables_of = tables_of
        self._starting_for = starting_for
        self.seam_calls: list[str] = []
        self.statements: list[str] = []

    def introspect_tables(self, source, schema_name):
        self.seam_calls.append(schema_name)
        if self._starting_for > 0:
            self._starting_for -= 1
            from provisa.federation.pgwire_replica import SourceStillStartingError

            raise SourceStillStartingError(source.id)
        return self._tables_of(schema_name)

    async def execute_engine(self, statement, **kwargs):
        self.statements.append(self.ran(statement))
        raise RuntimeError('Binder Error: Catalog "test" does not exist!')


class _Executes(RendersTrees):
    """An engine stand-in whose terminal hands ``execute`` the text it runs."""

    dialect = "trino"

    def __init__(self, execute) -> None:
        self._execute = execute

    async def execute_engine(self, statement, **kwargs):
        return await self._execute(self.ran(statement), **kwargs)


class _no_binding:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def _attached_source_arranged(monkeypatch, schemas):
    from types import SimpleNamespace

    from provisa.api.admin import introspect, schema_query
    from provisa.discovery import catalog_cache

    async def _schemas(source_id, source_type, pools, conn):
        return list(schemas)

    async def _no_native(*args):
        return None  # the driver lists nothing: the engine's attach does

    async def _attached(state, source_id):
        return None

    async def _source(source_id):
        return SimpleNamespace(id=source_id)

    monkeypatch.setattr(introspect, "native_schemas", _schemas)
    monkeypatch.setattr(introspect, "native_tables", _no_native)
    monkeypatch.setattr(introspect, "native_columns", _no_native)
    monkeypatch.setattr(introspect, "unattached_source", _attached)
    monkeypatch.setattr(schema_query, "_source_for_introspection", _source)
    # The seam runs inside the org's vault binding (the source's credential is a reference
    # into it); these stand-ins resolve none, so the binding is a no-op here.
    monkeypatch.setattr(catalog_cache, "_seam_bound", _no_binding, raising=False)


@pytest.mark.asyncio
async def test_an_attached_source_is_indexed_through_the_attach_seam(stores, monkeypatch, caplog):
    """The index asked the engine for `"<source>".information_schema.tables`. A native engine
    exposes an attached source as views of its registered tables, never as a catalog named after
    it, so every schema of an AskAmerica source logged `table list failed ... Catalog "test" does
    not exist!` and the source was never indexed."""
    import logging
    from types import SimpleNamespace

    from provisa.discovery.catalog_cache import index_source, read_cache

    model_db, tenant_db = stores
    _attached_source_arranged(monkeypatch, ["sec", "econ"])
    engine = _AttachingEngine(lambda schema: [f"{schema}_facts", f"{schema}_meta"])
    state = SimpleNamespace(tenant_db=tenant_db, catalog_for=lambda sid: sid)

    with caplog.at_level(logging.WARNING):
        await index_source("test", model_db, engine, None, {"test": "govdata"}, state)

    assert "table list failed" not in caplog.text
    assert engine.statements == []  # no catalog SQL for a source listed through its attach
    assert engine.seam_calls == ["sec", "econ"]
    sec = await read_cache(tenant_db, "test", "sec")
    assert sec is not None and [t.table_name for t in sec] == ["sec_facts", "sec_meta"]
    assert await read_cache(tenant_db, "test", "econ")


@pytest.mark.asyncio
async def test_a_source_that_is_still_starting_is_indexed_when_it_has_started(
    stores, monkeypatch, caplog
):
    """STARTING is "index later", not a failure: the index waits for the source's server and
    then lists it."""
    import logging
    from types import SimpleNamespace

    from provisa.discovery import catalog_cache

    model_db, tenant_db = stores
    _attached_source_arranged(monkeypatch, ["sec"])
    waits: list[float] = []

    async def _sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr(catalog_cache, "_wait", _sleep)
    engine = _AttachingEngine(lambda schema: ["financial_facts"], starting_for=3)
    state = SimpleNamespace(tenant_db=tenant_db, catalog_for=lambda sid: sid)

    with caplog.at_level(logging.WARNING):
        await catalog_cache.index_source("test", model_db, engine, None, {"test": "govdata"}, state)

    assert waits == [catalog_cache.INDEX_STARTING_POLL_SECONDS] * 3
    assert caplog.text == ""  # nothing failed: nothing is warned
    found = await catalog_cache.read_cache(tenant_db, "test", "sec")
    assert found is not None and [t.table_name for t in found] == ["financial_facts"]


@pytest.mark.asyncio
async def test_a_source_that_never_starts_is_reported_once_by_name(stores, monkeypatch, caplog):
    import logging
    from types import SimpleNamespace

    from provisa.discovery import catalog_cache

    model_db, tenant_db = stores
    _attached_source_arranged(monkeypatch, ["sec", "econ"])

    async def _sleep(seconds):
        return None

    monkeypatch.setattr(catalog_cache, "_wait", _sleep)
    monkeypatch.setattr(catalog_cache, "INDEX_STARTING_WAIT_SECONDS", 30)
    engine = _AttachingEngine(lambda schema: ["t"], starting_for=10_000)
    state = SimpleNamespace(tenant_db=tenant_db, catalog_for=lambda sid: sid)

    with caplog.at_level(logging.WARNING):
        await catalog_cache.index_source("test", model_db, engine, None, {"test": "govdata"}, state)

    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1, warnings
    assert "'test' is not indexed" in warnings[0] and "still starting" in warnings[0]
    assert engine.statements == []
    assert await catalog_cache.read_cache(tenant_db, "test", "sec") is None


def _driver_listed_source_arranged(monkeypatch, native_tables):
    """A source whose driver lists its tables (govdata's adapter information_schema) and that
    the engine holds no live attach of: the driver's list is the only list."""
    from provisa.api.admin import introspect

    async def _schemas(source_id, source_type, pools, conn):
        return ["weather"]

    async def _unattached(state, source_id):
        return "no live attach"

    monkeypatch.setattr(introspect, "native_schemas", _schemas)
    monkeypatch.setattr(introspect, "native_tables", native_tables)
    monkeypatch.setattr(introspect, "unattached_source", _unattached)


@pytest.mark.asyncio
async def test_a_driver_list_refused_while_the_source_starts_is_indexed_once_it_has_started(
    stores, monkeypatch, caplog
):
    """The driver's table list of a source whose server is preparing its catalog is answered
    STARTING (a read the server cancelled while it waited behind that preparation). That is
    "index later", as on the attach seam: the index asks again, and nothing is warned."""
    import logging
    from types import SimpleNamespace

    from provisa.api.admin.types import AvailableTableType
    from provisa.discovery import catalog_cache
    from provisa.federation.pgwire_replica import SourceStillStartingError

    model_db, tenant_db = stores
    refusals = [2]

    async def _native_tables(source_id, source_type, schema, pools, conn, state):
        if refusals[0] > 0:
            refusals[0] -= 1
            raise SourceStillStartingError(source_id, preparing_catalog=True)
        return [AvailableTableType(name="nws_stations", comment=None)]

    _driver_listed_source_arranged(monkeypatch, _native_tables)
    waits: list[float] = []

    async def _sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr(catalog_cache, "_wait", _sleep)
    state = SimpleNamespace(tenant_db=tenant_db, catalog_for=lambda sid: sid)

    with caplog.at_level(logging.WARNING):
        await catalog_cache.index_source(
            "gd", model_db, MagicMock(), None, {"gd": "govdata"}, state
        )

    assert waits == [catalog_cache.INDEX_STARTING_POLL_SECONDS] * 2
    assert caplog.text == ""
    found = await catalog_cache.read_cache(tenant_db, "gd", "weather")
    assert found is not None and [t.table_name for t in found] == ["nws_stations"]


@pytest.mark.asyncio
async def test_a_driver_list_whose_server_exited_is_reported_once_by_name(
    stores, monkeypatch, caplog
):
    import logging
    from types import SimpleNamespace

    from provisa.discovery import catalog_cache
    from provisa.federation.pgwire_replica import ServerExited

    model_db, tenant_db = stores

    async def _native_tables(source_id, source_type, schema, pools, conn, state):
        raise ServerExited(source_id, 1, "boom")

    _driver_listed_source_arranged(monkeypatch, _native_tables)
    state = SimpleNamespace(tenant_db=tenant_db, catalog_for=lambda sid: sid)

    with caplog.at_level(logging.WARNING):
        await catalog_cache.index_source(
            "gd", model_db, MagicMock(), None, {"gd": "govdata"}, state
        )

    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1, warnings
    assert "'gd' is not indexed" in warnings[0]
    assert await catalog_cache.read_cache(tenant_db, "gd", "weather") is None


@pytest.mark.asyncio
async def test_an_engine_with_no_attach_seam_is_still_asked_for_its_catalog(stores, monkeypatch):
    """A federator (Trino) lists a source through a catalog of its own, columns included:
    unchanged."""
    from types import SimpleNamespace

    from provisa.discovery.catalog_cache import index_source, read_cache

    model_db, tenant_db = stores
    _attached_source_arranged(monkeypatch, ["sec"])

    class _Federator(RendersTrees):
        dialect = "trino"
        statements: list[str] = []

        def introspect_tables(self, source, schema_name):
            return None  # no seam on this engine

        async def execute_engine(self, statement, **kwargs):
            sql = self.ran(statement)
            self.statements.append(sql)
            rows = [("financial_facts",)] if "information_schema.tables" in sql else [("cik",)]
            return SimpleNamespace(rows=rows)

    engine = _Federator()
    state = SimpleNamespace(tenant_db=tenant_db, catalog_for=lambda sid: "test_cat")
    await index_source("test", model_db, engine, None, {"test": "hive"}, state)

    assert any('"test_cat".information_schema.tables' in s for s in engine.statements)
    # REQ-464: no column statement at index time, for a federator's catalog either.
    assert not [s for s in engine.statements if "information_schema.columns" in s]
    found = await read_cache(tenant_db, "test", "sec")
    assert found is not None and [(t.table_name, t.column_names) for t in found] == [
        ("financial_facts", [])
    ]


# ---------------------------------------------------------------------------
# Column names for searching are loaded lazily (REQ-464)
# ---------------------------------------------------------------------------
#
# The index stays cheap: table names and comments. A schema's column names are fetched the first
# time a search needs them -- one query for the whole schema, through the source's adapter, off
# the request -- and kept in the cache from then on.


@pytest.fixture
def fills(monkeypatch):
    """Column fills run inline here instead of on a background worker, and are recorded."""
    from provisa.discovery import catalog_cache

    monkeypatch.setattr(catalog_cache, "_COLUMN_FILLS", {})
    started: list = []

    def _spawn(coro, *, name=None):
        started.append((name, coro))

    monkeypatch.setattr(catalog_cache, "_spawn_fill", _spawn)
    yield started
    for _, coro in started:
        coro.close()  # a fill a test started and did not run


async def _seeded(tenant_db, tables=("financial_facts", "filings")):
    from provisa.discovery.catalog_cache import write_cache

    await write_cache(
        tenant_db,
        "test",
        "sec",
        [
            CachedTable(schema_name="sec", table_name=t, column_names=[], comment=None)
            for t in tables
        ],
    )


def _columns_through_the_adapter(monkeypatch, answer):
    from types import SimpleNamespace

    from provisa.api.admin import schema_query
    from provisa.federation import pgwire_replica as pr

    asked: list[tuple[str, str]] = []

    async def _source(source_id):
        return SimpleNamespace(id=source_id)

    async def _columns(source, schema):
        asked.append((source.id, schema))
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(schema_query, "_source_for_introspection", _source)
    monkeypatch.setattr(pr, "schema_columns", _columns)
    return asked


@pytest.mark.asyncio
async def test_a_search_answers_with_what_is_known_and_the_columns_are_filled_off_the_request(
    stores, monkeypatch, fills
):
    from types import SimpleNamespace

    from provisa.discovery import catalog_cache

    _, tenant_db = stores
    await _seeded(tenant_db)
    asked = _columns_through_the_adapter(
        monkeypatch, {"financial_facts": ["cik", "value"], "filings": ["cik", "form"]}
    )
    state = SimpleNamespace(tenant_db=tenant_db)
    known = await catalog_cache.read_cache(tenant_db, "test", "sec")

    assert catalog_cache.request_column_fill("test", "govdata", "sec", known, state) is True
    assert asked == []  # nothing fetched on the request: the fill was handed off
    assert len(fills) == 1 and fills[0][0] == "catalog-columns:test/sec"

    await fills[0][1]  # the background work
    assert asked == [("test", "sec")]  # ONE query for the schema, not one per table
    filled = await catalog_cache.read_cache(tenant_db, "test", "sec")
    assert {t.table_name: t.column_names for t in filled} == {
        "financial_facts": ["cik", "value"],
        "filings": ["cik", "form"],
    }


@pytest.mark.asyncio
async def test_a_column_fill_reads_the_source_in_the_background(stores, monkeypatch, fills):
    """Its read goes after a Register Table listing waiting for the same server
    (``pgwire_replica.background_discovery``)."""
    from types import SimpleNamespace

    from provisa.discovery import catalog_cache
    from provisa.federation import pgwire_replica as pr

    _, tenant_db = stores
    await _seeded(tenant_db)
    seen: list[bool] = []

    async def _columns(source, schema):
        seen.append(pr.in_background_discovery())
        return {"financial_facts": ["cik"]}

    _columns_through_the_adapter(monkeypatch, {})
    monkeypatch.setattr(pr, "schema_columns", _columns)
    known = await catalog_cache.read_cache(tenant_db, "test", "sec")
    catalog_cache.request_column_fill(
        "test", "govdata", "sec", known, SimpleNamespace(tenant_db=tenant_db)
    )
    await fills[0][1]
    assert seen == [True]
    assert not pr.in_background_discovery()


@pytest.mark.asyncio
async def test_the_index_reads_the_source_in_the_background(stores, monkeypatch):
    """The index's reads go after a Register Table listing waiting for the same server: saving a
    source starts the index, and its walk of every schema held the server's one discovery slot
    for the whole walk (core lane run 42260219138: a govdata source's "weather" listing refused
    for over a minute)."""
    from types import SimpleNamespace

    from provisa.discovery import catalog_cache
    from provisa.federation import pgwire_replica as pr

    model_db, tenant_db = stores
    _attached_source_arranged(monkeypatch, ["sec"])
    seen: list[bool] = []

    async def _once(*args):
        seen.append(pr.in_background_discovery())

    monkeypatch.setattr(catalog_cache, "_index_source_once", _once)
    state = SimpleNamespace(tenant_db=tenant_db, catalog_for=lambda sid: sid)
    await catalog_cache.index_source("test", model_db, None, None, {"test": "govdata"}, state)
    assert seen == [True]
    assert not pr.in_background_discovery()


@pytest.mark.asyncio
async def test_a_schema_is_filled_at_most_once_per_index_generation(stores, monkeypatch, fills):
    from types import SimpleNamespace

    from provisa.discovery import catalog_cache

    _, tenant_db = stores
    await _seeded(tenant_db)
    # A table the adapter lists no columns for stays without: that is not "unfilled".
    asked = _columns_through_the_adapter(monkeypatch, {"financial_facts": ["cik"]})
    state = SimpleNamespace(tenant_db=tenant_db)

    async def _search() -> bool:
        known = await catalog_cache.read_cache(tenant_db, "test", "sec")
        return catalog_cache.request_column_fill("test", "govdata", "sec", known, state)

    assert await _search() is True
    assert await _search() is False  # in flight: not started twice
    await fills[0][1]
    assert await _search() is False  # filled this generation, "filings" still has none
    assert asked == [("test", "sec")]

    await catalog_cache.invalidate_source(tenant_db, "test")  # a new generation
    await _seeded(tenant_db)
    assert await _search() is True


@pytest.mark.asyncio
async def test_a_source_that_is_still_starting_is_filled_by_a_later_search(
    stores, monkeypatch, fills, caplog
):
    import logging
    from types import SimpleNamespace

    from provisa.discovery import catalog_cache
    from provisa.federation.pgwire_replica import SourceStillStartingError

    _, tenant_db = stores
    await _seeded(tenant_db)
    _columns_through_the_adapter(monkeypatch, SourceStillStartingError("test"))
    state = SimpleNamespace(tenant_db=tenant_db)
    known = await catalog_cache.read_cache(tenant_db, "test", "sec")

    with caplog.at_level(logging.WARNING):
        assert catalog_cache.request_column_fill("test", "govdata", "sec", known, state) is True
        await fills[0][1]
    assert caplog.text == ""  # "later", not an error
    assert catalog_cache.request_column_fill("test", "govdata", "sec", known, state) is True


@pytest.mark.asyncio
async def test_a_fill_that_fails_is_reported_once_and_not_repeated_this_generation(
    stores, monkeypatch, fills, caplog
):
    import logging
    from types import SimpleNamespace

    from provisa.discovery import catalog_cache
    from provisa.federation.pgwire_replica import ServerExited

    _, tenant_db = stores
    await _seeded(tenant_db)
    _columns_through_the_adapter(monkeypatch, ServerExited("test", 1, "boom"))
    state = SimpleNamespace(tenant_db=tenant_db)
    known = await catalog_cache.read_cache(tenant_db, "test", "sec")

    with caplog.at_level(logging.WARNING):
        catalog_cache.request_column_fill("test", "govdata", "sec", known, state)
        await fills[0][1]
    assert "column names of 'test'/'sec' are not loaded" in caplog.text
    assert catalog_cache.request_column_fill("test", "govdata", "sec", known, state) is False


@pytest.mark.asyncio
async def test_nothing_is_fetched_when_the_columns_are_known_or_the_kind_is_not_lazy(
    stores, monkeypatch, fills
):
    from types import SimpleNamespace

    from provisa.discovery import catalog_cache

    state = SimpleNamespace(tenant_db=stores[1])
    known = [CachedTable(schema_name="sec", table_name="t", column_names=["a"], comment=None)]
    assert catalog_cache.request_column_fill("test", "govdata", "sec", known, state) is False
    bare = [CachedTable(schema_name="public", table_name="t", column_names=[], comment=None)]
    # A kind whose tables come from a specification it was registered with is left as it is.
    assert catalog_cache.request_column_fill("api", "openapi", "public", bare, state) is False
    assert fills == []


@pytest.mark.asyncio
async def test_the_adapter_is_asked_for_a_schemas_columns_in_one_statement(monkeypatch):
    from types import SimpleNamespace

    from provisa.federation import pgwire_replica as pr

    statements: list[str] = []

    class _Conn:
        async def fetch(self, sql, *args, timeout=None):
            statements.append(sql)
            # Rows read by position, as the adapter's are: its labels are upper case.
            return [
                ("filings", "cik", "bigint"),
                ("filings", "form", "text"),
                ("financial_facts", "cik", "bigint"),
            ]

        async def close(self):
            statements.append("closed")

    async def _connect(host, port, password):
        return _Conn()

    monkeypatch.setattr(
        pr, "listening_endpoint", lambda source: pr.PortPair(5440, "127.0.0.1", 5540)
    )
    monkeypatch.setattr(pr, "_pg_connect", _connect)
    # What the source's running server says of its tables: none is reached through a link out.
    running = SimpleNamespace(tables_inside=lambda names: names)
    monkeypatch.setattr(pr, "_served_by", lambda _source_id: running)
    columns = await pr.schema_columns(SimpleNamespace(id="test", type="files"), "sec")

    assert columns == {"filings": ["cik", "form"], "financial_facts": ["cik"]}
    assert len(statements) == 2 and statements[1] == "closed"
    assert "information_schema.columns" in statements[0] and "table_schema = 'sec'" in statements[0]
    assert "ORDER BY table_name, ordinal_position" in statements[0]
    with pytest.raises(ValueError, match="not a schema name"):
        await pr.schema_columns(SimpleNamespace(id="test", type="files"), "sec'; DROP")


@pytest.mark.asyncio
async def test_the_index_fetches_no_column_of_an_attached_source(stores, monkeypatch):
    """The background index stays cheap: names only, no statement and no describe per table."""
    from types import SimpleNamespace

    from provisa.discovery.catalog_cache import index_source, read_cache
    from provisa.federation import pgwire_replica as pr

    model_db, tenant_db = stores
    _attached_source_arranged(monkeypatch, ["sec"])

    async def _never(source, schema):
        raise AssertionError("the index fetched columns")

    monkeypatch.setattr(pr, "schema_columns", _never)
    engine = _AttachingEngine(lambda schema: ["financial_facts"])
    state = SimpleNamespace(tenant_db=tenant_db, catalog_for=lambda sid: sid)
    await index_source("test", model_db, engine, None, {"test": "govdata"}, state)
    found = await read_cache(tenant_db, "test", "sec")
    assert found is not None and found[0].column_names == []
    assert engine.statements == []


@pytest.mark.asyncio
async def test_a_search_before_the_index_lists_an_attached_source_through_the_seam(monkeypatch):
    """The cache is cold (the index has not run): the request lists the schema's tables through
    the attach seam and fetches no column per table."""
    from types import SimpleNamespace

    from provisa.api.admin import introspect, schema_query, table_search_router
    from provisa.discovery import catalog_cache

    class _Pool:
        def acquire(self):
            return self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    async def _no_native(*args):
        return None

    async def _boom(*args, **kwargs):
        raise AssertionError("the request asked for a catalog or a table's columns")

    async def _source(source_id):
        return SimpleNamespace(id=source_id)

    monkeypatch.setattr("provisa.api.app.state.model_db", _Pool())
    monkeypatch.setattr(introspect, "native_tables", _no_native)
    monkeypatch.setattr(introspect, "native_columns", _boom)
    monkeypatch.setattr(introspect, "require_live_attach", _boom)
    monkeypatch.setattr(table_search_router, "run_admin_catalog_sql", _boom)
    monkeypatch.setattr(schema_query, "_source_for_introspection", _source)
    monkeypatch.setattr(catalog_cache, "_seam_bound", _no_binding, raising=False)
    state = SimpleNamespace(
        source_types={"test": "govdata"},
        source_pools=handed(SimpleNamespace(has=lambda _source_id: False)),
        federation_engine=_AttachingEngine(lambda schema_name: ["financial_facts", "filings"]),
    )

    found = await table_search_router._candidates_live("test", "sec", state)
    assert [(c.name, c.columns) for c in found] == [("financial_facts", []), ("filings", [])]


# -- a search says when column names are still loading ------------------------------------------
#
# The window between a schema's first search and its column fill is accepted, never silent: the
# answer names it, so a column searched for early is not taken for "no such column".


@pytest.mark.asyncio
async def test_a_search_says_its_column_names_are_loading_and_then_that_they_are_complete(
    stores, monkeypatch, fills
):
    from types import SimpleNamespace

    from provisa.discovery import catalog_cache as cc

    _, tenant_db = stores
    await _seeded(tenant_db)
    _columns_through_the_adapter(monkeypatch, {"financial_facts": ["cik"], "filings": ["form"]})
    state = SimpleNamespace(tenant_db=tenant_db)

    known = await cc.read_cache(tenant_db, "test", "sec")
    cc.request_column_fill("test", "govdata", "sec", known, state)
    assert cc.column_names_state("test", "govdata", "sec", known) == cc.COLUMNS_LOADING

    await fills[0][1]
    known = await cc.read_cache(tenant_db, "test", "sec")
    cc.request_column_fill("test", "govdata", "sec", known, state)
    assert cc.column_names_state("test", "govdata", "sec", known) == cc.COLUMNS_COMPLETE


@pytest.mark.asyncio
async def test_a_schema_filled_this_generation_is_complete_even_where_a_table_has_no_columns(
    stores, monkeypatch, fills
):
    from types import SimpleNamespace

    from provisa.discovery import catalog_cache as cc

    _, tenant_db = stores
    await _seeded(tenant_db)
    _columns_through_the_adapter(monkeypatch, {"financial_facts": ["cik"]})
    known = await cc.read_cache(tenant_db, "test", "sec")
    cc.request_column_fill("test", "govdata", "sec", known, SimpleNamespace(tenant_db=tenant_db))
    await fills[0][1]
    known = await cc.read_cache(tenant_db, "test", "sec")
    assert cc.column_names_state("test", "govdata", "sec", known) == cc.COLUMNS_COMPLETE


@pytest.mark.asyncio
async def test_a_search_says_when_column_names_could_not_be_loaded(stores, monkeypatch, fills):
    from types import SimpleNamespace

    from provisa.discovery import catalog_cache as cc
    from provisa.federation.pgwire_replica import ServerExited

    _, tenant_db = stores
    await _seeded(tenant_db)
    _columns_through_the_adapter(monkeypatch, ServerExited("test", 1, "boom"))
    known = await cc.read_cache(tenant_db, "test", "sec")
    cc.request_column_fill("test", "govdata", "sec", known, SimpleNamespace(tenant_db=tenant_db))
    await fills[0][1]
    assert cc.column_names_state("test", "govdata", "sec", known) == cc.COLUMNS_UNAVAILABLE


def test_a_search_of_a_source_whose_index_holds_its_columns_is_complete_from_the_start(fills):
    from provisa.discovery import catalog_cache as cc

    bare = [CachedTable(schema_name="public", table_name="t", column_names=[], comment=None)]
    assert cc.column_names_state("api", "openapi", "public", bare) == cc.COLUMNS_COMPLETE


@pytest.mark.asyncio
async def test_the_search_answer_carries_both_statements(stores, monkeypatch, fills):
    """The route's answer: table names complete from the start; column names loading, then
    complete."""
    from types import SimpleNamespace

    import provisa.api.app as app_mod
    from provisa.api.admin import table_search_router as router
    from provisa.core import org_secrets

    _, tenant_db = stores
    await _seeded(tenant_db)
    _columns_through_the_adapter(monkeypatch, {"financial_facts": ["cik"], "filings": ["form"]})
    state = SimpleNamespace(
        tenant_db=tenant_db, model_db=object(), source_types={"test": "govdata"}
    )
    monkeypatch.setattr(app_mod, "state", state, raising=False)
    monkeypatch.setattr(router, "require_capability_request", lambda request, cap: None)

    async def _no_keys(db):
        return {}

    monkeypatch.setattr(org_secrets, "read_org_api_keys", _no_keys)

    first = await router.search_source_tables(None, "test", q="facts", schema_name="sec")  # type: ignore[arg-type]
    assert first["table_names"] == "complete"
    assert first["column_names"] == "loading"
    assert "financial_facts" in [c["table_name"] for c in first["candidates"]]

    await fills[0][1]
    again = await router.search_source_tables(None, "test", q="facts", schema_name="sec")  # type: ignore[arg-type]
    assert again["table_names"] == "complete" and again["column_names"] == "complete"


# -- a selected table has its columns pulled at once, from its source ---------------------------


@pytest.mark.asyncio
async def test_selecting_a_table_fetches_its_columns_live_with_the_cache_empty(stores, monkeypatch):
    """The Register Table form's table pick and a search result opened are one path: the form
    asks `availableColumnsMetadata` for the table. It reads the source through the engine's
    attach, never the search cache, and what it fetched is kept for searching."""
    from types import SimpleNamespace

    import provisa.api.app as app_mod
    from provisa.api.admin import introspect, schema_query
    from provisa.discovery import catalog_cache as cc

    _, tenant_db = stores
    assert await cc.read_cache(tenant_db, "test", "sec") is None  # the cache holds nothing

    described: list[tuple[str, str]] = []

    def _describe(source, schema_name, table_name):
        described.append((schema_name, table_name))
        return {"cik": "VARCHAR", "value": "DOUBLE"}

    class _Unbound:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    class _Pool:
        def acquire(self):
            return _Unbound()

    async def _no_native(*args):
        return None

    async def _none(*args, **kwargs):
        return None

    async def _source(source_id):
        return SimpleNamespace(id=source_id)

    state = SimpleNamespace(
        tenant_db=tenant_db,
        model_db=_Pool(),
        source_types={"test": "govdata"},
        source_pools=handed(SimpleNamespace(has=lambda _source_id: False)),
        federation_engine=SimpleNamespace(
            engine=SimpleNamespace(native_store="duckdb", dialect="duckdb"),
            introspect_columns=_describe,
        ),
    )
    monkeypatch.setattr(app_mod, "state", state, raising=False)
    monkeypatch.setattr(schema_query, "_engine_reaches_live", lambda state, source_type: True)
    monkeypatch.setattr(schema_query, "_unattached_source", _none)
    monkeypatch.setattr(schema_query, "_ensure_openapi_spec", _none)
    monkeypatch.setattr(schema_query, "_require_live_attach", _none)
    monkeypatch.setattr(schema_query, "_source_for_introspection", _source)
    monkeypatch.setattr(schema_query, "_bound_to_request_org", _Unbound)
    monkeypatch.setattr(introspect, "native_columns", _no_native)

    columns = await schema_query.resolve_available_columns_metadata(
        "test", "sec", "financial_facts"
    )
    assert [(c.name, c.data_type) for c in columns] == [("cik", "varchar"), ("value", "double")]
    assert described == [("sec", "financial_facts")]  # asked of the source, at once

    await schema_query._remember_selected_columns("test", "sec", "financial_facts", columns)
    kept = await cc.read_cache(tenant_db, "test", "sec")
    assert kept is not None
    assert [(t.table_name, t.column_names) for t in kept] == [("financial_facts", ["cik", "value"])]


@pytest.mark.asyncio
async def test_columns_kept_from_a_selection_leave_the_tables_indexed_comment(stores):
    from provisa.discovery import catalog_cache as cc

    _, tenant_db = stores
    await cc.write_cache(
        tenant_db,
        "test",
        "sec",
        [CachedTable(schema_name="sec", table_name="filings", column_names=[], comment="10-K")],
    )
    await cc.record_table_columns(tenant_db, "test", "sec", "filings", ["cik", "form"])
    kept = await cc.read_cache(tenant_db, "test", "sec")
    assert kept is not None
    assert [(t.table_name, t.column_names, t.comment) for t in kept] == [
        ("filings", ["cik", "form"], "10-K")
    ]


def test_both_admin_column_fields_keep_what_a_selection_fetched():
    import inspect

    from provisa.api.admin import schema_query

    source = inspect.getsource(schema_query)
    assert source.count("await _remember_selected_columns(source_id, schema_name, table_name") == 2
    # The resolver itself never reads the search cache.
    resolver = inspect.getsource(
        schema_query.resolve_available_columns_metadata
    ) + inspect.getsource(schema_query._introspect_available_columns)
    assert "read_cache" not in resolver and "source_catalog_cache" not in resolver


# ---------------------------------------------------------------------------
# One rule for every source kind: column names are loaded lazily, a schema a statement
# ---------------------------------------------------------------------------


class _DriverPool(Binds):
    """A source's own driver: records each statement (written for the driver of ``kind``) and
    answers (table, column) rows."""

    def __init__(self, rows=None, *, has: bool = True, kind: str = "postgresql") -> None:
        super().__init__(kind)
        self._rows = (
            rows if rows is not None else [("orders", "id"), ("orders", "total"), ("items", "sku")]
        )
        self._has = has
        self.asked: list[BoundStatement] = []

    def has(self, source_id):
        return self._has

    async def execute(self, source_id, statement):
        from types import SimpleNamespace

        self.asked.append(statement)
        return SimpleNamespace(rows=self._rows)


_BOUND_KINDS = [
    "trino", "postgresql", "cockroachdb", "yugabytedb", "greenplum", "redshift", "sqlserver",
    "fabric", "synapse", "oracle", "saphana", "duckdb", "mysql", "mariadb", "tidb", "singlestore",
    "clickhouse", "snowflake",
]  # fmt: skip
# pyexasol sends no values beside a statement: the render writes the schema in (REQ-913: INLINE).
_WRITTEN_IN_KINDS = ["exasol"]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", _BOUND_KINDS)
async def test_a_schemas_columns_are_one_statement_through_the_drivers_catalog(kind):
    from provisa.api.admin.introspect import native_schema_columns

    pool = _DriverPool(kind=kind)
    columns = await native_schema_columns("src", kind, "sales", pool)  # type: ignore[arg-type]
    assert columns == {"orders": ["id", "total"], "items": ["sku"]}
    assert len(pool.asked) == 1
    (statement,) = pool.asked
    assert statement.values == ("sales",)  # the schema is bound, never a table
    assert statement.style == pool.bind_style("src")
    text = statement.text.lower()
    # ClickHouse's system.columns names the table "table".
    assert ("table_name" in text or '"table"' in text) and "order by" in text


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", _WRITTEN_IN_KINDS)
async def test_a_driver_that_binds_nothing_has_the_schema_written_into_its_one_statement(kind):
    from provisa.api.admin.introspect import native_schema_columns

    pool = _DriverPool(kind=kind)
    columns = await native_schema_columns("src", kind, "sales", pool)  # type: ignore[arg-type]
    assert columns == {"orders": ["id", "total"], "items": ["sku"]}
    assert len(pool.asked) == 1 and pool.asked[0].values == ()
    assert "'sales'" in pool.asked[0].text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "qualified"),
    [
        ("databricks", "`main`.information_schema.columns"),
        ("bigquery", "`main`.`sales`.INFORMATION_SCHEMA.COLUMNS"),
    ],
)
async def test_a_warehouse_qualifies_its_one_statement_by_the_sources_catalog(
    monkeypatch, kind, qualified
):
    from provisa.api.admin import introspect

    async def _database(source_id, conn):
        return "main"

    monkeypatch.setattr(introspect, "_source_database", _database)
    pool = _DriverPool(kind=kind)
    columns = await introspect.native_schema_columns("src", kind, "sales", pool, object())  # type: ignore[arg-type]
    assert columns == {"orders": ["id", "total"], "items": ["sku"]}
    assert len(pool.asked) == 1 and qualified in pool.asked[0].text


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["hiveserver2", "mongodb", "rss", "openapi"])
async def test_a_kind_with_no_schema_wide_column_view_has_no_such_statement(kind):
    from provisa.api.admin.introspect import native_schema_columns

    pool = _DriverPool()
    assert await native_schema_columns("src", kind, "sales", pool) is None  # type: ignore[arg-type]
    assert pool.asked == []


@pytest.mark.asyncio
async def test_a_source_with_no_driver_pool_has_no_driver_statement():
    from provisa.api.admin.introspect import native_schema_columns

    pool = _DriverPool(has=False)
    assert await native_schema_columns("src", "postgresql", "sales", pool) is None  # type: ignore[arg-type]


def _fetch_state(monkeypatch, *, pool, engine=None, native_store=None, attached=True):
    """What fetch_schema_columns reads of the running product."""
    from types import SimpleNamespace

    from provisa.api.admin import introspect

    class _Model:
        def acquire(self):
            return _no_binding()

    async def _unattached(state, source_id):
        return None if attached else object()

    monkeypatch.setattr("provisa.api.app.state.model_db", _Model())
    monkeypatch.setattr(introspect, "unattached_source", _unattached)
    engine = engine if engine is not None else SimpleNamespace()
    engine.engine = SimpleNamespace(native_store=native_store)
    return SimpleNamespace(
        source_pools=pool, federation_engine=engine, catalog_for=lambda sid: "the_catalog"
    )


@pytest.mark.asyncio
async def test_a_source_with_a_driver_is_filled_through_its_driver(monkeypatch):
    from provisa.discovery.catalog_cache import fetch_schema_columns

    pool = _DriverPool()
    state = _fetch_state(monkeypatch, pool=pool)
    columns = await fetch_schema_columns("src", "postgresql", "sales", state)
    assert columns == {"orders": ["id", "total"], "items": ["sku"]}
    assert len(pool.asked) == 1


@pytest.mark.asyncio
async def test_a_source_only_the_engine_lists_is_filled_by_one_engine_statement(monkeypatch):
    from types import SimpleNamespace

    from provisa.discovery.catalog_cache import fetch_schema_columns

    statements: list[str] = []

    async def _execute(sql, **kwargs):
        statements.append(sql)
        return SimpleNamespace(rows=[("events", "id"), ("events", "at")])

    engine = _Executes(_execute)
    state = _fetch_state(monkeypatch, pool=_DriverPool(has=False), engine=engine)
    columns = await fetch_schema_columns("src", "cassandra", "ks", state)
    assert columns == {"events": ["id", "at"]}
    assert len(statements) == 1  # one statement for the schema, not one a table
    assert '"the_catalog".information_schema.columns' in statements[0]
    assert "table_schema = 'ks'" in statements[0]


@pytest.mark.asyncio
async def test_a_source_neither_a_driver_nor_the_engine_lists_has_no_columns(monkeypatch):
    from provisa.discovery.catalog_cache import fetch_schema_columns

    state = _fetch_state(monkeypatch, pool=_DriverPool(has=False), attached=False)
    assert await fetch_schema_columns("src", "postgresql", "sales", state) == {}


@pytest.mark.asyncio
async def test_a_driver_with_no_schema_wide_view_is_filled_a_table_at_a_time_off_the_request(
    stores, monkeypatch
):
    """hiveserver2 describes one table at a time: the cached tables, each asked once."""
    from provisa.discovery import catalog_cache as cc

    _, tenant_db = stores
    await cc.write_cache(
        tenant_db,
        "hs",
        "default",
        [
            CachedTable(schema_name="default", table_name=t, column_names=[], comment=None)
            for t in ("logs", "users")
        ],
    )
    pool = _DriverPool(rows=[("id", "int"), ("name", "string")], kind="hiveserver2")
    state = _fetch_state(monkeypatch, pool=pool)
    state.tenant_db = tenant_db
    columns = await cc.fetch_schema_columns("hs", "hiveserver2", "default", state)
    assert columns == {"logs": ["id", "name"], "users": ["id", "name"]}
    assert sorted(statement.text for statement in pool.asked) == [
        "DESCRIBE `default`.`logs`",
        "DESCRIBE `default`.`users`",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["files", "sharepoint", "splunk", "salesforce", "cloudops"])
async def test_a_sibling_the_engine_attaches_is_filled_through_its_adapter(monkeypatch, kind):
    from types import SimpleNamespace

    from provisa.api.admin import schema_query
    from provisa.discovery.catalog_cache import fetch_schema_columns
    from provisa.federation import pgwire_replica as pr

    asked: list[str] = []

    async def _source(source_id):
        return SimpleNamespace(id=source_id)

    async def _columns(source, schema):
        asked.append(schema)
        return {"list_a": ["title"]}

    monkeypatch.setattr(schema_query, "_source_for_introspection", _source)
    monkeypatch.setattr(pr, "schema_columns", _columns)
    state = _fetch_state(monkeypatch, pool=_DriverPool(has=False), native_store="duckdb")
    assert await fetch_schema_columns("src", kind, "src", state) == {"list_a": ["title"]}
    assert asked == ["src"]


@pytest.mark.asyncio
async def test_a_sibling_on_a_federator_is_filled_from_the_engines_catalog_not_its_adapter(
    monkeypatch,
):
    """On Trino a SharePoint source is the engine's own catalog; no adapter is started for it."""
    from types import SimpleNamespace

    from provisa.discovery.catalog_cache import fetch_schema_columns
    from provisa.federation import pgwire_replica as pr

    async def _never(source, schema):
        raise AssertionError("an adapter was asked on an engine that does not attach it")

    async def _execute(sql, **kwargs):
        return SimpleNamespace(rows=[("list_a", "title")])

    monkeypatch.setattr(pr, "schema_columns", _never)
    engine = _Executes(_execute)
    state = _fetch_state(monkeypatch, pool=_DriverPool(has=False), engine=engine)
    assert await fetch_schema_columns("src", "sharepoint", "src", state) == {"list_a": ["title"]}


@pytest.mark.parametrize(
    "kind", ["postgresql", "mysql", "snowflake", "cassandra", "hiveserver2", "govdata", "files"]
)
def test_every_kind_whose_columns_cost_a_statement_is_loaded_lazily(kind):
    from provisa.discovery.catalog_cache import loads_columns_lazily

    assert loads_columns_lazily(kind)


@pytest.mark.parametrize("kind", ["openapi", "graphql", "graphql_remote", "grpc", "grpc_remote"])
def test_a_kind_registered_from_a_specification_is_left_as_it_is(kind):
    from provisa.discovery.catalog_cache import loads_columns_lazily

    assert not loads_columns_lazily(kind)


@pytest.mark.asyncio
async def test_a_fill_that_raises_anything_is_reported_once_and_not_repeated(
    stores, monkeypatch, fills, caplog
):
    import logging
    from types import SimpleNamespace

    from provisa.discovery import catalog_cache as cc

    _, tenant_db = stores
    await cc.write_cache(
        tenant_db,
        "pg",
        "sales",
        [CachedTable(schema_name="sales", table_name="orders", column_names=[], comment=None)],
    )

    async def _refused(source_id, source_type, schema_name, state):
        raise RuntimeError("permission denied for schema sales")

    monkeypatch.setattr(cc, "fetch_schema_columns", _refused)
    state = SimpleNamespace(tenant_db=tenant_db)
    known = await cc.read_cache(tenant_db, "pg", "sales")
    with caplog.at_level(logging.WARNING):
        assert cc.request_column_fill("pg", "postgresql", "sales", known, state) is True
        await fills[0][1]
    assert "the column names of 'pg'/'sales' are not loaded: permission denied" in caplog.text
    assert cc.request_column_fill("pg", "postgresql", "sales", known, state) is False
    assert cc.column_names_state("pg", "postgresql", "sales", known) == cc.COLUMNS_UNAVAILABLE


# ---------------------------------------------------------------------------
# Sources registered from a specification: fields indexed from the specification
# ---------------------------------------------------------------------------
#
# An OpenAPI document's operations, a gRPC proto's query methods, a GraphQL schema's tables: the
# fields are in the specification the source was registered with. They are indexed with their
# tables, so a search on a field name finds them, and the source itself is never called.

_PETSTORE = {
    "openapi": "3.0.0",
    "info": {"title": "petstore", "version": "1"},
    "paths": {
        "/pets": {
            "get": {
                "operationId": "listPets",
                "summary": "All pets",
                "parameters": [{"name": "status", "in": "query", "schema": {"type": "string"}}],
                "responses": {
                    "200": {
                        "description": "ok",
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "array",
                                    "items": {
                                        "type": "object",
                                        "properties": {
                                            "id": {"type": "integer"},
                                            "name": {"type": "string"},
                                            "breed": {"type": "string"},
                                        },
                                    },
                                }
                            }
                        },
                    }
                },
            }
        },
        "/pets/{petId}": {
            "get": {
                "operationId": "getPet",
                "parameters": [
                    {"name": "petId", "in": "path", "required": True, "schema": {"type": "integer"}}
                ],
                "responses": {
                    "200": {
                        "description": "ok",
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "properties": {"id": {"type": "integer"}},
                                }
                            }
                        },
                    }
                },
            }
        },
    },
}


def _openapi_state():
    from types import SimpleNamespace

    return SimpleNamespace(
        openapi_specs=held_remote({"petstore": {"spec": _PETSTORE, "base_url": "http://x"}})
    )


@pytest.mark.asyncio
async def test_an_openapi_operations_fields_are_read_from_the_registered_document():
    from provisa.api.admin.introspect import specification_columns

    fields = await specification_columns("petstore", "openapi", "openapi", _openapi_state())
    assert fields == {
        "listPets": ["id", "name", "breed", "_nf_status"],
        "getPet": ["id", "_nf_petId"],
    }


@pytest.mark.asyncio
async def test_a_grpc_query_methods_fields_are_read_from_the_registered_proto():
    from types import SimpleNamespace

    from provisa.api.admin.introspect import native_tables, specification_columns
    from provisa.grpc_remote.mapper import ColumnDef, GrpcQuery

    query = GrpcQuery(
        service="AnimalCatalog",
        method="ListAnimals",
        full_method_path="/zoo.AnimalCatalog/ListAnimals",
        input_message="ListRequest",
        output_message="Animal",
        columns=[ColumnDef(name="id", type="integer"), ColumnDef(name="species", type="text")],
        input_fields=[ColumnDef(name="zone", type="text")],
    )
    state = SimpleNamespace(
        grpc_remote_sources=held_remote({"zoo": {"namespace": "zoo", "queries": [query]}})
    )
    fields = await specification_columns("zoo", "grpc_remote", "grpc_remote", state)
    listed = await native_tables("zoo", "grpc_remote", "grpc_remote", None, None, state)  # type: ignore[arg-type]
    assert listed is not None and len(listed) == 1
    assert fields == {listed[0].name: ["id", "species", "_nf_zone"]}  # under the listed name


@pytest.mark.asyncio
async def test_a_graphql_tables_fields_are_read_from_the_schema_held_and_never_fetched(
    monkeypatch,
):
    from types import SimpleNamespace

    from provisa.api.admin import _graphql_table_registration as reg_mod
    from provisa.api.admin.introspect import specification_columns

    async def _offer(state, source_id):
        return ("the offer", {"namespace": "gh"})

    monkeypatch.setattr(reg_mod, "source_offer", _offer)
    monkeypatch.setattr(
        reg_mod,
        "offered_columns_of_every_table",
        lambda offer, reg: {"repos": [("id", "text", None), ("stars", "integer", None)]},
    )
    held = SimpleNamespace(
        graphql_remote_sources=held_remote({"gh": {"schema": {"types": []}, "url": "u"}})
    )
    assert await specification_columns("gh", "graphql_remote", "graphql", held) == {
        "repos": ["id", "stars"]
    }

    async def _would_call_the_source(state, source_id):
        raise AssertionError("the source's schema was fetched for the index")

    monkeypatch.setattr(reg_mod, "source_offer", _would_call_the_source)
    not_read_yet = SimpleNamespace(
        graphql_remote_sources=held_remote({"gh": {"schema": None, "url": "u"}})
    )
    assert await specification_columns("gh", "graphql_remote", "graphql", not_read_yet) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "schema"),
    [("openapi", "openapi"), ("grpc_remote", "grpc_remote"), ("graphql_remote", "graphql")],
)
async def test_a_specification_this_process_does_not_hold_has_no_fields_and_makes_no_call(
    kind, schema
):
    from types import SimpleNamespace

    from provisa.api.admin.introspect import specification_columns

    state = SimpleNamespace(
        openapi_specs=held_remote({}),
        grpc_remote_sources=held_remote({}),
        graphql_remote_sources=held_remote({}),
    )
    assert await specification_columns("absent", kind, schema, state) is None
    assert await specification_columns("absent", "postgresql", "public", state) is None


@pytest.mark.asyncio
async def test_the_index_of_an_openapi_source_carries_its_operations_fields(stores, monkeypatch):
    """Indexed from the document, with no statement to any driver or engine and no call to
    the API: a search on a field name finds the operation."""
    from provisa.api.admin import introspect
    from provisa.discovery.catalog_cache import index_source, read_cache

    model_db, tenant_db = stores

    async def _schemas(source_id, source_type, pools, conn):
        return ["openapi"]

    async def _attached(state, source_id):
        return object()  # an API source: the engine holds no live attach of it

    monkeypatch.setattr(introspect, "native_schemas", _schemas)
    monkeypatch.setattr(introspect, "unattached_source", _attached)

    class _NoEngine:
        async def execute_engine(self, sql, **kwargs):
            raise AssertionError("the index sent the engine a statement for an API source")

    state = _openapi_state()
    state.tenant_db = tenant_db
    await index_source("petstore", model_db, _NoEngine(), None, {"petstore": "openapi"}, state)

    found = await read_cache(tenant_db, "petstore", "openapi")
    assert found is not None
    assert {t.table_name: (t.column_names, t.comment) for t in found} == {
        "listPets": (["id", "name", "breed", "_nf_status"], "All pets"),
        "getPet": (["id", "_nf_petId"], None),
    }


@pytest.mark.asyncio
async def test_a_search_before_the_index_reads_an_openapi_sources_fields_from_its_document(
    monkeypatch,
):
    from provisa.api.admin import table_search_router

    class _Model:
        def acquire(self):
            return _no_binding()

    monkeypatch.setattr("provisa.api.app.state.model_db", _Model())
    state = _openapi_state()
    state.source_types = {"petstore": "openapi"}
    state.source_pools = handed(types.SimpleNamespace(has=lambda _source_id: False))
    found = await table_search_router._candidates_live("petstore", "openapi", state)
    assert {c.name: c.columns for c in found} == {
        "listPets": ["id", "name", "breed", "_nf_status"],
        "getPet": ["id", "_nf_petId"],
    }


def test_a_specification_kinds_column_names_are_complete_from_the_first_search(fills):
    from provisa.discovery import catalog_cache as cc

    known = [
        CachedTable(schema_name="openapi", table_name="getPet", column_names=["id"], comment=None)
    ]
    assert cc.request_column_fill("petstore", "openapi", "openapi", known, None) is False
    assert cc.column_names_state("petstore", "openapi", "openapi", known) == cc.COLUMNS_COMPLETE
    assert fills == []


# -- a source whose catalog lists one table's columns at a time (REQ-1954) ----------------------


@pytest.mark.asyncio
async def test_a_per_table_catalog_is_searched_by_its_listing_and_its_registered_columns(
    stores, monkeypatch, fills
):
    """A ServiceNow schema's column fill reads no table of the source: its search matches on
    each table's name, label and group, and on the columns of the tables registered from it."""
    from types import SimpleNamespace

    from provisa.discovery import catalog_cache as cc
    from provisa.discovery.table_search import TableCandidate, fuzzy_filter

    _, tenant_db = stores
    await cc.write_cache(
        tenant_db,
        "snow",
        "snow",
        [
            cc.CachedTable("snow", "incident", [], "Incident", group="Incident Management"),
            cc.CachedTable("snow", "cmdb_ci", [], "Configuration Item", group="CMDB"),
        ],
    )
    asked = _columns_through_the_adapter(monkeypatch, AssertionError("the source was read"))

    async def _registered(source_id, schema_name):
        return {"incident": ["sys_id", "short_description"]}

    monkeypatch.setattr(cc, "registered_columns", _registered)
    state = SimpleNamespace(tenant_db=tenant_db)
    known = await cc.read_cache(tenant_db, "snow", "snow")
    assert cc.request_column_fill("snow", "servicenow", "snow", known, state) is True
    await fills[0][1]
    assert asked == []  # no bulk read of the source's columns

    known = await cc.read_cache(tenant_db, "snow", "snow")
    assert {t.table_name: (t.column_names, t.group) for t in known} == {
        "incident": (["sys_id", "short_description"], "Incident Management"),
        "cmdb_ci": ([], "CMDB"),
    }
    assert cc.column_names_state("snow", "servicenow", "snow", known) == cc.COLUMNS_COMPLETE
    candidates = [
        TableCandidate(t.table_name, t.comment, t.column_names, t.schema_name, t.group)
        for t in known
    ]
    assert [c.name for c in fuzzy_filter("cmdb", candidates)] == ["cmdb_ci"]
    assert [c.name for c in fuzzy_filter("short description", candidates)] == ["incident"]


async def test_a_deleted_sources_catalog_walk_is_stopped_in_its_own_org_only():
    """A source's catalog walk reads its catalog and its engine catalog name; once the source is
    deleted neither exists, so stop_indexing cancels the walk (index and reindex) of that source in
    the bound org. The same source id in another org is another source: its walk runs on."""
    import asyncio
    import threading

    from provisa.core.connection_loop import shutdown_background, spawn_background
    from provisa.core.request_context import current_org, set_current_org
    from provisa.discovery import catalog_cache as cc

    started = threading.Semaphore(0)
    release = threading.Event()
    events: list[str] = []

    async def _walk(label: str) -> None:
        started.release()
        try:
            while not release.is_set():
                await asyncio.sleep(0.01)
            events.append(f"{label} finished")
        finally:
            events.append(f"{label} ended")

    token = set_current_org("org_b")
    try:
        other_org = spawn_background(
            _walk("org_b index"), name=cc.index_task_name("index", "weather")
        )
    finally:
        current_org.reset(token)
    token = set_current_org("org_a")
    try:
        assert cc.index_task_name("index", "weather") == "catalog-index:org_a:weather"
        mine = [
            spawn_background(_walk("org_a index"), name=cc.index_task_name("index", "weather")),
            spawn_background(_walk("org_a reindex"), name=cc.index_task_name("reindex", "weather")),
        ]
        for _walk_started in range(3):
            assert await asyncio.to_thread(started.acquire, True, 5)
        cc.stop_indexing("weather")
        await asyncio.wait_for(asyncio.gather(*map(asyncio.wrap_future, mine)), 5)
        assert sorted(events) == ["org_a index ended", "org_a reindex ended"]
        release.set()
        await asyncio.wait_for(asyncio.wrap_future(other_org), 5)
        assert events[-2:] == ["org_b index finished", "org_b index ended"]
    finally:
        current_org.reset(token)
        release.set()
        shutdown_background(timeout=5)


async def test_stopping_a_walk_inside_an_adapter_read_does_not_wait_for_the_read():
    """REQ-1824: a walk reads the adapter through ``to_thread``, which a background loop runs
    inline, so the walk cannot be cancelled until the read answers -- a read queued behind
    another on a server still starting answered after up to two minutes, and a deletion that
    waited for it took as long. stop_indexing returns at once; the walk ends at its first await
    after the read, and goes no further."""
    import asyncio
    import threading
    import time

    from provisa.core.connection_loop import shutdown_background, spawn_background
    from provisa.core.request_context import current_org, set_current_org
    from provisa.discovery import catalog_cache as cc

    reading, answer = threading.Event(), threading.Event()
    events: list[str] = []

    def _adapter_read() -> None:
        # Announced from inside the read: between two to_thread calls there is an await, where a
        # cancellation ends the walk before its read starts.
        reading.set()
        answer.wait(10)

    async def _walk() -> None:
        await asyncio.to_thread(_adapter_read)  # inline on its loop
        events.append("read answered")
        await asyncio.sleep(0)
        events.append("walk went on")

    token = set_current_org("org_a")
    try:
        walk = spawn_background(_walk(), name=cc.index_task_name("index", "weather"))
        assert await asyncio.to_thread(reading.wait, 5)
        began = time.monotonic()
        cc.stop_indexing("weather")
        assert time.monotonic() - began < 1
        assert not walk.done()  # still inside its read
        answer.set()
        await asyncio.wait_for(asyncio.wrap_future(walk), 5)
        assert "walk went on" not in events
    finally:
        current_org.reset(token)
        answer.set()
        shutdown_background(timeout=5)
