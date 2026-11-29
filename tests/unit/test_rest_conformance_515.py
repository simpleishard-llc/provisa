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
