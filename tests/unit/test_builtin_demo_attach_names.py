# Copyright (c) 2026 Kenneth Stott
# Canary: b52c7dd9-451f-4bb5-9a61-3bad288ca7f6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The default demo's built-in sources are attached under the names the naming authority gives
their tables (REQ-2267, REQ-2100; maintainer 2026-12-04).

An engine attaches an OpenAPI or remote GraphQL built-in through its pgwire sidecar, and each
registered table as a view over ``"_src_<source>"."<schema>"."<registered name>"``. The sidecar's
catalog is the code's name tables (``codesource.names.name_tables``), so every registered table the
code generates as a table must be one of them under its registered name: the demo's
``petstore-api`` once served ``findPetsByStatus`` where ``find_pets_by_status`` is registered, and
DuckDB's attach of every one of its tables failed.

The code is written as a save writes it (``codesource.builtin``) from the demo's own spec and
schema, and read by Provisa's Python reader; the registered names are the demo config's tables as
the config load settles them (``config_loader._settle_table_names``: the naming authority's
``apply_sql_name``).
"""

# Requirements: REQ-2267, REQ-2100
from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path

import pytest
import yaml
from graphql import get_introspection_query, graphql_sync

from provisa.codesource import builtin
from provisa.codesource.manifest import QUERY, TABLE
from provisa.codesource.names import name_tables
from provisa.compiler.naming import apply_sql_name
from provisa.core.models import GraphQLRemoteConfig

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]
#: The default demo's config (start-ui-install.sh --demo).
_DEMO_CONFIG = _ROOT / "config" / "provisa-install.yaml"
_PETSTORE_SPEC = _ROOT / "demo" / "petstore_server" / "openapi.json"
_GRAPHQL_SERVER = _ROOT / "demo" / "graphql_server" / "server.py"


def _registered(source_id: str) -> set[str]:
    """The names the demo's tables of ``source_id`` are registered under."""
    config = yaml.safe_load(_DEMO_CONFIG.read_text())
    return {apply_sql_name(t["table"]) for t in config["tables"] if t["source_id"] == source_id}


def _demo_schema(monkeypatch) -> dict:
    """The demo GraphQL server's introspected schema, answered in process."""
    spec = importlib.util.spec_from_file_location("demo_graphql_server", _GRAPHQL_SERVER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # strawberry resolves the module's annotations through sys.modules.
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    result = graphql_sync(module.schema._schema, get_introspection_query())
    assert result.errors is None
    assert result.data is not None
    return result.data["__schema"]


def _petstore_manifest(directory: Path):
    from provisa.openapi.code_source import write_code

    config = builtin._openapi_config("petstore-api", str(_PETSTORE_SPEC), {}, None)
    write_code(directory, **config)
    return builtin.read_code(directory, builtin.module_of("openapi").ENTRY)


def _graphql_manifest(directory: Path, monkeypatch):
    schema = _demo_schema(monkeypatch)

    async def _introspect(_url, _auth):
        return schema

    async def _credential(value):
        return value

    monkeypatch.setattr("provisa.graphql_remote.introspect.introspect_schema", _introspect)
    monkeypatch.setattr("provisa.core.secrets_store.resolved_credential", _credential)
    config = asyncio.run(
        builtin._graphql_config(
            "graphql-demo", "http://graphql-demo:4000/graphql", {}, GraphQLRemoteConfig()
        )
    )
    builtin.module_of("graphql_remote").write_code(directory, config)
    return builtin.read_code(directory, builtin.module_of("graphql_remote").ENTRY)


def _exports(manifest, kind: str) -> set[str]:
    return {e.name for e in manifest.exports if e.kind == kind}


@pytest.fixture
def petstore(tmp_path):
    return _petstore_manifest(tmp_path / "petstore-api")


@pytest.fixture
def graphql_demo(tmp_path, monkeypatch):
    return _graphql_manifest(tmp_path / "graphql-demo", monkeypatch)


def test_petstore_sidecar_serves_its_tables_under_their_registered_names(petstore):
    registered = _registered("petstore-api")
    served = set(name_tables(petstore))
    assert served == _exports(petstore, TABLE)
    # Every table the code generates is one the demo registers, by the same name.
    assert served <= registered
    assert served == {
        "find_pets_by_status",
        "find_pets_by_tags",
        "get_inventory",
        "get_order_by_id",
        "get_user_by_name",
    }


def test_graphql_demo_sidecar_serves_its_tables_under_their_registered_names(graphql_demo):
    registered = _registered("graphql-demo")
    served = set(name_tables(graphql_demo))
    assert served == _exports(graphql_demo, TABLE)
    assert served <= registered
    assert served == {"animal_breeds", "employees", "assignments", "schedules"}


def test_petstore_queries_are_named_as_their_tables_are_registered(petstore):
    # REQ-1986: a parameterised read of a plain list's row type is a query on that list's table,
    # named under the naming authority as its registration names it.
    assert _exports(petstore, QUERY) & _registered("petstore-api") == {"get_pet_by_id"}


def test_graphql_demo_queries_are_named_as_their_tables_are_registered(graphql_demo):
    assert _exports(graphql_demo, QUERY) & _registered("graphql-demo") == {
        "animal_breed",
        "employee",
        "assignments_by_breed",
        "assignments_by_employee",
        "schedule_by_employee",
    }
