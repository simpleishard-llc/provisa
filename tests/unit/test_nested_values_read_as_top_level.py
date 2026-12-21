# Copyright (c) 2026 Kenneth Stott
# Canary: c19e4b70-6a2f-4d83-b5e7-08d3f1a9c264
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A value inside a relationship's list or object, or an aggregate's ``nodes``, reads as the same
column does at the top level (REQ-1867, REQ-2171): a decimal in the form responses.exact_decimals gives it, a
timestamp with its T and its offset's minutes, binary as ``\\x00ff``, NaN and the infinities as
text. Each column is read at the top level and at every place a row nests, on PostgreSQL read
directly (through the encoder's libpq reader), on DuckDB and on ClickHouse (embedded chdb), each
through its engine's own transpile. Trino: tests/integration/test_nested_values_on_trino.py."""

# Requirements: REQ-1867, REQ-2171

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

import duckdb
import psycopg
import pytest
import sqlglot
import sqlglot.expressions as exp
from psycopg import sql as pgsql

from provisa.executor import json_encoders as je
from provisa.executor.drivers import postgresql as pgd
from provisa.executor.drivers.duckdb_arrow import LOSSLESS_ARROW
from provisa.transpiler.json_member import MARKER
from provisa.transpiler.nested_reads import mark_indexes
from provisa.transpiler.transpile import transpile, transpile_to_duckdb
from tests.bound_statements import ch, ch_authored
from tests.nested_values import COLUMNS, PLACES, decimal_texts, differences, nested_values

_UUID = "a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11"

_PG_TABLE = (
    "id integer, parent_id integer, amount numeric(38,10), price numeric(10,2), free numeric, "
    "cash money, r real, f double precision, d date, ts timestamp, tz timestamptz, t time, "
    "ttz timetz, iv interval, bin bytea, ok boolean, n bigint, u uuid, txt text, js jsonb"
)
_PG_ROWS = [
    "12.5, 12.50, 12.50, 1.10, 0.1, 0.1, '2024-01-02', '2024-01-02 03:04:05', "
    "'2024-01-02 03:04:05+02', '03:04:05', '03:04:05+02', '1 year 2 mons 3 days 04:05:06.5', "
    f"'\\x00ff6162', true, 9007199254740993, '{_UUID}', '[1]', '{{\"a\": \"2024-01-02 03:04:05\"}}'",
    "1234567890123456789012345678.0123456789, -99999999.90, 1234567890123456.789, -0.05, "
    "16777216, 1e-05, '1969-12-31', '1969-12-31 23:59:59.999999', '2024-07-01 12:00:00.120+00', "
    "'23:59:59.12', '03:04:05.5-03:30', '-3 days -04:05:06', '\\x', false, -1, NULL, '', '[1.10]'",
    "0, 0, 0, 0, 'NaN', 'NaN', 'infinity', 'infinity', 'infinity', '00:00:00', '00:00:00+00', "
    "'1 mon -1 days', '\\x5c', NULL, 0, NULL, 'a\"b\\c', 'null'",
    "0.0000000010, 0.01, 0.10, 100, 'Infinity', 'Infinity', '-infinity', '-infinity', "
    "'-infinity', '24:00'::interval::time, '12:00:00-00:00', '00:00:00.000001', '\\xff', true, 1, "
    "NULL, 'é', '{}'",
    "-1, 1.00, 100, 5, '-Infinity', '-Infinity', '9999-12-31', '0001-01-01 00:00:00', "
    "'1999-12-31 23:59:59.5+00', '01:00:00', '01:00:00+14', '00:00:00', '\\x0a', true, 1, NULL, 'x', '1'",
    "'1e27', 1.10, '1e20', 1234567.89, 1e20, 1e300, '2000-02-29', '2000-02-29 00:00:00.1', "
    "'2000-02-29 00:00:00.000001+00', '01:00:00', '01:00:00+14', '-1 years -1 mons', '\\x00', true, 1, "
    "NULL, 'x', '1'",
    ", ".join(["NULL"] * 18),
]
#: Exact decimals off, which is the default, and on (REQ-2171, JSON FORM SETTINGS).
_EITHER = pytest.mark.parametrize("exact", [False, True], ids=["numbers", "exact decimals"])
#: PostgreSQL holds a decimal that is no number; DuckDB and ClickHouse hold none.
_PG_NAN = ("price", "'NaN'")


class _Result:
    def __init__(self, batches):
        self._batches = batches
        self.column_types = None

    def batches(self):
        return iter(self._batches)


@pytest.fixture(scope="module")
def postgres(embedded_postgres):
    """The rows in a database of this module's own, read as a direct PostgreSQL source is."""
    name = f"nested_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as admin:
        admin.execute(pgsql.SQL("CREATE DATABASE {}").format(pgsql.Identifier(name)))
    con = psycopg.connect(embedded_postgres.dsn(name), autocommit=True)
    pgd._configure(con)
    con.execute("SET TimeZone = 'UTC'")
    con.execute(f"CREATE TABLE public.vals ({_PG_TABLE})")
    for i, row in enumerate(_PG_ROWS, 1):
        con.execute(f"INSERT INTO public.vals VALUES ({i}, {i}, {row})")
    con.execute(f"INSERT INTO public.vals (id, parent_id, {_PG_NAN[0]}) VALUES (90, 90, 'NaN')")
    pgexec = pgd._pgexec()
    facts = pgexec.Facts(name, raw_readable=True, zone=None, prepares=True)
    # The connection as the driver holds one it lends.
    held = pgd._Held(pgexec.Lender(1, 1), con, pgexec.Session(con.pgconn, facts, 100), {})

    def run(root, sql):
        cur = con.cursor()
        cur.execute(transpile(_indexed(sql), "postgres", generated=True, json_build_object=True))
        raw = pgd._raw_rows(con, cur.pgresult)
        if raw is None:  # a type the libpq reader does not read: psycopg's rows
            types = pgd.PostgreSQLDriver()._type_names(held, [d.type_code for d in cur.description])
            return je._encoders().RowBatches([cur.fetchall()], types)
        return je.result_batches(_Result([raw]))

    yield SimpleNamespace(con=con, run=run, dialect="postgres")
    con.close()
    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as admin:
        admin.execute(pgsql.SQL("DROP DATABASE {}").format(pgsql.Identifier(name)))


def _indexed(sql: str) -> exp.Expr:
    """The statement with its tables' keys told indexed: its nested reads are per row (REQ-2404)."""
    tree = sqlglot.parse_one(sql, read="postgres")
    return mark_indexes(
        tree, {(t.db, t.name): (("id",), ("parent_id",)) for t in tree.find_all(exp.Table)}
    )


_DUCK_TYPES = {
    "cash": "DECIMAL(21,4)",
    "free": "DECIMAL(38,4)",
    "ttz": "TIMETZ",
    "bin": "BLOB",
    "js": "JSON",
}


@pytest.fixture(scope="module")
def duck():
    con = duckdb.connect()
    con.execute("SET TimeZone = 'UTC'")
    con.execute(LOSSLESS_ARROW)
    types = ", ".join(
        f"{c} {_DUCK_TYPES.get(c, t.replace('double precision', 'DOUBLE'))}"
        for c, (t, _) in COLUMNS.items()
    )
    con.execute(
        f"CREATE TABLE public.vals (id INTEGER, parent_id INTEGER, {types})".replace(
            "public.", "main."
        )
    )
    con.execute("CREATE SCHEMA public")
    con.execute("CREATE VIEW public.vals AS SELECT * FROM main.vals")
    for i, row in enumerate(_PG_ROWS, 1):
        written = (
            row.replace("'\\x00ff6162'", "'\\x00\\xFFab'::BLOB")
            .replace("'\\x',", "''::BLOB,")
            .replace("'\\x5c'", "'\\x5C'::BLOB")
            .replace("'\\xff'", "'\\xFF'::BLOB")
            .replace("'\\x0a'", "'\\x0A'::BLOB")
            .replace("'\\x00'", "'\\x00'::BLOB")
            .replace("'24:00'::interval::time", "'23:00'")
        )
        con.execute(f"INSERT INTO main.vals VALUES ({i}, {i}, {written})")

    def run(root, sql):
        return je.arrow_batches(con.sql(transpile_to_duckdb(sql, generated=True)).to_arrow_reader())

    yield SimpleNamespace(con=con, run=run, dialect="duckdb")
    con.close()


_CH_TYPES = {
    "amount": "Decimal(38,10)",
    "price": "Decimal(10,2)",
    "free": "Decimal(38,4)",
    "r": "Float32",
    "f": "Float64",
    "d": "Date32",
    "ts": "DateTime64(6)",
    "tz": "DateTime64(6, 'UTC')",
    "bin": "String",
    "ok": "Bool",
    "n": "Int64",
    "u": "UUID",
    "txt": "String",
}
_CH_ROWS = [
    "12.5, 12.50, 12.50, 0.1, 0.1, '2024-01-02', '2024-01-02 03:04:05', '2024-01-02 01:04:05', "
    f"unhex('00FF6162'), true, 9007199254740993, '{_UUID}', '[1]'",
    "'1234567890123456789012345678.0123456789', -99999999.90, '1234567890123456.789', 16777216, "
    "1e-05, '1969-12-31', '1969-12-31 23:59:59.999999', '2024-07-01 12:00:00.120', '', false, -1, "
    "NULL, ''",
    "0, 0, 0, nan, nan, '2000-02-29', '2000-02-29 00:00:00.1', '2000-02-29 00:00:00.000001', "
    "unhex('5C'), NULL, 0, NULL, 'a\"b'",
    "'0.0000000010', 0.01, 0.10, inf, inf, '2000-02-29', '2000-02-29 00:00:00', "
    "'2000-02-29 00:00:00', unhex('FF'), true, 1, NULL, 'é'",
    "-1, 1.00, 100, -inf, -inf, '2000-02-29', '2000-02-29 00:00:00', '2000-02-29 00:00:00', "
    "unhex('0A'), true, 1, NULL, 'x'",
    "1, 1.10, 1, 1e20, 1e300, '2000-02-29', '2000-02-29 00:00:00', '2000-02-29 00:00:00', "
    "unhex('00'), true, 1, NULL, 'x'",
    ", ".join(["NULL"] * 13),
]


@pytest.fixture(scope="module")
def clickhouse():
    from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime

    runtime = ClickHouseFederationRuntime.embedded()

    def does(sql: str) -> None:
        list(runtime.run_sync(ch_authored(sql)).iter_rows())

    types = ", ".join(f"{c} Nullable({t})" for c, t in _CH_TYPES.items())
    does("CREATE DATABASE IF NOT EXISTS public")
    does("DROP TABLE IF EXISTS public.vals")
    does(f"CREATE TABLE public.vals (id Int32, parent_id Nullable(Int32), {types}) ENGINE = Memory")
    for i, row in enumerate(_CH_ROWS, 1):
        does(f"INSERT INTO public.vals VALUES ({i}, {i}, {row})")

    def run(root, sql):
        return je.result_batches(runtime.run_sync(ch(sql, generated=True)))

    yield SimpleNamespace(run=run, dialect="clickhouse")
    does("DROP TABLE IF EXISTS public.vals")


@_EITHER
def test_on_postgresql_read_directly(postgres, exact):
    said = differences(list(COLUMNS), postgres.run, exact_decimals=exact)
    assert not said, "\n".join(said)


@_EITHER
def test_on_duckdb(duck, exact):
    # ttz: the top level reads a timetz as PostgreSQL's text of it (+02) on an engine and as the
    # encoder writes one (+02:00) on PostgreSQL read directly; the nested form is the second.
    columns = [c for c in COLUMNS if c != "ttz"]
    said = differences(columns, duck.run, exact_decimals=exact, written_by="duckdb")
    assert not said, "\n".join(said)


#: ``price`` and ``amount``, as PostgreSQL writes their digits.
_DIGITS = {
    "price": {1: "12.50", 2: "-99999999.90", 3: "0.00", 4: "0.01", 5: "1.00", 6: "1.10", 7: None},
    "amount": {
        1: "12.5000000000",
        2: "1234567890123456789012345678.0123456789",
        3: "0.0000000000",
        4: "0.0000000010",
        5: "-1.0000000000",
        7: None,
    },
}


@_EITHER
@pytest.mark.parametrize("place", [None, *PLACES])
@pytest.mark.parametrize("engine", ["postgres", "duck", "clickhouse"])
@pytest.mark.parametrize("column", list(_DIGITS))
def test_a_decimal_is_its_digits_as_the_setting_writes_them(request, engine, column, place, exact):
    """REQ-2171 (JSON FORM SETTINGS): off, the JSON number of PostgreSQL's digits, the zeros of its
    scale kept and no exponent; on, the string of them. At the top level and nested alike."""
    held = request.getfixturevalue(engine)
    read = decimal_texts(column, held.run, place, exact, held.dialect)
    for i, digits in _DIGITS[column].items():
        assert read[i] == (None if digits is None else (str if exact else float, digits)), i


@_EITHER
@pytest.mark.parametrize("place", [None, *PLACES])
def test_a_decimal_that_is_no_number_is_its_string_either_way(postgres, place, exact):
    """JSON has no NaN: PostgreSQL's own form of one is its string."""
    assert decimal_texts("price", postgres.run, place, exact)[90] == (str, "NaN")


def test_postgresql_formats_no_decimal_where_exact_decimals_are_off(postgres):
    """REQ-2171: the number is the one PostgreSQL's own JSON writes; no cast or format is asked."""
    from tests.nested_values import model, statement

    query = "{ vals { children { price amount } } }"
    sent = {
        exact: transpile(
            _indexed(statement(model(["price", "amount"], exact), query)[1]),
            "postgres",
            generated=True,
            json_build_object=True,
        )
        for exact in (False, True)
    }
    # The row PostgreSQL writes as JSON under its columns' names (REQ-2404).
    unformatted = 'SELECT "t1"."price" AS "price", "t1"."amount" AS "amount" FROM'
    assert unformatted in sent[False]
    assert unformatted not in sent[True]


@pytest.mark.parametrize("place", list(PLACES))
@pytest.mark.parametrize("engine", ["postgres", "duck"])
def test_a_zoned_time_has_its_offsets_minutes(request, engine, place):
    held = request.getfixturevalue(engine)
    read = nested_values("ttz", held.run, place, written_by=held.dialect)
    assert {i: read[i] for i in range(1, 8)} == {
        1: "03:04:05+02:00",
        2: "03:04:05.5-03:30",
        3: "00:00:00+00:00",
        4: "12:00:00+00:00",
        5: "01:00:00+14:00",
        6: "01:00:00+14:00",
        7: None,
    }


#: What the top level on ClickHouse writes otherwise than PostgreSQL's JSON does: a DateTime64 of
#: no zone with the server's offset, and a String's bytes as their text where they are UTF-8.
_CH_ALONE = {
    "ts": {
        1: "2024-01-02T03:04:05",
        2: "1969-12-31T23:59:59.999999",
        3: "2000-02-29T00:00:00.1",
        4: "2000-02-29T00:00:00",
        5: "2000-02-29T00:00:00",
        6: "2000-02-29T00:00:00",
        7: None,
    },
    "bin": {1: "\\x00ff6162", 2: "\\x", 3: "\\x5c", 4: "\\xff", 5: "\\x0a", 6: "\\x00", 7: None},
}


@_EITHER
def test_on_clickhouse(clickhouse, exact):
    columns = [c for c in _CH_TYPES if c not in _CH_ALONE]
    said = differences(columns, clickhouse.run, exact_decimals=exact, written_by="clickhouse")
    assert not said, "\n".join(said)


@pytest.mark.parametrize("place", list(PLACES))
@pytest.mark.parametrize("column", list(_CH_ALONE))
def test_the_nested_form_on_clickhouse(clickhouse, column, place):
    read = nested_values(column, clickhouse.run, place, written_by="clickhouse")
    assert read == _CH_ALONE[column]


def _ch_over(clickhouse, column: str, values: list[str]):
    """The runner over rows of ``values``, each ClickHouse's own expression, in the table's place."""
    rows = " UNION ALL ".join(
        f"SELECT {i} AS id, {i} AS parent_id, {value} AS {column}"
        for i, value in enumerate(values, 1)
    )

    def run(root, sql):
        return clickhouse.run(root, sql.replace('"public"."vals"', f"({rows})"))

    return run


#: How ClickHouse holds each type it has none of its own for: a replica's or a reached source's text.
_CH_TEXTS = {
    "t": ["'03:04:05'", "'23:59:59.12'", "''", "NULL"],
    "ttz": ["'03:04:05+02'", "'03:04:05.5-03:30'", "'00:00:00+00'", "NULL"],
    "iv": ["'1 year 2 mons 3 days 04:05:06.5'", "'-3 days'", "'00:00:00'", "NULL"],
}


@pytest.mark.parametrize("column", list(_CH_TEXTS))
def test_a_time_or_an_interval_held_as_text_on_clickhouse(clickhouse, column):
    run = _ch_over(clickhouse, column, _CH_TEXTS[column])
    said = differences([column], run, written_by="clickhouse")
    assert not said, "\n".join(said)


#: An interval of ClickHouse's own, and the duration it reads as.
_CH_DURATIONS = {
    "toIntervalSecond(5)": "PT5S",
    "toIntervalSecond(-93784)": "-P1DT2H3M4S",
    "toIntervalSecond(0)": "PT0S",
    "toIntervalSecond(86400)": "P1D",
    "toIntervalMillisecond(600010)": "PT10M0.01S",
    "toIntervalMicrosecond(-1500000)": "-PT1.5S",
    "toIntervalMicrosecond(1)": "PT0.000001S",
    "toIntervalNanosecond(1500)": "PT0.000001S",
    "toIntervalNanosecond(-1500)": "-PT0.000002S",
    "CAST(NULL AS Nullable(IntervalSecond))": None,
}


@pytest.mark.parametrize("value", list(_CH_DURATIONS))
def test_an_interval_of_clickhouse_is_its_duration(clickhouse, value):
    run = _ch_over(clickhouse, "iv", [value])
    said = differences(["iv"], run, written_by="clickhouse")
    assert not said, "\n".join(said)
    assert nested_values("iv", run, written_by="clickhouse") == {1: _CH_DURATIONS[value]}


#: An interval of a unit of a minute or longer, and its duration: the months, days or microseconds
#: PostgreSQL's ``interval 'N unit'`` holds, none carried into another.
_CH_LONGER = {
    "toIntervalMinute(3)": "PT3M",
    "toIntervalMinute(-90)": "-PT1H30M",
    "toIntervalHour(25)": "PT25H",
    "toIntervalDay(40)": "P40D",
    "toIntervalDay(-3)": "-P3D",
    "toIntervalWeek(1)": "P7D",
    "toIntervalMonth(14)": "P1Y2M",
    "toIntervalMonth(-1)": "-P1M",
    "toIntervalQuarter(3)": "P9M",
    "toIntervalYear(3)": "P3Y",
    "toIntervalHour(0)": "PT0S",
}


@pytest.mark.parametrize("place", [None, *PLACES])
@pytest.mark.parametrize("unit", ["Minute", "Hour", "Day", "Week", "Month", "Quarter", "Year"])
def test_an_interval_of_clickhouses_longer_units(clickhouse, unit, place):
    values = [v for v in _CH_LONGER if v.startswith(f"toInterval{unit}(")]
    run = _ch_over(clickhouse, "iv", [*values, "NULL"])
    read = nested_values("iv", run, place, written_by="clickhouse")
    assert read == {**{i: _CH_LONGER[v] for i, v in enumerate(values, 1)}, len(values) + 1: None}


def test_a_time_of_clickhouse(clickhouse):
    run = _ch_over(clickhouse, "t", ["CAST('03:04:05' AS Time)", "NULL"])
    said = differences(["t"], run, written_by="clickhouse")
    assert not said, "\n".join(said)


@pytest.mark.parametrize("place", [None, *PLACES])
def test_a_time64_of_clickhouse(clickhouse, place):
    """As PostgreSQL's JSON writes a time, at the top level and nested alike."""
    values = {
        "03:04:05.5": "03:04:05.5",
        "00:00:00": "00:00:00",
        "23:59:59.000001": "23:59:59.000001",
        "10:20:30.120": "10:20:30.12",
    }
    run = _ch_over(
        clickhouse, "t", [*(f"CAST('{v}' AS Nullable(Time64(6)))" for v in values), "NULL"]
    )
    read = nested_values("t", run, place, written_by="clickhouse")
    assert read == {**dict(enumerate(values.values(), 1)), len(values) + 1: None}


@pytest.mark.parametrize("engine", ["postgres", "duck", "clickhouse"])
def test_a_real_reads_its_own_digits(request, engine):
    """As PostgreSQL's JSON writes it, not the digits of the double it widens to."""
    held = request.getfixturevalue(engine)
    read = nested_values("r", held.run, written_by=held.dialect)
    assert {i: read[i] for i in range(1, 8)} == {
        1: 0.1,
        2: 16777216,
        3: "NaN",
        4: "Infinity",
        5: "-Infinity",
        6: 1e20,
        7: None,
    }


#: A BC date and a year past 9999, as PostgreSQL's own JSON writes them.
_PAST = {
    "d": {1: "0044-03-15 BC", 2: "10000-01-01"},
    "ts": {1: "0044-03-15T01:02:03.5 BC", 2: "10000-01-01T00:00:00"},
    "tz": {1: "0044-03-15T01:02:03+00:00 BC", 2: "10000-01-01T00:00:00.1+00:00"},
}
_PAST_COLUMNS = {"d": "date", "ts": "timestamp", "tz": "timestamptz"}


def _over(con, run, created: str, inserted: str):
    """``run`` over a table of another schema in the place of ``public.vals``."""
    con.execute("CREATE SCHEMA IF NOT EXISTS past")
    con.execute("DROP TABLE IF EXISTS past.vals")
    con.execute(f"CREATE TABLE past.vals {created}")
    if inserted:
        con.execute(f"INSERT INTO past.vals VALUES {inserted}")
    return lambda root, sql: run(root, sql.replace('"public"."vals"', '"past"."vals"'))


@pytest.mark.parametrize("place", list(PLACES))
@pytest.mark.parametrize("engine", ["postgres", "duck"])
def test_a_year_outside_four_digits_reads_as_postgresqls_json(request, engine, place):
    held = request.getfixturevalue(engine)
    first = (
        "'0044-03-15 BC', '0044-03-15 01:02:03.5 BC', '0044-03-15 01:02:03+00 BC'"
        if engine == "postgres"
        else "'0044-03-15 (BC)', '0044-03-15 (BC) 01:02:03.5', '0044-03-15 (BC) 01:02:03+00'"
    )
    columns = ", ".join(f"{c} {t}" for c, t in _PAST_COLUMNS.items())
    run = _over(
        held.con,
        held.run,
        f"(id integer, parent_id integer, {columns})",
        f"(1, 1, {first}), "
        "(2, 2, '10000-01-01', '10000-01-01 00:00:00', '10000-01-01 00:00:00.1+00')",
    )
    for column, read in _PAST.items():
        assert nested_values(column, run, place, written_by=held.dialect) == read


@pytest.mark.parametrize("engine", ["postgres", "duck"])
@pytest.mark.parametrize("column", [c for c in COLUMNS if c != "js"])
def test_a_masked_column_reads_null(request, engine, column):
    """A mask gives an untyped NULL in the column's place (REQ-2131): each form takes it."""
    held = request.getfixturevalue(engine)
    run = _over(held.con, held.run, f"AS SELECT 1 AS id, 1 AS parent_id, NULL AS {column}", "")
    assert nested_values(column, run, written_by=held.dialect) == {1: None}


@pytest.mark.parametrize("column", [c for c in COLUMNS if c != "js"])
def test_a_masked_column_reads_null_on_clickhouse(clickhouse, column):
    def run(root, sql):
        masked = f"(SELECT 1 AS id, 1 AS parent_id, NULL AS {column})"
        return clickhouse.run(root, sql.replace('"public"."vals"', masked))

    assert nested_values(column, run, written_by="clickhouse") == {1: None}


@pytest.mark.parametrize("place", ["ordered list", "one of each in a list"])
@pytest.mark.parametrize("product", ["greenplum", "yugabytedb"])
@pytest.mark.parametrize("indexed", [True, False])
def test_greenplum_is_read_by_grouped_reads_alone(place, product, indexed):
    """Its segments lose the rows of a lateral whose parent another segment holds, and any other
    product's reads are per row where the key is known to be indexed alone (REQ-2404)."""
    from provisa.transpiler.transpile import lowered_statement
    from tests.nested_values import model, statement

    _root, sql = statement(model([]), PLACES[place][0].format(fields="id"))
    written = lowered_statement(
        _indexed(sql) if indexed else sql,
        "postgres",
        generated=True,
        engine_kind=product,
        json_build_object=True,
    ).text()
    per_row = indexed and product != "greenplum"
    assert ("LATERAL" in written) is per_row
    assert ('ORDER BY "_rows"."_row"' in written) is not per_row


@pytest.mark.parametrize("product", ["cockroachdb", "yugabytedb", "greenplum", "opengauss"])
def test_an_engine_of_postgresqls_dialect_is_sent_a_call_it_parses(product):
    """None of them reads PostgreSQL 16's JSON_OBJECT('k': v) (REQ-2404)."""
    from provisa.transpiler.transpile import lowered_statement
    from tests.nested_values import model, statement

    _root, sql = statement(model([]), PLACES["to-many"][0].format(fields="id"))
    written = lowered_statement(sql, "postgres", generated=True, engine_kind=product).text()
    assert "JSON_BUILD_OBJECT('id', " in written and "JSON_OBJECT(" not in written


@pytest.mark.parametrize("exact", [False, True])
def test_cockroachdb_hands_a_decimal_over_as_its_digits(exact):
    """Its JSON number of one below 1e-6 is 1.0E-9, not PostgreSQL's digits (REQ-2171, REQ-2404)."""
    from provisa.transpiler.transpile import lowered_statement
    from tests.nested_values import model, statement

    _root, sql = statement(model(["amount"], exact), PLACES["to-one"][0].format(fields="amount"))

    def sent(product):
        return lowered_statement(
            sql, "postgres", generated=True, engine_kind=product, json_build_object=True
        ).text()

    assert "LIKE '%E-%'" in sent("cockroachdb")
    assert "LIKE '%E-%'" not in sent("yugabytedb")


def test_the_form_is_the_output_values_alone():
    """No filter, join key or order reads the spelled value, and the marker reaches no engine."""
    from tests.nested_values import model, statement

    built = model(["price", "ts"])
    query = (
        '{ vals(order_by: {price: asc}) { children(where: {price: {gt: "1.00"}}) { price ts } } }'
    )
    root, sql = statement(built, query)
    tree = sqlglot.parse_one(sql, read="postgres")
    marked = [n for n in tree.find_all(exp.Anonymous) if n.name.lower() == MARKER]
    assert len(marked) == 2
    assert all(isinstance(n.parent, exp.JSONKeyValue) for n in marked)
    for dialect in ("postgres", "trino", "clickhouse", "snowflake", "mysql"):
        assert MARKER not in transpile(sql, dialect, generated=True).lower(), dialect
    assert MARKER not in transpile_to_duckdb(sql, generated=True).lower()


@pytest.mark.parametrize(
    ("array", "value", "written"),
    [
        (
            "numeric(38,2)[]",
            "[12345678901234567890123.40, NULL, -0.50]::DECIMAL(38,2)[]",
            ["12345678901234567890123.40", None, "-0.50"],
        ),
        (
            "numeric(5,2)[][]",
            "[[1.50], [2.25, NULL]]::DECIMAL(5,2)[][]",
            [["1.50"], ["2.25", None]],
        ),
        ("numeric(5,2)[]", "NULL::DECIMAL(5,2)[]", None),
    ],
)
@pytest.mark.parametrize("exact", [False, True])
def test_duckdb_hands_an_array_of_decimals_in_an_object_over_as_its_digits(
    array, value, written, exact
):
    """REQ-2171: DuckDB's own JSON of one rounds its elements, so it writes their digits, which the
    encoder writes as the setting says."""
    from provisa.transpiler.json_member import array_kind, member_form

    kind = array_kind(array, exact=exact)
    assert kind is not None
    form, _ = member_form(sqlglot.column("v"), kind, "duckdb")
    sql = f"SELECT json_object('v', {form.sql(dialect='duckdb')}) FROM (SELECT {value} AS v)"
    ((answered,),) = duckdb.connect().execute(sql).fetchall()
    assert json.loads(answered) == {"v": written}
