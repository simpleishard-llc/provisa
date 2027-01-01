# Copyright (c) 2026 Kenneth Stott
# Canary: 6b78d69d-21c6-4684-aed2-6592c775c961
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A GraphQL answer over HTTP is written of a direct PostgreSQL read as libpq holds it, with no
Python row in between (REQ-2194, REQ-2403): lists flat and nested, past one batch too, an
aggregate and a read by key. Its bytes are the ones the driver's Python rows are written as, for
every type the type bench holds, a masked column and a computed one, and the response cache keeps
and serves the same answer. Run over the real driver, the pipeline's own terminal
(``open_plan_rows``) and the endpoint's streamed answer."""

# Requirements: REQ-2194, REQ-2399, REQ-2403

from __future__ import annotations

import json
import sys
import uuid
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

from provisa.api.data import endpoint as E
from provisa.cache.parts import Keep, PartsStore
from provisa.compiler.sql_types import ColumnRef
from provisa.core.statement_warnings import collecting
from provisa.executor.drivers.postgresql import PgRows, PostgreSQLDriver
from provisa.pgwire import _pipeline as P
from provisa.transpiler.router import Route
from tests.bound_statements import Handed, authored
from tests.embedded_pg import PASSWORD, ROLE
from tests.helpers import stand_in_plan
from tests.unit.test_graphql_streamed_answer import _FIELD_ARGS, _compiled, _store

BENCH = Path(__file__).resolve().parents[2] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import pg_types  # noqa: E402

# The unit tests' server is built without libxml, so it takes no xml value: those columns hold NULL
# here, and the bench's own run (tests/integration/test_bench_types_e2e.py) reads the values.
_XML = {"xml", "_xml"}
_FAMILIES = [
    replace(
        family,
        cases=tuple(
            case
            for case in family.cases
            if case.label == pg_types.NULL_LABEL or family.column(case.column).pgtype not in _XML
        ),
    )
    for family in pg_types.FAMILIES
]

# Three of the driver's batches and a part of one.
_PEOPLE = 3_500


@pytest.fixture(scope="module")
def database(embedded_postgres):
    """A database of this module's holding the type bench's tables and two of its own."""
    name = f"reads_libpq_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name}")  # pyright: ignore[reportArgumentType]
        with psycopg.connect(embedded_postgres.dsn(name), autocommit=True) as conn:
            for family in _FAMILIES:
                for statement in pg_types.create_statements(family):
                    conn.execute(statement)  # pyright: ignore[reportArgumentType]
            conn.execute("CREATE TABLE teams (id integer PRIMARY KEY, name text)")
            conn.execute("INSERT INTO teams VALUES (1, 'red'), (2, NULL), (3, 'none in it')")
            conn.execute(
                "CREATE TABLE people (id integer PRIMARY KEY, team integer, name text, "
                "pay numeric(10,2), doc jsonb, born date, seen timestamptz)"
            )
            # Team 1's people are read in the driver's first three batches.
            conn.execute(
                "INSERT INTO people SELECT g, CASE WHEN g <= 3200 THEN 1 ELSE 2 END, "
                "'né \"' || g, g / 7.0, CASE WHEN g % 3 > 0 THEN "
                "jsonb_build_object('n', g, 'tags', jsonb_build_array('a', NULL)) END, "
                "DATE '1999-01-01' + g, TIMESTAMPTZ '2024-07-01 12:00:00+00' + g * INTERVAL '1 h' "
                f"FROM generate_series(1, {_PEOPLE}) g"
            )
        yield embedded_postgres.port, name
        admin.execute(f"DROP DATABASE {name} WITH (FORCE)")  # pyright: ignore[reportArgumentType]


@pytest.fixture
async def driver(database):
    port, name = database
    made = PostgreSQLDriver()
    await made.connect("127.0.0.1", port, name, ROLE, PASSWORD)
    yield made
    await made.close()


class _AsRows:
    """A driver's stream for a consumer that reads Python rows."""

    libpq_columns = None

    def __init__(self, stream: Any) -> None:
        self.column_names, self.column_types = stream.column_names, stream.column_types
        self.fetch, self.close = stream.fetch, stream.close


class _Pools(Handed):
    """The source pools of one PostgreSQL source."""

    def __init__(self, driver: PostgreSQLDriver, *, as_rows: bool) -> None:
        self._driver, self._as_rows = driver, as_rows

    def has(self, _source_id: str) -> bool:
        return True

    supports_stream = has

    def bind_style(self, _source_id: str) -> Any:
        return self._driver.bind_style

    async def open_stream(self, _source_id: str, statement: Any) -> Any:
        stream = await self._driver.open_stream(statement)
        return _AsRows(stream) if self._as_rows else stream


@pytest.fixture
def answer(monkeypatch, driver):
    """Answers a compiled field whose statement is ``sql``, as the endpoint does."""
    monkeypatch.setattr(P, "_response_cache_org_id", lambda state: "acme")
    monkeypatch.setattr(E, "_record_per_source_stats", lambda *a, **k: None)
    loads = PgRows.rows

    async def _audit(plan: Any, status: int, state: Any = None, **kw: Any) -> None:
        pass

    monkeypatch.setattr(P, "finalize_audit", _audit)

    async def _answer(
        compiled: Any, sql: str, *, as_rows: bool = False, store: Any = None, keep: Any = None
    ) -> bytes:
        direct = SimpleNamespace(bound=lambda style, values: authored(sql, "postgres", style))

        async def _govern(statement: Any, role_id: str, **kw: Any) -> Any:
            return stand_in_plan(
                route=Route.DIRECT,
                source_id="pg",
                sources={"pg"},
                sql=sql,
                direct=direct,
                answer_parts=True,
                stamp=P._mint_stamp(),
            )

        def _refused(self: PgRows) -> list[tuple]:
            raise AssertionError("Python rows were built of a read the encoder reads from libpq")

        monkeypatch.setattr(P, "govern_graphql_stream", _govern)
        monkeypatch.setattr(P, "graphql_part_keep", lambda plan, state: keep)
        monkeypatch.setattr(PgRows, "rows", loads if as_rows else _refused)
        state = SimpleNamespace(
            response_cache_store=store if store is not None else _store(),
            redis_url=None,
            source_pools=_Pools(driver, as_rows=as_rows),
        )
        with collecting():
            response = await E._streamed_answer([compiled], None, state, "r", _FIELD_ARGS)
            return b"".join([chunk async for chunk in response.body_iterator])

    return _answer


def _col(name: str, nested_in: str | None = None, **said: Any) -> ColumnRef:
    cardinality = "one-to-many" if nested_in else None
    return ColumnRef(None, name, name, nested_in, cardinality, exact_decimals=True, **said)


_FLAT = [
    _col("id", integer=True),
    _col("name"),
    _col("pay"),
    _col("doc", json=True),
    _col("born"),
    _col("seen"),
    _col("masked"),
    _col("computed"),
]
_FLAT_SQL = (
    "SELECT id, name, pay, doc, born, seen, "
    "CASE WHEN name IS NULL THEN NULL ELSE '***' || RIGHT(name, 2) END AS masked, "
    "pay * 2 + 1 AS computed FROM people ORDER BY id"
)
_NESTED = [
    _col("id", integer=True),
    _col("name"),
    _col("name", "people"),
    _col("pay", "people"),
    _col("doc", "people", json=True),
    ColumnRef(None, "p", "p", "people", "one-to-many", row_id="row"),
    ColumnRef(None, "t", "t", None, row_id="number"),
]
_NESTED_SQL = (
    "SELECT t.id, t.name, p.name AS pname, p.pay, p.doc, p.id AS p, t.id AS t "
    "FROM teams t LEFT JOIN people p ON p.team = t.id ORDER BY t.id, p.id"
)


@pytest.mark.parametrize("limit", ["", " LIMIT 5000", " LIMIT 3", " LIMIT 0"])
async def test_a_flat_list_is_written_of_libpqs_result(answer, limit):
    compiled = _compiled("people", _FLAT)
    body = await answer(compiled, _FLAT_SQL + limit)
    assert body == await answer(compiled, _FLAT_SQL + limit, as_rows=True)
    rows = json.loads(body)["data"]["people"]
    assert len(rows) == {"": _PEOPLE, " LIMIT 5000": _PEOPLE}.get(limit, len(rows))
    if rows:
        assert rows[0] == {
            "id": 1,
            "name": 'né "1',
            "pay": "0.14",
            "doc": {"n": 1, "tags": ["a", None]},
            "born": "1999-01-02",
            "seen": "2024-07-01T13:00:00+00:00",
            "masked": '***"1',
            "computed": "1.28",
        }


@pytest.mark.parametrize("limit", ["", " LIMIT 5000"])
async def test_a_nested_list_is_written_of_libpqs_result(answer, limit):
    """A root whose rows come in several of the driver's batches is one object."""
    compiled = _compiled("teams", _NESTED)
    body = await answer(compiled, _NESTED_SQL + limit)
    assert body == await answer(compiled, _NESTED_SQL + limit, as_rows=True)
    teams = json.loads(body)["data"]["teams"]
    assert [(t["id"], t["name"], len(t["people"])) for t in teams] == [
        (1, "red", 3200),
        (2, None, 300),
        (3, "none in it", 0),
    ]


async def test_a_read_by_key_and_an_aggregate_are_written_of_libpqs_result(answer):
    by_key = _compiled("person", _FLAT, single_row=True)
    one = _FLAT_SQL.replace("ORDER BY", "WHERE id = 7 ORDER BY")
    body = await answer(by_key, one)
    assert body == await answer(by_key, one, as_rows=True)
    assert json.loads(body)["data"]["person"]["id"] == 7

    totals = [_col("count", "aggregate", integer=True), _col("sum", "aggregate")]
    totals = [ColumnRef(None, c.field_name, c.field_name, "aggregate", None) for c in totals]
    grouped = _compiled("people_aggregate", totals, is_aggregate=True, agg_alias="aggregate")
    sql = "SELECT COUNT(*) AS count, SUM(pay) AS sum FROM people"
    body = await answer(grouped, sql)
    assert body == await answer(grouped, sql, as_rows=True)
    assert json.loads(body)["data"]["people_aggregate"]["aggregate"]["count"] == _PEOPLE


@pytest.mark.parametrize("columns, sql", [(_FLAT, _FLAT_SQL), (_NESTED, _NESTED_SQL)])
async def test_the_response_cache_keeps_and_serves_the_same_answer(answer, columns, sql):
    compiled, store = _compiled("rows", columns), _store()
    keep = Keep(key="k", ttl=60)
    uncached = await answer(compiled, sql)
    assert await answer(compiled, sql, store=store, keep=keep) == uncached
    # Nothing is read of the source: its statement is no longer one that runs.
    assert await answer(compiled, "SELECT 1 / 0", store=store, keep=keep) == uncached


async def test_a_kept_list_is_landed_in_a_few_entries(answer, monkeypatch):
    """The store takes and gives an entry at a time: libpq's 1,000-row batches are joined, so a
    hit on a long list does not read one entry for each."""
    landed: list[int] = []
    push = PartsStore._push

    async def _push(self: PartsStore, key: str, batch: list[bytes]) -> bool:
        landed.extend(len(entry) for entry in batch)
        return await push(self, key, batch)

    monkeypatch.setattr(PartsStore, "_push", _push)
    compiled = _compiled("rows", _FLAT)
    long = _FLAT_SQL.replace("FROM people", "FROM people CROSS JOIN generate_series(1, 6)")
    for sql in (_FLAT_SQL, long):
        landed.clear()
        body = await answer(compiled, sql, store=_store(), keep=Keep(key="k", ttl=60))
        assert body == await answer(compiled, sql, as_rows=True)
        assert len(landed) <= -(-sum(landed) // E._LIST_ENTRY_BYTES), landed
        assert all(size >= E._LIST_ENTRY_BYTES for size in landed[:-1]), landed
    assert len(landed) > 1


_INTEGERS = {"int2", "int4", "int8"}


def _typed(column: Any) -> ColumnRef:
    """The bench's column as its registered type has the compiler describe it."""
    return _col(
        column.name,
        json=column.pgtype in ("json", "jsonb"),
        integer=column.pgtype in _INTEGERS,
        number=column.pgtype == "money" or column.ddl == "numeric",
    )


async def _outcome(
    answer: Any, column: Any, table: str, *, as_rows: bool, case: int | None = None
) -> Any:
    """The answer's bytes, or how it is refused: of the column's every row, or of one ``case``."""
    compiled = _compiled("t", [_col(pg_types.KEY, integer=True), _typed(column)])
    one = "" if case is None else f"WHERE {pg_types.KEY} = {case} "
    sql = f"SELECT {pg_types.KEY}, {column.name} FROM {table} {one}ORDER BY {pg_types.KEY}"
    try:
        return await answer(compiled, sql, as_rows=as_rows)
    except Exception as exc:  # noqa: BLE001 -- the outcome compared
        return type(exc), str(exc)


@pytest.mark.parametrize("family", _FAMILIES, ids=lambda f: f.table)
async def test_every_type_is_written_as_its_python_rows_are(answer, driver, family):
    for column in family.columns:
        read = await _outcome(answer, column, family.table, as_rows=False)
        rows = await _outcome(answer, column, family.table, as_rows=True)
        assert read == rows, column.name
        if isinstance(rows, bytes):
            continue
        # One value refused hides the others' text: each is read by itself.
        for n, case in enumerate(family.cases, 1):
            if case.column == column.name:
                read = await _outcome(answer, column, family.table, as_rows=False, case=n)
                rows = await _outcome(answer, column, family.table, as_rows=True, case=n)
                assert read == rows, f"{column.name}: {case.label}"


async def test_the_types_read_as_python_rows_are_these(driver):
    """Every type of the bench is read from libpq's result but those no reader of it takes."""
    of_rows = set()
    for family in _FAMILIES:
        for column in family.columns:
            stream = await driver.open_stream(
                authored(f"SELECT {column.name} FROM {family.table}", "postgres", driver.bind_style)
            )
            if stream.libpq_columns is None:
                of_rows.add(column.pgtype)
            await stream.close()
    assert of_rows == set()
