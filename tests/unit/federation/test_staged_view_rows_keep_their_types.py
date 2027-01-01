# Copyright (c) 2026 Kenneth Stott
# Canary: 5b0c9e52-7d1f-4a86-93e4-c2f86a1d0b37
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A view whose rows are staged beside its table as they are read (REQ-788) is stored and served as
one whose rows are not: DuckDB computes it and a PostgreSQL server stores it, which has no type for
some of DuckDB's (a ``SUM`` of integers is a ``HUGEINT``)."""

# Requirements: REQ-788, REQ-826, REQ-970

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

from tests.embedded_pg import start_local_postgres
from tests.helpers import build_through_a_stand_in_pipeline, hold_registered_tables

from provisa.federation.engine import build_duckdb_engine
from provisa.federation.execution_auth import run_as_system
from provisa.federation.replica_address import ReplicaRoutes
from provisa.federation.runtime import EngineRuntime
from provisa.mv.bitemporal import BitemporalSpec
from provisa.mv.models import MVDefinition
from provisa.mv.refresh import refresh_mv
from provisa.mv.registry import MVRegistry
from provisa.mv.store_sql import select_all

_SCHEMA = "mv_staged"

# One column of each type, by name.
_VALUES = {
    "whole": "9007199254740993::BIGINT",
    "small": "2::INTEGER",
    "sized": "1234567890123456.1234::DECIMAL(20, 4)",
    "list": "[9007199254740993, 2]::BIGINT[]",
    "texts": "['a', 'b,c']",
    "struct": "{'a': 9007199254740993, 'b': 'x'}",
    "structs": "[{'a': 1, 'b': 'x'}]",
    "span": "INTERVAL '1 month 2 days 03:04:05.5'",
    "ident": "'6ec1b0f7-6f6f-4f0e-9b1a-0a7d2b7b5a11'::UUID",
    "instant": "TIMESTAMPTZ '2026-01-02 03:04:05.123456+00'",
    "moment": "TIMESTAMP '2026-01-02 03:04:05.123456'",
    "single": "1.1::FLOAT",
    "bytes": "'ab'::BLOB",
}

# What DuckDB writes to no PostgreSQL column, by whether the view is a history: its STRUCT, and, in
# the JSON column a list lands as, a list of text. The build is refused, staged or not.
_REFUSED = {
    False: {'MAX("texts")', 'MAX("struct")', 'MAX("structs")'},
    True: {'MAX("struct")', 'MAX("structs")'},
}


@pytest.fixture(scope="module")
def store():
    server = start_local_postgres()
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture
def engine(store, monkeypatch):
    monkeypatch.setenv("PROVISA_MATERIALIZE_URL", store.dsn())
    build_through_a_stand_in_pipeline(monkeypatch)
    hold_registered_tables(monkeypatch, "src")
    state = SimpleNamespace(
        config=None,
        engine_conn_kwargs={},
        source_types={},
        source_catalogs={},
        tables=[],
        replica_routes=ReplicaRoutes(),
        view_sql_map={},
        schema_build_cache={"tables": []},
    )
    runtime = EngineRuntime(build_duckdb_engine(), state)
    duck = runtime.engine.backend._store_runtime()  # noqa: SLF001
    columns = ", ".join(f'{value} AS "{name}"' for name, value in _VALUES.items())
    duck.connection.execute(f"CREATE TABLE src AS SELECT 1 AS id, {columns}")
    duck.connection.execute(f"INSERT INTO src SELECT 2 AS id, {columns.replace('993', '995')}")
    yield runtime
    duck.close()
    with psycopg.connect(store.dsn(), autocommit=True) as conn:
        conn.execute(f'DROP SCHEMA IF EXISTS "{_SCHEMA}" CASCADE')


async def _built(
    engine, store, monkeypatch, sql: str, *, staged: bool, history: bool = False
) -> Any:
    """The view of ``sql`` built twice, ``staged`` or not: its columns' types in the store, its rows
    there as text, and its rows as the engine serves them. Why its build failed, where it did."""
    name = "staged" if staged else "direct"
    mv = MVDefinition(
        id=name,
        source_tables=[],
        target_catalog="mat_store",
        target_schema=_SCHEMA,
        target_table=name,
        sql=sql,
        bitemporal=BitemporalSpec(key=("id",)) if history else None,
    )
    registry = MVRegistry()
    registry.register(mv)
    monkeypatch.setattr(engine, "reads_files", lambda _tree, _authorization: staged)
    for _ in range(2):
        await refresh_mv(engine, mv, registry)
        if mv.last_error is not None:
            return mv.last_error
    with psycopg.connect(store.dsn(), autocommit=True) as conn:
        tables = conn.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = %s", [_SCHEMA]
        ).fetchall()
        assert not [t for (t,) in tables if t.startswith("stage_")]
        types = conn.execute(
            "SELECT a.attname, format_type(a.atttypid, a.atttypmod) FROM pg_attribute a "
            "WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND a.attname NOT LIKE 'sys_%%' "
            "ORDER BY a.attnum",
            [f"{_SCHEMA}.{name}"],
        ).fetchall()
        columns = ", ".join(f'"{column}"::text' for column, _ in types)
        rows = conn.execute(f'SELECT {columns} FROM "{_SCHEMA}"."{name}" ORDER BY 1').fetchall()
    read = await run_as_system(engine, select_all(mv.stored_table()), "test")
    shown = [i for i, column in enumerate(read.column_names) if not column.startswith("sys_")]
    served = sorted(repr([row[i] for i in shown]) for row in read.rows)
    return types, rows, served


async def test_a_sum_of_integers_is_whole(engine, store, monkeypatch):
    sql = "SELECT SUM(whole) AS s, SUM(small) AS n, MAX(whole) AS m FROM src"
    types, rows, served = await _built(engine, store, monkeypatch, sql, staged=True)
    assert types == [("s", "bigint"), ("n", "bigint"), ("m", "bigint")]
    assert rows == [("18014398509481988", "4", "9007199254740995")]
    assert served == ["[18014398509481988, 4, 9007199254740995]"]


async def test_a_sum_of_integers_by_group_is_whole(engine, store, monkeypatch):
    sql = "SELECT id, SUM(whole) AS s, SUM(small) AS n FROM src GROUP BY id"
    types, _, served = await _built(engine, store, monkeypatch, sql, staged=True)
    assert types == [("id", "integer"), ("s", "bigint"), ("n", "bigint")]
    assert served == ["[1, 9007199254740993, 2]", "[2, 9007199254740995, 2]"]


@pytest.mark.parametrize("history", [False, True], ids=["replaced", "history"])
@pytest.mark.parametrize(
    "item",
    [
        "SUM(whole)",
        "SUM(small)",
        "AVG(small)",
        "SUM(sized)",
        *(f'MAX("{name}")' for name in _VALUES),
    ],
)
async def test_a_staged_view_is_stored_and_served_as_one_that_is_not(
    engine, store, monkeypatch, item, history
):
    sql = f"SELECT id, {item} AS v FROM src GROUP BY id"
    direct = await _built(engine, store, monkeypatch, sql, staged=False, history=history)
    staged = await _built(engine, store, monkeypatch, sql, staged=True, history=history)
    if item in _REFUSED[history]:
        assert isinstance(direct, str) and isinstance(staged, str)
        return
    assert not isinstance(direct, str), direct
    assert staged == direct
