# Copyright (c) 2026 Kenneth Stott
# Canary: 7c3e91d4-58a2-4f6b-9e0d-2b14a6f8c351
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2403: every resource a query needs is ready before the worker reports ready.

The readiness gate owns one hook per part of the worker; it reports ready only after every hook
has run. Its own parts send one internal GraphQL read of a source's table through the data endpoint,
on a request thread, as the system role, and build that role's names table, and no other role's surface."""

# Requirements: REQ-2403

from __future__ import annotations

import gc
import logging
import sys
import threading
from types import SimpleNamespace

import pytest
from fastapi import Request
from graphql import build_schema

from provisa.api import app_startup
from provisa.api.admin import schema as admin_schema_mod
from provisa.api.app import state


class _NoEngine:
    def is_connected(self) -> bool:
        return False


class _Result:
    errors = None


@pytest.fixture
def warmup(monkeypatch):
    monkeypatch.setattr(state, "federation_engine", _NoEngine(), raising=False)
    monkeypatch.setattr(state, "is_warm", False, raising=False)

    async def _execute(_query, context_value):
        return _Result()

    monkeypatch.setattr(admin_schema_mod.admin_schema, "execute", _execute)
    monkeypatch.setattr(app_startup, "_READY_HOOKS", list(app_startup._READY_HOOKS))
    gc.unfreeze()
    yield
    gc.unfreeze()


def test_the_gate_holds_the_data_query_and_names_table_parts() -> None:
    names = [name for name, _ in app_startup._READY_HOOKS]
    assert names[:2] == ["data query", "names tables"]


@pytest.mark.asyncio
async def test_the_worker_reports_ready_only_after_every_hook_has_run(warmup) -> None:
    seen: list[tuple[str, bool]] = []

    async def _part(_log: logging.Logger) -> None:
        seen.append(("part", state.is_warm))

    app_startup.register_ready_hook("test part", _part)
    await app_startup._warmup_readiness(logging.getLogger("test"))
    assert seen == [("part", False)]
    assert state.is_warm


def test_a_part_registers_one_hook(warmup) -> None:
    async def _part(_log: logging.Logger) -> None:
        return None

    app_startup.register_ready_hook("test once", _part)
    with pytest.raises(ValueError, match="test once"):
        app_startup.register_ready_hook("test once", _part)


_SCHEMA = build_schema(
    """
    type Trip { id: Int, zone: Zone, fare: Float }
    type Zone { name: String }
    type Query {
      trip_by_pk(id: Int!): Trip
      trips(limit: Int, offset: Int): [Trip!]!
    }
    """
)


def test_the_warmup_read_is_one_row_of_one_column_under_its_own_operation_name() -> None:
    assert app_startup.warmup_query(_SCHEMA, frozenset()) == (
        "query ProvisaReadinessWarmup { trips(limit: 1) { id } }"
    )


def test_a_schema_with_no_table_field_has_no_warmup_read() -> None:
    schema = build_schema("type Query { ping: String }")
    assert app_startup.warmup_query(schema, frozenset()) is None


# Provisa's own table first, as a schema lists it, then one served from a replica, then one the
# engine reads live at its source.
_MODEL_SCHEMA = build_schema(
    """
    type Row { id: Int }
    type Query {
      meta__tables(limit: Int): [Row!]!
      landed(limit: Int): [Row!]!
      inquiries(limit: Int): [Row!]!
    }
    """
)


def test_the_warmup_reads_a_source_table_before_provisas_own() -> None:
    assert app_startup.warmup_query(_MODEL_SCHEMA, frozenset({"inquiries"})) == (
        "query ProvisaReadinessWarmup { inquiries(limit: 1) { id } }"
    )


def test_a_model_with_no_table_read_in_place_is_warmed_on_its_first_table() -> None:
    assert app_startup.warmup_query(_MODEL_SCHEMA, frozenset()) == (
        "query ProvisaReadinessWarmup { meta__tables(limit: 1) { id } }"
    )


@pytest.mark.asyncio
async def test_the_warmup_read_takes_a_client_requests_path_to_a_source(monkeypatch) -> None:
    """The read reaches a source as a client's read does, on a request thread and under the
    transport's deadline. A table whose source the engine does not attach, or that is served from
    its replica (in ``floored``, not ``unfloored``), is not the one read."""
    from fastapi import APIRouter

    from provisa.api import app as app_module
    from provisa.api.data import endpoint
    from provisa.api.role_surface import RoleSurface
    from provisa.core import request_deadline
    from provisa.federation import registry_view, strategy
    from provisa.federation.replica_address import ReplicaRoutes
    from provisa.security.rights import ORG_ADMIN_ROLE

    served: list[tuple[str, str, bool, str]] = []
    router = APIRouter()

    @router.post("/data/graphql")
    async def _graphql(request: Request) -> dict:
        body = await request.json()
        served.append(
            (
                body["query"],
                threading.current_thread().name,
                request_deadline.current() is not None,
                request.state.role,
            )
        )
        return {"data": {}}

    async def _registered(_state) -> list:
        return [SimpleNamespace(id="api"), SimpleNamespace(id="files")]

    tables = {"meta__tables": 1, "landed": 2, "inquiries": 3}
    context = SimpleNamespace(
        tables={name: SimpleNamespace(table_id=table_id) for name, table_id in tables.items()}
    )
    stand_in = SimpleNamespace(
        org_id="default",
        surfaces={ORG_ADMIN_ROLE: RoleSurface(schema=_MODEL_SCHEMA, context=context)},
        federation_engine=object(),
        replica_routes=ReplicaRoutes(unfloored={1: "provisa-admin", 2: "api", 3: "files"}),
    )
    monkeypatch.setattr(app_module, "state", stand_in)
    monkeypatch.setattr(endpoint, "router", router)
    monkeypatch.setattr(registry_view, "registered_sources", _registered)
    monkeypatch.setattr(strategy, "engine_attaches_source", lambda _engine, s: s.id == "files")
    # What a person's query writes its span attributes with: this read has no person.
    monkeypatch.delitem(sys.modules, "provisa.observability.span_attrs", raising=False)
    monkeypatch.delattr("provisa.observability.span_attrs", raising=False)

    await app_startup._warm_data_query(logging.getLogger("test"))
    assert served == [
        (
            "query ProvisaReadinessWarmup { inquiries(limit: 1) { id } }",
            "provisa-request",
            True,
            ORG_ADMIN_ROLE,
        )
    ]
    assert "provisa.observability.span_attrs" in sys.modules


@pytest.mark.asyncio
async def test_the_names_table_part_builds_the_system_roles_and_no_other(monkeypatch) -> None:
    """REQ-1882: a role's surface is built when it is first read, so the warm-up reads one role's."""
    from provisa.api import app as app_module
    from provisa.api.role_surface import LazySurface, RoleSurface
    from provisa.compiler import names_table
    from provisa.security.rights import ORG_ADMIN_ROLE

    built: list[str] = []
    named: list[object] = []

    def _lazy(role_id: str) -> LazySurface:
        def _build() -> RoleSurface:
            built.append(role_id)
            return RoleSurface(context=f"context of {role_id}")

        return LazySurface(role_id, _build)

    surfaces = {role: _lazy(role) for role in ("analyst", ORG_ADMIN_ROLE, "steward")}
    monkeypatch.setattr(app_module, "state", SimpleNamespace(org_id="default", surfaces=surfaces))
    monkeypatch.setattr(names_table, "context_names", named.append)
    await app_startup._warm_names_tables(logging.getLogger("test"))
    assert built == [ORG_ADMIN_ROLE]
    assert named == [f"context of {ORG_ADMIN_ROLE}"]
