# Copyright (c) 2026 Kenneth Stott
# Canary: 108b7d3b-3900-40ac-bffc-3d1e8c22425b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REST conformance: nullable and JSON columns are declared as served; every 401 challenges;
HEAD is answered as GET (RFC 9110 §9.3.2, §15.5.2)."""

import asyncio
from types import SimpleNamespace

import pytest
from graphql import GraphQLInt, GraphQLList, GraphQLNonNull, GraphQLString
from jsonschema import Draft202012Validator

from provisa.api.rest.generator import create_rest_router
from provisa.api.rest.openapi_spec import _gql_to_openapi_schema
from provisa.auth.middleware import AuthMiddleware
from provisa.compiler.type_map import JSONScalar


def _valid(schema, value) -> bool:
    return Draft202012Validator(schema).is_valid(value)


def test_a_nullable_column_is_declared_nullable():
    schema = _gql_to_openapi_schema(GraphQLString)
    assert _valid(schema, None) and _valid(schema, "x") and not _valid(schema, 1)
    assert _valid(_gql_to_openapi_schema(GraphQLInt), None)
    assert _valid(_gql_to_openapi_schema(GraphQLList(GraphQLNonNull(GraphQLString))), None)


def test_a_non_null_column_stays_non_null():
    schema = _gql_to_openapi_schema(GraphQLNonNull(GraphQLString))
    assert schema == {"type": "string"}
    assert not _valid(schema, None)


def test_a_json_column_is_declared_any_json_value():
    schema = _gql_to_openapi_schema(JSONScalar)
    for value in (["glossary_read"], {"a": 1}, "s", 3, None):
        assert _valid(schema, value)


def test_every_401_carries_a_challenge():
    mw = AuthMiddleware(app=None)
    sent: list[dict] = []

    async def send(message):
        sent.append(message)

    async def run():
        challenged = mw._challenging(send)
        await challenged({"type": "http.response.start", "status": 401, "headers": []})
        await challenged({"type": "http.response.start", "status": 200, "headers": []})
        await challenged(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [(b"WWW-Authenticate", b'Basic realm="x"')],
            }
        )

    asyncio.run(run())
    assert (b"www-authenticate", b'Bearer realm="Provisa"') in sent[0]["headers"]
    assert sent[1]["headers"] == []
    assert sent[2]["headers"] == [(b"WWW-Authenticate", b'Basic realm="x"')]


def test_the_rest_reads_answer_head():
    router = create_rest_router(SimpleNamespace())
    reads = {r.path: r.methods for r in router.routes if "GET" in getattr(r, "methods", set())}
    assert reads
    assert all("HEAD" in methods for methods in reads.values())


# --- A list, object or integer column is declared with its own type -------------------------------


def _reflected_type(sa_type) -> str:
    """The data type the control plane registers a PostgreSQL column of ``sa_type`` as."""
    from provisa.core.database import Connection

    conn = SimpleNamespace(capabilities=SimpleNamespace(dialect="postgresql"), _sc=None)
    (record,) = Connection._column_records(conn, [{"name": "c", "type": sa_type}], set(), "t", None)
    return record["data_type"]


def test_a_json_column_is_registered_as_json():
    from sqlalchemy.dialects.postgresql import JSON, JSONB

    assert _reflected_type(JSON()) == "json"
    assert _reflected_type(JSONB()) == "jsonb"


def test_an_array_column_is_registered_as_an_array():
    from sqlalchemy.dialects.postgresql import ARRAY
    from sqlalchemy.types import TEXT

    from provisa.compiler.type_map import column_type_to_graphql

    registered = _reflected_type(ARRAY(TEXT()))
    assert registered == "array"
    assert _valid(_gql_to_openapi_schema(column_type_to_graphql(registered)), ["a", "b"])


def test_list_object_and_integer_values_are_valid_against_their_declared_schemas():
    """masks [], parameters {}, capabilities [..], warnings [] (json columns) and refCount 1 (a
    bigint count) as the REST conformance read served them."""
    from provisa.compiler.type_map import column_type_to_graphql

    for data_type, value in (
        ("json", []),
        ("jsonb", {}),
        ("json", ["glossary_read", "data_product_read"]),
        ("array", ["a"]),
        ("bigint", 1),
        ("int8", 1),
        ("integer", 1),
    ):
        schema = _gql_to_openapi_schema(column_type_to_graphql(data_type))
        assert _valid(schema, value), (data_type, schema, value)
        assert _valid(schema, None), (data_type, schema)


def test_a_bigint_column_is_declared_an_integer():
    from provisa.compiler.type_map import BigInt

    assert _gql_to_openapi_schema(GraphQLNonNull(BigInt)) == {"type": "integer", "format": "int64"}
    assert not _valid(_gql_to_openapi_schema(BigInt), "1")


# --- REQ-2171 (amended 2026-11-29): money is written as its number; a sized numeric keeps its
# exact digits (REQ-1961) ----------------------------------------------------------------------


def _types_fixture():
    """A registered table with a money column (numeric(21,4), subtype money: GraphQL Float) and a
    numeric(38,10) column (GraphQL String), compiled, with its generated GraphQL schema."""
    from graphql import parse

    from provisa.compiler import naming as _naming
    from provisa.compiler.context import build_context
    from provisa.compiler.introspect import ColumnMetadata
    from provisa.compiler.schema_gen import SchemaInput, generate_schema
    from provisa.compiler.sql_gen import compile_query

    _naming.configure(gql="snake")
    si = SchemaInput(
        tables=[
            {
                "id": 1,
                "source_id": "conf-pg",
                "domain_id": "conformance",
                "schema_name": "public",
                "table_name": "types_fixture",
                "columns": [
                    {"column_name": c, "visible_to": ["admin"]}
                    for c in ("id", "c_money", "c_numeric")
                ],
                "write_ops": [],
                "write_returns_rows": True,
                "write_refused_forms": [],
            }
        ],
        relationships=[],
        column_types={
            1: [
                ColumnMetadata(column_name="id", data_type="integer", is_nullable=False),
                ColumnMetadata(
                    column_name="c_money",
                    data_type="numeric(21,4)",
                    is_nullable=True,
                    subtype="money",
                ),
                ColumnMetadata(
                    column_name="c_numeric", data_type="numeric(38,10)", is_nullable=True
                ),
            ]
        },
        naming_rules=[],
        role={"id": "admin", "capabilities": [], "domain_access": ["*"]},
        domains=[{"id": "conformance", "description": "Conformance"}],
        source_types={"conf-pg": "postgresql"},
        exact_decimals=True,  # REQ-2171: a sized numeric is declared and written as its string
    )
    schema = generate_schema(si)
    (compiled,) = compile_query(
        parse("{ types_fixture { id c_money c_numeric } }"), build_context(si), None
    )
    row_type = schema.query_type.fields["types_fixture"].type  # type: ignore[union-attr]
    while hasattr(row_type, "of_type"):
        row_type = row_type.of_type
    declared = {name: f.type for name, f in row_type.fields.items()}  # type: ignore[union-attr]
    return compiled, declared


def _types_batch():
    import pyarrow as pa
    from decimal import Decimal

    return [
        pa.record_batch(
            [
                pa.array([1, 2], pa.int32()),
                pa.array(
                    [Decimal("12.3400"), Decimal("-92233720368547758.0800")], pa.decimal128(21, 4)
                ),
                pa.array(
                    [Decimal("1234567890123456789012345678.0123456789"), None],
                    pa.decimal128(38, 10),
                ),
            ],
            names=["id", "c_money", "c_numeric"],
        )
    ]


def test_the_compiler_marks_a_money_column_a_number_and_a_sized_numeric_not():
    compiled, _ = _types_fixture()
    marks = {c.field_name: c.number for c in compiled.columns}
    assert marks == {"id": False, "c_money": True, "c_numeric": False}


def _assert_money_number_numeric_exact(rows: list[dict], declared: dict) -> None:
    from decimal import Decimal

    assert rows[0]["c_money"] == Decimal("12.3400")
    assert not isinstance(rows[0]["c_money"], str)
    assert rows[1]["c_money"] == Decimal("-92233720368547758.0800")
    assert rows[0]["c_numeric"] == "1234567890123456789012345678.0123456789"
    for row in rows:
        for name, value in row.items():
            schema = _gql_to_openapi_schema(declared[name])
            assert _valid(schema, float(value) if isinstance(value, Decimal) else value), (
                name,
                value,
                schema,
            )


def test_rest_writes_money_as_a_number_and_a_sized_numeric_as_its_digits():
    import json
    from decimal import Decimal

    from provisa.executor.json_encoders import rest

    compiled, declared = _types_fixture()
    body, _ = rest(_types_batch(), compiled.columns)
    rows = json.loads(body, parse_float=Decimal)["data"]
    _assert_money_number_numeric_exact(rows, declared)


def test_graphql_writes_money_as_a_number_and_a_sized_numeric_as_its_digits():
    import json
    from decimal import Decimal

    from provisa.executor.json_encoders import graphql_field

    compiled, declared = _types_fixture()
    rows = json.loads(graphql_field(_types_batch(), compiled.columns).body, parse_float=Decimal)
    _assert_money_number_numeric_exact(rows, declared)


def test_a_money_decimal_from_a_row_reader_is_a_number():
    from decimal import Decimal

    from provisa.executor.serialize import JsonNumber, column_value

    compiled, _ = _types_fixture()
    money = next(c for c in compiled.columns if c.field_name == "c_money")
    written = column_value(Decimal("12.34"), money)
    assert isinstance(written, JsonNumber) and written.text == "12.34"


def test_a_two_scheme_provider_challenges_with_each_registered_spelling():
    """The challenge names each offered scheme as the IANA registry spells it, not as a
    validator key happens to be cased."""
    provider = SimpleNamespace(token_validators={"basic": None, "bearer": None})
    assert AuthMiddleware(app=None, provider=provider)._challenge_schemes() == ["Basic", "Bearer"]


def test_an_unregistered_scheme_is_refused_by_name():
    provider = SimpleNamespace(token_validators={"digest": None})
    with pytest.raises(KeyError, match="digest"):
        AuthMiddleware(app=None, provider=provider)._challenge_schemes()
