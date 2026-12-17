# Copyright (c) 2026 Kenneth Stott
# Canary: 9b4e2f61-7c3a-4d85-a0e6-5f81c2d93b47
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A nested field read grouped answers each parent once, with every row it equals (REQ-2404).

A double equals two bigints that differ: 9007199254740992 and 9007199254740993 are both the double
9007199254740992. Grouped by its key, a read of the bigints joined back to a parent holding that
double would answer the parent once for each. Compiled, the two are grouped as the doubles they are
compared as; on PostgreSQL, a read whose key and parent's column are told of is grouped by the
parent's values. Each query is compiled, and DuckDB and PostgreSQL each run it."""

# Requirements: REQ-2404

from __future__ import annotations

import json

import duckdb
import pytest
from graphql import parse, validate

from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.compiler.sql_gen import compile_query
from provisa.transpiler.transpile import transpile_to_duckdb
from tests.sql_text import rewrite_semantic_to_physical
from tests.unit.test_nested_rows_are_the_json import _made, _same

pytestmark = pytest.mark.unit

_ONE = 9007199254740992
#: Each pair: the key's type, the parent's, the keys, the parents' values, and each parent's notes.
_PAIRS = {
    "bigint key, double parent": (
        "bigint",
        "double",
        [(_ONE, "a"), (_ONE + 1, "b"), (7, "c")],
        [(1, float(_ONE)), (2, None), (3, 7.0)],
        {1: ["a", "b"], 2: [], 3: ["c"]},
    ),
    "double key, bigint parent": (
        "double",
        "bigint",
        [(float(_ONE), "a"), (1.5, "b")],
        [(1, _ONE), (2, _ONE + 1), (3, 1)],
        {1: ["a"], 2: ["a"], 3: []},
    ),
    "numeric key, double parent": (
        "decimal(20,17)",
        "double",
        [("0.1", "a"), ("0.10000000000000001", "b")],
        [(1, 0.1), (2, None)],
        {1: ["a", "b"], 2: []},
    ),
    "bigint key, bigint parent": (
        "bigint",
        "bigint",
        [(_ONE, "a"), (_ONE + 1, "b")],
        [(1, _ONE), (2, None)],
        {1: ["a"], 2: []},
    ),
}
_DECLARED = {"double": "double precision", "bigint": "bigint", "decimal(20,17)": "numeric(20,17)"}
_QUERIES = {
    "a list": "{ parents(order_by: [{id: asc}]) { id many { note } } }",
    "an ordered list": "{ parents(order_by: [{id: asc}]) { id many(order_by: [{note: asc}]) { note } } }",
    "a list of one": "{ parents(order_by: [{id: asc}]) { id many(limit: 1, order_by: [{note: asc}]) { note } } }",
    "an object": "{ parents(order_by: [{id: asc}]) { id one { note } } }",
}


def _statement(key: str, parent: str, query: str) -> str:
    """``query`` compiled over ``parents(id, one_id)`` and ``ones(id, note)``, the two columns that
    join them registered ``parent`` and ``key``, as PostgreSQL's SQL."""
    columns = {
        "parents": [("id", "integer"), ("one_id", parent)],
        "ones": [("id", key), ("note", "text")],
    }
    ids = {"parents": 1, "ones": 2}

    def relationship(field: str, cardinality: str) -> dict:
        return {
            "id": f"parents-{field}",
            "source_table_id": 1,
            "target_table_id": 2,
            "source_column": "one_id",
            "target_column": "id",
            "cardinality": cardinality,
            "graphql_alias": field,
        }

    si = SchemaInput(
        tables=[
            {
                "id": ids[name],
                "source_id": "s",
                "domain_id": "d",
                "schema_name": "public",
                "table_name": name,
                "columns": [{"column_name": c, "visible_to": ["admin"]} for c, _ in held],
                "write_ops": [],
                "write_returns_rows": False,
                "write_refused_forms": [],
            }
            for name, held in columns.items()
        ],
        relationships=[relationship("many", "one-to-many"), relationship("one", "many-to-one")],
        column_types={
            ids[name]: [ColumnMetadata(c, typed, True) for c, typed in held]
            for name, held in columns.items()
        },
        naming_rules=[],
        role={"id": "admin", "capabilities": ["query_development"], "domain_access": ["*"]},
        domains=[{"id": "d", "description": "D"}],
    )
    schema, ctx = generate_schema(si), build_context(si)
    document = parse(query)
    assert not validate(schema, document)
    (root,) = compile_query(document, ctx)
    return rewrite_semantic_to_physical(root.sql, ctx)


def _notes(rows: list[tuple], query: str) -> dict[int, list[str]]:
    """Each parent's notes, by its id; a parent answered twice fails."""
    read: dict[int, list[str]] = {}
    for i, value in rows:
        assert i not in read, rows
        held = json.loads(value) if isinstance(value, str) else value
        if query == "an object":
            read[i] = [] if held is None else [held["note"]]
        else:
            read[i] = sorted(m["note"] for m in held)
    return read


def _holds(read: dict[int, list[str]], pair: str, query: str) -> None:
    """Each parent holds the rows it equals: all of them, the first in order of one, or any one of
    them as an object."""
    want = _PAIRS[pair][-1]
    if query == "an object":
        assert {i: len(notes) for i, notes in read.items()} == {
            i: min(1, len(notes)) for i, notes in want.items()
        }, read
        assert all(set(notes) <= set(want[i]) for i, notes in read.items()), read
    elif query == "a list of one":
        assert read == {i: notes[:1] for i, notes in want.items()}
    else:
        assert read == want


@pytest.mark.parametrize("query", _QUERIES)
@pytest.mark.parametrize("pair", _PAIRS)
def test_duckdb_answers_each_parent_once(pair, query):
    key, parent, ones, parents, _ = _PAIRS[pair]
    sql = transpile_to_duckdb(_statement(key, parent, _QUERIES[query]), generated=True)
    with duckdb.connect() as con:
        con.execute("CREATE SCHEMA public")
        con.execute(f"CREATE TABLE public.ones (id {key}, note TEXT)")
        con.execute(f"CREATE TABLE public.parents (id INTEGER, one_id {parent})")
        con.executemany("INSERT INTO public.ones VALUES (?, ?)", ones)
        con.executemany("INSERT INTO public.parents VALUES (?, ?)", parents)
        rows = con.execute(sql).fetchall()
    _holds(_notes(rows, query), pair, query)


@pytest.fixture(scope="module")
def pairs(embedded_postgres):
    def fill(con) -> None:
        for i, (key, parent, ones, parents, _) in enumerate(_PAIRS.values()):
            con.execute(f"CREATE SCHEMA p{i}")
            con.execute(f"CREATE TABLE p{i}.ones (id {_DECLARED[key]}, note text)")
            con.execute(f"CREATE INDEX ON p{i}.ones (id)")
            con.execute(
                f"CREATE TABLE p{i}.parents (id int PRIMARY KEY, one_id {_DECLARED[parent]})"
            )
            with con.cursor() as cur:
                cur.executemany(f"INSERT INTO p{i}.ones VALUES (%s, %s)", ones)
                cur.executemany(f"INSERT INTO p{i}.parents VALUES (%s, %s)", parents)

    yield from _made(embedded_postgres, fill)


@pytest.mark.parametrize("indexed", [True, False], ids=["by an index", "grouped"])
@pytest.mark.parametrize("query", _QUERIES)
@pytest.mark.parametrize("pair", _PAIRS)
def test_postgresql_answers_each_parent_once(pairs, pair, query, indexed):
    key, parent, *_ = _PAIRS[pair]
    schema = f'"p{[*_PAIRS].index(pair)}"'
    sql = _statement(key, parent, _QUERIES[query]).replace('"public"', schema)
    _holds(_notes(_same(pairs, sql, indexed=indexed), query), pair, query)
