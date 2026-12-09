# Copyright (c) 2026 Kenneth Stott
# Canary: 5e2a7c94-1b3d-4f86-a0c9-8d4e6b2f1a37
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every parameterized read is listed as a command, in one of two forms (REQ-1986, ONE FIELD and
BASE OBJECTS).

A read whose return type no plain list serves has a parameterized table, its only GraphQL form:
the table's field takes the operation's arguments and the standard clauses, and is the command's
field, listed under the table's name on the Commands page, as an MCP tool and as a REST endpoint.
No command field of its own sits beside it. A read returning a base type a plain list serves has
no table: one Query field under the operation's name, taking only its arguments. Register Table
of an operation's table that requires a parameter registers that read under the table's name,
and asks for no command name.
"""

# Requirements: REQ-1986
# ruff: noqa: F811 -- the fixture plane, imported here, is redefined by each test that takes it

from __future__ import annotations

import types
from unittest.mock import AsyncMock

import pytest
from graphql import parse
from sqlalchemy import insert, select

from provisa.api.admin import actions_router
from provisa.api.command_fields import command_fields
from provisa.api.errors import ApiError
from provisa.compiler import naming
from provisa.compiler.schema_gen import generate_schema
from provisa.compiler.schema_types import SchemaInput
from provisa.core.schema_org import registered_tables, tracked_functions
from tests.unit.test_command_graphql_source_operation import (  # noqa: F401  (fixtures)
    _form,
    _request,
    _served,
    _stored,
    plane,
)
from tests.unit.test_group_by import _col

_ROLE = {"id": "admin", "capabilities": ["command_execution"], "domain_access": ["*"]}


@pytest.fixture(autouse=True)
def _convention():
    naming.configure(gql="apollo_graphql", sql="snake")
    yield
    naming.configure(gql="apollo_graphql", sql="snake")


def _read(name: str, returns: str, exposed: bool, arguments: list[str]) -> dict:
    """A source operation's read as the loader holds it."""
    return {
        "name": name,
        "source_id": "gql",
        "schema_name": "graphql",
        "function_name": name,
        "returns": returns,
        "arguments": [{"name": a, "type": "integer"} for a in arguments],
        "domain_id": "shelter",
        "kind": "query",
        "impl_kind": "source_operation",
        "exposed_as_table": exposed,
        "visible_to": ["admin"],
    }


def _table(table_id: int, name: str, parameter: str | None = None) -> dict:
    columns = [{"column_name": c, "visible_to": ["admin"]} for c in ("id", "name")]
    if parameter is not None:
        columns.append(
            {
                "column_name": f"_nf_{parameter}",
                "visible_to": [],
                "native_filter_type": "query_param",
                "native_filter_required": True,
            }
        )
    return {
        "id": table_id,
        "source_id": "gql",
        "domain_id": "shelter",
        "schema_name": "graphql",
        "table_name": name,
        "columns": columns,
        "write_ops": [],
        "write_returns_rows": False,
        "write_refused_forms": [],
    }


def _schema(functions: list[dict]):
    si = SchemaInput(
        tables=[_table(1, "keeper", parameter="keeper_id"), _table(2, "animal_breeds")],
        relationships=[],
        column_types={
            1: [
                _col("id", "integer"),
                _col("name"),
                _col("_nf_keeper_id", "integer", nullable=True),
            ],
            2: [_col("id", "integer"), _col("name")],
        },
        naming_rules=[],
        role=_ROLE,
        domains=[{"id": "shelter", "description": "Shelter"}],
        domain_prefix=False,
        functions=functions,
        webhooks=[],
    )
    return generate_schema(si)


_KEEPER = _read("keeper", "graphql.keeper", True, ["keeper_id"])
_BREED = _read("animal_breed", "graphql.animal_breeds", False, ["name"])


# --- ONE FIELD: the parameterized table's field is the command's field ---------------------------


def test_a_parameterized_read_is_one_field_its_tables():
    schema = _schema([_KEEPER])
    assert schema.query_type is not None
    field = schema.query_type.fields["keeper"]
    assert field.extensions["provisa_command"] == "keeper"
    # It is the table's field: its arguments and the standard clauses.
    assert {"keeper_id", "where", "order_by", "limit"} <= set(field.args)


def test_a_parameterized_read_is_listed_under_the_tables_name_taking_its_arguments():
    (listed,) = [cf for cf in command_fields(_schema([_KEEPER])) if cf.command == "keeper"]
    assert listed.field_name == "keeper"
    assert (listed.name_in("rest"), listed.name_in("mcp")) == ("keeper", "keeper")
    assert set(listed.arguments) == {"keeper_id"}
    assert listed.is_read and listed.is_table_form


def test_a_parameterized_read_on_graphql_is_read_as_its_table():
    from provisa.api.data.mutations import _split_action_fields

    state = types.SimpleNamespace(tracked_functions={"keeper": _KEEPER}, tracked_webhooks={})
    commands, regular = _split_action_fields(parse("{ keeper(keeper_id: 1) { id } }"), state)
    assert (commands, regular) == ([], ["keeper"])


# --- BASE OBJECTS: a read returning a base type is a command in its own right --------------------


def test_a_base_object_read_is_one_field_under_its_name_taking_only_its_arguments():
    schema = _schema([_BREED])
    assert schema.query_type is not None
    field = schema.query_type.fields["animalBreed"]
    assert set(field.args) == {"name"}
    assert str(field.type) == "[AnimalBreeds!]"
    # The plain list keeps its own field.
    assert "animalBreeds" in schema.query_type.fields


def test_a_base_object_reads_rest_endpoint_offers_only_its_arguments():
    from provisa.api.rest.openapi_spec import _command_read_parameters

    (listed,) = [cf for cf in command_fields(_schema([_BREED])) if cf.command == "animal_breed"]
    assert [p["name"] for p in _command_read_parameters(listed)] == ["name"]


# --- MCP: each form listed as a tool under its name ----------------------------------------------


def test_both_forms_are_mcp_tools_under_their_names():
    from provisa.api.mcp.command_tools import tools_for

    state = types.SimpleNamespace(
        tracked_functions={"keeper": _KEEPER, "animal_breed": _BREED},
        tracked_webhooks={},
        roles={"admin": _ROLE},
    )
    tools = {t.name: t for t in tools_for(state, "admin")}
    assert set(tools) == {"keeper", "animal_breed"}
    assert set(tools["keeper"].inputSchema["properties"]) == {"keeper_id"}


# --- Register Table and the Commands page --------------------------------------------------------


def _table_input(name: str):
    from provisa.api.admin.types import ColumnInput, TableInput

    return TableInput(
        source_id="gql",
        domain_id="shelter",
        schema_name="graphql",
        table_name=name,
        alias="Keepers",
        description="One keeper",
        columns=[
            ColumnInput(name="id", visible_to=["steward"], description="The keeper's id"),
            ColumnInput(name="name", visible_to=["steward"]),
        ],
    )


@pytest.mark.asyncio
async def test_register_table_registers_the_read_under_the_tables_name(plane):
    from provisa.api.admin.schema_mutation import Mutation

    info = types.SimpleNamespace(context={"request": _request()})
    result = await Mutation().register_table(info, _table_input("keeper"))  # pyright: ignore[reportCallIssue]
    assert result.success, result.message
    stored = await _stored(plane, "keeper")
    assert stored is not None
    assert (stored["exposed_as_table"], stored["returns"]) == (True, "graphql.keeper")
    async with plane.acquire() as conn:
        derived = (
            await conn.execute_core(
                select(registered_tables.c.table_name, registered_tables.c.alias).where(
                    registered_tables.c.source_id == "gql"
                )
            )
        ).fetchall()
    # The table is the one derived from it, the steward's alias carried in.
    assert [(r.table_name, r.alias) for r in derived] == [("keeper", "Keepers")]


@pytest.mark.asyncio
async def test_the_commands_page_lists_it_under_the_tables_name(plane, monkeypatch):
    from provisa.api.admin.schema_mutation import Mutation

    info = types.SimpleNamespace(context={"request": _request()})
    await Mutation().register_table(info, _table_input("keeper"))  # pyright: ignore[reportCallIssue]
    monkeypatch.setattr(actions_router, "require_capability_request", lambda *a, **k: None)
    listed = await actions_router.list_actions(_request())
    (keeper,) = [f for f in listed["functions"] if f["name"] == "keeper"]
    assert keeper["exposedAsTable"] is True
    assert [a["name"] for a in keeper["arguments"]] == ["id"]


@pytest.mark.asyncio
async def test_a_read_registered_under_another_name_is_refused_naming_its_own(plane):
    with pytest.raises(ApiError) as refused:
        await actions_router.create_function(_request(), _form("one_keeper", "keeper"))
    assert refused.value.code == "functions.read_named_by_operation"
    assert refused.value.params["operation"] == "keeper"
    async with plane.acquire() as conn:
        held = (await conn.execute_core(select(tracked_functions.c.name))).fetchall()
    assert held == []


@pytest.mark.asyncio
async def test_register_table_of_an_openapi_lookup_registers_its_read(monkeypatch, control_plane):
    """The OpenAPI kind: a GET whose path parameter is required, registered from Register Table."""
    import provisa.api.app as appmod
    from provisa.api.admin import schema_mutation_ops
    from provisa.api.admin.schema_mutation import Mutation
    from provisa.api.admin.types import AvailableColumnType, MutationResult, TableInput
    from provisa.core.schema_org import domains, sources
    from tests.unit.test_function_table import _State

    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="api", type="openapi"))
        await conn.execute_core(insert(domains).values(id="pets"))
    state = _State(db)
    state.roles = {"admin": _ROLE}
    state.tracked_functions = {}
    state.tracked_webhooks = {}
    monkeypatch.setattr(appmod, "state", state, raising=False)
    monkeypatch.setattr(
        "provisa.api.admin.schema_helpers._ensure_openapi_spec", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(
        "provisa.api.admin.schema_query.resolve_available_columns_metadata",
        AsyncMock(
            return_value=[
                AvailableColumnType(name="id", data_type="integer", comment=None),
                AvailableColumnType(
                    name="_nf_orderId",
                    data_type="integer",
                    comment=None,
                    native_filter_type="path_param",
                    native_filter_required=True,
                ),
            ]
        ),
    )
    registered = AsyncMock(return_value=MutationResult(success=True, message="registered"))
    monkeypatch.setattr(schema_mutation_ops, "register_table", registered)

    async def _rebuild() -> None:
        return None

    monkeypatch.setattr(appmod, "_rebuild_schemas", _rebuild)
    request = types.SimpleNamespace(state=types.SimpleNamespace(identity=None, role="admin"))
    info = types.SimpleNamespace(context={"request": request})
    table = TableInput(
        source_id="api",
        domain_id="pets",
        schema_name="openapi",
        table_name="getOrderById",
        columns=[],
    )
    result = await Mutation().register_table(info, table)  # pyright: ignore[reportCallIssue]
    assert result.success, result.message
    assert registered.await_count == 1
    async with db.acquire() as conn:
        row = (
            await conn.execute_core(
                select(tracked_functions).where(tracked_functions.c.name == "getOrderById")
            )
        ).fetchone()
    assert row is not None
    assert (row.function_name, row.exposed_as_table, row.returns) == (
        "getOrderById",
        True,
        "openapi.getOrderById",
    )
