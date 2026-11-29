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
    assert (b"www-authenticate", b'Bearer realm="provisa"') in sent[0]["headers"]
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
