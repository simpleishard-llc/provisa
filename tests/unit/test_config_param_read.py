# Copyright (c) 2026 Kenneth Stott
# Canary: 7e3b1c95-4a28-4d6f-b0e1-92c5d8a4f613
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A config's parameterized tables and reads of OpenAPI and remote GraphQL sources (REQ-1986,
amended 2026-12-08).

A config that declares a parameterized table of an OpenAPI or remote GraphQL source with no read
behind it has that read derived at load, named as the table, so the table is listed as a command
like one made in Register Table. A config read declared under a name other than its operation's
is refused at load, naming both.
"""

# Requirements: REQ-1986

from __future__ import annotations

import pytest

from provisa.core.models import ProvisaConfig

_VIS = ["admin"]

_SPEC = {
    "openapi": "3.0.0",
    "info": {"title": "pets", "version": "1"},
    "paths": {
        "/pets": {
            "get": {
                "operationId": "listPets",
                "responses": {
                    "200": {
                        "description": "ok",
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "array",
                                    "items": {"$ref": "#/components/schemas/Pet"},
                                }
                            }
                        },
                    }
                },
            }
        },
        "/pets/{petId}": {
            "get": {
                "operationId": "getPetById",
                "parameters": [
                    {
                        "name": "petId",
                        "in": "path",
                        "required": True,
                        "schema": {"type": "integer"},
                    }
                ],
                "responses": {
                    "200": {
                        "description": "ok",
                        "content": {
                            "application/json": {"schema": {"$ref": "#/components/schemas/Pet"}}
                        },
                    }
                },
            }
        },
    },
    "components": {
        "schemas": {
            "Pet": {
                "type": "object",
                "properties": {"id": {"type": "integer"}, "name": {"type": "string"}},
            }
        }
    },
}


def _columns() -> list[dict]:
    return [
        {"name": "id", "data_type": "integer", "visible_to": _VIS},
        {"name": "name", "data_type": "varchar", "visible_to": _VIS},
    ]


def _parameter(name: str, data_type: str, kind: str) -> dict:
    return {
        "name": f"_nf_{name}",
        "data_type": data_type,
        "native_filter_type": kind,
        "native_filter_required": True,
        "visible_to": _VIS,
    }


def _config(functions: list[dict] | None = None) -> ProvisaConfig:
    return ProvisaConfig.model_validate(
        {
            "sources": [
                {"id": "api", "type": "openapi", "path": "spec.json", "base_url": "http://x"},
                {"id": "gql", "type": "graphql_remote", "path": "http://g/graphql"},
            ],
            "domains": [{"id": "pets"}],
            "roles": [],
            "tables": [
                {
                    "source_id": "api",
                    "domain_id": "pets",
                    "schema": "default",
                    "table": "list_pets",
                    "columns": _columns(),
                },
                {
                    "source_id": "api",
                    "domain_id": "pets",
                    "schema": "default",
                    "table": "get_pet_by_id",
                    "description": "A pet by its id",
                    "columns": [*_columns(), _parameter("petId", "integer", "path_param")],
                },
                {
                    "source_id": "gql",
                    "domain_id": "pets",
                    "schema": "graphql",
                    "table": "animal_breed",
                    "columns": [*_columns(), _parameter("name", "varchar", "graphql_arg")],
                },
            ],
            "functions": functions or [],
        }
    )


def _read(name: str, function_name: str, returns: str, source_id: str = "api") -> dict:
    return {
        "name": name,
        "source_id": source_id,
        "schema_name": "openapi" if source_id == "api" else "graphql",
        "function_name": function_name,
        "impl_kind": "source_operation",
        "kind": "query",
        "returns": returns,
        "arguments": [{"name": "petId", "type": "integer"}],
        "domain_id": "pets",
        "exposed_as_table": True,
    }


# --- 1. a parameterized table with no read declared has its read derived ----------------------


def test_a_parameterized_table_with_no_read_has_its_read_derived_named_as_the_table():
    from provisa.core.config_loader import derived_reads

    config = _config()
    derived = {f.name: f for f in derived_reads(config, {"api": _SPEC})}
    # The plain list requires no parameter: it is no read.
    assert sorted(derived) == ["animal_breed", "get_pet_by_id"]
    pet = derived["get_pet_by_id"]
    assert (pet.source_id, pet.schema_name, pet.function_name) == ("api", "openapi", "getPetById")
    assert (pet.impl_kind, pet.kind, pet.exposed_as_table) == ("source_operation", "query", True)
    assert pet.returns == "default.get_pet_by_id"
    assert [(a.name, a.type) for a in pet.arguments] == [("petId", "integer")]
    assert (pet.domain_id, pet.description) == ("pets", "A pet by its id")
    breed = derived["animal_breed"]
    assert (breed.source_id, breed.schema_name, breed.function_name) == (
        "gql",
        "graphql",
        "animal_breed",
    )
    assert breed.returns == "graphql.animal_breed"
    assert [(a.name, a.type) for a in breed.arguments] == [("name", "varchar")]


def test_a_parameterized_table_whose_read_is_declared_derives_none():
    from provisa.core.config_loader import derived_reads

    config = _config([_read("get_pet_by_id", "getPetById", "default.get_pet_by_id")])
    assert [f.name for f in derived_reads(config, {"api": _SPEC})] == ["animal_breed"]


def test_a_parameterized_openapi_table_no_operation_of_the_spec_reads_is_refused():
    from provisa.core.config_loader import derived_reads

    spec = {**_SPEC, "paths": {"/pets": _SPEC["paths"]["/pets"]}}
    with pytest.raises(ValueError, match=r"get_pet_by_id.*no operation"):
        derived_reads(_config(), {"api": spec})


# --- 2. a config read is named as its operation -------------------------------------------------


def test_a_config_read_named_other_than_its_operation_is_refused_naming_both():
    from provisa.core.config_loader import _validate_read_names

    config = _config([_read("get_pet", "getPetById", "default.get_pet_by_id")])
    with pytest.raises(ValueError, match=r"'get_pet'.*'getPetById'"):
        _validate_read_names(config)


@pytest.mark.parametrize("name", ["get_pet_by_id", "getPetById"])
def test_a_config_read_named_as_its_operation_is_kept(name):
    from provisa.core.config_loader import _validate_read_names

    _validate_read_names(_config([_read(name, "getPetById", "default.get_pet_by_id")]))


def test_a_config_write_keeps_the_name_the_config_gives_it():
    from provisa.core.config_loader import _validate_read_names

    write = {
        **_read("add_a_pet", "addPet", ""),
        "kind": "mutation",
        "exposed_as_table": None,
        "arguments": [{"name": "body", "type": "json"}],
    }
    _validate_read_names(_config([write]))


# --- 3. the Commands page is told which operation is a source read ------------------------------


@pytest.mark.asyncio
async def test_available_functions_mark_a_source_read(monkeypatch):
    """The Commands page fills in and locks the name of an operation offered as a source read
    (one with a table); a write operation is no source read."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch

    from provisa.api.admin.schema_query import Query
    from provisa.executor.source_operation import Operation
    from tests.unit.gate_identity import grant

    state = SimpleNamespace(source_types={"gql": "graphql_remote"})
    monkeypatch.setattr("provisa.api.app.state", state)
    info, _ = grant(monkeypatch, "table_registration", state=state)
    offered = [
        Operation(name="animal_breed", comment=None, arguments=("name",), reads=True,
                  table="animal_breed"),
        Operation(name="addBreed", comment=None, arguments=("name",)),
    ]  # fmt: skip
    with patch(
        "provisa.executor.source_operation.offered_operations",
        new=AsyncMock(return_value=offered),
    ):
        listed = await Query().available_functions(info, source_id="gql", schema_name="graphql")
    assert [(o.name, o.source_read) for o in listed] == [
        ("animal_breed", True),
        ("addBreed", False),
    ]
