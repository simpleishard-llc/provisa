# Copyright (c) 2026 Kenneth Stott
# Canary: 80383f0f-98f4-47c6-9323-9327fc8363de
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A single value given for a list is the list of it, GraphQL's input coercion (REQ-2398), where a
where of a read is not compiled to SQL: a Hasura mutation's objects and update_columns, a read
lowered to the graph, and a list of an array of a subtype nested deeper than one level."""

# Requirements: REQ-2398, REQ-194, REQ-2135

from __future__ import annotations

from typing import Any

import pytest
from graphql import parse, validate

from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.mutation_gen import compile_mutation
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.compiler.sql_gen import compile_query
from provisa.cypher.printer import print_cypher
from provisa.gql.label_map import CypherLabelMap
from provisa.graphql_front.lower import GRAPHQL, GraphQLLoweringRefused, lower_read
from tests.unit.test_graphql_front_projections import (
    _cypher,
    _cypher_answer,
    _graphql_answer,
    _sorted,
    glossary,  # noqa: F401 -- a fixture
)
from tests.unit.test_graphql_single_value_lists import ROLE, _model
from tests.unit.test_hasura_serve import _PRESETS, _built

# --- a Hasura mutation ---

_NAMES = {
    "hasura-default": {
        "field": "insert_order_lines",
        "pk": "order_lines_pkey",
        "name": "customer_name",
        "conflict": "on_conflict",
        "updates": "update_columns",
        "rows": "affected_rows",
        "object_type": "order_lines_insert_input",
        "column_type": "order_lines_update_column",
    },
    "graphql-default": {
        "field": "insertOrderLines",
        "pk": "order_lines_pkey",
        "name": "customerName",
        "conflict": "onConflict",
        "updates": "updateColumns",
        "rows": "affectedRows",
        "object_type": "OrderLinesInsertInput",
        "column_type": "OrderLinesUpdateColumn",
    },
}


def _written(
    built: Any,  # noqa: ANN401 -- a (schema, context)
    names: dict[str, str],
    objects: str,
    updates: str,
    head: str = "mutation",
    variables: dict | None = None,
) -> tuple[str, list]:
    """The SQL and the bound values of the insert of ``objects`` updating ``updates``."""
    schema, ctx = built
    document = parse(
        f"{head} {{ {names['field']}(objects: {objects}, {names['conflict']}: "
        f"{{constraint: {names['pk']}, {names['updates']}: {updates}}}) {{ {names['rows']} }} }}"
    )
    assert not validate(schema, document), validate(schema, document)
    (result,) = compile_mutation(document, ctx, {"pg": "postgresql"}, variables)
    return result.sql, result.params


@pytest.mark.parametrize(("preset", "convention"), _PRESETS)
def test_one_update_column_is_the_list_of_it(preset, convention):
    built, names = _built(preset), _NAMES[convention]
    rows, column = f'[{{id: 1, {names["name"]}: "a"}}]', names["name"]
    (enum,) = [
        n
        for n, v in built[0].type_map[names["column_type"]].values.items()
        if n.replace("_", "").lower() == column.replace("_", "").lower()
    ]
    listed = _written(built, names, rows, f"[{enum}]")
    assert 'DO UPDATE SET "customer_name" = EXCLUDED."customer_name" RETURNING' in listed[0]
    assert _written(built, names, rows, enum) == listed
    head = f"mutation($u: [{names['column_type']}!]!)"
    assert _written(built, names, rows, "$u", head, {"u": enum}) == listed


@pytest.mark.parametrize(("preset", "convention"), _PRESETS)
def test_one_inserted_object_is_the_list_of_it(preset, convention):
    built, names = _built(preset), _NAMES[convention]
    row = f'{{id: 1, {names["name"]}: "a"}}'
    listed = _written(built, names, f"[{row}]", "[]")
    assert 'VALUES ($1, $2) ON CONFLICT("id") DO NOTHING' in listed[0]
    assert listed[1] == [1, "a"]
    assert _written(built, names, row, "[]") == listed
    head = f"mutation($o: [{names['object_type']}!]!)"
    given = {"o": {"id": 1, names["name"]: "a"}}
    assert _written(built, names, "$o", "[]", head, given) == listed


# --- a read lowered to the graph ---


@pytest.mark.parametrize(
    ("single", "listed"),
    [
        ('{name: {in: "party"}}', '{name: {in: ["party"]}}'),
        ('{name: {nin: "party"}}', '{name: {nin: ["party"]}}'),
        ("{id: {in: 2}}", "{id: {in: [2]}}"),
        ("{id: {nin: 2}}", "{id: {nin: [2]}}"),
        ('{_and: {name: {in: "party"}}}', '{_and: [{name: {in: ["party"]}}]}'),
        (
            '{_or: {id: {in: 2}, name: {eq: "party"}}}',
            '{_or: [{id: {in: [2]}, name: {eq: "party"}}]}',
        ),
        ('{_not: {name: {in: "party"}}}', '{_not: {name: {in: ["party"]}}}'),
        ('{tables: {domainId: {in: "sales"}}}', '{tables: {domainId: {in: ["sales"]}}}'),
        ('{edgesIn: {relType: {in: "KIND_OF"}}}', '{edgesIn: {relType: {in: ["KIND_OF"]}}}'),
        (
            '{edgesIn: {_and: {relType: {in: "KIND_OF"}}}}',
            '{edgesIn: {_and: [{relType: {in: ["KIND_OF"]}}]}}',
        ),
    ],
)
def test_a_lowered_read_takes_a_single_value_as_the_list_of_it(
    glossary,  # noqa: F811
    single,
    listed,
):
    text = "{{ on_terms(where: {}) {{ id name }} }}"
    cypher = _cypher(text.format(single), GRAPHQL)
    assert cypher == _cypher(text.format(listed), GRAPHQL)
    expected = _graphql_answer(glossary, text.format(listed))
    assert _sorted(_cypher_answer(glossary, cypher)) == _sorted(expected)


@pytest.mark.parametrize("op", ["eq", "neq"])
def test_an_array_columns_single_value_is_refused_as_its_list_is(op):
    """The graph's literals hold no list, so an array column's equality is refused; one element
    is the list of it, never a comparison of the array with the element."""
    _schema, ctx = _model(None)
    labels = CypherLabelMap.from_schema(ctx, domain_access=["*"])
    for given in ('["abc"]', '"abc"'):
        document = parse(f"{{ items(where: {{tags: {{{op}: {given}}}}}) {{ id }} }}")
        with pytest.raises(GraphQLLoweringRefused, match=r"the value \['abc'\]"):
            print_cypher(lower_read(document, ctx, labels, None)[0].statement)


# --- an array of a subtype, deeper than one level ---


def _hosts_model(depth: int, native: str = "inet[]") -> tuple[Any, Any]:
    """Items whose ``hosts`` is an inet array of ``depth``, recorded as PostgreSQL spells it."""
    hosts = {
        "column_name": "hosts",
        "visible_to": ["clerk"],
        "native_type": native,
        "native_platform": "postgresql",
        "array_depth": depth,
        "element_type": "text",
    }
    si = SchemaInput(
        tables=[
            {
                "id": 1,
                "source_id": "pg",
                "domain_id": "shop",
                "schema_name": "deep_arrays",
                "table_name": "items",
                "columns": [{"column_name": "id", "visible_to": ["clerk"]}, hosts],
                "write_ops": [],
                "write_returns_rows": False,
                "write_refused_forms": [],
            }
        ],
        relationships=[],
        column_types={
            1: [
                ColumnMetadata("id", "integer", False),
                ColumnMetadata("hosts", "json", True, native_type=native),
            ]
        },
        naming_rules=[],
        role=ROLE,
        domains=[{"id": "shop", "description": "Shop"}],
        source_types={"pg": "postgresql"},
    )
    return generate_schema(si), build_context(si)


def _hosts_read(model: tuple[Any, Any], op: str, given: str) -> tuple[str, list]:
    schema, ctx = model
    document = parse(f"{{ items(where: {{hosts: {{{op}: {given}}}}}) {{ id }} }}")
    assert not validate(schema, document), validate(schema, document)
    (root,) = compile_query(document, ctx, row_ids=False)
    return root.sql, root.params


@pytest.mark.parametrize("native", ["inet[]", "inet[][]", "_inet"])
@pytest.mark.parametrize("depth", [1, 2, 3])
def test_an_array_of_a_subtype_keeps_its_recorded_depth(native, depth):
    _schema, ctx = _hosts_model(depth, native)
    assert ctx.array_columns[1] == {"hosts": "inet" + "[]" * depth}


@pytest.mark.parametrize("op", ["eq", "neq", "contains", "contained_in"])
def test_a_single_value_of_a_subtypes_nested_array_is_listed_to_its_depth(op):
    model = _hosts_model(2)
    assert _hosts_read(model, op, '"::1"') == _hosts_read(model, op, '[["::1"]]')
    assert _hosts_read(model, op, '["::1", "::2"]') == _hosts_read(model, op, '[["::1"], ["::2"]]')


def test_a_subtypes_nested_array_keeps_the_rows_its_list_keeps(embedded_postgres):
    import psycopg

    model = _hosts_model(2)
    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as conn:
        conn.execute("DROP SCHEMA IF EXISTS deep_arrays CASCADE")
        conn.execute("CREATE SCHEMA deep_arrays")
        conn.execute("CREATE TABLE deep_arrays.items (id integer, hosts inet[][])")
        conn.execute(
            "INSERT INTO deep_arrays.items VALUES (1, ARRAY[['::1'::inet]]), "
            "(2, ARRAY[['::1'::inet], ['::2'::inet]]), (3, ARRAY['::1'::inet])"
        )
        cursor = psycopg.RawCursor(conn)

        def kept(given: str) -> list[int]:
            sql, params = _hosts_read(model, "eq", given)
            return sorted(row[0] for row in cursor.execute(sql, params).fetchall())

        got = {given: kept(given) for given in ('"::1"', '[["::1"]]', '["::1", "::2"]')}
        conn.execute("DROP SCHEMA deep_arrays CASCADE")
    assert got == {'"::1"': [1], '[["::1"]]': [1], '["::1", "::2"]': [2]}
