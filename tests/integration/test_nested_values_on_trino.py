# Copyright (c) 2026 Kenneth Stott
# Canary: 70d5b2e8-1c94-4a6f-93d7-5be82f0c6a19
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A value inside a relationship or an aggregate's ``nodes`` reads as the same column does at the
top level on a real Trino (REQ-1867, REQ-2171). PostgreSQL, DuckDB and ClickHouse:
tests/unit/test_nested_values_read_as_top_level.py."""

# Requirements: REQ-1867, REQ-2171

from __future__ import annotations

import pytest

from provisa.executor import json_encoders as je
from provisa.transpiler.transpile import transpile_to_trino
from tests.nested_values import PLACES, decimal_texts, differences, nested_values

pytestmark = [pytest.mark.integration, pytest.mark.requires_trino]

_TYPES = {
    "amount": "decimal(38,10)",
    "price": "decimal(10,2)",
    "free": "decimal(38,4)",
    "r": "real",
    "f": "double",
    "d": "date",
    "ts": "timestamp(6)",
    "tz": "timestamp(6) with time zone",
    "t": "time(6)",
    "bin": "varbinary",
    "ok": "boolean",
    "n": "bigint",
    "u": "uuid",
    "txt": "varchar",
}
_ROWS = [
    "DECIMAL '12.5', DECIMAL '12.50', DECIMAL '12.50', REAL '0.1', 0.1E0, DATE '2024-01-02', "
    "TIMESTAMP '2024-01-02 03:04:05', TIMESTAMP '2024-01-02 01:04:05 UTC', TIME '03:04:05', "
    "X'00FF6162', true, 9007199254740993, UUID 'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11', '[1]'",
    "DECIMAL '1234567890123456789012345678.0123456789', DECIMAL '-99999999.90', DECIMAL '1.5', "
    "REAL '16777216', 1E-5, DATE '1969-12-31', TIMESTAMP '1969-12-31 23:59:59.999999', "
    "TIMESTAMP '2024-07-01 12:00:00.120 UTC', TIME '23:59:59.12', X'', false, -1, NULL, ''",
    "DECIMAL '0', DECIMAL '0', DECIMAL '0', CAST(nan() AS real), nan(), DATE '9999-12-31', "
    "TIMESTAMP '0001-01-01 00:00', TIMESTAMP '1999-12-31 23:59:59.5 UTC', TIME '00:00', X'5C', "
    "NULL, 0, NULL, 'a\"b'",
    "DECIMAL '0.0000000010', DECIMAL '0.01', DECIMAL '0.10', CAST(infinity() AS real), "
    "infinity(), DATE '2000-02-29', TIMESTAMP '2000-02-29 00:00:00.1', "
    "TIMESTAMP '2000-02-29 00:00:00.000001 UTC', TIME '10:00', X'FF', true, 1, NULL, 'é'",
    "DECIMAL '-1', DECIMAL '1.00', DECIMAL '100', CAST(-infinity() AS real), -infinity(), "
    "DATE '2000-01-01', TIMESTAMP '2000-01-01 10:20:30', TIMESTAMP '2000-01-01 10:20:30 UTC', "
    "TIME '10:20:30', X'0A', true, 1, NULL, 'x'",
    "DECIMAL '1', DECIMAL '1.10', DECIMAL '1', REAL '1E20', 1E300, DATE '2000-01-01', "
    "TIMESTAMP '2000-01-01 10:20:30', TIMESTAMP '2000-01-01 10:20:30 UTC', TIME '10:20:30', "
    "X'00', true, 1, NULL, 'x'",
    ", ".join(["NULL"] * 14),
]


def _with_rows(sql: str, types: dict[str, str], rows: list[str]) -> str:
    """``sql`` over ``rows`` as the table it reads; as it is where it reads no table."""
    if not rows:
        return sql
    names = ", ".join(["id", "parent_id", *types])
    read = " UNION ALL ".join(f"SELECT {i}, {i}, {row}" for i, row in enumerate(rows, 1))
    typed = ", ".join(f"CAST({c} AS {t}) AS {c}" for c, t in types.items())
    return (
        f"WITH vals AS (SELECT id, parent_id, {typed} FROM ({read}) AS r({names})) "
        + sql.replace('"public"."vals"', '"vals"').replace("public.vals", "vals")
    )


def _runner(conn, types: dict[str, str], rows: list[str]):
    def run(_root, sql):
        cursor = conn.cursor()
        cursor.execute(_with_rows(transpile_to_trino(sql, generated=True), types, rows))
        read = [list(r) for r in cursor.fetchall()]
        return je._encoders().RowBatches([read], [str(d[1]) for d in cursor.description])

    return run


#: Exact decimals off, which is the default, and on (REQ-2171, JSON FORM SETTINGS).
_EITHER = pytest.mark.parametrize("exact", [False, True], ids=["numbers", "exact decimals"])


@_EITHER
def test_on_trino(trino_conn, exact):
    run = _runner(trino_conn, _TYPES, _ROWS)
    said = differences(list(_TYPES), run, exact_decimals=exact, written_by="trino")
    assert not said, "\n".join(said)


@_EITHER
@pytest.mark.parametrize("place", [None, *PLACES])
def test_a_decimal_is_its_digits_as_the_setting_writes_them(trino_conn, place, exact):
    """Off, the JSON number of PostgreSQL's digits; on, the string of them."""
    digits = {
        1: "12.5000000000",
        2: "1234567890123456789012345678.0123456789",
        3: "0.0000000000",
        4: "0.0000000010",
        5: "-1.0000000000",
        6: "1.0000000000",
        7: None,
    }
    read = decimal_texts("amount", _runner(trino_conn, _TYPES, _ROWS), place, exact, "trino")
    kind = str if exact else float
    assert read == {i: None if d is None else (kind, d) for i, d in digits.items()}


@pytest.mark.parametrize("place", list(PLACES))
def test_a_year_outside_four_digits_reads_as_postgresqls_json(trino_conn, place):
    types = {"d": "date", "ts": "timestamp(6)"}
    rows = [
        "DATE '-0043-03-15', TIMESTAMP '-0043-03-15 01:02:03.5'",
        "DATE '+10000-01-01', TIMESTAMP '+10000-01-01 00:00:00'",
    ]
    run = _runner(trino_conn, types, rows)
    assert nested_values("d", run, place, written_by="trino") == {
        1: "0044-03-15 BC",
        2: "10000-01-01",
    }
    assert nested_values("ts", run, place, written_by="trino") == {
        1: "0044-03-15T01:02:03.5 BC",
        2: "10000-01-01T00:00:00",
    }


@pytest.mark.parametrize("place", list(PLACES))
def test_a_zoned_time_has_its_offsets_minutes(trino_conn, place):
    rows = [
        "TIME '03:04:05.500000+02:00'",
        "TIME '03:04:05-03:30'",
        "TIME '23:59:59.120000+00:00'",
        "NULL",
    ]
    run = _runner(trino_conn, {"ttz": "time(6) with time zone"}, rows)
    assert nested_values("ttz", run, place, written_by="trino") == {
        1: "03:04:05.5+02:00",
        2: "03:04:05-03:30",
        3: "23:59:59.12+00:00",
        4: None,
    }


@pytest.mark.parametrize("column", list(_TYPES))
def test_a_masked_column_reads_null(trino_conn, column):
    """A mask gives an untyped NULL in the column's place (REQ-2131): each form takes it."""
    inner = _runner(trino_conn, {}, [])

    def run(root, sql):
        masked = f"(SELECT 1 AS id, 1 AS parent_id, NULL AS {column})"
        return inner(root, sql.replace('"public"."vals"', masked))

    assert nested_values(column, run, written_by="trino") == {1: None}


@pytest.mark.parametrize(
    "kind, held",
    [
        (
            "interval day to second",
            {
                "INTERVAL '3 04:05:06.500' DAY TO SECOND": "P3DT4H5M6.5S",
                "INTERVAL '-3 04:05:06' DAY TO SECOND": "-P3DT4H5M6S",
                "INTERVAL '36' HOUR": "P1DT12H",
                "INTERVAL '0' SECOND": "PT0S",
                "INTERVAL '10' MINUTE": "PT10M",
                "INTERVAL '10 00:00:30.010' DAY TO SECOND": "P10DT30.01S",
                "INTERVAL '-0.001' SECOND": "-PT0.001S",
                "INTERVAL '100' DAY": "P100D",
                "NULL": None,
            },
        ),
        (
            "interval year to month",
            {
                "INTERVAL '1-2' YEAR TO MONTH": "P1Y2M",
                "INTERVAL '-1-2' YEAR TO MONTH": "-P1Y2M",
                "INTERVAL '10' YEAR": "P10Y",
                "INTERVAL '-10' MONTH": "-P10M",
                "INTERVAL '0' MONTH": "PT0S",
                "NULL": None,
            },
        ),
        # An engine that holds a source's interval as its text answers that text.
        ("varchar", {"'1 year 2 mons'": "1 year 2 mons", "''": "", "NULL": None}),
    ],
)
def test_an_interval_is_its_duration(trino_conn, kind, held):
    run = _runner(trino_conn, {"iv": kind}, list(held))
    said = differences(["iv"], run, written_by="trino")
    assert not said, "\n".join(said)
    for place in PLACES:
        read = nested_values("iv", run, place, written_by="trino")
        assert read == dict(enumerate(held.values(), 1)), place


def test_a_masked_interval_reads_null(trino_conn):
    inner = _runner(trino_conn, {}, [])

    def run(root, sql):
        masked = "(SELECT 1 AS id, 1 AS parent_id, NULL AS iv)"
        return inner(root, sql.replace('"public"."vals"', masked))

    assert nested_values("iv", run, written_by="trino") == {1: None}
