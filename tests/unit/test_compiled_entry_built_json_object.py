# Copyright (c) 2026 SimpleIsHard LLC
# Canary: e28082fa-e6bd-4861-ad89-546e3d240950
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The compiled pipeline entry governs a built JSON_OBJECT as a parse of its text reads it
(REQ-913).

The Cypher translator builds every JSON object (a node, its properties, an edge) as an Anonymous
``JSON_OBJECT(k1, v1, k2, v2, ...)``. A parse of that text reads it through sqlglot's JSON_OBJECT
function parser as a JSONObject of key/value pairs; READ's FUNCTIONS table has no JSON_OBJECT
builder, so calls_as_read left the built call Anonymous. pg_functions then took an Anonymous
json_object of two arguments for PostgreSQL's ``json_object(keys text[], values text[])``, and
DuckDB was handed ``CAST(n."num" AS TEXT[])`` (TCK graph observation: "Unimplemented type for
cast (BIGINT -> VARCHAR[])", "Type VARCHAR with value 'e:1' can't be cast to the destination
type VARCHAR[]").
"""

# Requirements: REQ-913

from __future__ import annotations

import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.compiler.params import with_params
from provisa.compiler.sql_validator import READ, calls_as_read, relation_aliases_as_read
from provisa.cypher.parser import parse_cypher
from provisa.gql.label_map import CypherLabelMap, NodeMapping
from provisa.gql.translator import cypher_to_sql
from provisa.transpiler.transpile import duckdb_lowered

_T = NodeMapping(
    label="T",
    type_name="T",
    domain_label=None,
    table_label="T",
    table_id=1,
    source_id="s",
    id_column="id",
    pk_columns=[],
    catalog_name="c",
    schema_name="public",
    table_name="t",
    properties={"num": "num"},
)
_LABELS = CypherLabelMap(nodes={"T": _T}, relationships={})


def _translated(query: str) -> exp.Expr:
    sql_ast, _, _ = cypher_to_sql(parse_cypher(query), _LABELS, {})
    return with_params(sql_ast, [])


def _on_duckdb(tree: exp.Expr) -> str:
    return duckdb_lowered(tree, generated=True).sql(dialect="duckdb")


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (n:T) RETURN properties(n) AS p",  # one property: JSON_OBJECT of two arguments
        "MATCH (n:T) RETURN n",
        "RETURN {a: 1} AS m",
    ],
)
def test_the_governed_tree_renders_on_duckdb_as_the_parse_of_its_text(query):
    statement = _translated(query)
    parsed = sqlglot.parse_one(statement.sql(dialect="postgres"), read=READ)
    read = statement.copy()
    relation_aliases_as_read(read)
    read = calls_as_read(read)
    assert _on_duckdb(read) == _on_duckdb(parsed)


def test_a_built_json_object_of_one_pair_is_the_parse_s_key_value_object():
    built = exp.select(
        exp.Anonymous(
            this="JSON_OBJECT", expressions=[exp.Literal.string("num"), exp.column("num")]
        ).as_("p")
    )
    read = calls_as_read(built)
    parsed = sqlglot.parse_one("SELECT JSON_OBJECT('num', num) AS p", read=READ)
    assert read == parsed
    assert "TEXT[]" not in _on_duckdb(read)


def test_a_built_empty_json_object_is_the_parse_s():
    read = calls_as_read(exp.select(exp.Anonymous(this="JSON_OBJECT", expressions=[]).as_("p")))
    assert read == sqlglot.parse_one("SELECT JSON_OBJECT() AS p", read=READ)


def test_a_built_json_object_of_arrays_stays_postgresql_s_call():
    # json_object(keys text[], values text[]): a parse reads it as PostgreSQL's plain call.
    built = exp.select(
        exp.Anonymous(
            this="json_object",
            expressions=[
                exp.Array(expressions=[exp.Literal.string("a")]),
                exp.Array(expressions=[exp.Literal.string("b")]),
            ],
        ).as_("p")
    )
    read = calls_as_read(built.copy())
    assert read == sqlglot.parse_one("SELECT json_object(ARRAY['a'], ARRAY['b']) AS p", read=READ)


def test_a_built_json_object_of_null_array_cast_is_postgresql_s_call():
    # json_object(NULL::text[]): one argument that is a cast to an array type is PostgreSQL's plain
    # call (REQ-913). pg_catalog."json_object"(NULL::text[]) is the catalog probe that failed
    # ("JSON_OBJECT: the key CAST(NULL AS ARRAY<TEXT>) has no value").
    null_text_array = exp.Cast(
        this=exp.Null(),
        to=exp.DataType(
            this=exp.DataType.Type.ARRAY,
            expressions=[exp.DataType(this=exp.DataType.Type.TEXT)],
        ),
    )
    built = exp.select(exp.Anonymous(this="json_object", expressions=[null_text_array]).as_("v"))
    # Must not raise ValueError and must remain a plain Anonymous call (not JSONObject).
    read = calls_as_read(built.copy())
    assert read.find(exp.Anonymous) is not None
    assert read.find(exp.JSONObject) is None
    # The built and parsed readings agree: parsing the text the built tree writes gives the same.
    text = built.sql(dialect="postgres")  # SELECT json_object(CAST(NULL AS TEXT[])) AS v
    parsed = sqlglot.parse_one(text, read=READ)
    assert calls_as_read(parsed.copy()).find(exp.JSONObject) is None


def test_a_built_json_object_of_two_null_array_casts_is_postgresql_s_call():
    # json_object(NULL::text[], NULL::text[]): two array-typed args is also PostgreSQL's form.
    null_text_array = exp.Cast(
        this=exp.Null(),
        to=exp.DataType(
            this=exp.DataType.Type.ARRAY,
            expressions=[exp.DataType(this=exp.DataType.Type.TEXT)],
        ),
    )
    built = exp.select(
        exp.Anonymous(this="json_object", expressions=[null_text_array, null_text_array]).as_("v")
    )
    read = calls_as_read(built.copy())
    assert read.find(exp.Anonymous) is not None
    assert read.find(exp.JSONObject) is None


def test_a_json_object_of_key_value_pairs_is_still_sql_s():
    # Regression: even-argument key/value form remains JSONObject.
    built = exp.select(
        exp.Anonymous(
            this="JSON_OBJECT",
            expressions=[exp.Literal.string("k"), exp.Literal.number(1)],
        ).as_("v")
    )
    read = calls_as_read(built.copy())
    assert read.find(exp.JSONObject) is not None
    assert read.find(exp.Anonymous) is None


def test_a_json_object_with_odd_key_value_args_still_refuses():
    # Odd non-array args: refuses as before.
    import pytest as _pytest

    built = exp.select(
        exp.Anonymous(
            this="JSON_OBJECT",
            expressions=[
                exp.Literal.string("a"),
                exp.Literal.string("b"),
                exp.Literal.string("c"),
            ],
        ).as_("v")
    )
    with _pytest.raises(ValueError, match="has no value"):
        calls_as_read(built.copy())


def test_named_path_json_object_reparsed_as_postgresql_text_does_not_fail():
    # Named paths build JSON_OBJECT('nodes', arr, 'edges', arr). calls_as_read converts this to
    # JSONObject (key-value form). _pipeline.py writes the exec_tree as PostgreSQL SQL for the
    # routing key; that text uses ':' syntax: JSON_OBJECT('nodes': ARRAY_CAT(CAST(...), ...)).
    # redact_sql then calls sqlglot.parse_one(text, read="postgres"). _of_cast_to_array must stop
    # at the ':' separator, never trigger the array-call branch, and let the parse succeed.
    # (Match6[14] and Match7[19] fail with 400 on a7dee4b31e without this fix.)
    nodes_expr = exp.Anonymous(
        this="ARRAY_CAT",
        expressions=[
            exp.Cast(
                this=exp.Array(expressions=[exp.column("a"), exp.column("b")]),
                to=exp.DataType(
                    this=exp.DataType.Type.ARRAY,
                    expressions=[exp.DataType(this=exp.DataType.Type.JSON)],
                ),
            ),
            exp.column("c"),
        ],
    )
    built = exp.select(
        exp.Anonymous(
            this="JSON_OBJECT",
            expressions=[exp.Literal.string("nodes"), nodes_expr],
        ).as_("p")
    )
    # calls_as_read: first arg is a plain string key, so it must produce JSONObject, not Anonymous.
    read = calls_as_read(built.copy())
    assert read.find(exp.JSONObject) is not None, "named-path JSON_OBJECT must be a key-value form"
    assert read.find(exp.Anonymous) is None, "no Anonymous left after calls_as_read"
    # Writing as PostgreSQL uses ':' syntax.
    text = read.sql(dialect="postgres")
    assert "JSON_OBJECT('nodes':" in text
    # Re-parsing that text must not raise ParseError (the routing-key path in _pipeline.py).
    parsed = sqlglot.parse_one(text, read=READ)
    assert parsed is not None
