# Copyright (c) 2026 Kenneth Stott
# Canary: 12b0d5b3-591b-4e51-8ca5-e96bb51a33f2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A source's catalog is listed through the source's own driver (REQ-1912).

A source the operator floors has no live attach on any engine — on Trino no catalog is registered
for it — so the admin discovery reads (schemas, tables, columns, primary keys) cannot go through
an engine catalog. They ask the source's driver first; the engine's catalog is queried only for a
source the driver cannot list AND the engine holds a live attach of, and is otherwise not queried
at all. A source with neither answers with an error naming it.
"""

# Requirements: REQ-1912, REQ-826

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from provisa.api.admin.introspect import (
    SourceNotListable,
    native_columns,
    native_primary_keys,
    require_live_attach,
    unattached_source,
)
from provisa.core.models import Source, SourceType
from provisa.executor.result import QueryResult
from provisa.federation.engine import build_engine
from provisa.federation.replica_routing import has_live_attach
from provisa.transpiler.bind_style import BoundStatement
from tests.bound_statements import Binds

pytestmark = pytest.mark.unit


def _source(
    sid: str = "orders-pg", stype: SourceType = SourceType.postgresql, **settings
) -> Source:
    return Source(
        id=sid,
        type=stype,
        host="orders-db.internal",
        port=5432,
        database="shop",
        username="reader",
        password="secret",
        **settings,
    )


class _Pool(Binds):
    """The source's own driver (that of ``kind``): answers each statement from ``answers`` (first
    key the SQL contains) and records what it was asked."""

    def __init__(self, answers: dict[str, list[tuple]], kind: str = "postgresql") -> None:
        super().__init__(kind)
        self._answers = answers
        self.asked: list[tuple[str, str, BoundStatement]] = []

    def has(self, source_id: str) -> bool:
        del source_id
        return True

    async def execute(self, source_id: str, statement: BoundStatement) -> QueryResult:
        sql = statement.text
        self.asked.append((source_id, sql, statement))
        for marker, rows in self._answers.items():
            if marker in sql:
                return QueryResult(rows=rows, column_names=[])
        raise AssertionError(f"unexpected driver statement: {sql}")


class _Engine:
    """The bound engine. Any statement sent to it is the defect under test."""

    def __init__(self, name: str = "trino") -> None:
        self.engine = build_engine(name)
        self.statements: list[str] = []

    async def execute_engine(self, sql: str, *args: Any, **kwargs: Any) -> QueryResult:
        del args, kwargs
        self.statements.append(sql)
        raise AssertionError(
            f"the engine's catalog was asked about a source it does not attach: {sql}"
        )

    def introspect_columns(self, *args: Any) -> dict:
        raise AssertionError("the engine was asked to attach a source it does not attach")

    introspect_schemas = introspect_tables = introspect_columns


class _Acquire:
    async def __aenter__(self) -> object:
        return object()

    async def __aexit__(self, *exc: Any) -> bool:
        del exc
        return False


# A PostgreSQL catalog row: name, information_schema's data_type and udt_name, then pg_catalog's
# format_type and typtype.
_PG_COLUMNS = [
    ("id", "integer", "int4", "integer", "b"),
    ("name", "character varying", "varchar", "character varying(40)", "b"),
    ("placed_at", "timestamp without time zone", "timestamp", "timestamp without time zone", "b"),
    ("tags", "ARRAY", "_text", "text[]", "b"),
    ("amounts", "ARRAY", "_numeric", "numeric(18,2)[]", "b"),
    ("status", "USER-DEFINED", "order_status", "order_status", "e"),
    ("ship_to", "USER-DEFINED", "address", "address", "c"),
    ("stops", "ARRAY", "_address", "address[]", "b"),
]


def _state(monkeypatch, source: Source, pool: _Pool, engine: _Engine) -> SimpleNamespace:
    state = SimpleNamespace(
        source_types={source.id: source.type.value},
        source_pools=pool,
        federation_engine=engine,
        config=SimpleNamespace(sources=[source]),
        catalog_for=lambda sid: sid.replace("-", "_"),
    )

    async def _registered(_state, _conn=None):
        return [source]

    monkeypatch.setattr("provisa.federation.registry_view.registered_sources", _registered)
    monkeypatch.setattr("provisa.api.app.state", state)

    async def _pool() -> Any:
        return SimpleNamespace(acquire=lambda: _Acquire())

    monkeypatch.setattr("provisa.api.admin.schema_query._get_pool", _pool)
    return state


# -- the driver listings ----------------------------------------------------------------------------


async def test_postgres_columns_come_from_the_driver_in_the_ir_vocabulary():
    pool = _Pool({"information_schema.columns": _PG_COLUMNS})
    columns = await native_columns("orders-pg", "postgresql", "public", "orders", pool)  # type: ignore[arg-type]
    assert columns == [
        ("id", "integer"),
        ("name", "text"),
        ("placed_at", "timestamp"),
        ("tags", "json"),  # REQ-1965: a native array is a JSON column
        ("amounts", "json"),
        ("status", "text"),  # an enum or a domain
        ("ship_to", "json"),  # a composite is a struct
        ("stops", "json"),  # an array of structs
    ]
    ((_sid, _sql, statement),) = pool.asked
    assert statement.values == ("public", "orders")


async def test_sqlserver_columns_come_from_the_driver_through_its_ir_overlay():
    rows = [
        ("id", "int", 10, 0),
        ("name", "nvarchar", None, None),
        ("placed_at", "datetime2", None, None),
        ("open", "bit", None, None),
        ("ref", "uniqueidentifier", None, None),
        ("total", "money", 19, 4),
    ]
    pool = _Pool({"INFORMATION_SCHEMA.COLUMNS": rows}, "sqlserver")
    columns = await native_columns("erp", "sqlserver", "dbo", "orders", pool)  # type: ignore[arg-type]
    assert columns == [
        ("id", "integer"),
        ("name", "text"),
        ("placed_at", "timestamp"),
        ("open", "boolean"),
        ("ref", "uuid"),
        ("total", "numeric"),
    ]


@pytest.mark.parametrize(("stype", "placeholders"), [("postgresql", "%(p1)s"), ("sqlserver", "?")])
async def test_primary_keys_come_from_the_driver(stype, placeholders):
    pool = _Pool({"PRIMARY KEY": [("tenant",), ("id",)]}, stype)
    keys = await native_primary_keys("s", stype, "public", "orders", pool)  # type: ignore[arg-type]
    assert keys == ["tenant", "id"]
    ((_sid, sql, statement),) = pool.asked
    assert placeholders in sql and statement.values == ("public", "orders")


async def test_a_type_with_no_driver_listing_of_keys_answers_none():
    pool = _Pool({})
    assert await native_primary_keys("s", "mongodb", "db", "c", pool) is None  # type: ignore[arg-type]
    assert pool.asked == []


# -- the live-attach decision -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("settings", "attached"),
    [
        ({}, True),
        ({"replicate": 0, "cache_ttl": 60}, False),
        ({"load_protected": True, "cache_ttl": 60}, False),
    ],
    ids=["live", "replicate", "load_protected"],
)
def test_a_floored_source_has_no_live_attach(settings, attached):
    for name in ("trino", "duckdb"):
        assert has_live_attach(_source(**settings), build_engine(name)) is attached, name


def test_a_source_the_engine_only_replicates_has_no_live_attach():
    api = Source(id="pets", type=SourceType.grpc_remote, base_url="grpc://example.test:443")
    assert has_live_attach(api, build_engine("duckdb")) is False


async def test_an_engine_listing_of_an_unattached_source_is_refused_naming_it(monkeypatch):
    source = _source(replicate=0, cache_ttl=60)
    state = _state(monkeypatch, source, _Pool({}), _Engine())
    assert await unattached_source(state, "orders-pg") is source
    with pytest.raises(SourceNotListable) as refused:
        await require_live_attach(state, "orders-pg", "tables")
    message = str(refused.value)
    assert "'orders-pg'" in message and "tables" in message and "no live attach" in message
    # An id that is not a registered source is Provisa's own catalog: the engine lists it.
    await require_live_attach(state, "provisa-admin", "tables")


async def test_an_attached_source_is_still_listed_by_the_engine(monkeypatch):
    state = _state(monkeypatch, _source(), _Pool({}), _Engine())
    assert await unattached_source(state, "orders-pg") is None
    await require_live_attach(state, "orders-pg", "tables")


# -- the callers ------------------------------------------------------------------------------------


async def test_column_metadata_of_a_floored_source_never_asks_the_engine(monkeypatch):
    from provisa.api.admin.schema_query import resolve_available_columns_metadata

    pool = _Pool({"information_schema.columns": _PG_COLUMNS, "PRIMARY KEY": [("id",)]})
    engine = _Engine()
    _state(monkeypatch, _source(replicate=0, cache_ttl=60), pool, engine)

    columns = await resolve_available_columns_metadata("orders-pg", "public", "orders")

    assert [(c.name, c.data_type, c.is_primary_key) for c in columns] == [
        ("id", "integer", True),
        ("name", "text", False),
        ("placed_at", "timestamp", False),
        ("tags", "json", False),
        ("amounts", "json", False),
        ("status", "text", False),
        ("ship_to", "json", False),
        ("stops", "json", False),
    ]
    # REQ-1965: the hidden attributes, read from the catalog's own spelling of each type; a
    # character column keeps its native type the same way (REQ-1961).
    assert {
        c.name: (c.array_depth, c.element_type, c.native_type) for c in columns if c.native_type
    } == {
        "name": (0, None, "character varying(40)"),
        "tags": (1, "text", "text[]"),
        "amounts": (1, "numeric(18,2)", "numeric(18,2)[]"),
        "ship_to": (0, None, "address"),
        "stops": (0, None, "address[]"),
    }
    # The source's own driver listed them: the spelling is PostgreSQL's.
    assert {c.native_platform for c in columns if c.native_type} == {"postgresql"}
    assert engine.statements == []


async def test_a_floored_table_the_driver_cannot_list_is_refused_not_answered_empty(monkeypatch):
    from provisa.api.admin import schema_query

    engine = _Engine()
    _state(monkeypatch, _source(replicate=0, cache_ttl=60), _Pool({}), engine)

    async def _no_listing(*args: Any, **kwargs: Any) -> None:
        del args, kwargs

    monkeypatch.setattr("provisa.api.admin.introspect.native_column_typings", _no_listing)
    with pytest.raises(SourceNotListable):
        await schema_query.resolve_available_columns_metadata("orders-pg", "public", "orders")
    assert engine.statements == []


@pytest.mark.parametrize(
    ("stype", "native", "attributes"),
    [
        (SourceType.duckdb, "VARCHAR[]", (1, "text", "varchar[]")),
        (SourceType.duckdb, "DECIMAL(18,2)[][]", (2, "numeric(18,2)", "decimal(18,2)[][]")),
        (
            SourceType.duckdb,
            "STRUCT(a INTEGER, b VARCHAR)",
            (0, None, "struct(a integer, b varchar)"),
        ),
        (SourceType.clickhouse, "Array(String)", (1, "text", "array(string)")),
        (SourceType.trino, "array(row(a integer))", (0, None, "array(row(a integer))")),
    ],
)
async def test_registration_suggests_json_for_a_native_array_struct_or_map(
    monkeypatch, stype, native, attributes
):
    """REQ-1965: a reader that lists a column in the source's own spelling has it suggested as
    json, with the hidden attributes read from that spelling."""
    from provisa.api.admin.schema_query import resolve_available_columns_metadata

    # Each driver words its catalog statements its own way; the column listing is the one that
    # is not the primary-key lookup.
    answers = {"PRIMARY": [], "KEY": [], "pk": [], "": [("id", "integer"), ("tags", native)]}
    _state(
        monkeypatch,
        _source(stype=stype, replicate=0, cache_ttl=60),
        _Pool(answers, stype.value),
        _Engine(),
    )

    columns = await resolve_available_columns_metadata("orders-pg", "public", "orders")

    assert [(c.name, c.data_type) for c in columns] == [("id", "integer"), ("tags", "json")]
    tags = columns[1]
    assert (tags.array_depth, tags.element_type, tags.native_type) == attributes
    assert columns[0].native_type is None


async def test_a_column_that_is_json_at_its_source_carries_no_hidden_attribute(monkeypatch):
    from provisa.api.admin.schema_query import resolve_available_columns_metadata

    # MySQL's catalog reports a column's precision and scale beside its type.
    listed = [("id", "int", 10, 0), ("doc", "json", None, None)]
    answers = {"PRIMARY": [], "KEY": [], "pk": [], "": listed}
    _state(
        monkeypatch,
        _source(stype=SourceType.mysql, replicate=0, cache_ttl=60),
        _Pool(answers, "mysql"),
        _Engine(),
    )

    columns = await resolve_available_columns_metadata("orders-pg", "public", "orders")

    doc = columns[1]
    assert (doc.data_type, doc.array_depth, doc.element_type, doc.native_type) == (
        "json",
        0,
        None,
        None,
    )


async def test_table_search_of_a_floored_source_never_asks_the_engine(monkeypatch):
    from provisa.api.admin import table_search_router

    pool = _Pool(
        {
            "information_schema.tables": [("orders", "Orders placed")],
            "information_schema.columns": _PG_COLUMNS,
        }
    )
    engine = _Engine()
    state = _state(monkeypatch, _source(replicate=0, cache_ttl=60), pool, engine)

    async def _pool() -> Any:
        return SimpleNamespace(acquire=lambda: _Acquire())

    monkeypatch.setattr("provisa.api.admin.schema._get_pool", _pool)
    candidates = await table_search_router._candidates_live("orders-pg", "public", state)

    # REQ-464: the tables are listed by the driver; their columns are not fetched on the
    # request (one statement a table) -- they are loaded lazily, a schema at a time.
    assert [(c.name, c.columns) for c in candidates] == [("orders", [])]
    assert not [sql for sql in pool.asked if "information_schema.columns" in sql[1]]
    assert engine.statements == []


async def test_the_catalog_index_of_a_floored_source_never_asks_the_engine(monkeypatch):
    from provisa.discovery import catalog_cache

    pool = _Pool(
        {
            "information_schema.schemata": [("public",)],
            "information_schema.tables": [("orders", None)],
            "information_schema.columns": _PG_COLUMNS,
            "pg_proc": [],
        }
    )
    engine = _Engine()
    source = _source(replicate=0, cache_ttl=60)
    state = _state(monkeypatch, source, pool, engine)
    written: list[tuple[str, str, list]] = []

    async def _write(_pool, source_id, schema_name, tables):
        written.append((source_id, schema_name, [(t.table_name, t.column_names) for t in tables]))

    monkeypatch.setattr(catalog_cache, "write_cache", _write)
    control_plane = SimpleNamespace(acquire=lambda: _Acquire())
    state.tenant_db = control_plane  # the state store the index is written through

    await catalog_cache.index_source(
        "orders-pg", control_plane, engine, pool, state.source_types, state
    )

    # REQ-464: the index records the tables; column names are loaded on first search.
    assert written == [("orders-pg", "public", [("orders", [])])]
    assert not [sql for sql in pool.asked if "information_schema.columns" in sql[1]]
    assert engine.statements == []


async def test_the_catalog_index_registers_none_of_the_sources_routines(monkeypatch):
    """REQ-887: indexing a source's catalog records its tables on offer and registers nothing: a
    routine the source holds stays on offer until a steward registers it as a command."""
    from unittest.mock import AsyncMock

    from provisa.core.repositories import function as function_repo
    from provisa.discovery import catalog_cache

    pool = _Pool(
        {
            "information_schema.schemata": [("public",)],
            "information_schema.tables": [("orders", None)],
            "information_schema.columns": _PG_COLUMNS,
            "pg_proc": [
                ("public", "close_order", "p", "v", False, ["order_id"], ["integer"], None)
            ],
        }
    )
    engine = _Engine()
    state = _state(monkeypatch, _source(replicate=0, cache_ttl=60), pool, engine)
    monkeypatch.setattr(catalog_cache, "write_cache", AsyncMock())
    upsert = AsyncMock()
    monkeypatch.setattr(function_repo, "upsert_function", upsert)
    monkeypatch.setattr(function_repo, "get_function", AsyncMock(return_value=None))
    control_plane = SimpleNamespace(acquire=lambda: _Acquire())
    state.tenant_db = control_plane  # the state store the index is written through

    await catalog_cache.index_source(
        "orders-pg", control_plane, engine, pool, state.source_types, state
    )

    upsert.assert_not_called()
