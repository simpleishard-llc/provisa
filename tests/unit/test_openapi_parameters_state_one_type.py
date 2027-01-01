# Copyright (c) 2026 Kenneth Stott
# Canary: 47809d08-d9a2-474f-967e-df276c932a4c
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1929, REQ-2168: no query parameter of the REST OpenAPI document lists null.

Leaving an optional argument out is what null means there, so a parameter states its one type and
``required`` alone says whether it may be left out. Swagger UI compares a required parameter's type
with one name: a list of types matched none, and it called a value typed in "Required field is not
provided". A JSON request body is not a query string: there a null is a value, and stays one.

The document is that of every command Provisa ships, one more command holding each type a command's
argument takes, and a table with parameters."""

# Requirements: REQ-1929, REQ-2168

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import jsonschema
import pytest
from graphql import GraphQLArgument, GraphQLInt, GraphQLList, GraphQLNonNull, GraphQLString

from provisa.api.rest.openapi_spec import generate_rest_openapi_spec
from provisa.compiler import naming
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.rls import RLSContext
from provisa.compiler.schema_gen import SchemaInput, build_table_path_map, generate_schema
from provisa.core.builtin_commands import declared
from tests.role_state import RoleState

pytestmark = pytest.mark.unit

_ROLE = "analyst"
_TYPES = (
    "text",
    "smallint",
    "integer",
    "bigint",
    "float",
    "double",
    "numeric",
    "boolean",
    "date",
    "timestamp",
    "json",
)
_DEFAULTS: dict[str, Any] = {"text": "", "integer": 0, "double": 0.5, "boolean": False}


def _every_type(kind: str) -> dict:
    """A command taking a required argument of each type, one with a default of the types that have
    one here, and one whose default is null."""
    return {
        "name": f"every_type_{kind}",
        "domain_id": "shelter",
        "kind": kind,
        "visible_to": [_ROLE],
        "arguments": [
            *({"name": f"r_{t}", "type": t} for t in _TYPES),
            *({"name": f"d_{t}", "type": t, "default": v} for t, v in _DEFAULTS.items()),
            {"name": "d_null", "type": "text", "default": None},
        ],
        "returns": "",
    }


@pytest.fixture(scope="module")
def document() -> dict[str, Any]:
    naming.configure(gql="apollo_graphql", sql="snake")
    functions = [
        *({**f, "visible_to": [_ROLE]} for f in declared()),
        _every_type("query"),
        _every_type("mutation"),
    ]
    domains = sorted({f["domain_id"] for f in functions})
    role = {
        "id": _ROLE,
        "capabilities": ["usage", "catalog_read", "command_execution"],
        "domain_access": domains,
    }
    columns = [
        {"column_name": "id", "visible_to": [_ROLE]},
        {"column_name": "name", "visible_to": [_ROLE]},
        {
            "column_name": "_nf_keeper_id",
            "native_filter_type": "query_param",
            "native_filter_required": False,
            "visible_to": [_ROLE],
        },
    ]
    si = SchemaInput(
        tables=[
            {
                "id": 1,
                "source_id": "pg1",
                "domain_id": "shelter",
                "schema_name": "public",
                "table_name": "keepers",
                "columns": columns,
                "write_ops": [],
                "write_returns_rows": False,
                "write_refused_forms": [],
            }
        ],
        relationships=[],
        column_types={
            1: [
                ColumnMetadata(column_name="id", data_type="integer", is_nullable=False),
                ColumnMetadata(column_name="name", data_type="varchar", is_nullable=True),
                ColumnMetadata(column_name="_nf_keeper_id", data_type="integer", is_nullable=True),
            ]
        },
        naming_rules=[],
        role=role,
        domains=[{"id": d, "description": d} for d in domains],
        functions=functions,
        webhooks=[],
    )
    state = RoleState(
        schemas={_ROLE: generate_schema(si)},
        contexts={_ROLE: build_context(si)},
        rls_contexts={_ROLE: RLSContext(rules={})},
        table_path_maps={_ROLE: build_table_path_map(si)},
        roles={_ROLE: role},
        tracked_functions={f["name"]: f for f in functions},
        tracked_webhooks={},
        schema_build_cache={"domains": [{"id": d, "description": d} for d in domains]},
    )
    return generate_rest_openapi_spec(state, _ROLE)


def _parameters(document: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    """Every parameter of the document, named by its path."""
    for path, item in document["paths"].items():
        for operation in item.values():
            for parameter in operation.get("parameters", []):
                yield f"{path} {parameter['name']}", parameter


def _schema(parameter: dict[str, Any]) -> dict[str, Any]:
    if "schema" in parameter:
        return parameter["schema"]
    ((_, media),) = parameter["content"].items()
    return media["schema"]


def _lists_null(schema: Any, document: dict[str, Any]) -> bool:
    """Whether ``schema``, or any schema it holds or refers to, names null: as a type, as a value
    of its enum or as its default. (A schema naming no type takes any JSON, and lists nothing.)"""
    if isinstance(schema, list):
        return any(_lists_null(s, document) for s in schema)
    if not isinstance(schema, dict):
        return schema is None or schema == "null"
    if "$ref" in schema:
        name = schema["$ref"].removeprefix("#/components/schemas/")
        return _lists_null(document["components"]["schemas"][name], document)
    return any(_lists_null(value, document) for key, value in schema.items() if key != "nullable")


def _of(document: dict[str, Any], path: str) -> dict[str, dict[str, Any]]:
    return {p["name"]: p for p in document["paths"][path]["get"]["parameters"]}


def test_no_query_parameter_lists_null(document):
    parameters = dict(_parameters(document))
    assert [n for n, p in parameters.items() if _lists_null(_schema(p), document)] == []
    # The document holds what is claimed of it: the shipped commands, and the table's parameters.
    assert "/meta/commands/provisa.query_metric metric" in parameters
    assert "/shelter/keepers params" in parameters


def test_the_metric_command_s_arguments_state_their_type(document):
    params = _of(document, "/meta/commands/provisa.query_metric")
    arguments = ("metric", "dimensions", "filters")
    said = {n: (params[n]["required"], params[n]["schema"]) for n in arguments}
    assert said["metric"] == (True, {"type": "string"})
    assert said["dimensions"] == (False, {"type": "string", "default": ""})
    # Its default is null: left out is what that says.
    assert said["filters"] == (False, {"type": "string"})


def test_each_type_an_argument_takes_is_one_type_or_any_json(document):
    params = _of(document, "/shelter/commands/every_type_query")
    for name in _TYPES:
        parameter = params[f"r_{name}"]
        assert parameter["required"] is True
        if name == "json":  # any JSON value, so no type is stated (REQ-1924)
            assert parameter["schema"] == {}
        else:
            assert isinstance(parameter["schema"]["type"], str)


def test_a_stated_default_stays_stated_and_is_of_its_type(document):
    params = _of(document, "/shelter/commands/every_type_query")
    for name, default in _DEFAULTS.items():
        parameter = params[f"d_{name}"]
        assert parameter["required"] is False
        assert parameter["schema"]["default"] == default
        jsonschema.validate(default, parameter["schema"])


def test_a_list_argument_is_a_list_of_its_one_type():
    from provisa.api.rest.openapi_spec import _query_argument_schema

    of_int = GraphQLArgument(GraphQLList(GraphQLInt))
    assert _query_argument_schema(of_int) == {"type": "array", "items": {"type": "integer"}}
    nested = GraphQLArgument(GraphQLNonNull(GraphQLList(GraphQLList(GraphQLString))))
    assert _query_argument_schema(nested) == {
        "type": "array",
        "items": {"type": "array", "items": {"type": "string"}},
    }


def test_a_table_s_parameters_state_one_type_and_which_are_required(document):
    schema = _schema(_of(document, "/shelter/keepers")["params"])
    assert [p["type"] for p in schema["properties"].values()] == ["integer"]
    assert schema["required"] == []


def test_a_json_parameter_left_alone_narrows_nothing(document):
    """Swagger UI fills a JSON list or object that states no default with a made-up example, and
    sends it with a call typed in by hand: a filter and an order on columns that are not there."""
    left_out = {"array": [], "object": {}}
    said = {
        name: (_schema(p).get("default"), left_out[_schema(p)["type"]])
        for name, p in _parameters(document)
        if "content" in p and not p.get("required")
    }
    assert "/meta/commands/provisa.query_metric filter" in said
    assert "/shelter/keepers params" in said
    assert {n: stated for n, (stated, empty) in said.items() if stated != empty} == {}


def test_a_request_body_still_takes_null(document):
    operation = document["paths"]["/shelter/commands/every_type_mutation"]["post"]
    properties = operation["requestBody"]["content"]["application/json"]["schema"]["properties"]
    assert properties["r_integer"] == {"type": ["integer", "null"]}
    assert properties["d_null"] == {"type": ["string", "null"], "default": None}
