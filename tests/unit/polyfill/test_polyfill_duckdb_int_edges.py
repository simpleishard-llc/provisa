# Copyright (c) 2026 Kenneth Stott
# Canary: 7a3f2e91-4b6c-4d85-9e1a-0c5f8d2b7e63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""DuckDB polyfill edge values: INT_MIN/INT_MAX operands in array_length, array_upper,
generate_subscripts and in_range, and an empty fill in lpad/rpad (REQ-2236, K26).

DuckDB evaluates both branches of a CASE expression eagerly for column references in
vectorized execution. The polyfills were written assuming lazy evaluation, so extreme
integer operands (INT_MIN = -2147483648, INT_MAX = 2147483647) overflowed or produced
huge strings. These tests confirm each function answers like PostgreSQL after the fix.

Each test uses the same form the functions conformance measure sends: a single SELECT with
typed literal expressions, one edge value per call, the same LIMIT the runner applies."""

# Requirements: REQ-2236, REQ-2171

from __future__ import annotations

import duckdb
import pytest

from provisa.federation.duckdb_pg_functions import register
from provisa.transpiler.transpile import transpile, transpile_to_duckdb

#: String literal casts match the conformance measure's edge-call format (function_edges.py).
_INT_MIN = "'-2147483648'::integer"
_INT_MAX = "'2147483647'::integer"
_BIGINT_MIN = "'-9223372036854775808'::bigint"
_BIGINT_MAX = "'9223372036854775807'::bigint"
_SMALLINT_MIN = "'-32768'::smallint"


@pytest.fixture(scope="module")
def con() -> duckdb.DuckDBPyConnection:
    c = duckdb.connect()
    register(c)
    return c


def _run(con: duckdb.DuckDBPyConnection, pg_select: str) -> list:
    """Transpile ``pg_select`` to DuckDB and return all result rows, as the conformance
    measure does (bounded at 1001 rows)."""
    sql = transpile(f"SELECT {pg_select} LIMIT 1001", "duckdb", generated=False)
    return [r[0] for r in con.execute(sql).fetchall()]


def _duckdb(con: duckdb.DuckDBPyConnection, pg_select: str) -> list:
    """As :func:`_run`, through the DuckDB statement form the engine serves."""
    sql = transpile_to_duckdb(f"SELECT {pg_select} LIMIT 1001", generated=False)
    return [r[0] for r in con.execute(sql).fetchall()]


# ---------------------------------------------------------------------------
# array_length / array_upper: INT_MIN and INT_MAX as the dimension argument
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fn", "d_lit"),
    [
        ("array_length", _INT_MIN),
        ("array_length", _INT_MAX),
        ("array_upper", _INT_MIN),
        ("array_upper", _INT_MAX),
    ],
)
def test_array_dim_fn_extreme_d_returns_null(con, fn, d_lit):
    """array_length / array_upper with an extreme dimension: PostgreSQL returns NULL (the
    dimension does not exist); DuckDB used to overflow on ``$d - 1`` (K26, REQ-2236)."""
    result = _run(con, f'pg_catalog."{fn}"(ARRAY[1, 2, 3]::integer[], {d_lit})')
    assert result == [None], f"{fn}(arr, {d_lit}) should be NULL, got {result}"


def test_array_dim_fn_normal_d_still_answers(con):
    """Sanity: array_length and array_upper still answer for valid dimensions after the fix."""
    assert _run(con, 'pg_catalog."array_length"(ARRAY[1, 2, 3]::integer[], 1::integer)') == [3]
    assert _run(con, 'pg_catalog."array_upper"(ARRAY[1, 2, 3]::integer[], 1::integer)') == [3]


# ---------------------------------------------------------------------------
# generate_subscripts: INT_MIN and INT_MAX as the dimension argument
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("d_lit", [_INT_MIN, _INT_MAX])
def test_generate_subscripts_extreme_d_returns_empty(con, d_lit):
    """generate_subscripts with an extreme dimension: PostgreSQL returns no rows (the
    dimension does not exist); DuckDB used to overflow on ``$d - 1`` (K26, REQ-2236)."""
    result = _run(
        con,
        f'pg_catalog."generate_subscripts"(ARRAY[1, 2, 3]::integer[], {d_lit}, false::boolean)',
    )
    assert result == [], f"generate_subscripts(arr, {d_lit}) should be empty, got {result}"


def test_generate_subscripts_normal_d_still_answers(con):
    """Sanity: generate_subscripts still returns subscripts for valid dimensions after the fix."""
    assert _run(
        con,
        'pg_catalog."generate_subscripts"(ARRAY[1, 2, 3]::integer[], 1::integer, false::boolean)',
    ) == [1, 2, 3]


# ---------------------------------------------------------------------------
# in_range: extreme integer operands that cause overflow in native DuckDB arithmetic
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("v_lit", "b_lit", "o_lit", "s", "less_than", "want", "label"),
    [
        # subtract=true, base=INT_MIN, offset=1: base-offset=-2147483649 (int64 → HUGEINT),
        # value=0 >= -2147483649 → True (PostgreSQL answer).
        ("0::integer", _INT_MIN, "1::integer", True, False, True, "int subtract base=INT_MIN"),
        # add: base=INT_MAX, offset=1: base+offset=2147483648 (int64 → HUGEINT),
        # value=0 <= 2147483648 → True.
        ("0::integer", _INT_MAX, "1::integer", False, True, True, "int add base=INT_MAX"),
        # subtract=true, base=BIGINT_MIN, offset=1: base-offset=-9223372036854775809 (HUGEINT),
        # value=0 >= -9223372036854775809 → True.
        (
            "0::bigint",
            _BIGINT_MIN,
            "1::bigint",
            True,
            False,
            True,
            "bigint subtract base=BIGINT_MIN",
        ),
        # add: base=BIGINT_MAX, offset=1: base+offset=9223372036854775808 (HUGEINT),
        # value=0 <= 9223372036854775808 → True.
        ("0::bigint", _BIGINT_MAX, "1::bigint", False, True, True, "bigint add base=BIGINT_MAX"),
        # subtract=true, base=SMALLINT_MIN, offset=1: base-offset=-32769 (int64 → HUGEINT),
        # value=0 >= -32769 → True.
        (
            "0::smallint",
            _SMALLINT_MIN,
            "1::smallint",
            True,
            False,
            True,
            "smallint subtract base=SMALLINT_MIN",
        ),
    ],
)
def test_in_range_integer_extreme_base(con, v_lit, b_lit, o_lit, s, less_than, want, label):
    """in_range with extreme integer base values: PostgreSQL computes in a wider type and
    answers without error; DuckDB used to raise 22003 from integer overflow (K26, REQ-2236)."""
    s_sql = "true" if s else "false"
    l_sql = "true" if less_than else "false"
    result = _run(
        con,
        f'pg_catalog."in_range"({v_lit}, {b_lit}, {o_lit}, {s_sql}::boolean, {l_sql}::boolean)',
    )
    assert result == [want], f"in_range ({label}) expected {want}, got {result}"


def test_in_range_integer_normal_still_answers(con):
    """Sanity: in_range still answers correctly for ordinary integer values after the fix.

    PostgreSQL semantics (int8.c): less=false → val >= (base ± offset);
    less=true → val <= (base ± offset)."""
    # less=false, subtract=false: val >= base+offset → 5 >= 1+3=4 → True
    assert _run(
        con,
        'pg_catalog."in_range"(5::integer, 1::integer, 3::integer, false::boolean, false::boolean)',
    ) == [True]
    # less=false, subtract=false: val >= base+offset → 3 >= 1+3=4 → False
    assert _run(
        con,
        'pg_catalog."in_range"(3::integer, 1::integer, 3::integer, false::boolean, false::boolean)',
    ) == [False]
    # less=true, subtract=false: val <= base+offset → 3 <= 5+3=8 → True
    assert _run(
        con,
        'pg_catalog."in_range"(3::integer, 5::integer, 3::integer, false::boolean, true::boolean)',
    ) == [True]


# ---------------------------------------------------------------------------
# lpad / rpad: empty fill string crashes DuckDB natively
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fn", "t", "n", "f_lit", "want"),
    [
        # fill='': no padding possible, return first $n chars of $t (len $t <= $n: return $t)
        ("lpad", "'hello'::text", "10::integer", "''::text", "hello"),
        ("rpad", "'hello'::text", "10::integer", "''::text", "hello"),
        # fill='': $t longer than $n, truncate to first $n chars
        ("lpad", "'hello world'::text", "3::integer", "''::text", "hel"),
        ("rpad", "'hello world'::text", "3::integer", "''::text", "hel"),
        # fill='': $n=0, empty result
        ("lpad", "'hi'::text", "0::integer", "''::text", ""),
        ("rpad", "'hi'::text", "0::integer", "''::text", ""),
    ],
)
def test_pad_empty_fill(con, fn, t, n, f_lit, want):
    """lpad/rpad with empty fill: PostgreSQL returns the first $n characters of $t (no padding);
    DuckDB used to raise an error on empty fill (K26, REQ-2236)."""
    result = _run(con, f'pg_catalog."{fn}"({t}, {n}, {f_lit})')
    assert result == [want], f"{fn}({t}, {n}, '') expected '{want}', got {result}"


def test_pad_normal_fill_still_answers(con):
    """Sanity: lpad/rpad still answer correctly for non-empty fill after the fix."""
    assert _run(con, "pg_catalog.\"lpad\"('hi'::text, 5::integer, '.'::text)") == ["...hi"]
    assert _run(con, "pg_catalog.\"rpad\"('hi'::text, 5::integer, '.'::text)") == ["hi..."]


# ---------------------------------------------------------------------------
# bpchar / varchar length casts: INT_MIN as the typmod
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("fn", ["bpchar", "varchar"])
def test_length_cast_int_min_typmod_is_the_text(con, fn):
    """bpchar / varchar with the least typmod: a typmod below the header says no length, so
    PostgreSQL answers the text; DuckDB used to overflow on ``typmod - 4`` (K26, REQ-2236)."""
    arg = "'abc'::character" if fn == "bpchar" else "'abc'::text"
    want = "a" if fn == "bpchar" else "abc"  # character is character(1)
    assert _duckdb(con, f'pg_catalog."{fn}"({arg}, {_INT_MIN}, true::boolean)') == [want]


def test_bpchar_length_cast_still_pads_and_cuts(con):
    """Sanity: a declared length still pads (typmod 8 is 4 characters) and cuts (typmod 6 is 2)."""
    assert _duckdb(con, "pg_catalog.\"bpchar\"('abc'::text, 8::integer, true::boolean)") == ["abc "]
    assert _duckdb(con, "pg_catalog.\"bpchar\"('abc'::text, 6::integer, true::boolean)") == ["ab"]
