# Copyright (c) 2026 Kenneth Stott
# Canary: 2c8e4f17-6b3d-4a90-9e51-d7a0c3b8f264
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1965, REQ-1908, REQ-2171: a timestamp[] or timestamptz[] element read as JSON is written as
the scalar column of its type writes it (``json_response.dumps``): ``infinity`` and ``-infinity``
kept, a timestamptz in UTC with its ``+00:00``, no trailing zeros in the fraction and none when it
is zero, a BC one with its era last. The bench (type-fidelity-2026-12-22) found the infinities null and the offset dropped.

Executed by each backend: DuckDB in process, PostgreSQL on the session's embedded server in a
session zone that is not UTC."""

# Requirements: REQ-1965, REQ-1908, REQ-2171

from __future__ import annotations

import json
from datetime import datetime, timezone

import duckdb
import psycopg
import pytest

from provisa.api.json_response import dumps
from provisa.core.ir_types import calendar_text, infinite_timestamp
from provisa.transpiler.native_json import NestedColumn, to_json_sql

_UTC = timezone.utc

# (element literals in PostgreSQL's input text, the IR values the scalar column holds for them)
_PLAIN = [
    ("2020-01-02 03:04:05.123456", datetime(2020, 1, 2, 3, 4, 5, 123456)),
    ("2024-11-03 06:00:00", datetime(2024, 11, 3, 6, 0, 0)),
    ("2020-01-01 00:00:00.5", datetime(2020, 1, 1, 0, 0, 0, 500000)),
    ("2020-01-01 00:00:10", datetime(2020, 1, 1, 0, 0, 10)),
    ("infinity", infinite_timestamp(1, aware=False)),
    ("-infinity", infinite_timestamp(-1, aware=False)),
    ("0044-03-15 10:20:30.5 BC", calendar_text("0044-03-15 10:20:30.5 BC")),
    ("0001-01-01 00:00:00 BC", calendar_text("0001-01-01 00:00:00 BC")),
    ("4713-01-01 00:00:10 BC", calendar_text("4713-01-01 00:00:10 BC")),
    (None, None),
]
_ZONED = [
    ("2020-01-02 03:04:05.123456+00", datetime(2020, 1, 2, 3, 4, 5, 123456, tzinfo=_UTC)),
    ("2024-03-10 01:59:59.999999-05", datetime(2024, 3, 10, 6, 59, 59, 999999, tzinfo=_UTC)),
    ("2024-11-03 01:00:00-05", datetime(2024, 11, 3, 6, 0, 0, tzinfo=_UTC)),
    ("2020-06-15 02:30:00.5-04", datetime(2020, 6, 15, 6, 30, 0, 500000, tzinfo=_UTC)),
    ("infinity", infinite_timestamp(1, aware=True)),
    ("-infinity", infinite_timestamp(-1, aware=True)),
    ("0044-03-15 10:20:30.5+00 BC", calendar_text("0044-03-15 10:20:30.5+00 BC")),
    # The era is the instant's in UTC, whatever the text's own zone says.
    ("0001-12-31 23:30:00-05 BC", datetime(1, 1, 1, 4, 30, tzinfo=_UTC)),
    ("0001-01-01 01:00:00+05", calendar_text("0001-12-31 20:00:00+00 BC")),
    (None, None),
]

_KINDS = {
    "timestamp": (NestedColumn("timestamp without time zone[]", 1, "timestamp"), _PLAIN),
    "timestamptz": (NestedColumn("timestamp with time zone[]", 1, "timestamptz"), _ZONED),
}


def _scalar_json(values: list[object]) -> object:
    """What the scalar column of the element's type writes for each value."""
    return json.loads(dumps(values))


def _literal(text: str | None, sql_type: str) -> str:
    return "NULL" if text is None else f"CAST('{text}' AS {sql_type})"


def _duckdb_text(text: str | None) -> str | None:
    """PostgreSQL's input text as DuckDB reads it: the era after the date. DuckDB drops one at the
    end without a word."""
    if text is None or not text.endswith(" BC"):
        return text
    day, clock = text.removesuffix(" BC").split(" ")
    return f"{day} (BC) {clock}"


@pytest.mark.parametrize("kind", sorted(_KINDS))
def test_duckdb_writes_each_timestamp_element_as_the_scalar_column_does(kind):
    nested, cases = _KINDS[kind]
    sql_type = "TIMESTAMPTZ" if kind == "timestamptz" else "TIMESTAMP"
    con = duckdb.connect()
    con.execute("SET TimeZone = 'America/New_York'")
    array = "[" + ", ".join(_literal(_duckdb_text(text), sql_type) for text, _ in cases) + "]"
    (got,) = con.execute(
        f'SELECT {to_json_sql('"v"', nested, "duckdb", "v")} FROM (SELECT {array} AS "v")'
    ).fetchone()  # type: ignore[misc]

    assert json.loads(got) == _scalar_json([value for _, value in cases])


@pytest.mark.parametrize("kind", sorted(_KINDS))
def test_postgresql_writes_each_timestamp_element_as_the_scalar_column_does(
    embedded_postgres, kind
):
    nested, cases = _KINDS[kind]
    array = "ARRAY[" + ", ".join(_literal(text, kind) for text, _ in cases) + f"]::{kind}[]"
    sql = f"SELECT {to_json_sql('r.v', nested, 'postgres', 'v')} FROM (SELECT {array} AS v) AS r"
    with psycopg.connect(embedded_postgres.dsn()) as con:
        # A session zone that is not UTC: the scalar column writes an instant in UTC whatever it is.
        con.execute("SET TimeZone = 'America/New_York'")
        (got,) = con.execute(sql).fetchone()  # type: ignore[misc]

    assert (got if not isinstance(got, str) else json.loads(got)) == _scalar_json(
        [value for _, value in cases]
    )
