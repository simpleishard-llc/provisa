# Copyright (c) 2026 Kenneth Stott
# Canary: a6ecc10e-d840-41ba-8ee9-218f574832ff
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1961 (amended 2026-11-23): a sized numeric(p,s) is the string of its exact digits on the
surfaces with no exact decimal type -- String in the GraphQL schema (and so in the OpenAPI and
JSON:API descriptions built from it), string in gRPC proto, a string on Bolt -- while an unsized
numeric stays Float / double. GraphQL filters and aggregates still treat a sized numeric column
as an ordered number: a comparison binds the decimal its digits are, never text."""

# Requirements: REQ-1961

from __future__ import annotations

from decimal import Decimal
from typing import Any

import orjson
import pyarrow as pa
import pytest
import sqlglot
import sqlglot.expressions as exp
from graphql import GraphQLFloat, GraphQLNonNull, GraphQLString

from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.parser import parse_query
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.compiler.sql_gen import compile_query

_COLUMNS = [("id", "integer"), ("amount", "numeric(18,2)"), ("ratio", "numeric")]


def _model(columns=_COLUMNS) -> tuple[Any, Any]:
    # Its digits are a string where exact decimals are on (REQ-2171).
    si = SchemaInput(
        exact_decimals=True,
        tables=[
            {
                "id": 1,
                "source_id": "pg1",
                "domain_id": "sales",
                "schema_name": "public",
                "table_name": "ledger",
                "columns": [{"column_name": c, "visible_to": ["admin"]} for c, _t in columns],
                "enable_aggregates": True,
                "enable_group_by": True,
                "write_ops": [],
                "write_returns_rows": False,
                "write_refused_forms": [],
            }
        ],
        relationships=[],
        column_types={
            1: [ColumnMetadata(column_name=c, data_type=t, is_nullable=True) for c, t in columns]
        },
        naming_rules=[],
        role={"id": "admin", "domain_access": ["*"], "capabilities": []},
        domains=[{"id": "sales", "description": "Sales"}],
    )
    return generate_schema(si), build_context(si)


def _unwrap(t):
    return t.of_type if isinstance(t, GraphQLNonNull) else t


def _row_type(schema):
    (name,) = [n for n in schema.type_map if n.lower().endswith("ledger") and "__" not in n[:2]]
    return schema.type_map[name]


def _root_field(schema, suffix: str = "ledger") -> str:
    (name,) = [n for n in schema.query_type.fields if n.lower().endswith(suffix)]
    return name


def _compiled(query: str) -> tuple[str, list]:
    schema, ctx = _model()
    (compiled,) = compile_query(parse_query(schema, query, {}, ctx=ctx), ctx, {})
    return compiled.sql, list(compiled.params)


# --- GraphQL ------------------------------------------------------------------------------------


def test_a_sized_numeric_is_declared_a_string_and_an_unsized_one_a_float():
    schema, _ = _model()
    fields = _row_type(schema).fields
    assert _unwrap(fields["amount"].type) is GraphQLString
    assert _unwrap(fields["ratio"].type) is GraphQLFloat


def test_a_sized_numeric_is_filtered_by_ordered_number_comparisons_of_its_digits():
    schema, _ = _model()
    where = schema.type_map[f"{_row_type(schema).name}Where"]
    amount_filter = _unwrap(where.fields["amount"].type)
    assert amount_filter.name == "DecimalFilter"
    assert {"eq", "neq", "in", "gt", "gte", "lt", "lte", "is_null"} <= set(amount_filter.fields)
    assert "like" not in amount_filter.fields
    assert _unwrap(amount_filter.fields["gt"].type) is GraphQLString
    assert _unwrap(where.fields["ratio"].type).name == "FloatFilter"


def test_a_gt_on_a_sized_numeric_binds_the_decimal_its_digits_are():
    root = _root_field(_model()[0])
    sql, params = _compiled(f'{{ {root}(where: {{amount: {{gt: "9.75"}}}}) {{ id amount }} }}')
    assert params == [Decimal("9.75")]
    assert all(isinstance(p, Decimal) for p in params)
    where = sqlglot.parse_one(sql, read="postgres").args["where"]
    assert isinstance(where, exp.Where)
    assert '"amount" > $1' in where.sql(dialect="postgres")


def test_a_gt_on_a_sized_numeric_compares_as_a_number_on_duckdb():
    """As text "10.25" sorts before "9.75"; as the numbers they are, it is greater."""
    import duckdb

    from provisa.transpiler import bind_style
    from provisa.transpiler.transpile import transpile_bound

    root = _root_field(_model()[0])
    sql, params = _compiled(f'{{ {root}(where: {{amount: {{gt: "9.75"}}}}) {{ id }} }}')
    predicate = sqlglot.parse_one(sql, read="postgres").args["where"].this.sql(dialect="postgres")
    written = transpile_bound(
        f"SELECT id FROM ledger WHERE {predicate} ORDER BY id",
        "duckdb",
        bind_style.QMARK,
        params,
        generated=False,
    )
    statement, bound = written.text, list(written.values)
    con = duckdb.connect()
    try:
        con.execute("CREATE TABLE ledger (id INTEGER, amount DECIMAL(18,2))")
        con.execute("INSERT INTO ledger VALUES (1, 9.50), (2, 10.25)")
        assert con.execute(statement, bound).fetchall() == [(2,)]
    finally:
        con.close()


def test_in_on_a_sized_numeric_binds_decimals():
    root = _root_field(_model()[0])
    _sql, params = _compiled(f'{{ {root}(where: {{amount: {{in: ["1.5", "12.50"]}}}}) {{ id }} }}')
    assert params == [Decimal("1.5"), Decimal("12.50")]


def test_digits_that_are_not_a_number_are_refused():
    root = _root_field(_model()[0])
    with pytest.raises(ValueError, match="not a number"):
        _compiled(f'{{ {root}(where: {{amount: {{gt: "ten"}}}}) {{ id }} }}')


def test_sum_min_and_max_of_a_sized_numeric_are_its_digits_and_avg_a_number():
    """REQ-1961 (amended 2026-12-11): a sum of a sized numeric is exact and carried as the column
    is; avg, stddev and variance are numbers."""
    schema, _ = _model()
    agg_fields = schema.type_map[f"{_row_type(schema).name}AggregateFields"].fields
    sum_fields = _unwrap(agg_fields["sum"].type).fields
    assert _unwrap(sum_fields["amount"].type) is GraphQLString
    assert _unwrap(sum_fields["ratio"].type) is GraphQLFloat
    assert _unwrap(sum_fields["id"].type) is GraphQLFloat
    for computed in ("avg", "stddev", "variance"):
        computed_fields = _unwrap(agg_fields[computed].type).fields
        assert _unwrap(computed_fields["amount"].type) is GraphQLFloat, computed
    assert _unwrap(_unwrap(agg_fields["min"].type).fields["amount"].type) is GraphQLString
    assert _unwrap(_unwrap(agg_fields["max"].type).fields["ratio"].type) is GraphQLFloat
    root = _root_field(schema, "ledgeraggregate")
    sql, _ = _compiled(
        f"{{ {root} {{ aggregate {{ sum {{ amount }} avg {{ amount }} max {{ amount }} }} }} }}"
    )
    assert 'SUM("amount")' in sql and 'AVG("amount")' in sql


# --- OpenAPI and JSON:API ------------------------------------------------------------------------


def test_the_openapi_description_of_a_sized_numeric_is_string():
    from provisa.api.rest.openapi_spec import _gql_to_openapi_schema

    fields = _row_type(_model()[0]).fields
    # A nullable column is declared nullable: its body may be null.
    assert _gql_to_openapi_schema(fields["amount"].type) == {"type": ["string", "null"]}
    assert _gql_to_openapi_schema(fields["ratio"].type) == {
        "type": ["number", "null"],
        "format": "double",
    }


def test_the_jsonapi_description_of_a_sized_numeric_is_string():
    from provisa.api.jsonapi.spec import _gql_to_schema

    fields = _row_type(_model()[0]).fields
    # A nullable column is declared nullable: its body may be null.
    assert _gql_to_schema(fields["amount"].type) == {"type": ["string", "null"]}
    assert _gql_to_schema(fields["ratio"].type) == {"type": ["number", "null"]}


# --- gRPC ----------------------------------------------------------------------------------------


def test_the_proto_field_of_a_sized_numeric_is_string_and_an_unsized_one_double():
    from provisa.grpc.proto_gen import _physical_to_proto

    assert _physical_to_proto("numeric(18,2)") == "string"
    assert _physical_to_proto("decimal(10,2)") == "string"
    assert _physical_to_proto("numeric") == "double"


@pytest.mark.asyncio
async def test_grpc_carries_a_sized_numerics_exact_digits_in_its_string_field():
    from tests.unit.test_grpc_values_exact import _served_arrow

    digits = [Decimal("12.50"), Decimal("12345678901234567.89")]
    sent = await _served_arrow("payload", pa.array(digits, pa.decimal128(19, 2)))
    assert [m.payload for m in sent] == ["12.50", "12345678901234567.89"]


# --- Bolt ----------------------------------------------------------------------------------------


def test_bolt_sends_a_decimal_as_the_string_of_its_exact_digits():
    from provisa.bolt.packstream import pack, unpack

    assert unpack(pack(Decimal("12.50"))) == "12.50"
    assert unpack(pack(Decimal("12345678901234567.89"))) == "12345678901234567.89"
    assert unpack(pack(0.5)) == 0.5  # an unsized numeric arrives as a float and stays one


def test_a_having_on_a_sum_of_a_sized_numeric_takes_its_exact_digits():
    """REQ-1961 (amended 2026-12-11): the sum's filter is the one a max's is; an average's is a
    Float's."""
    schema, _ = _model()
    having = schema.type_map[f"{_row_type(schema).name}HavingExp"].fields

    def _filter(function: str, column: str) -> str:
        return _unwrap(_unwrap(having[function].type).fields[column].type).name

    assert _filter("sum", "amount") == _filter("max", "amount") == "DecimalFilter"
    assert _filter("sum", "ratio") == _filter("sum", "id") == "FloatFilter"
    assert _filter("avg", "amount") == "FloatFilter"

    root = _root_field(schema, "ledgergroupby")
    by = _unwrap(_unwrap(schema.query_type.fields[root].args["by"].type).of_type)
    key = next(name for name in by.values if name.lower() == "id")
    sql, params = _compiled(
        f'{{ {root}(by: [{key}], having: {{sum: {{amount: {{gt: "9007199254740993.01"}}}}}}) '
        "{ groupKey aggregate { sum { amount } } } }"
    )
    assert 'HAVING SUM("amount") > $1' in sql
    assert params == [Decimal("9007199254740993.01")]


def test_a_having_on_the_sum_or_max_of_a_sized_numeric_binds_a_decimal():
    from provisa.compiler.aggregates import _compile_having
    from provisa.compiler.params import ParamCollector
    from provisa.compiler.sql_types import CompilationContext

    collector = ParamCollector()
    having = _compile_having(
        {"max": {"amount": {"gt": "9.75"}}, "sum": {"amount": {"gt": "20.5"}}},
        collector,
        1,
        CompilationContext(),
        {"amount": "numeric(18,2)"},
    )
    assert having is not None
    assert having.sql(dialect="postgres") == 'MAX("amount") > $1 AND SUM("amount") > $2'
    assert collector.params == [Decimal("9.75"), Decimal("20.5")]


def test_a_sized_numeric_parameter_stays_a_double_as_its_graphql_argument_is_a_float():
    """A parameter is an argument, typed as its GraphQL argument (a Float); the exact digits are
    a sized numeric COLUMN's."""
    from tests.grpc_model import compiled_read, grpc_model

    model = grpc_model([("id", "integer")], parameters=[("floor", "numeric(10,2)")])
    sql, _ = compiled_read(model, "Orders", 0, None, None, {"floor": 10.5})  # type: ignore[misc]
    assert '"_nf_floor" = 10.5' in sql


def test_a_bolt_row_keeps_a_decimal_for_its_exact_digits_and_cypher_http_writes_them():
    """Bolt's rows pass ``keep_values``: the decimal reaches packstream, which sends its digits.
    Cypher over HTTP (and every JSON surface) writes the same digits as a string (amended
    2026-11-24)."""
    from provisa.bolt.packstream import pack, unpack
    from provisa.gql.assembler import to_serializable

    row = {"amount": Decimal("12.50"), "ratio": 0.5}
    kept = to_serializable(row, keep_values=True)
    assert kept == {"amount": Decimal("12.50"), "ratio": 0.5}
    assert unpack(pack(kept["amount"])) == "12.50"
    assert to_serializable(row) == {"amount": "12.50", "ratio": 0.5}


@pytest.mark.usefixtures("exact_decimals")
def test_cypher_over_http_writes_a_sized_numeric_as_its_exact_digits():
    """The rows the Cypher HTTP routes (cypher_router, neo4j_compat_router, Flight's Cypher
    stream, NL) take from to_serializable, encoded by the app's JSON response: a scalar decimal
    and one a node property holds are each the string of its exact digits, never an exponent."""
    from provisa.api.json_response import dumps
    from provisa.gql.assembler import to_serializable
    from provisa.gql.assembler import Node

    node = Node(
        id="Orders:1", label="Orders", table_label="orders", properties={"amount": Decimal("12.50")}
    )
    row = {
        "a": Decimal("12.50"),
        "big": Decimal("12345678901234567.89"),
        "e": Decimal("1E+3"),
        "o": node,
        "xs": [Decimal("0.10")],
    }
    out = to_serializable(row)
    assert out["a"] == "12.50"
    assert out["big"] == "12345678901234567.89"
    assert out["e"] == "1000"
    assert out["xs"] == ["0.10"]
    body = orjson.loads(dumps([out]))
    assert body[0]["o"]["properties"] == {"amount": "12.50"}


@pytest.mark.usefixtures("exact_decimals")
def test_the_neo4j_query_api_writes_a_node_property_decimal_as_its_exact_digits():
    from provisa.api.json_response import AppJSONResponse
    from provisa.api.rest import neo4j_compat_router

    assert neo4j_compat_router.AppJSONResponse is AppJSONResponse
    value = neo4j_compat_router._to_query_v2_value(
        {"id": 1, "label": "Orders", "properties": {"amount": Decimal("12.50")}}
    )
    assert orjson.loads(AppJSONResponse(value).body)["properties"] == {"amount": "12.50"}


@pytest.mark.usefixtures("exact_decimals")
def test_an_nl_job_stores_a_sized_numeric_as_its_exact_digits():
    from provisa.api.json_response import dumps

    assert orjson.loads(dumps({"a": Decimal("12.50")})) == {"a": "12.50"}


def test_a_cypher_float_literal_is_a_double_so_a_json_surface_writes_a_float():
    """An engine types a bare 1.5 an exact DECIMAL, which a JSON surface writes as its digits; a
    Cypher float is an IEEE double, so it is read as one. Compared, it stays as written."""
    import duckdb

    from provisa.cypher.parser import parse_cypher
    from provisa.gql.assembler import to_serializable
    from provisa.gql.label_map import CypherLabelMap
    from provisa.gql.translator import cypher_to_sql

    empty = CypherLabelMap(nodes={}, relationships={})
    ast, _, _ = cypher_to_sql(parse_cypher("RETURN 1.5 AS a, 1.5 * 2 AS b, 7 AS c"), empty, {})
    sql = ast.sql(dialect="duckdb")
    assert "CAST(1.5 AS DOUBLE)" in sql
    row = duckdb.sql(sql).fetchall()[0]
    assert [to_serializable(v) for v in row] == [1.5, 3.0, 7]
    compared, _, _ = cypher_to_sql(
        parse_cypher("UNWIND [1, 2] AS x RETURN x > 1.5 AS a"), empty, {}
    )
    assert "> 1.5" in compared.sql(dialect="duckdb")
    assert "CAST(1.5" not in compared.sql(dialect="duckdb")
