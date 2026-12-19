# Copyright (c) 2026 Kenneth Stott
# Canary: b736ae02-d010-4332-9150-77cf9fb89891
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Regression tests for admin GraphQL schema wiring (no stack required).

Guards two shipped defects:
  1. refresh_source_statistics (REQ-276) was missing @strawberry.mutation, so it
     never appeared in the schema and was unreachable via GraphQL.
  2. available_schemas called state.federation_engine.reachable(...), but
     federation_engine is an EngineRuntime whose reachable() lives on the wrapped
     FederationEngine at .engine — the call raised AttributeError.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import strawberry
from strawberry.printer import print_schema

from provisa.api.admin.schema_mutation import Mutation
from provisa.api.admin.schema_query import Query
from tests.bound_statements import handed


def test_refresh_source_statistics_exposed_in_schema():
    sdl = print_schema(strawberry.Schema(query=Query, mutation=Mutation))
    assert "refreshSourceStatistics" in sdl


class _FakeAcquire:
    def __init__(self, conn):
        self._conn = conn

    async def __aenter__(self):
        return self._conn

    async def __aexit__(self, *exc):
        return False


@pytest.mark.asyncio
async def test_available_schemas_uses_engine_reachable_on_wrapped_engine(monkeypatch):
    # native_schemas returns None -> forces the engine-reachability branch (line 324).
    reachable = SimpleNamespace(reachable=lambda source_type: False)
    fake_state = SimpleNamespace(
        source_types={"warehouse": "snowflake"},
        source_pools=handed(SimpleNamespace(has=lambda _source_id: False)),
        federation_engine=SimpleNamespace(engine=reachable),
    )
    fake_pool = SimpleNamespace(acquire=lambda: _FakeAcquire(object()))

    from tests.unit.gate_identity import grant

    info, _ = grant(monkeypatch, "table_registration", state=fake_state)
    with (
        patch("provisa.api.app.state", fake_state),
        patch("provisa.api.admin.schema_query._get_pool", new=AsyncMock(return_value=fake_pool)),
        patch("provisa.api.admin.introspect.native_schemas", new=AsyncMock(return_value=None)),
    ):
        result = await Query().available_schemas(info, source_id="warehouse")

    assert result == []  # unreachable -> no engine schemas, and no AttributeError


@pytest.mark.asyncio
async def test_available_schemas_engine_runtime_has_no_direct_reachable():
    # Documents the fix: EngineRuntime does not expose reachable() itself; it is a
    # method of the wrapped FederationEngine reached via .engine.
    from provisa.federation.runtime import EngineRuntime
    from provisa.federation.engine import FederationEngine

    assert not hasattr(EngineRuntime, "reachable")
    assert hasattr(FederationEngine, "reachable")


class _FakeConn:
    """No naming conflicts: no other source's table holds a name in the domain."""

    def __init__(self, held: tuple[str, ...] = ()) -> None:
        self.held = held

    async def execute_core(self, _stmt):
        return SimpleNamespace(fetchall=lambda: [(name,) for name in self.held])


@pytest.mark.asyncio
async def test_suggest_table_alias_defaults_to_snake_case(monkeypatch):  # REQ-1831
    # suggest_table_alias's own docstring promises "a plain snake_case alias" — it used to
    # instead read the SOURCE's gql_naming_convention (default "apollo_graphql", a camelCase
    # convention), producing e.g. "irisIris" instead of "iris_iris" for a two-word table name.
    fake_state = SimpleNamespace()  # no global_sql_naming_convention set -> getattr default "snake"
    fake_pool = SimpleNamespace(acquire=lambda: _FakeAcquire(_FakeConn()))

    from tests.unit.gate_identity import grant

    info, _ = grant(monkeypatch, "table_registration", state=fake_state)
    with (
        patch("provisa.api.app.state", fake_state),
        patch("provisa.api.admin.schema_query._get_pool", new=AsyncMock(return_value=fake_pool)),
    ):
        result = await Query().suggest_table_alias(
            info, table_name="IrisSpecies", domain_id="shelter", source_id="kaggle-iris-dataset"
        )

    assert result == "iris_species"


@pytest.mark.asyncio
async def test_suggest_table_alias_prefix_is_a_sql_identifier(monkeypatch):  # REQ-194, REQ-1831
    # A taken name gets the source in front: its catalog name, since a hyphen in the id is no SQL
    # identifier character. Run 42541883433 offered "kg_1_iris-flower-dataset_iris__iris", which
    # the SQL page then could not parse.
    fake_state = SimpleNamespace()
    fake_pool = SimpleNamespace(acquire=lambda: _FakeAcquire(_FakeConn(("iris",))))

    from tests.unit.gate_identity import grant

    info, _ = grant(monkeypatch, "table_registration", state=fake_state)
    with (
        patch("provisa.api.app.state", fake_state),
        patch("provisa.api.admin.schema_query._get_pool", new=AsyncMock(return_value=fake_pool)),
    ):
        result = await Query().suggest_table_alias(
            info, table_name="iris", domain_id="shelter", source_id="kaggle-iris-dataset"
        )

    assert result == "kaggle_iris_dataset_iris"


@pytest.mark.asyncio
async def test_suggest_table_alias_honors_the_orgs_sql_naming_convention(
    monkeypatch,
):  # REQ-1831, REQ-1327
    # It IS still configurable -- from the acting org's own SQL-plane convention (matching
    # register_table's own auto-gen), never a per-source GraphQL convention and never a
    # process-wide value: REQ-1327 makes naming the org's, read from the org the call is bound to.
    from provisa.core import request_context

    fake_state = SimpleNamespace()
    fake_pool = SimpleNamespace(acquire=lambda: _FakeAcquire(_FakeConn()))

    from tests.unit.gate_identity import grant

    info, _ = grant(monkeypatch, "table_registration", state=fake_state)
    request_context.register_org_overrides_provider(
        lambda: {"naming": {"sql_convention": "apollo_graphql"}}
    )
    token = request_context.current_org.set("alpha")
    try:
        with (
            patch("provisa.api.app.state", fake_state),
            patch(
                "provisa.api.admin.schema_query._get_pool", new=AsyncMock(return_value=fake_pool)
            ),
        ):
            result = await Query().suggest_table_alias(
                info,
                table_name="iris_species",
                domain_id="shelter",
                source_id="kaggle-iris-dataset",
            )
    finally:
        request_context.reset_current_org(token)
        request_context.register_org_overrides_provider(None)

    assert result == "irisSpecies"


@pytest.mark.asyncio
async def test_suggest_table_alias_is_the_naming_authoritys(monkeypatch):  # REQ-2361, REQ-194
    # The suggestion comes from naming.suggest_table_alias, asked with the names other sources'
    # tables hold in the domain and the org's SQL convention; the resolver composes nothing.
    fake_state = SimpleNamespace()
    fake_pool = SimpleNamespace(acquire=lambda: _FakeAcquire(_FakeConn(("orders", "pg_orders"))))
    asked: list[tuple] = []

    def _authority(table_name, source_id, taken, convention):
        asked.append((table_name, source_id, taken("orders"), taken("free"), convention))
        return "<authority>"

    from tests.unit.gate_identity import grant

    info, _ = grant(monkeypatch, "table_registration", state=fake_state)
    with (
        patch("provisa.api.app.state", fake_state),
        patch("provisa.api.admin.schema_query._get_pool", new=AsyncMock(return_value=fake_pool)),
        patch("provisa.compiler.naming.suggest_table_alias", new=_authority),
    ):
        result = await Query().suggest_table_alias(
            info, table_name="Orders", domain_id="sales", source_id="pg"
        )

    assert result == "<authority>"
    assert asked == [("Orders", "pg", True, False, "snake")]
