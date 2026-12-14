# Copyright (c) 2026 Kenneth Stott
# Canary: 908e8f22-8683-4421-9f29-c6b34a3f4c01
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A single value given in a where for a list is the list of it, GraphQL's input coercion
(REQ-2398): the rows kept are those the list of one keeps, the value written or a variable."""

# Requirements: REQ-2398

from __future__ import annotations

import json
from typing import Any

import duckdb
import pytest
from graphql import get_named_type, parse, validate

from provisa.compiler import naming
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.params import ParamCollector
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.compiler.sql_gen import compile_query
from provisa.compiler.sql_nodes import col
from provisa.compiler.sql_where import _compile_column_filter
from provisa.transpiler.transpile import transpile
from tests.sql_text import lower_to_catalog_physical

ROLE = {"id": "clerk", "capabilities": ["query_development"], "domain_access": ["*"]}

#: "a" and "c" are letters of "abc"; "" and 0 are values too.
_ROWS = [
    (1, "abc", '{"abc": 1}', ["abc"], [1], [[1]], 2),
    (2, "a", '{"a": 1, "b": 2}', ["a", "b"], [1, 2], [[1], [2]], None),
    (3, "", '{"abc": 1, "a": 2}', ["abc", "a"], [2, 1], [[1, 2]], 1),
    (0, "c", None, None, None, None, None),
]


def _column(name: str, native: str | None = None, depth: int = 0) -> dict[str, Any]:
    held: dict[str, Any] = {"column_name": name, "visible_to": ["clerk"]}
    if native is not None:
        held |= {
            "native_type": native,
            "array_depth": depth,
            "element_type": native.split("[", 1)[0],
        }
    return held


def _model(preset: str | None) -> tuple[Any, Any]:
    naming.configure(gql="apollo_graphql", sql="snake")
    nested = {"tags": "text[]", "scores": "integer[]", "grid": "integer[][]"}
    typed = {"id": "integer", "name": "varchar", "doc": "jsonb", "parent_id": "integer"}
    si = SchemaInput(
        tables=[
            {
                "id": 1,
                "source_id": "pg",
                "domain_id": "shop",
                "schema_name": "public",
                "table_name": "items",
                "gql_naming_convention": preset,
                "enable_aggregates": True,
                "enable_group_by": True,
                "columns": [
                    *(_column(name) for name in typed),
                    *(_column(name, native, native.count("[]")) for name, native in nested.items()),
                ],
                "write_ops": [],
                "write_returns_rows": False,
                "write_refused_forms": [],
            }
        ],
        relationships=[
            {
                "id": "items-parent",
                "source_table_id": 1,
                "target_table_id": 1,
                "source_column": "parent_id",
                "target_column": "id",
                "cardinality": "many-to-one",
                "graphql_alias": "parent",
            }
        ],
        column_types={
            1: [
                *(ColumnMetadata(name, data_type, True) for name, data_type in typed.items()),
                *(ColumnMetadata(n, "json", True, native_type=t) for n, t in nested.items()),
            ]
        },
        naming_rules=[],
        role=ROLE,
        domains=[{"id": "shop", "description": "Shop"}],
        source_types={"pg": "postgresql"},
    )
    return generate_schema(si), build_context(si)


PRESETS = {
    "provisa": None,
    "hasura-default": "hasura_graphql",
    "graphql-default": "hasura_graphql_default",
    "postgraphile": "postgraphile_graphql",
}


@pytest.fixture(scope="module")
def models():
    return {name: _model(preset) for name, preset in PRESETS.items()}


@pytest.fixture(scope="module")
def duck():
    from provisa.federation.duckdb_pg_json import register

    with duckdb.connect() as con:
        register(con)
        con.execute("ATTACH ':memory:' AS pg")
        con.execute("CREATE SCHEMA pg.public")
        con.execute(
            "CREATE TABLE pg.public.items (id INTEGER, name VARCHAR, doc JSON, tags VARCHAR[], "
            "scores INTEGER[], grid INTEGER[][], parent_id INTEGER)"
        )
        con.executemany("INSERT INTO pg.public.items VALUES (?, ?, ?, ?, ?, ?, ?)", _ROWS)
        yield con


def _rows(model, duck, query: str, variables: dict[str, Any] | None = None) -> list[tuple]:
    schema, ctx = model
    document = parse(query)
    assert not validate(schema, document), query
    (root,) = compile_query(document, ctx, variables, row_ids=False)
    sql = transpile(lower_to_catalog_physical(root.sql, ctx), "duckdb", generated=True)
    return duck.execute(sql, list(root.params)).fetchall()


def _operator(preset: str, op: str) -> str:
    if preset == "provisa":
        return op
    if preset == "postgraphile":
        return naming.POSTGRAPHILE_OPERATORS[op]
    return naming.hasura_operator(preset, op)


def _written(value: Any) -> str:  # noqa: ANN401 -- a JSON value
    """``value`` as GraphQL writes it."""
    if isinstance(value, dict):
        return "{" + ", ".join(f"{k}: {_written(v)}" for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(_written(v) for v in value) + "]"
    return json.dumps(value)


def _where_type(schema) -> Any:  # noqa: ANN401 -- an input object type
    return get_named_type(schema.query_type.fields["items"].args["where"].type)


def _kept(model, duck, where: dict, by: str) -> list[int]:
    """The ids of the rows ``where`` keeps, given as ``by`` says."""
    schema = model[0]
    variables = None
    head = ""
    given = _written(where)
    if by == "a whole where variable":
        head, given, variables = f"query($w: {_where_type(schema).name})", "$w", {"w": where}
    elif by != "written":
        # the one condition's value as a variable of the type its place has
        ((key, held),) = where.items()
        field = _where_type(schema).fields[key].type
        if isinstance(held, dict) and key not in ("_and", "_or", "and", "or"):
            ((op, value),) = held.items()
            type_, given = str(get_named_type(field).fields[op].type), f"{{{key}: {{{op}: $v}}}}"
        else:
            value, type_, given = held, str(field), f"{{{key}: $v}}"
        if by == "a variable's default":
            head = f"query($v: {type_} = {_written(value)})"
        else:
            head, variables = f"query($v: {type_})", {"v": value}
    text = f"{head} {{ items(where: {given}) {{ id }} }}"
    return sorted(row[0] for row in _rows(model, duck, text, variables))


_BY = ["written", "a variable", "a variable's default", "a whole where variable"]

#: A column's operator, the single value, the list it is, and the rows kept.
_CONDITIONS = [
    ("name", "in", "abc", ["abc"], [1]),
    ("name", "in", "", [""], [3]),
    ("name", "nin", "abc", ["abc"], [0, 2, 3]),
    ("name", "nin", "", [""], [0, 1, 2]),
    ("id", "in", 2, [2], [2]),
    ("id", "in", 0, [0], [0]),
    ("id", "nin", 0, [0], [1, 2, 3]),
    ("doc", "has_keys_any", "abc", ["abc"], [1, 3]),
    ("doc", "has_keys_all", "abc", ["abc"], [1, 3]),
    ("tags", "contains", "abc", ["abc"], [1, 3]),
    ("tags", "contained_in", "abc", ["abc"], [1]),
    ("scores", "contains", 2, [2], [2, 3]),
    ("scores", "contained_in", 1, [1], [1]),
]
#: PostGraphile's connection filter is served the same equality.
_EQUALITIES = [
    ("tags", "eq", "abc", ["abc"], [1]),
    ("tags", "neq", "abc", ["abc"], [2, 3]),
    ("scores", "eq", 1, [1], [1]),
    ("scores", "neq", 1, [1], [2, 3]),
]


@pytest.mark.parametrize("preset", list(PRESETS))
@pytest.mark.parametrize("by", _BY)
@pytest.mark.parametrize(("column", "op", "single", "listed", "ids"), _CONDITIONS + _EQUALITIES)
def test_a_single_value_keeps_the_rows_its_list_keeps(
    models, duck, column, op, single, listed, ids, by, preset
):
    name = _operator(preset, op)
    assert _kept(models[preset], duck, {column: {name: listed}}, by) == ids
    assert _kept(models[preset], duck, {column: {name: single}}, by) == ids


@pytest.mark.parametrize("preset", list(PRESETS))
@pytest.mark.parametrize("by", _BY)
@pytest.mark.parametrize("combinator", ["_and", "_or"])
def test_one_condition_for_a_combinators_list_is_the_list_of_it(
    models, duck, combinator, by, preset
):
    key = combinator[1:] if preset == "postgraphile" else combinator
    one = {"name": {_operator(preset, "in"): "abc"}}
    assert _kept(models[preset], duck, {key: [one]}, by) == [1]
    assert _kept(models[preset], duck, {key: one}, by) == [1]
    # its two conditions are both to hold, under either combinator
    both = {"id": {_operator(preset, "in"): 2}, "name": {_operator(preset, "in"): "abc"}}
    assert _kept(models[preset], duck, {key: both}, by) == []


def test_a_value_of_a_nested_list_is_listed_to_its_depth(models):
    """[[Int]]: 1 is [[1]], and [1, 2] is [[1], [2]]."""
    schema, ctx = models["provisa"]

    def sql(given: str) -> tuple[str, list]:
        document = parse(f"{{ items(where: {{grid: {{eq: {given}}}}}) {{ id }} }}")
        assert not validate(schema, document)
        (root,) = compile_query(document, ctx)
        return root.sql, root.params

    assert sql("1") == sql("[[1]]")
    assert sql("[1, 2]") == sql("[[1], [2]]")
    assert sql("[[1, 2], 3]") == sql("[[1, 2], [3]]")
    assert "ARRAY[ARRAY[$1], ARRAY[$2]]" in sql("[1, 2]")[0]


@pytest.mark.parametrize(
    ("query", "rows"),
    [
        ('{ items(where: {parent: {name: {in: "abc"}}}) { id } }', [(3,)]),
        ('{ items(where: {_not: {name: {in: "abc"}}}) { id } }', [(0,), (2,), (3,)]),
        ('{ itemsAggregate(where: {name: {in: "abc"}}) { aggregate { count } } }', [(1,)]),
        (
            "{ itemsGroupBy(by: [name], having: {sum: {id: {in: 1}}}) { aggregate { count } } }",
            [("abc", 1)],
        ),
    ],
)
def test_the_rows_kept_wherever_a_condition_is_read(models, duck, query, rows):
    assert sorted(_rows(models["provisa"], duck, query)) == rows


def test_a_json_value_is_no_list_of_itself(models, duck):
    """A jsonb's contains takes a JSON value: {abc: 1} and "abc" are compared as they are."""
    assert _kept(models["provisa"], duck, {"doc": {"contains": {"abc": 1}}}, "written") == [1, 3]
    (held,) = _compile_column_filter(
        col("doc", "t0"), {"contains": "abc"}, ParamCollector(), "jsonb"
    )
    assert held.sql("postgres") == '"t0"."doc" @> CAST(\'"abc"\' AS JSONB)'
