# Copyright (c) 2026 Kenneth Stott
# Canary: 2267ddac-bd2e-4edd-95ae-9397744a7fc1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A nested JSON object on DuckDB is written once, as to_json of a STRUCT (duckdb_json_once), and
reads as json_object wrote it, text for text; an object a STRUCT cannot hold alike stays
json_object."""

# Requirements: REQ-349, REQ-2006

from __future__ import annotations

import duckdb
import pytest
import sqlglot

from provisa.transpiler.duckdb_json_once import json_written_once
from provisa.transpiler.transpile import transpile_to_duckdb

pytestmark = pytest.mark.unit


def _once(duckdb_sql: str) -> str:
    return json_written_once(sqlglot.parse_one(duckdb_sql, read="duckdb")).sql(dialect="duckdb")


_VALUES = (
    "FROM (VALUES (1, 'a\"b', NULL::INTEGER, TIMESTAMP '2026-01-02 03:04:05', [1, 2]), "
    "(NULL, 'é\n', 7, NULL, []))"
    " AS t(i, s, n, ts, l)"
)


@pytest.mark.parametrize(
    "select",
    [
        "json_object('a', i, 'o', json_object('s', s, 'n', n, 'l', l))",
        "json_object('a', json_object('b', json_object('c', s)), 'e', json_object())",
        "CASE WHEN i IS NULL THEN NULL ELSE json_object('a', json_object('s', s)) END",
        "json_group_array(json_object('s', s, 'o', json_object('i', i)))",
        "json_object('with space', i, 'quote''s', json_object('t', ts))",
    ],
)
def test_the_text_is_json_objects(select):
    con = duckdb.connect()
    written = f"SELECT {select} {_VALUES}"
    once = _once(written)
    assert "to_json" in once.lower()
    assert con.execute(once).fetchall() == con.execute(written).fetchall()


@pytest.mark.parametrize(
    "select",
    [
        "json_object('a', i, 'b', s)",  # flat: written once already
        "json_object()",  # no member
        # an object under a CASE is JSON text to the one around it either way
        "json_object('o', CASE WHEN n IS NULL THEN NULL ELSE json_object('n', n) END)",
        "json_object(s, json_object('i', i))",  # a key that is no constant
        "json_object('a', json_object('i', i), 'A', s)",  # one name to DuckDB's STRUCT
        "json_object('', json_object('i', i))",  # the empty name
    ],
)
def test_an_object_a_struct_holds_otherwise_stays(select):
    written = f"SELECT {select} {_VALUES}"
    once = _once(written)
    assert "to_json" not in once.lower(), once
    con = duckdb.connect()
    assert con.execute(once).fetchall() == con.execute(written).fetchall()


def test_postgres_json_reaches_duckdb_written_once():
    """As a Cypher node reaches DuckDB: a timestamp member keeps PostgreSQL's text."""
    pg = (
        "SELECT JSON_OBJECT('id': x.i, 'properties': JSON_OBJECT('at': x.ts, 's': x.s)) AS n "
        "FROM (SELECT 1 AS i, CAST('2026-01-02 03:04:05' AS TIMESTAMP) AS ts, 'q' AS s) AS x"
    )
    written = transpile_to_duckdb(pg, generated=True)
    assert written.lower().count("to_json({") == 1, written
    ((n,),) = duckdb.connect().execute(written).fetchall()
    assert n == '{"id":1,"properties":{"at":"2026-01-02T03:04:05","s":"q"}}'
