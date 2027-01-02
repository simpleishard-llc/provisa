# Copyright (c) 2026 Kenneth Stott
# Canary: e81b4f07-92d5-4c3a-b6e0-17fa5c9d2e68
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``@skip`` and ``@include`` taken out of a parsed document, and what the compiler writes for a
selection they leave empty, run on DuckDB."""

# Requirements: REQ-007, REQ-011, REQ-218

from __future__ import annotations

import json

import duckdb
import pytest
import sqlglot.expressions as exp
from graphql import GraphQLError, parse, print_ast, validate

from provisa.compiler.conditional_selection import selected, selects_nothing
from provisa.compiler.normalize import compile_normalized
from provisa.compiler.sql_gen import compile_query
from provisa.compiler.sql_rewrite import make_semantic_sql
from provisa.executor import json_encoders as je
from provisa.graphql_front.lower import GraphQLLoweringRefused, lower_read
from provisa.transpiler.object_lists import object_or_items, resolve_object_lists
from tests import city_rows
from tests.integration.test_graphql_execution import _build_schema_and_ctx

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("query", "variables", "left"),
    [
        ("{ a b @skip(if: true) }", {}, "{ a }"),
        ("{ a b @skip(if: $w) @include(if: $v) }", {"w": False, "v": True}, "{ a b }"),
        ("{ a b @skip(if: $w) @include(if: $v) }", {"w": False, "v": False}, "{ a }"),
        ("{ a { b { c d @skip(if: true) } } }", {}, "{ a { b { c } } }"),
        ("{ a b @other @skip(if: false) }", {}, "{ a b @other }"),
        ("{ a ... @skip(if: true) { b } }", {}, "{ a }"),
        ("{ a ... @skip(if: false) { b } }", {}, "{ a ... { b } }"),
        ("{ a ... { b @skip(if: true) } }", {}, "{ a }"),
        ("{ a ...F @skip(if: true) } fragment F on T { b }", {}, "{ a } fragment F on T { b }"),
        (
            "{ a ...F } fragment F on T { b c @skip(if: true) }",
            {},
            "{ a ...F } fragment F on T { b }",
        ),
        (
            "{ a ...F } fragment F on T { ...G } fragment G on T { b @skip(if: true) }",
            {},
            "{ a }",
        ),
        ("mutation { a b @skip(if: true) }", {}, "mutation { a }"),
        ("subscription { a { b c @skip(if: true) } }", {}, "subscription { a { b } }"),
    ],
)
def test_what_is_left_of_a_document(query, variables, left):
    document = parse(query)
    written = print_ast(document)
    assert print_ast(selected(document, variables)) == print_ast(parse(left))
    assert print_ast(document) == written  # a document kept for its text is read again


def test_a_document_with_neither_directive_is_itself():
    document = parse("{ a { b @other } ...F } fragment F on T { c }")
    assert selected(document, {}) is document


def test_an_operation_left_with_no_field_selects_nothing():
    assert selects_nothing(selected(parse("{ a @skip(if: true) { b } }"), {}))
    assert selects_nothing(
        selected(parse("{ ...F } fragment F on Q { a @include(if: false) }"), {})
    )
    assert not selects_nothing(selected(parse("{ a { b @skip(if: true) } }"), {}))
    assert not selects_nothing(parse("fragment F on Q { a }"))  # it has no operation


@pytest.mark.parametrize("variables", [{}, {"w": None}, {"w": "false"}, {"w": 0}])
def test_a_condition_that_is_no_boolean_is_refused(variables):
    with pytest.raises(GraphQLError):
        selected(parse("query($w: Boolean!) { a @skip(if: $w) }"), variables)


# --- Compiled -----------------------------------------------------------------------------------

_ROWS = {
    "zones": [(1, 0, 0), (2, 0, 0)],
    "trips": [(1, 1, 5, 1), (2, 1, 6, None), (3, 1, 7, 9)],
    "signs": [(1, 4)],
    "drivers": [(1, 9)],
    "stops": [(1, 1), (1, 2)],
}


@pytest.fixture(scope="module")
def duck():
    with duckdb.connect() as con:
        con.execute("CREATE SCHEMA city")
        for name, columns in city_rows.TABLES.items():
            con.execute(f"CREATE TABLE city.{name} ({', '.join(f'{c} INTEGER' for c in columns)})")
            marks = ", ".join("?" for _ in columns)
            con.executemany(f"INSERT INTO city.{name} VALUES ({marks})", _ROWS[name])
        yield con


@pytest.mark.parametrize(
    ("query", "answer"),
    [
        ("{ zones { id @skip(if: true) } }", [{}, {}]),
        (
            "{ zones(order_by: [{id: asc}]) { id trips { id @skip(if: true) } } }",
            [{"id": 1, "trips": [{}, {}, {}]}, {"id": 2, "trips": []}],
        ),
        # A trip with no driver, and one whose driver is no row, have none.
        (
            "{ trips(order_by: [{id: asc}]) { id driver { id @skip(if: true) } } }",
            [{"id": 1, "driver": {}}, {"id": 2, "driver": None}, {"id": 3, "driver": None}],
        ),
        (
            "{ zones(order_by: [{id: asc}], limit: 1) "
            "{ trips(order_by: [{id: asc}]) { driver { id @skip(if: true) } } } }",
            [{"trips": [{"driver": {}}, {"driver": None}, {"driver": None}]}],
        ),
        (
            "{ zones(order_by: [{id: asc}], limit: 1) "
            "{ trips(order_by: [{id: asc}], limit: 2) { id @skip(if: true) } } }",
            [{"trips": [{}, {}]}],
        ),
    ],
)
def test_a_selection_left_empty_is_an_object_for_each_row(duck, query, answer):
    schema, ctx = city_rows.schema_and_context()
    document = parse(query)
    assert not validate(schema, document)
    (root,) = compile_query(selected(document, {}), ctx)
    tree = make_semantic_sql(root.statement_tree.copy(), ctx)
    rows = duck.execute(city_rows.on_duckdb(tree), root.params).fetchall()
    batches = je._encoders().RowBatches([rows], None)
    got = je.graphql_field(batches, root.columns, root.result_limit, "duckdb")
    assert json.loads(got.body) == answer


def test_a_selection_left_empty_is_no_cypher_statement():
    _schema, ctx = city_rows.schema_and_context()
    document = selected(parse("{ zones { id trips { id @skip(if: true) } } }"), {})
    with pytest.raises(GraphQLLoweringRefused, match="@skip or @include"):
        lower_read(document, ctx, None, {})


@pytest.mark.parametrize(
    ("conditional", "left"),
    [
        (
            "edges { cursor node { id region @skip(if: true) } } pageInfo { hasNextPage }",
            "edges { cursor node { id } } pageInfo { hasNextPage }",
        ),
        (
            "edges { cursor node @skip(if: true) { id region } } pageInfo { hasNextPage }",
            "edges { cursor } pageInfo { hasNextPage }",
        ),
        (
            "edges @skip(if: true) { node { id } } pageInfo { hasNextPage }",
            "pageInfo { hasNextPage }",
        ),
    ],
    ids=["a node's field", "the node", "the edges"],
)
def test_a_connection_reads_what_is_left(conditional, left):
    schema, ctx = _build_schema_and_ctx(relay_pagination=True)

    def compiled(selection: str):
        document = parse(f"{{ orders_connection(first: 5) {{ {selection} }} }}")
        assert not validate(schema, document)
        (root,) = compile_query(selected(document, {}), ctx)
        return root.sql, root.params, root.columns

    assert compiled(conditional) == compiled(left)


def test_a_normalized_read_of_a_selection_left_empty_holds_the_keys_alone():
    _schema, ctx = city_rows.schema_and_context()

    def tables(query: str):
        document = selected(parse(query), {})
        return [(t.path, t.compiled.sql) for t in compile_normalized(document, ctx)]

    emptied = tables("{ trips { id driver { grade @skip(if: true) } } }")
    assert emptied == tables("{ trips { id driver { id } } }")
    assert tables("{ trips @skip(if: true) { id } }") == []


@pytest.mark.parametrize("dialect", ["postgres", "duckdb"])
def test_an_object_column_left_with_no_field_is_an_object_with_none(duck, dialect):
    """Never the whole value, which the role asked nothing of."""
    marker = object_or_items("j", exp.column("j"), [], exp.column("j"))
    read = exp.select(marker.as_("v")).from_("t")
    tree = resolve_object_lists(read.sql(), read, dialect)
    assert "JSON_OBJECT()" in tree.sql(dialect)
    if dialect == "duckdb":
        rows = '(VALUES (\'{"a": 1}\'::JSON), (\'[{"a": 1}, {"a": 2}]\'::JSON), (NULL)) t(j)'
        sql = tree.sql(dialect).replace("FROM t", f"FROM {rows}")
        got = [None if v is None else json.loads(v) for (v,) in duck.execute(sql).fetchall()]
        assert got == [{}, [{}, {}], None]
