# Copyright (c) 2026 Kenneth Stott
# Canary: 9d4a7c21-3e6f-4b85-a2d0-1f8c5e7b9a36
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2398 on a real PostgreSQL: a table with text, jsonb and array columns, filtered through
GraphQL with each Hasura v2 operator, and in the PostGraphile preset with each connection-filter
name, returns the rows the same predicate returns run directly in PostgreSQL. The GraphQL
statement takes the pipeline's path (compile, governance, physical names, transpile to postgres)
and runs with its bound values."""

# Requirements: REQ-2398

from __future__ import annotations

import os
import uuid

import psycopg2
import pytest

from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.parser import parse_query
from provisa.compiler.rls import RLSContext
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.compiler.sql_gen import compile_query
from provisa.compiler.stage2 import build_governance_context
from provisa.transpiler.transpile import transpile
from tests.sql_text import apply_governance, rewrite_semantic_to_physical

pytestmark = [pytest.mark.integration]

ROLE = {"id": "clerk", "capabilities": ["query_development"], "domain_access": ["*"]}

_ROWS = [
    "(1, 'apple', '{\"a\": 1, \"b\": 2}', ARRAY['red', 'green'], ARRAY[1, 2])",
    "(2, 'Banana', '{\"a\": 2}', ARRAY['yellow'], ARRAY[3])",
    "(3, 'cherry', '{\"c\": [1, 2]}', ARRAY['red', NULL], ARRAY[1, 2, 3])",
    "(4, NULL, NULL, NULL, NULL)",
    "(5, 'a_b%c', '[1, 2]', ARRAY[]::text[], ARRAY[]::int[])",
]

# The GraphQL where, and the same predicate as PostgreSQL reads it directly.
_CASES = [
    ('{name: {nlike: "a%"}}', "name NOT LIKE 'a%'"),
    ('{name: {nilike: "B%"}}', "name NOT ILIKE 'B%'"),
    ('{name: {similar: "(a|c)%"}}', "name SIMILAR TO '(a|c)%'"),
    ('{name: {nsimilar: "(a|c)%"}}', "name NOT SIMILAR TO '(a|c)%'"),
    ('{name: {regex: "an+a$"}}', "name ~ 'an+a$'"),
    ('{name: {iregex: "^b"}}', "name ~* '^b'"),
    ('{name: {nregex: "^a"}}', "name !~ '^a'"),
    ('{name: {niregex: "^B"}}', "name !~* '^B'"),
    ("{id: {nin: [1, 2]}}", "id NOT IN (1, 2)"),
    ("{id: {nin: []}}", "NOT (id = ANY('{}'::int[]))"),
    ("{doc: {eq: {b: 2.0, a: 1}}}", 'doc = \'{"a": 1, "b": 2}\'::jsonb'),
    ("{doc: {neq: {a: 2}}}", "doc <> '{\"a\": 2}'::jsonb"),
    ("{doc: {contains: {a: 1}}}", "doc @> '{\"a\": 1}'::jsonb"),
    ("{doc: {contains: [1]}}", "doc @> '[1]'::jsonb"),
    ("{doc: {contained_in: {a: 2, b: 5}}}", 'doc <@ \'{"a": 2, "b": 5}\'::jsonb'),
    ('{doc: {has_key: "a"}}', "doc ? 'a'"),
    ('{doc: {has_keys_any: ["b", "c"]}}', "doc ?| ARRAY['b', 'c']"),
    ('{doc: {has_keys_all: ["a", "b"]}}', "doc ?& ARRAY['a', 'b']"),
    ('{tags: {contains: ["red"]}}', "tags @> ARRAY['red']"),
    ('{tags: {contained_in: ["red", "yellow"]}}', "tags <@ ARRAY['red', 'yellow']"),
    ("{scores: {contains: [1, 2]}}", "scores @> ARRAY[1, 2]"),
    ("{scores: {contained_in: [1, 2]}}", "scores <@ ARRAY[1, 2]"),
    ("{scores: {contains: []}}", "scores @> ARRAY[]::int[]"),
]


# REQ-2398 (amended 2026-12-10, POSTGRAPHILE PRESET): the PostGraphile preset's filter, under
# connection-filter names, and the same predicate as PostgreSQL reads it directly.
_POSTGRAPHILE_CASES = [
    ("{id: {equalTo: 2}}", "id = 2"),
    ("{id: {notEqualTo: 2}}", "id <> 2"),
    ("{id: {greaterThan: 1, lessThanOrEqualTo: 3}}", "id > 1 AND id <= 3"),
    ("{id: {in: [1, 2]}}", "id IN (1, 2)"),
    ("{id: {notIn: [1, 2]}}", "id NOT IN (1, 2)"),
    ("{name: {isNull: true}}", "name IS NULL"),
    ('{name: {like: "a%"}}', "name LIKE 'a%'"),
    ('{name: {notLike: "a%"}}', "name NOT LIKE 'a%'"),
    ('{name: {likeInsensitive: "B%"}}', "name ILIKE 'B%'"),
    ('{name: {notLikeInsensitive: "B%"}}', "name NOT ILIKE 'B%'"),
    ('{name: {similarTo: "(a|c)%"}}', "name SIMILAR TO '(a|c)%'"),
    ('{name: {notSimilarTo: "(a|c)%"}}', "name NOT SIMILAR TO '(a|c)%'"),
    ("{doc: {contains: {a: 1}}}", "doc @> '{\"a\": 1}'::jsonb"),
    ("{doc: {containedBy: {a: 2, b: 5}}}", 'doc <@ \'{"a": 2, "b": 5}\'::jsonb'),
    ('{doc: {containsKey: "a"}}', "doc ? 'a'"),
    ('{doc: {containsAnyKeys: ["b", "c"]}}', "doc ?| ARRAY['b', 'c']"),
    ('{doc: {containsAllKeys: ["a", "b"]}}', "doc ?& ARRAY['a', 'b']"),
    ('{tags: {contains: ["red"]}}', "tags @> ARRAY['red']"),
    ('{tags: {containedBy: ["red", "yellow"]}}', "tags <@ ARRAY['red', 'yellow']"),
    ("{scores: {containedBy: [1, 2]}}", "scores <@ ARRAY[1, 2]"),
    (
        "{or: [{id: {equalTo: 1}}, "
        "{and: [{id: {greaterThan: 2}}, {not: {name: {isNull: true}}}]}]}",
        "id = 1 OR (id > 2 AND NOT (name IS NULL))",
    ),
]


@pytest.fixture(scope="module")
def pg(docker_postgres):
    con = psycopg2.connect(
        host=docker_postgres["host"],
        port=docker_postgres["port"],
        dbname=os.environ.get("PG_DATABASE", "provisa"),
        user=os.environ.get("PG_USER", "provisa"),
        password=os.environ.get("PG_PASSWORD", "provisa"),
    )
    con.autocommit = True
    schema = f"hasura_ops_{uuid.uuid4().hex[:8]}"
    cur = con.cursor()
    cur.execute(f'CREATE SCHEMA "{schema}"')
    cur.execute(
        f'CREATE TABLE "{schema}".items '
        "(id integer, name text, doc jsonb, tags text[], scores integer[])"
    )
    cur.execute(f'INSERT INTO "{schema}".items VALUES {", ".join(_ROWS)}')
    yield con, schema
    cur.execute(f'DROP SCHEMA "{schema}" CASCADE')
    con.close()


def _model(pg, convention: str | None):
    schema_name = pg[1]
    arrays = {"tags": "text", "scores": "integer"}
    columns = [{"column_name": c, "visible_to": ["clerk"]} for c in ("id", "name", "doc")] + [
        {
            "column_name": c,
            "visible_to": ["clerk"],
            "native_type": f"{element}[]",
            "array_depth": 1,
            "element_type": element,
        }
        for c, element in arrays.items()
    ]
    tables = [
        {
            "id": 1,
            "source_id": "pg",
            "domain_id": "shop",
            "schema_name": schema_name,
            "table_name": "items",
            "gql_naming_convention": convention,
            "columns": columns,
            "write_ops": [],
            "write_returns_rows": False,
            "write_refused_forms": [],
        }
    ]
    types = [
        ColumnMetadata(column_name="id", data_type="integer", is_nullable=False),
        ColumnMetadata(column_name="name", data_type="varchar", is_nullable=True),
        ColumnMetadata(column_name="doc", data_type="jsonb", is_nullable=True),
        *(
            ColumnMetadata(
                column_name=c, data_type="json", is_nullable=True, native_type=f"{element}[]"
            )
            for c, element in arrays.items()
        ),
    ]
    si = SchemaInput(
        tables=tables,
        relationships=[],
        column_types={1: types},
        naming_rules=[],
        role=ROLE,
        domains=[{"id": "shop", "description": "Shop"}],
        source_types={"pg": "postgresql"},
    )
    schema, ctx = generate_schema(si), build_context(si)
    gov = build_governance_context("clerk", RLSContext(rules={}), {}, ctx, tables, ROLE, [])
    return schema, ctx, gov


@pytest.fixture(scope="module")
def model(pg):
    return _model(pg, None)


@pytest.fixture(scope="module")
def postgraphile_model(pg):
    return _model(pg, "postgraphile_graphql")


def _graphql_ids(pg, model, where: str) -> list[int]:
    schema, ctx, gov = model
    (compiled,) = compile_query(
        parse_query(schema, f"{{ items(where: {where}) {{ id }} }}", ctx=ctx), ctx
    )
    physical = rewrite_semantic_to_physical(apply_governance(compiled.sql, gov), ctx)
    sql = transpile(physical, "postgres", generated=True)
    # psycopg2 binds pyformat: a literal % doubled, each $N its named value (highest first, so
    # $1 is never read inside $10).
    params = list(compiled.params)
    sql = sql.replace("%", "%%")
    for n in range(len(params), 0, -1):
        sql = sql.replace(f"${n}", f"%(p{n})s")
    cur = pg[0].cursor()
    cur.execute(sql, {f"p{n}": v for n, v in enumerate(params, start=1)})
    rows = cur.fetchall()
    # The statement answers one JSON document or one row per item, by the compiler's shape.
    return sorted(_id_of(r) for r in rows)


def _id_of(row) -> int:
    value = row[0]
    return value["id"] if isinstance(value, dict) else int(value)


def _direct_ids(pg, predicate: str) -> list[int]:
    con, schema = pg
    cur = con.cursor()
    cur.execute(f'SELECT id FROM "{schema}".items WHERE {predicate}')
    return sorted(r[0] for r in cur.fetchall())


@pytest.mark.parametrize(("where", "predicate"), _CASES)
def test_each_operator_returns_the_rows_postgresql_does(pg, model, where, predicate):
    expected = _direct_ids(pg, predicate)
    assert _graphql_ids(pg, model, where) == expected


@pytest.mark.parametrize(("where", "predicate"), _POSTGRAPHILE_CASES)
def test_each_connection_filter_name_returns_the_rows_postgresql_does(
    pg, postgraphile_model, where, predicate
):
    expected = _direct_ids(pg, predicate)
    assert _graphql_ids(pg, postgraphile_model, where) == expected
