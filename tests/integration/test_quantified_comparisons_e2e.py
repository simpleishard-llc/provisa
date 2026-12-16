# Copyright (c) 2026 Kenneth Stott
# Canary: 856e4415-977c-4c05-8fcc-0d0182491bdc
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E: a value compared with ANY, SOME or ALL of a list or of a query's rows answers on the DuckDB
and ClickHouse engines as it does on PostgreSQL (REQ-913, REQ-2236).

Each statement is lowered, bound and run as the engine runs it, over the same rows a real PostgreSQL
answers it over. ClickHouse runs embedded (chdb); its server, read as a source, is asked the same in
test_clickhouse_source_e2e.py."""

# Requirements: REQ-913, REQ-2236

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from tests.quantified import (
    COMPARED,
    MORE,
    QUANTIFIED,
    asked_of,
    clickhouse_ddl,
    in_postgresql,
    named,
    wrong_answers,
)

pytestmark = [pytest.mark.integration, pytest.mark.local_platform]

_DUCKDB_TYPES = {"bigint": "BIGINT", "text": "VARCHAR", "date": "DATE", "text[]": "VARCHAR[]"}


def _duckdb():
    from provisa.federation.duckdb_runtime import DuckDBFederationRuntime
    from provisa.federation.engine import build_duckdb_engine

    runtime = DuckDBFederationRuntime()
    for table, (columns, rows) in COMPARED.items():
        said = ", ".join(f"{name} {_DUCKDB_TYPES[kind]}" for name, kind in columns)
        runtime.connection.execute(f"CREATE TABLE quantified_{table} ({said})")
        marks = ", ".join("?" for _ in columns)
        runtime.connection.executemany(
            f"INSERT INTO quantified_{table} VALUES ({marks})", [list(row) for row in rows]
        )
    return build_duckdb_engine().backend, runtime


def _clickhouse():
    from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime
    from provisa.federation.engine import build_clickhouse_engine

    runtime = ClickHouseFederationRuntime.embedded()
    for statement in clickhouse_ddl():
        runtime._backend.command(statement)
    return build_clickhouse_engine().backend, runtime


@pytest.fixture(scope="module", params=[_duckdb, _clickhouse], ids=["duckdb", "clickhouse"])
def engine(request):
    """An engine's backend, ``COMPARED``'s tables in its runtime."""
    backend, runtime = request.param()
    backend._runtime = runtime
    yield backend
    runtime.close()


def _answer(backend, statement: str, values: list) -> list[tuple] | str:
    """The rows ``backend`` answers ``statement`` with; a refusal is its message."""
    try:
        tree = backend.lower_physical(backend.statement(named(statement)), generated=False)
        bound = backend.bound_physical(tree, values)
        table = backend.execute_arrow(SimpleNamespace(config=None), bound)
        return [tuple(row.values()) for row in table.to_pylist()]
    except Exception as refused:  # noqa: BLE001 -- shown beside the answer it was to give
        return f"{type(refused).__name__}: {str(refused)[:400]}"


def _answers_alike(backend, statements: list[str], values: list) -> None:
    expected = asyncio.run(in_postgresql(statements, values))
    answered = [_answer(backend, statement, values) for statement in statements]
    assert not (wrong := wrong_answers(statements, expected, answered)), wrong


@pytest.mark.parametrize(("predicates", "values"), [*QUANTIFIED, *MORE])
def test_an_engine_answers_a_quantified_comparison_as_postgresql_does(engine, predicates, values):
    """REQ-2236: each comparison with ANY, SOME and ALL says of every row, and keeps as a filter
    and as its negation, what PostgreSQL does of the same rows."""
    _answers_alike(engine, asked_of(predicates), values)


def test_an_engine_compares_groups_windows_and_joins_as_postgresql_does(engine):
    """REQ-2236: an aggregate, a window function and the two sides of a join are compared with a
    list and with a query's rows as PostgreSQL says."""
    counted = "SELECT n FROM {p}"
    statements = [
        "SELECT k, max(n) > ANY($1) AS a, max(n) <= ALL($1) AS b, max(n) = ANY($1) AS c, "
        "max(n) <> ALL($1) AS d FROM {p} AS p GROUP BY k ORDER BY k",
        f"SELECT k, max(n) >= ALL({counted}) AS a, max(n) = ANY({counted}) AS b, "
        f"max(n) < ANY({counted}) AS c FROM {{p}} AS p WHERE k <> ALL($1) GROUP BY k ORDER BY k",
        f"SELECT k FROM {{p}} AS p GROUP BY k HAVING max(n) > ANY({counted}) AND k <> ALL($1) "
        "ORDER BY k",
        "SELECT id, row_number() OVER (ORDER BY id) = ANY($1) AS a, "
        "row_number() OVER (ORDER BY id) < ALL($1) AS b FROM {t} AS t ORDER BY id",
        "SELECT t.id, p.n FROM {t} AS t LEFT JOIN {p} AS p ON p.k = t.id AND p.n <> ALL($1) "
        "ORDER BY t.id, p.n",
        f"SELECT t.id, p.n FROM {{t}} AS t JOIN {{p}} AS p ON p.k = t.id AND t.n > ANY({counted}) "
        "AND p.n <> ALL($1) ORDER BY t.id, p.n",
    ]
    _answers_alike(engine, statements, [[1, 5]])


def test_a_statement_answers_each_list_bound_to_it(engine):
    """REQ-913: one statement, lowered once, answers lists of values, holding a null, empty and
    null in turn: what one binding is told of does not stay for the next."""
    statement = (
        "SELECT id, n = ANY($1) AS a, n <> ALL($1) AS b, n > ANY($1) AS c FROM {t} AS t "
        "WHERE n = ANY($1) OR id = $2 OR n <> ALL($1) ORDER BY id"
    )
    tree = engine.lower_physical(engine.statement(named(statement)), generated=False)
    for listed in ([1, 3], [1, None], [], None, [None], [1, 3]):
        values = [listed, 2]
        table = engine.execute_arrow(
            SimpleNamespace(config=None), engine.bound_physical(tree, values)
        )
        (expected,) = asyncio.run(in_postgresql([statement], values))
        assert [tuple(row.values()) for row in table.to_pylist()] == expected, listed
