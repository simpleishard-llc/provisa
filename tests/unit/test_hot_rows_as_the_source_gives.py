# Copyright (c) 2026 Kenneth Stott
# Canary: 0d6f3b8a-71c4-4e25-9a5e-c2b84f1e7d93
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A small table is held hot whatever types its columns have, and a statement answered from the rows
held is given each value as the source itself gives it (REQ-230, REQ-232, REQ-2171).

Each type is a column of a real table: of PostgreSQL read by the PostgreSQL engine's own runtime, and
of DuckDB read by DuckDB's. The hot tier loads it as a promotion does, and one statement is answered
twice: from the table, and from the rows held. ``test_every_type_a_reader_returns_is_held`` lists the
Python types the readers return, from the readers themselves, so one the tier cannot hold fails here
rather than in a promotion's log."""

# Requirements: REQ-230, REQ-232, REQ-2171

from __future__ import annotations

import asyncio
import ipaddress
import json
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

import duckdb
import pytest
import sqlglot
from dateutil.relativedelta import relativedelta

from provisa.api.data.materialization import _registered_types, _StatementHot
from provisa.cache import hot_tables
from provisa.cache.hot_tables import HotTableManager
from provisa.cache.values_cte import inexact_columns, with_values_ctes
from provisa.compiler.sql_literals import literal_expr
from provisa.core.ir_arrow import StructKey
from provisa.core.ir_types import CalendarText, calendar_text, infinite_date, interval_value
from provisa.transpiler.bind_style import BoundStatement
from tests.governed_pg import governed_database
from tests.hot_rows import ProcessMarks

TABLE_ID = 31
READ = 'SELECT "id", "c" FROM "src"."typed" ORDER BY "id"'


class _Runtime:
    """An engine's reads, over a runtime's ``run``: what the hot tier loads a table through."""

    def __init__(self, dialect: str, run, lower) -> None:
        self.engine = SimpleNamespace(dialect=dialect)
        self.run, self.lower = run, lower

    def engine_physical(self, tree) -> str:
        for table in tree.find_all(sqlglot.exp.Table):
            table.set("catalog", None)
        return tree.sql(dialect="postgres")

    def bound(self, physical: str, values) -> BoundStatement:
        return BoundStatement(self.lower(physical), tuple(values), None)

    async def execute_engine(self, statement, *_args, **_kwargs):
        return self.run(statement)

    def answer(self, pg_sql: str) -> list:
        """The rows, after the types the engine names their columns (PostgreSQL's OIDs, which the
        reads of the other surfaces choose a column's form by)."""
        result = self.run(BoundStatement(self.lower(pg_sql), (), None))
        return [result.column_type_oids, *result.rows]


@pytest.fixture(scope="module")
def pg_engine(embedded_postgres):
    from provisa.federation.pg_runtime import PgFederationRuntime
    from provisa.transpiler.transpile import transpile

    dsn = governed_database(embedded_postgres, "test_hot_rows_as_given").dsn
    runtime = PgFederationRuntime(engine_dsn=dsn)
    runtime._con.cursor().execute("CREATE SCHEMA src")
    yield (
        _Runtime("postgres", runtime.run_sync, lambda s: transpile(s, "postgres", generated=False)),
        runtime._con.cursor(),
    )
    runtime.close()


@pytest.fixture(scope="module")
def duckdb_engine():
    from provisa.executor.drivers.duckdb_arrow import LOSSLESS_ARROW, engine_rows
    from provisa.executor.result import QueryResult
    from provisa.transpiler.transpile import duckdb_lowered, written

    con = duckdb.connect()
    con.execute("SET TimeZone = 'UTC'")
    con.execute("CREATE SCHEMA src")

    def run(statement: BoundStatement) -> QueryResult:
        con.execute(LOSSLESS_ARROW)
        table = con.sql(statement.text).to_arrow_table()
        return QueryResult(rows=engine_rows(table), column_names=table.schema.names)

    yield (
        _Runtime("duckdb", run, lambda s: written(duckdb_lowered(s, generated=False), "duckdb")),
        con,
    )
    con.close()


@pytest.fixture
def acting(monkeypatch):
    monkeypatch.setattr(hot_tables, "_scope_parts", lambda: ("acme", 7))


def _plain(value: object) -> object:
    """``value`` with its type, a buffer as its bytes, to compare: 1 is not 1.0, nor a Decimal."""
    if isinstance(value, memoryview):
        value = bytes(value)
    if isinstance(value, (list, tuple)):
        return type(value).__name__, [_plain(v) for v in value]
    if isinstance(value, dict):
        return type(value).__name__, [(_plain(k), _plain(v)) for k, v in value.items()]
    return type(value).__name__, repr(value)


def _registered(data_type: str, subtype: str | None) -> dict:
    return {
        "id": TABLE_ID,
        "source_id": "src",
        "schema_name": "src",
        "table_name": "typed",
        "columns": [
            {"column_name": "id", "data_type": "integer", "path": None},
            {"column_name": "c", "data_type": data_type, "subtype": subtype, "path": None},
        ],
    }


async def _held(manager: HotTableManager, engine: _Runtime, table: dict) -> list[dict]:
    """The rows of ``src.typed`` as a promotion holds them, and as Redis gives them back."""
    await manager.load_table(
        engine, TABLE_ID, "typed", "src", "engine", "id", _registered_types(table)
    )
    assert manager.is_hot(TABLE_ID), "the table is not held"
    return await manager.get_rows(TABLE_ID)


def _answers(engine: _Runtime, table: dict, *, inlined: bool) -> tuple[list, list]:
    """The statement answered by the source, and by the rows held."""

    async def held() -> _StatementHot:
        manager = HotTableManager(
            redis_url=None, auto_threshold=100, max_rows=1000, marks=ProcessMarks()
        )
        await manager._connect()
        await manager._redis.flushall()
        try:
            stored = await _held(manager, engine, table)
            rows = manager.get_entry(TABLE_ID).rows
            assert [_plain(r) for r in stored] == [_plain(r) for r in rows]
            return _StatementHot(
                manager, SimpleNamespace(tables=[table], federation_engine=engine), [TABLE_ID]
            )
        finally:
            await manager.close()

    entries = asyncio.run(held()).entries
    direct = engine.answer(READ)
    if not inlined:
        assert entries == {}, "a type this engine does not hold exactly is read of its source"
        return direct, direct
    assert set(entries) == {TABLE_ID}
    tree = with_values_ctes(sqlglot.parse_one(READ, read="postgres"), {"typed": entries[TABLE_ID]})
    assert "src" not in tree.sql(dialect="postgres")
    return direct, engine.answer(tree.sql(dialect="postgres"))


#: Each PostgreSQL column type: the IR type and subtype it registers as, and its values.
PG_TYPES: dict[str, tuple[str, str | None, list[str]]] = {
    "smallint": ("smallint", None, ["7"]),
    "bigint": ("bigint", None, ["9223372036854775807"]),
    "boolean": ("boolean", None, ["true", "false"]),
    "text": ("text", None, ["it's \\x41", ""]),
    "real": ("float", None, ["0.1", "NaN"]),
    "double precision": ("double", None, ["0.1", "NaN", "Infinity", "-Infinity"]),
    "numeric(20,5)": ("numeric(20,5)", None, ["1234567890.12345", "NaN"]),
    "uuid": ("uuid", None, ["0d6f3b8a-71c4-4e25-9a5e-c2b84f1e7d93"]),
    "bytea": ("bytea", None, ["\\x00ff27615c", "\\x"]),
    "date": ("date", None, ["2026-12-24", "infinity", "-infinity"]),
    "time": ("time", None, ["01:02:03.000456", "01:02:03", "24:00:00"]),
    "timetz": ("text", "timetz", ["01:02:03.000456+02", "23:59:59-04:30"]),
    "timestamp": (
        "timestamp",
        None,
        ["2026-12-24 01:02:03.000456", "infinity", "-infinity"],
    ),
    "timestamptz": (
        "timestamptz",
        None,
        ["2026-12-24 01:02:03.000456+02", "infinity", "-infinity"],
    ),
    "interval": (
        "interval",
        None,
        ["1 day 00:00:05", "14 mons 3 days 04:05:06.5", "26:01:00", "-1 mons +2 days -00:00:01"],
    ),
    "json": ("json", None, ['{"b": [1, 2.50], "a": "it\'s"}', '"5"', "null"]),
    "jsonb": ("json", "jsonb", ['{"a": 1.50}']),
    "money": ("numeric(21,4)", "money", ["12.34", "-1234.50"]),
    "inet": ("text", "inet", ["10.0.0.1/24", "::1"]),
    "cidr": ("text", "cidr", ["10.0.0.0/24"]),
    "macaddr": ("text", "macaddr", ["08:00:2b:01:02:03"]),
    "int4range": ("text", "int4range", ["[1,10)", "(,4)"]),
    "varbit": ("text", "varbit", ["0101"]),
    "point": ("text", "point", ["(1,2)"]),
    "integer[]": ("integer[]", None, ["{1,NULL,3}", "{}"]),
    "uuid[]": ("uuid[]", None, ["{0d6f3b8a-71c4-4e25-9a5e-c2b84f1e7d93}"]),
    "text[]": ("text[]", None, ['{a,NULL,"it\'s"}']),
    "interval[]": ("interval[]", None, ['{"1 mon 2 days"}']),
    "date[]": ("date[]", None, ["{2026-12-24}"]),
}

#: The types whose rows are inlined under their registered base: the values are the source's, and
#: the engine names the column by the base (text, or integer).
_NAMED_BY_BASE = frozenset({"smallint", "inet", "cidr", "macaddr", "int4range", "varbit", "point"})
#: Values the direct driver reads and the PostgreSQL engine's reader refuses, of the table itself.
_PAST_PYTHON = {
    "date": ["0044-03-15 BC"],
    "timestamp": ["12026-12-24 01:02:03"],
    "timestamptz": ["0044-03-15 00:00:00+00 BC"],
}

#: Each DuckDB column type, as PG_TYPES, its values as DuckDB expressions.
DUCKDB_TYPES: dict[str, tuple[str, str | None, list[str]]] = {
    "BIGINT": ("bigint", None, ["9223372036854775807"]),
    "BOOLEAN": ("boolean", None, ["true"]),
    "VARCHAR": ("text", None, ["'it''s \\x41'"]),
    "DOUBLE": ("double", None, ["0.1"]),
    "DECIMAL(20,5)": ("numeric(20,5)", None, ["1234567890.12345"]),
    "UUID": ("uuid", None, ["'0d6f3b8a-71c4-4e25-9a5e-c2b84f1e7d93'"]),
    "BLOB": ("bytea", None, ["unhex('00ff27615c')"]),
    "DATE": ("date", None, ["'2026-12-24'", "'infinity'", "'-infinity'", "'0044-03-15 (BC)'"]),
    "TIME": ("time", None, ["'01:02:03.000456'", "'24:00:00'"]),
    "TIMETZ": ("text", "timetz", ["'01:02:03.000456+02'", "'23:59:59-04:30'"]),
    "TIMESTAMP": (
        "timestamp",
        None,
        ["'2026-12-24 01:02:03.000456'", "'infinity'", "'-infinity'", "'12026-12-24 01:02:03'"],
    ),
    "TIMESTAMPTZ": (
        "timestamptz",
        None,
        ["'2026-12-24 01:02:03.000456+02'", "'infinity'", "'-infinity'"],
    ),
    "JSON": ("json", None, ["'{\"a\": 1.50}'"]),
}
#: The types a hot table is not inlined for on DuckDB (REQ-2171): held, and read of the source.
DUCKDB_READ_OF_THE_SOURCE: dict[str, tuple[str, str | None, list[str]]] = {
    "INTERVAL": ("interval", None, ["'14 months 3 days 04:05:06.5'", "'5 seconds'"]),
    "TEXT": ("text", None, ["'a' || chr(0)"]),
    "UUID[]": ("uuid[]", None, ["['0d6f3b8a-71c4-4e25-9a5e-c2b84f1e7d93']"]),
    "BLOB[]": ("bytea[]", None, ["[unhex('00ff')]"]),
}


@pytest.mark.parametrize("pg_type", PG_TYPES)
def test_postgresql_answers_from_the_rows_held_as_from_the_table(pg_engine, acting, pg_type):
    engine, cur = pg_engine
    data_type, subtype, values = PG_TYPES[pg_type]
    cur.execute("DROP TABLE IF EXISTS src.typed")
    cur.execute(f"CREATE TABLE src.typed (id integer, c {pg_type})")
    for i, value in enumerate([*values, None]):
        cur.execute("INSERT INTO src.typed VALUES (%s, %s)", (i, value))
    direct, hot = _answers(engine, _registered(data_type, subtype), inlined=True)
    assert len(direct) == len(values) + 2
    if pg_type in _NAMED_BY_BASE:
        direct, hot = direct[1:], hot[1:]
    assert [_plain(r) for r in hot] == [_plain(r) for r in direct]


@pytest.mark.parametrize("duckdb_type", {**DUCKDB_TYPES, **DUCKDB_READ_OF_THE_SOURCE})
def test_duckdb_answers_from_the_rows_held_as_from_the_table(duckdb_engine, acting, duckdb_type):
    engine, con = duckdb_engine
    inlined = duckdb_type in DUCKDB_TYPES
    data_type, subtype, values = {**DUCKDB_TYPES, **DUCKDB_READ_OF_THE_SOURCE}[duckdb_type]
    con.execute(f"CREATE OR REPLACE TABLE src.typed (id INTEGER, c {duckdb_type})")
    for i, value in enumerate([*values, "NULL"]):
        con.execute(f"INSERT INTO src.typed VALUES ({i}, {value})")
    direct, hot = _answers(engine, _registered(data_type, subtype), inlined=inlined)
    assert len(direct) == len(values) + 2
    assert [_plain(r) for r in hot] == [_plain(r) for r in direct]


def test_a_struct_is_answered_as_the_json_of_the_table(duckdb_engine, acting):
    """A struct, a map and a fixed array register as JSON: the rows held answer the JSON every
    surface writes of the value, whatever is inside it."""
    from provisa.api.json_response import dumps

    engine, con = duckdb_engine
    con.execute(
        "CREATE OR REPLACE TABLE src.typed AS SELECT 1 AS id, {"
        "'u': '0d6f3b8a-71c4-4e25-9a5e-c2b84f1e7d93'::UUID, 'd': 1.50::DECIMAL(10,2), "
        "'t': '01:02:03.500'::TIME, 'at': '2026-12-24 01:02:03+02'::TIMESTAMPTZ, "
        "'b': unhex('00ff'), 'i': INTERVAL '1 month 2 days', 'x': 'infinity'::DATE, "
        "'n': 'nan'::DOUBLE, 'f': [1, 2]::INTEGER[2], 'm': MAP {'k': DATE '2026-01-02'}} AS c"
    )
    direct, hot = _answers(engine, _registered("json", None), inlined=True)
    said = json.loads(dumps(direct[1][1]), parse_float=str)
    assert json.loads(hot[1][1], parse_float=str) == said


def _pg_samples(embedded_postgres) -> dict[str, list]:
    """What the direct PostgreSQL driver reads of every type above."""
    import psycopg

    from provisa.executor.drivers.postgresql import _configure

    seen: dict[str, list] = {}
    with psycopg.connect(embedded_postgres.dsn()) as conn:
        _configure(conn)
        for pg_type, (_ir, _sub, values) in PG_TYPES.items():
            for value in [*values, *_PAST_PYTHON.get(pg_type, [])]:
                row = conn.execute(f"SELECT CAST(%s AS {pg_type})", (value,)).fetchone()  # pyright: ignore[reportArgumentType]
                seen.setdefault(f"postgresql {pg_type}", []).append(row[0])
    return seen


def _duckdb_samples() -> dict[str, list]:
    """What the DuckDB engine reads of every type DuckDB has."""
    from provisa.executor.drivers.duckdb_arrow import LOSSLESS_ARROW, engine_rows

    with duckdb.connect() as con:
        con.execute(LOSSLESS_ARROW)
        table = con.execute("SELECT * FROM test_all_types()").to_arrow_table()
        keyed = con.execute("SELECT MAP {{'a': 1}: 'x'} AS struct_keyed").to_arrow_table()
    seen = {
        f"duckdb {name}": [row[i] for row in engine_rows(table)]
        for i, name in enumerate(table.schema.names)
    }
    seen["duckdb struct_keyed"] = [row[0] for row in engine_rows(keyed)]
    return seen


def _trino_samples() -> dict[str, list]:
    """What the Trino client maps each of Trino's types to."""
    from provisa.executor.trino import value_mapper

    def of(raw: str, *arguments) -> dict:
        kinds = {int: "LONG", str: "VARIABLE", dict: "TYPE"}
        return {
            "rawType": raw,
            "arguments": [{"kind": kinds[type(a)], "value": a} for a in arguments],
        }

    integer, char = of("integer"), of("varchar", 10)
    row = {
        "rawType": "row",
        "arguments": [
            {
                "kind": "NAMED_TYPE",
                "value": {"fieldName": {"name": name}, "typeSignature": signature},
            }
            for name, signature in (("a", integer), ("b", char))
        ],
    }
    said = {
        "decimal": (of("decimal", 10, 2), "1.50"),
        "varbinary": (of("varbinary"), "AP8="),
        "date": (of("date"), "2026-12-24"),
        "time": (of("time", 3), "01:02:03.456"),
        "time with time zone": (of("time with time zone", 3), "01:02:03.456+02:00"),
        "timestamp": (of("timestamp", 3), "2026-12-24 01:02:03.456"),
        "timestamp with time zone": (
            of("timestamp with time zone", 3),
            "2026-12-24 01:02:03.456 America/New_York",
        ),
        "interval year to month": (of("interval year to month"), "1-2"),
        "interval day to second": (of("interval day to second"), "3 04:05:06.500"),
        "uuid": (of("uuid"), "0d6f3b8a-71c4-4e25-9a5e-c2b84f1e7d93"),
        "ipaddress": (of("ipaddress"), "10.0.0.1"),
        "json": (of("json"), '{"a": 1}'),
        "array": (of("array", integer), [1, None]),
        "map": (of("map", char, integer), {"k": 1}),
        "row": (row, [1, "x"]),
    }
    return {f"trino {name}": [value_mapper(sig)(raw)] for name, (sig, raw) in said.items()}


#: The types only a reader no unit test can run gives, each as it gives it.
_OTHER_READERS: dict[str, list] = {
    "clickhouse_connect IPv4, IPv6": [
        ipaddress.ip_address("10.0.0.1"),
        ipaddress.ip_address("::1"),
    ],
    "clickhouse_connect Tuple": [(1, UUID(int=1))],
    "psycopg2 bytea": [memoryview(b"\x00\xff")],
    "pyodbc varbinary": [bytearray(b"\x00\xff")],
    "mysql time": [timedelta(hours=-1, microseconds=5)],
}

#: Every Python type a reader gives a column's value as, or holds in one.
RETURNED = {
    type(None), bool, int, float, str, Decimal, bytes, bytearray, memoryview, UUID,
    date, datetime, time, timedelta, relativedelta, CalendarText, list, tuple, dict, StructKey,
    type(infinite_date(1)), type(interval_value(0, 0, 26 * 3_600_000_000)),
    ipaddress.IPv4Address, ipaddress.IPv6Address, ipaddress.IPv4Interface, ipaddress.IPv4Network,
}  # fmt: skip


def _types_in(value: object) -> set[type]:
    """The types of ``value`` and of everything it holds."""
    found = {type(value)}
    if isinstance(value, dict):
        for k, v in value.items():
            found |= _types_in(k) | _types_in(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            found |= _types_in(v)
    return found


def _unwritable(value: object) -> bool:
    """Whether no bare PostgreSQL literal writes ``value``, whose type others of have one."""
    if isinstance(value, Decimal):
        return not value.is_finite()
    return isinstance(value, str) and "\0" in value


def test_every_type_a_reader_returns_is_held(embedded_postgres, acting):
    """Each value a reader gives is held, read back as it is, and has a form in a statement."""
    from provisa.cache.held_values import read_back, said

    seen = {
        **_pg_samples(embedded_postgres),
        **_duckdb_samples(),
        **_trino_samples(),
        **_OTHER_READERS,
    }
    types = {t for values in seen.values() for v in values for t in _types_in(v)}
    named = {t for t in types if t.__name__ in ("NamedRowTuple", "_InfiniteDatetime")}
    assert types - named <= RETURNED, "a reader gives a type this test does not list"
    assert RETURNED <= types, "a type listed that no reader gives"

    # The table is read of its source where a column holds one (``inexact_columns``), or, a NaN in a
    # PostgreSQL numeric, inlined under the column's type: each has its own test.
    failed: dict[str, str] = {}
    for column, values in seen.items():
        for value in values:
            try:
                back = read_back(json.loads(json.dumps(said(value))))
                if _plain(back) != _plain(
                    value if not isinstance(value, bytearray) else bytes(value)
                ):
                    failed[column] = f"{value!r} is read back as {back!r}"
                if not _unwritable(value):
                    literal_expr(value)
            except (TypeError, ValueError) as error:
                failed[column] = f"{type(value).__name__}: {error}"
    assert failed == {}


@pytest.mark.parametrize(
    ("data_type", "value"),
    [
        ("date", infinite_date(1)),
        ("date", calendar_text("0044-03-15 BC")),
        ("text", "a\0"),
        ("numeric(20,5)", Decimal("NaN")),
    ],
)
def test_a_value_with_no_literal_on_an_engine_is_read_of_the_source(data_type, value):
    columns = _registered(data_type, None)["columns"]
    assert inexact_columns(columns, [{"id": 1, "c": value}], "trino") == ["c"]
    assert inexact_columns(columns, [{"id": 1, "c": None}], "trino") == []


def test_a_date_past_the_calendar_is_read_back_with_its_json_text():
    from provisa.cache.held_values import read_back, said

    back = read_back(said(calendar_text("0044-03-15 BC")))
    assert (type(back), back, back.iso_text) == (CalendarText, "0044-03-15 BC", "0044-03-15 BC")


def test_a_zone_is_read_back():
    from provisa.cache.held_values import read_back, said

    at = time(1, 2, 3, tzinfo=timezone(timedelta(hours=2)))
    assert read_back(said(at)) == at and read_back(said(at)).utcoffset() == timedelta(hours=2)
