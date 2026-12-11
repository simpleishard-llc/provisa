# Copyright (c) 2026 Kenneth Stott
# Canary: 3f6b1d82-7c4e-4a95-b0e3-9d2a5c8f1e47
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""PostGraphile naming is a served naming preset (REQ-2398, amended 2026-12-10, POSTGRAPHILE
PRESET): a table in it is filtered under postgraphile-plugin-connection-filter's names (equalTo,
notIn, likeInsensitive, containedBy, containsKey, ...) combined by and / or / not, and each
compiles to the SQL of the Provisa operator it names."""

# Requirements: REQ-2398

from __future__ import annotations

import pytest
from graphql import GraphQLList, get_named_type, parse, validate

from provisa.compiler import naming
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.compiler.sql_gen import compile_query

ROLE = {"id": "clerk", "capabilities": ["query_development"], "domain_access": ["*"]}
PRESET = "postgraphile_graphql"

# Provisa operator -> its connection-filter name, as the plugin names it.
_NAMES = {
    "eq": "equalTo",
    "neq": "notEqualTo",
    "gt": "greaterThan",
    "gte": "greaterThanOrEqualTo",
    "lt": "lessThan",
    "lte": "lessThanOrEqualTo",
    "in": "in",
    "nin": "notIn",
    "is_null": "isNull",
    "like": "like",
    "nlike": "notLike",
    "ilike": "likeInsensitive",
    "nilike": "notLikeInsensitive",
    "similar": "similarTo",
    "nsimilar": "notSimilarTo",
    "contains": "contains",
    "contained_in": "containedBy",
    "has_key": "containsKey",
    "has_keys_any": "containsAnyKeys",
    "has_keys_all": "containsAllKeys",
}


def _columns(*extra: str) -> list[dict]:
    return [{"column_name": c, "visible_to": ["clerk"]} for c in ("id", "name", "doc", *extra)] + [
        {
            "column_name": "scores",
            "visible_to": ["clerk"],
            "native_type": "integer[]",
            "array_depth": 1,
            "element_type": "integer",
        }
    ]


def _table(table_id: int, name: str, convention: str | None, *extra: str) -> dict:
    return {
        "id": table_id,
        "source_id": "pg",
        "domain_id": "shop",
        "schema_name": "public",
        "table_name": name,
        "gql_naming_convention": convention,
        "columns": _columns(*extra),
        "write_ops": [],
        "write_returns_rows": False,
        "write_refused_forms": [],
    }


def _types(*extra: str) -> list[ColumnMetadata]:
    return [
        ColumnMetadata(column_name="id", data_type="integer", is_nullable=False),
        ColumnMetadata(column_name="name", data_type="varchar", is_nullable=True),
        ColumnMetadata(column_name="doc", data_type="jsonb", is_nullable=True),
        ColumnMetadata(
            column_name="scores", data_type="json", is_nullable=True, native_type="integer[]"
        ),
        *(ColumnMetadata(column_name=c, data_type="integer", is_nullable=True) for c in extra),
    ]


def _schema_input(*tables: dict, types: dict | None = None) -> SchemaInput:
    return SchemaInput(
        tables=list(tables),
        relationships=[],
        column_types=types or {t["id"]: _types() for t in tables},
        naming_rules=[],
        role=ROLE,
        domains=[{"id": "shop", "description": "Shop"}],
        source_types={"pg": "postgresql"},
    )


@pytest.fixture(autouse=True)
def _apollo_default():
    naming.configure(gql="apollo_graphql", sql="snake")


@pytest.fixture
def postgraphile():
    si = _schema_input(_table(1, "items", PRESET))
    return generate_schema(si), build_context(si)


@pytest.fixture
def provisa():
    si = _schema_input(_table(1, "items", None))
    return generate_schema(si), build_context(si)


def _where(schema):
    return get_named_type(schema.query_type.fields["items"].args["where"].type)


def _ops(schema, column: str) -> set[str]:
    return set(get_named_type(_where(schema).fields[column].type).fields)


# --- the preset -----------------------------------------------------------------------------


def test_postgraphile_is_a_preset_named_by_its_literal_too():
    assert PRESET in naming.PRESET_CONVENTIONS
    assert naming.stored_convention("postgraphile") == PRESET
    assert naming.validation_error_for_convention("postgraphile") is None


def test_the_preset_names_fields_in_camel_case_as_postgraphile_does():
    assert naming.apply_convention("order_id", PRESET) == "orderId"
    assert naming.mutation_style(PRESET) == "camel"


@pytest.mark.parametrize(("op", "name"), _NAMES.items())
def test_each_connection_filter_name_is_the_operator_the_compiler_reads(op, name):
    assert naming.compiled_operator(name) == op


# --- schema ---------------------------------------------------------------------------------


def test_the_filter_type_is_named_as_postgraphile_names_it(postgraphile):
    assert _where(postgraphile[0]).name == "ItemsFilter"


def test_a_string_column_offers_the_connection_filter_names(postgraphile):
    ops = _ops(postgraphile[0], "name")
    string_ops = (
        *("eq", "neq", "gt", "gte", "lt", "lte", "in", "nin", "is_null"),
        *("like", "nlike", "ilike", "nilike", "similar", "nsimilar"),
    )
    assert ops == {_NAMES[op] for op in string_ops}


def test_an_int_column_offers_not_in_of_ints(postgraphile):
    field = get_named_type(_where(postgraphile[0]).fields["id"].type).fields["notIn"]
    assert isinstance(field.type, GraphQLList) and get_named_type(field.type).name == "Int"


def test_a_jsonb_column_offers_equality_containment_and_key_tests(postgraphile):
    # REQ-2398 (amended 2026-12-10): jsonb equality, as PostGraphile's own JSON filter offers it
    assert _ops(postgraphile[0], "doc") == {
        "equalTo",
        "notEqualTo",
        "isNull",
        "contains",
        "containedBy",
        "containsKey",
        "containsAnyKeys",
        "containsAllKeys",
    }


def test_an_array_column_offers_equality_and_containment_of_a_list(postgraphile):
    # REQ-2398 (amended 2026-12-10): an array's _eq and _neq of a list, element by element
    comparison = get_named_type(_where(postgraphile[0]).fields["scores"].type)
    assert set(comparison.fields) == {"equalTo", "notEqualTo", "isNull", "contains", "containedBy"}
    assert get_named_type(comparison.fields["containedBy"].type).name == "Int"


def test_the_filter_combines_by_and_or_not(postgraphile):
    fields = _where(postgraphile[0]).fields
    assert {"and", "or", "not"} <= set(fields)
    assert not {"_and", "_or", "_not"} & set(fields)


def test_a_schema_serves_both_presets_side_by_side():
    si = _schema_input(_table(1, "items", PRESET), _table(2, "orders", None))
    schema = generate_schema(si)
    items = get_named_type(schema.query_type.fields["items"].args["where"].type)
    orders = get_named_type(schema.query_type.fields["orders"].args["where"].type)
    assert "equalTo" in get_named_type(items.fields["id"].type).fields
    assert "eq" in get_named_type(orders.fields["id"].type).fields
    assert "_and" in orders.fields and "and" in items.fields


def test_a_column_under_a_combinators_name_is_refused():
    si = _schema_input(_table(1, "items", PRESET, "or"), types={1: _types("or")})
    with pytest.raises(ValueError, match=r"fields named \['or'\]"):
        generate_schema(si)


# --- SQL ------------------------------------------------------------------------------------


def _compiled(model, where: str, variables: dict | None = None):
    schema, ctx = model
    head = "query($f: ItemsFilter) " if variables else ""
    doc = parse(f"{head}{{ items(where: {where}) {{ id }} }}")
    assert not validate(schema, doc)
    (compiled,) = compile_query(doc, ctx, variables)
    return compiled


# Each Provisa where, and the same filter under connection-filter names.
_PAIRS = [
    ("{id: {eq: 1}}", "{id: {equalTo: 1}}"),
    ("{id: {neq: 1}}", "{id: {notEqualTo: 1}}"),
    ("{id: {gt: 1, lte: 3}}", "{id: {greaterThan: 1, lessThanOrEqualTo: 3}}"),
    ("{id: {gte: 1, lt: 3}}", "{id: {greaterThanOrEqualTo: 1, lessThan: 3}}"),
    ("{id: {in: [1, 2]}}", "{id: {in: [1, 2]}}"),
    ("{id: {nin: [1, 2]}}", "{id: {notIn: [1, 2]}}"),
    ("{id: {nin: []}}", "{id: {notIn: []}}"),
    ("{name: {is_null: true}}", "{name: {isNull: true}}"),
    ('{name: {like: "a%"}}', '{name: {like: "a%"}}'),
    ('{name: {nlike: "a%"}}', '{name: {notLike: "a%"}}'),
    ('{name: {ilike: "A%"}}', '{name: {likeInsensitive: "A%"}}'),
    ('{name: {nilike: "A%"}}', '{name: {notLikeInsensitive: "A%"}}'),
    ('{name: {similar: "(a|b)%"}}', '{name: {similarTo: "(a|b)%"}}'),
    ('{name: {nsimilar: "(a|b)%"}}', '{name: {notSimilarTo: "(a|b)%"}}'),
    ("{doc: {eq: {a: 2, bb: 1}}}", "{doc: {equalTo: {a: 2, bb: 1}}}"),
    ("{doc: {neq: {a: 2}}}", "{doc: {notEqualTo: {a: 2}}}"),
    ("{doc: {contains: {a: 1}}}", "{doc: {contains: {a: 1}}}"),
    ("{doc: {contained_in: {a: 1}}}", "{doc: {containedBy: {a: 1}}}"),
    ('{doc: {has_key: "a"}}', '{doc: {containsKey: "a"}}'),
    ('{doc: {has_keys_any: ["a", "b"]}}', '{doc: {containsAnyKeys: ["a", "b"]}}'),
    ('{doc: {has_keys_all: ["a"]}}', '{doc: {containsAllKeys: ["a"]}}'),
    ("{scores: {eq: [1, 2]}}", "{scores: {equalTo: [1, 2]}}"),
    ("{scores: {neq: [1]}}", "{scores: {notEqualTo: [1]}}"),
    ("{scores: {contains: [1]}}", "{scores: {contains: [1]}}"),
    ("{scores: {contained_in: [1, 2]}}", "{scores: {containedBy: [1, 2]}}"),
    (
        "{_or: [{id: {eq: 1}}, {_and: [{id: {gt: 2}}, {_not: {name: {is_null: true}}}]}]}",
        "{or: [{id: {equalTo: 1}}, "
        "{and: [{id: {greaterThan: 2}}, {not: {name: {isNull: true}}}]}]}",
    ),
]


@pytest.mark.parametrize(("provisa_where", "postgraphile_where"), _PAIRS)
def test_each_name_compiles_to_the_provisa_operators_sql(
    provisa, postgraphile, provisa_where, postgraphile_where
):
    expected = _compiled(provisa, provisa_where)
    served = _compiled(postgraphile, postgraphile_where)
    assert served.sql == expected.sql
    assert list(served.params) == list(expected.params)


def test_a_filter_passed_as_a_variable_combines_by_name(provisa, postgraphile):
    expected = _compiled(provisa, "{_or: [{id: {eq: 1}}, {_not: {id: {lt: 3}}}]}")
    served = _compiled(
        postgraphile,
        "$f",
        {"f": {"or": [{"id": {"equalTo": 1}}, {"not": {"id": {"lessThan": 3}}}]}},
    )
    assert served.sql == expected.sql
    assert list(served.params) == list(expected.params)


def test_a_provisa_table_keeps_a_column_named_like_a_combinator():
    # Only a PostGraphile-preset table reads and / or / not as combinators.
    si = _schema_input(_table(1, "items", None, "or"), types={1: _types("or")})
    schema, ctx = generate_schema(si), build_context(si)
    (compiled,) = compile_query(parse("{ items(where: {or: {eq: 1}}) { id } }"), ctx)
    assert '"or" = $1' in compiled.sql, compiled.sql
    assert not validate(schema, parse("{ items(where: {or: {eq: 1}}) { id } }"))


def _related(convention: str | None):
    items = _table(1, "items", convention, "owner_id")
    owners = _table(2, "owners", convention)
    si = SchemaInput(
        tables=[items, owners],
        relationships=[
            {
                "id": "items-to-owners",
                "source_table_id": 1,
                "target_table_id": 2,
                "source_column": "owner_id",
                "target_column": "id",
                "cardinality": "many-to-one",
            }
        ],
        column_types={1: _types("owner_id"), 2: _types()},
        naming_rules=[],
        role=ROLE,
        domains=[{"id": "shop", "description": "Shop"}],
        source_types={"pg": "postgresql"},
    )
    return generate_schema(si), build_context(si)


def test_a_relationships_condition_inside_a_combinator_compiles_as_provisas():
    expected = _compiled(_related(None), '{_and: [{owner: {name: {eq: "x"}}}]}')
    served = _compiled(_related(PRESET), '{and: [{owner: {name: {equalTo: "x"}}}]}')
    assert '"owners"' in expected.sql
    assert served.sql == expected.sql
    assert list(served.params) == list(expected.params)
