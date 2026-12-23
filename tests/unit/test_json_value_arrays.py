# Copyright (c) 2026 Kenneth Stott
# Canary: 8a41c6d2-0f7b-4e95-b3d8-62e9f1c07a54
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1965, AN ARRAY OF JSON VALUES IS A LIST: a ``json[]`` or ``jsonb[]`` column is a plain JSON
column read as the list of its values, not of their texts, and written back value by value. Each
statement is run by the database it is written for: a real PostgreSQL, and DuckDB over its own
JSON[] and over the VARCHAR[] an attached PostgreSQL's column is there."""

# Requirements: REQ-1965

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import duckdb
import psycopg
import pytest
import sqlglot.expressions as exp

from provisa.compiler.sql_types import ColumnRef
from provisa.core.ir_types import column_typing
from provisa.executor.drivers.postgresql import PostgreSQLDriver
from provisa.transpiler.bind_style import PYFORMAT
from provisa.transpiler.native_json import (
    VALUE_MARKER,
    NativeJsonUnsupported,
    NestedColumn,
    native_json_marker,
    source_projection,
)
from provisa.transpiler.transpile import transpile
from tests.bound_statements import bound
from tests.embedded_pg import DATABASE, PASSWORD, ROLE
from tests.unit.json_encoder.rows import encoded

pytestmark = pytest.mark.unit

#: Each element as its column holds it, and the value a read gives of it.
_ELEMENTS: list[tuple[str | None, Any]] = [
    ('{"b": 1, "a": ["x", null]}', {"b": 1, "a": ["x", None]}),
    ('"he said \\"hi\\", twice, {ok}"', 'he said "hi", twice, {ok}'),
    ("9007199254740993", 9007199254740993),
    ("null", None),  # the JSON null
    (None, None),  # a NULL element
    ("[]", []),
    ("[[1, 2], [3]]", [[1, 2], [3]]),
]
_TEXTS = [text for text, _ in _ELEMENTS]
_VALUES = [value for _, value in _ELEMENTS]
_PG_TYPES = ["json[]", "jsonb[]"]


def _nested(native: str, platform: str = "postgresql") -> NestedColumn:
    typing = column_typing(native, platform)
    return NestedColumn(
        native, typing.array_depth, typing.element_type, platform=typing.native_platform or ""
    )


def _read(relation: str, nested: NestedColumn, dialect: str) -> str:
    """The statement a query of the column ``v`` compiles to over ``relation``."""
    read = exp.alias_(native_json_marker(exp.column("v", "r", quoted=True), nested), "v")
    return transpile(
        f"SELECT {read.sql(dialect='postgres')} FROM {relation} AS r", dialect, generated=False
    )


def _array(native: str, texts: list[str | None]) -> str:
    held = ", ".join("NULL" if t is None else "'" + t.replace("'", "''") + "'" for t in texts)
    return f"CAST(ARRAY[{held}] AS {native})"


@pytest.mark.parametrize("native", ["json[]", "jsonb[]", "_json", "_jsonb"])
def test_it_registers_as_a_plain_json_column(native: str) -> None:
    typing = column_typing(native, "postgresql")
    assert (typing.data_type, typing.array_depth, typing.element_type) == ("json", 0, None)
    assert typing.native_type == native


def test_a_json_column_is_no_natively_nested_one() -> None:
    assert column_typing("jsonb", "postgresql").native_type is None
    assert column_typing("json", "postgresql").native_type is None


@pytest.mark.parametrize("native", _PG_TYPES)
@pytest.mark.parametrize(
    ("array", "want"),
    [
        (_array("{native}", _TEXTS), _VALUES),
        ("CAST('{}' AS {native})", []),
        ("CAST(NULL AS {native})", None),
        (
            "CAST(ARRAY[ARRAY['1', '\"a\"'], ARRAY['[2]', NULL]] AS {native})",
            [[1, "a"], [[2], None]],
        ),
    ],
    ids=["each", "empty", "null", "two_dimensions"],
)
async def test_postgresql_reads_the_values(
    embedded_postgres, native: str, array: str, want: Any
) -> None:
    held = array.replace("{native}", native)
    sql = _read(f"(SELECT {held} AS v)", _nested(native), "postgres")
    driver = PostgreSQLDriver()
    await driver.connect("127.0.0.1", embedded_postgres.port, DATABASE, ROLE, PASSWORD)
    try:
        result = await driver.execute(bound(sql, [], style=PYFORMAT))
    finally:
        await driver.close()
    column = ColumnRef(alias=None, column="v", field_name="v", nested_in=None, json=True)
    assert json.loads(encoded(result.rows, [column]))[0]["v"] == want


def test_a_column_recorded_with_its_element_type_is_read_the_same() -> None:
    """What registration recorded of one before it was a list: depth 1, element json."""
    recorded = NestedColumn("jsonb[]", 1, "json", platform="postgresql")
    assert _read("t", recorded, "postgres") == _read("t", _nested("jsonb[]"), "postgres")


@pytest.mark.parametrize("held", ["JSON[]", "VARCHAR[]"])
def test_duckdb_reads_the_values(held: str) -> None:
    """``VARCHAR[]``: what DuckDB's PostgreSQL attach gives a json[] and a jsonb[] column."""
    con = duckdb.connect()
    con.execute(f"CREATE TABLE t (id INTEGER, v {held})")
    con.execute("INSERT INTO t VALUES (1, ?), (2, []), (3, NULL)", [_TEXTS])
    nested = _nested("json[]", "duckdb") if held == "JSON[]" else _nested("jsonb[]")
    rows = con.execute(_read("t", nested, "duckdb") + " ORDER BY r.id").fetchall()
    assert [None if v is None else json.loads(v) for (v,) in rows] == [_VALUES, [], None]


def test_duckdb_keeps_every_digit_and_an_array_of_arrays() -> None:
    con = duckdb.connect()
    con.execute("CREATE TABLE t (v JSON[][])")
    digits = "123456789012345678901234567890.5"
    con.execute("INSERT INTO t VALUES (?)", [[[digits, None], None, []]])
    (value,) = con.execute(_read("t", _nested("json[][]", "duckdb"), "duckdb")).fetchall()[0]
    assert value == f"[[{digits},null],null,[]]"


@pytest.mark.parametrize("native", _PG_TYPES)
def test_a_replica_lands_the_values(embedded_postgres, native: str) -> None:
    typing = column_typing(native, "postgresql")
    column = SimpleNamespace(
        name="v",
        native_type=typing.native_type,
        array_depth=typing.array_depth,
        element_type=typing.element_type,
    )
    (read,) = source_projection([column], "postgres")
    select = exp.select(read).from_(exp.to_table("r")).sql(dialect="postgres")
    with psycopg.connect(embedded_postgres.dsn()) as con:
        rows = con.execute(f"WITH r AS (SELECT {_array(native, _TEXTS)} AS v) {select}").fetchall()
    assert rows == [(_VALUES,)]


def _written(value: exp.Expr, native: str, dialect: str = "postgres") -> str:
    platform = "duckdb" if dialect == "duckdb" else "postgresql"
    marker = native_json_marker(value, _nested(native, platform), VALUE_MARKER)
    return transpile(f"SELECT {marker.sql(dialect='postgres')} AS v", dialect, generated=False)


@pytest.mark.parametrize("native", _PG_TYPES)
@pytest.mark.parametrize("value", [_VALUES, [], [[1, 2], [3]], [[1, 2], [3, 4]]])
def test_a_list_is_written_value_by_value(embedded_postgres, native: str, value: list) -> None:
    sql = _written(exp.Literal.string(json.dumps(value)), native)
    with psycopg.connect(embedded_postgres.dsn()) as con:
        kind, held, dimensions, elements = con.execute(
            "SELECT CAST(pg_typeof(v) AS TEXT), to_jsonb(v), array_ndims(v), "
            f"ARRAY(SELECT x IS NULL FROM unnest(v) AS x) FROM ({sql}) AS w"
        ).fetchone()  # type: ignore[misc]
    assert (kind, held) == (native, value)
    assert dimensions == (1 if value else None)  # a list in it is one value
    assert elements == [v is None for v in value]


@pytest.mark.parametrize("native", _PG_TYPES)
def test_an_array_is_written_as_the_array_it_is(embedded_postgres, native: str) -> None:
    array = exp.Array(expressions=[exp.Literal.string('{"a": 1}'), exp.Null()])
    literal = exp.Literal.string('{"{\\"a\\": 1}",NULL}')
    with psycopg.connect(embedded_postgres.dsn()) as con:
        for value in (array, literal):
            (held,) = con.execute(_written(value, native)).fetchone()  # type: ignore[misc]
            assert held == [{"a": 1}, None]


def test_a_mutation_writes_the_list() -> None:
    from provisa.compiler.mutation_gen import _nested_value

    assert _nested_value([{"a": 1}, None], _nested("jsonb[]")) == '[{"a": 1}, null]'


def test_duckdb_writes_the_list() -> None:
    con = duckdb.connect()
    con.execute("CREATE TABLE t (v JSON[])")
    sql = _written(exp.Literal.string(json.dumps(_VALUES)), "json[]", "duckdb")
    con.execute(f"INSERT INTO t {sql}")
    (value,) = con.execute(_read("t", _nested("json[]", "duckdb"), "duckdb")).fetchall()[0]
    assert json.loads(value) == _VALUES


def test_an_engine_with_no_verified_form_is_refused_by_name() -> None:
    with pytest.raises(NativeJsonUnsupported) as refused:
        _read("t", _nested("array(json)", "trino"), "trino")
    assert refused.value.params["backend"] == "trino"
    assert refused.value.params["native_type"] == "array(json)"
