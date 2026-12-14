# Copyright (c) 2026 Kenneth Stott
# Canary: d2ec7043-1356-477c-9031-e6f4d5d902bb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A composite (row type) value on every JSON surface (REQ-1908, REQ-2171, amended 2026-12-11): a
JSON object of its fields, named from the type, each value written by the same rules as a column's,
recursively, a NULL field as null -- never PostgreSQL's ``(a,b)`` row text, which pgwire alone
keeps. Each case is held on the Arrow form and on the row form of the same result."""

# Requirements: REQ-1908, REQ-2171

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from decimal import Decimal

import pyarrow as pa
import pytest

from tests.unit.json_encoder import encoders as rs
from tests.unit.json_encoder.cases import C

_ADDRESS = pa.struct(
    [
        pa.field("street", pa.string()),
        pa.field("zip", pa.int32()),
        pa.field("since", pa.date32()),
    ]
)
_PERSON = pa.struct(
    [
        pa.field("name", pa.string()),
        pa.field("home", _ADDRESS),
        pa.field("balance", pa.decimal128(12, 2)),
        pa.field("seen", pa.timestamp("us", "UTC")),
    ]
)


def _graphql(batch: pa.RecordBatch, exact: bool = False) -> list:
    doc = json.loads(
        rs.encode_response([batch], [C(n, exact=exact) for n in batch.schema.names], "t")
    )
    return doc["data"]["t"]


def _rest(batch: pa.RecordBatch, exact: bool = False) -> list:
    return json.loads(rs.encode_rest([batch], [C(n, exact=exact) for n in batch.schema.names]))[
        "data"
    ]


SURFACES = [_graphql, _rest]


@pytest.mark.parametrize("surface", SURFACES, ids=["graphql", "rest"])
def test_a_composite_is_an_object_of_its_fields(surface):
    b = pa.record_batch(
        {"home": pa.array([{"street": "1 Main", "zip": 2134, "since": date(2020, 5, 1)}], _ADDRESS)}
    )
    assert surface(b) == [{"home": {"street": "1 Main", "zip": 2134, "since": "2020-05-01"}}]


@pytest.mark.parametrize("surface", SURFACES, ids=["graphql", "rest"])
def test_a_nested_composite_writes_each_field_by_the_column_rules(surface):
    person = {
        "name": "Ada",
        "home": {"street": "1 Main", "zip": 2134, "since": date(2020, 5, 1)},
        "balance": Decimal("10.50"),
        "seen": datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
    }
    b = pa.record_batch({"p": pa.array([person], _PERSON)})
    (off,) = surface(b)
    assert off["p"]["balance"] == 10.5  # exact decimals off (REQ-2171)
    assert surface(b, exact=True) == [
        {
            "p": {
                "name": "Ada",
                "home": {"street": "1 Main", "zip": 2134, "since": "2020-05-01"},
                "balance": "10.50",
                "seen": "2026-01-02T03:04:05+00:00",  # as a column of the type is
            }
        }
    ]


@pytest.mark.parametrize("surface", SURFACES, ids=["graphql", "rest"])
def test_a_composite_in_an_array_is_a_list_of_objects(surface):
    homes = [
        {"street": "1 Main", "zip": 2134, "since": date(2020, 5, 1)},
        None,
        {"street": None, "zip": None, "since": None},
    ]
    b = pa.record_batch({"homes": pa.array([homes], pa.list_(_ADDRESS))})
    assert surface(b) == [
        {
            "homes": [
                {"street": "1 Main", "zip": 2134, "since": "2020-05-01"},
                None,
                {"street": None, "zip": None, "since": None},
            ]
        }
    ]


@pytest.mark.parametrize("surface", SURFACES, ids=["graphql", "rest"])
def test_a_composite_of_null_fields_is_an_object_of_nulls_and_a_null_composite_is_null(surface):
    b = pa.record_batch(
        {"home": pa.array([{"street": None, "zip": None, "since": None}, None], _ADDRESS)}
    )
    assert surface(b) == [
        {"home": {"street": None, "zip": None, "since": None}},
        {"home": None},
    ]


def test_a_composite_keeps_its_field_order():
    """The fields are written in the type's order, as PostgreSQL's to_json writes them."""
    b = pa.record_batch(
        {"home": pa.array([{"street": "x", "zip": 1, "since": date(2020, 1, 1)}], _ADDRESS)}
    )
    body = rs.encode_rest([b], [C("home")])
    assert b'{"street":"x","zip":1,"since":"2020-01-01"}' in body


# ------------------------------------------------------------------ an anonymous row on DuckDB


def _duckdb_rest(pg_sql: str) -> list:
    """``pg_sql`` as the DuckDB route runs it, its result as the REST surface writes it."""
    import duckdb

    from provisa.transpiler.transpile import transpile_to_duckdb

    table = duckdb.connect().sql(transpile_to_duckdb(pg_sql, generated=False)).to_arrow_table()
    return json.loads(rs.encode_rest(table.to_batches(), [C(n) for n in table.schema.names]))[
        "data"
    ]


def test_an_anonymous_row_names_its_fields_as_postgresql_does():
    """PostgreSQL names an anonymous record's fields f1, f2, ... (to_json(ROW(1, 'a')) is
    {"f1":1,"f2":"a"}); DuckDB's own row names them element1, element2."""
    assert _duckdb_rest("SELECT ROW(1, 'a') AS r") == [{"r": {"f1": 1, "f2": "a"}}]


def test_a_row_written_as_a_parenthesized_list_is_the_same_record():
    assert _duckdb_rest("SELECT (1, 'a') AS r") == [{"r": {"f1": 1, "f2": "a"}}]


def test_a_row_cast_to_record_is_the_same_record():
    assert _duckdb_rest("SELECT CAST(ROW(1, 'a') AS record) AS r") == [{"r": {"f1": 1, "f2": "a"}}]


def test_a_row_within_a_row_and_rows_in_an_array_name_their_fields():
    assert _duckdb_rest(
        "SELECT ROW(1, ROW('x', NULL)) AS r, ARRAY[ROW(1, 'a'), ROW(2, NULL)] AS rs"
    ) == [
        {
            "r": {"f1": 1, "f2": {"f1": "x", "f2": None}},
            "rs": [{"f1": 1, "f2": "a"}, {"f1": 2, "f2": None}],
        }
    ]


def test_a_row_of_null_fields_is_an_object_of_nulls():
    assert _duckdb_rest("SELECT ROW(NULL, NULL) AS r") == [{"r": {"f1": None, "f2": None}}]


def test_a_row_in_a_union_names_its_fields_in_every_branch():
    assert _duckdb_rest("SELECT ROW(1, 'a') AS r UNION ALL SELECT ROW(2, 'b')") == [
        {"r": {"f1": 1, "f2": "a"}},
        {"r": {"f1": 2, "f2": "b"}},
    ]


def test_a_row_compared_in_a_filter_is_not_renamed():
    """Only the result's values are named: a row the statement compares answers as before."""
    assert _duckdb_rest("SELECT 1 AS x WHERE ROW(1, 'a') = ROW(1, 'a')") == [{"x": 1}]
