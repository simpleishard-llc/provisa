# Copyright (c) 2026 Kenneth Stott
# Canary: c221d993-8933-4feb-908c-f38e2314e390
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913: the function support measure's calls the one-tree transpile answered below main's
baseline (Conformance (functions) run 47347588360), each written as the text path wrote it.

Each statement is the measure's own (scripts/conformance/expected/functions.json). Where the engine
runs in-process (DuckDB) the answer is PostgreSQL's; elsewhere the statement written is the one
main wrote, which answered as the baseline records."""

# Requirements: REQ-913, REQ-2236, REQ-2167

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from provisa.core.pg_error import as_any_process_writes
from provisa.federation.duckdb_pg_scalars import register
from provisa.transpiler.transpile import transpile, transpile_to_duckdb, transpile_to_trino


def _money(call: str) -> str:
    return f'SELECT pg_catalog."{call} AS v'


# -- money's input on the exact-or-refused engines ----------------------------------------------
# The base of money's text form is REPLACE's node, which Db2's and SAP HANA's checks list as exact;
# a call node named REPLACE is no construct they know, and was refused.

_DB2_TEXT = "VARCHAR(8168 CODEUNITS32)"


@pytest.mark.parametrize(
    ("dialect", "call", "written"),
    [
        (
            "db2",
            'money"(3::integer)',
            "SELECT CAST(REPLACE(REPLACE(CAST(CAST(3 AS INTEGER) AS "
            f"{_DB2_TEXT}), '$', ''), ',', '') AS DECIMAL(21, 4)) AS \"v\" "
            'FROM "SYSIBM"."SYSDUMMY1"',
        ),
        (
            "db2",
            'money"(2.5::numeric)',
            "SELECT CAST(REPLACE(REPLACE(CAST(CAST(2.5 AS DECIMAL(20, 1)) AS "
            f"{_DB2_TEXT}), '$', ''), ',', '') AS DECIMAL(21, 4)) AS \"v\" "
            'FROM "SYSIBM"."SYSDUMMY1"',
        ),
        (
            "db2",
            "cash_in\"('12.34'::cstring)",
            f"SELECT CAST(REPLACE(REPLACE(CAST(CAST('12.34' AS {_DB2_TEXT}) AS "
            f"{_DB2_TEXT}), '$', ''), ',', '') AS DECIMAL(21, 4)) AS \"v\" "
            'FROM "SYSIBM"."SYSDUMMY1"',
        ),
        (
            "saphana",
            'money"(3::bigint)',
            "SELECT CAST(REPLACE(REPLACE(CAST(CAST(3 AS BIGINT) AS NVARCHAR(5000)), '$', ''), "
            "',', '') AS DECIMAL(21, 4)) AS \"v\" FROM \"DUMMY\"",
        ),
    ],
)
def test_money_input_is_written_on_the_exact_engines(dialect: str, call: str, written: str):
    assert transpile(_money(call), dialect, generated=False, engine_kind=dialect) == written


# -- numeric_in's fold, sized as every literal numeric is --------------------------------------
# readable folds numeric_in('2.5', ...) to CAST('2.5' AS numeric); the literal's exact decimal
# (pg_literals.exact_inputs) reads that cast, which the statement's own text did not say.

_NUMERIC_IN = (
    "SELECT pg_catalog.\"numeric_in\"('2.5'::cstring, 'numeric'::regtype::oid, (-1)::integer) AS v"
)


@pytest.mark.parametrize(
    ("dialect", "written"),
    [
        ("db2", 'SELECT CAST(\'2.5\' AS DECIMAL(20, 1)) AS "v" FROM "SYSIBM"."SYSDUMMY1"'),
        ("mysql", "SELECT CAST('2.5' AS DECIMAL(20, 1)) AS v"),
        ("tsql", "SELECT CAST('2.5' AS NUMERIC(20, 1)) AS v"),
    ],
)
def test_numeric_in_keeps_its_digits(dialect: str, written: str):
    assert transpile(_NUMERIC_IN, dialect, generated=False, engine_kind=dialect) == written


def test_numeric_in_keeps_its_digits_on_trino():
    assert transpile_to_trino(_NUMERIC_IN, generated=False) == (
        "SELECT CAST('2.5' AS DECIMAL(2, 1)) AS v"
    )


# -- a macaddr8 comparison's form on Trino --------------------------------------------------------
# The form's regexp_replace is written after the grid's row read the statement's flags; Trino's has
# no fourth argument and replaces every match.


@pytest.mark.parametrize(
    "call",
    [
        'macaddr8_eq"(NULL::macaddr8, NULL::macaddr8)',
        'macaddr_lt"(NULL::macaddr, NULL::macaddr)',
        'macaddr8"(NULL::macaddr)',
        'macaddr"(NULL::macaddr8)',
    ],
)
def test_macaddr_forms_on_trino_give_regexp_replace_three_arguments(call: str):
    written = transpile_to_trino(_money(call), generated=False)
    assert "'g'" not in written, written


def test_macaddr8_eq_on_trino_is_mains():
    assert transpile_to_trino(
        _money('macaddr8_eq"(NULL::macaddr8, NULL::macaddr8)'), generated=False
    ) == (
        "SELECT LOWER(REGEXP_REPLACE(CAST(NULL AS VARCHAR), '[^0-9A-Fa-f]', '')) = "
        "LOWER(REGEXP_REPLACE(CAST(NULL AS VARCHAR), '[^0-9A-Fa-f]', '')) AS v"
    )


# -- a range's subdiff at an instant BC, on DuckDB ------------------------------------------------
# DuckDB's subdiff form is nodes, so its literal BC is written in DuckDB's spelling.


@pytest.fixture(scope="module")
def con() -> duckdb.DuckDBPyConnection:
    c = duckdb.connect()
    register(c)
    return c


@pytest.mark.parametrize(
    ("call", "postgres"),
    [
        (
            "tsrange_subdiff\"('4713-01-01 00:00:00 BC'::timestamp without time zone, "
            "'2024-06-15 12:30:45'::timestamp without time zone)",
            -212581974645.0,
        ),
        ("daterange_subdiff\"('4713-01-01 BC'::date, '2024-06-15'::date)", -2460439.0),
        (
            "tstzrange_subdiff\"('4713-01-01 00:00:00+00 BC'::timestamp with time zone, "
            "'2024-06-15 12:30:45+00'::timestamp with time zone)",
            -212581974645.0,
        ),
    ],
)
def test_range_subdiff_of_a_year_bc_on_duckdb(
    con: duckdb.DuckDBPyConnection, call: str, postgres: float
):
    con.execute("SET TimeZone = 'UTC'")
    written = transpile_to_duckdb(f"{_money(call)} LIMIT 1001", generated=False)
    assert con.execute(written).fetchall() == [(postgres,)]


# -- money times a float, rounded as numeric ------------------------------------------------------
# PostgreSQL has no round(double precision, integer): the rint of a product of money and a float
# rounds the value cast to numeric, which round's grid row then writes for the target.


def test_money_times_a_float_rounds_a_numeric():
    written = transpile(
        _money("cash_mul_flt8\"('12.34'::money, 0.5::double precision)"),
        "mysql",
        generated=False,
        engine_kind="mysql",
    )
    assert "AS DOUBLE) / 2 AS DECIMAL), 0) AS DECIMAL(38, 0))" in written, written
    assert "AS DOUBLE) AS DECIMAL), 0) AS DECIMAL(38, 0)) END" in written, written


# -- money and a float on Exasol ------------------------------------------------------------------
# Exasol's DECIMAL holds 36 digits at most: round's grid row writes the rounded numeric as a
# DECIMAL(38, 0), which Exasol refuses (J1388b). The cents double is rounded as it is, as on
# ClickHouse: Exasol's ROUND of a DOUBLE is a whole DOUBLE, exact up to money's int8 cents.


@pytest.mark.parametrize(
    "call",
    [
        "cash_mul_flt4\"('12.34'::money, 0.5::real)",
        "cash_mul_flt8\"('12.34'::money, 0.5::double precision)",
        "cash_div_flt4\"('12.34'::money, 2::real)",
        "cash_div_flt8\"('12.34'::money, 2::double precision)",
        "flt4_mul_cash\"(0.5::real, '12.34'::money)",
        "flt8_mul_cash\"(0.5::double precision, '12.34'::money)",
    ],
)
def test_money_and_a_float_rounds_the_double_on_exasol(call: str):
    written = transpile(_money(call), "exasol", generated=False, engine_kind="exasol")
    assert "DECIMAL(38" not in written, written
    assert "AS DECIMAL)" not in written, written
    assert " / 2, 0) ELSE ROUND(" in written, written
    # REQ-1730: a statement for the engine quotes every name, as the engine's tables are made.
    assert written.endswith(' AS DECIMAL(21, 4)) AS "v"'), written


# -- money divided by a float on ClickHouse ---------------------------------------------------------
# ClickHouse evaluates every branch whatever the guard says: the rint of the cents of money's least
# divided by a half (-1.8e19, outside int8) rounds the double as it is, where a cast of it to a
# Decimal raised CH407 in place of PostgreSQL's 22003 (Conformance (functions) run 47365655667).
# The statement written is the one 7318940e3f wrote, which raised 22003 as PostgreSQL does.

_CLICKHOUSE_WRITTEN = Path(__file__).parents[1] / "fixtures" / "req_913_clickhouse_cash_div"


@pytest.mark.parametrize(
    ("name", "call"),
    [
        ("cash_div_flt4", "cash_div_flt4\"('-92233720368547758.08'::money, 0.5::real)"),
        (
            "cash_div_flt8",
            "cash_div_flt8\"('-92233720368547758.08'::money, 0.5::double precision)",
        ),
    ],
)
def test_money_divided_by_a_float_rounds_the_double_on_clickhouse(name: str, call: str):
    written = transpile(
        f"{_money(call)} LIMIT 1001", "clickhouse", generated=False, engine_kind="clickhouse"
    )
    kept = (_CLICKHOUSE_WRITTEN / f"{name}.sql").read_text().rstrip("\n")
    assert as_any_process_writes(written) == kept
    assert "AS Nullable(Decimal))" not in written
