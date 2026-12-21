# Copyright (c) 2026 Kenneth Stott
# Canary: 58c1e60c-994d-459f-947e-dc2dda875afa
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Cypher pattern naming a table the role is served no column of, with no hop to it, is an access
denial on every surface that runs Cypher, recorded once in the audit log as the SQL join to that
table is. A hop to it is no longer refused: it is left out for the role (REQ-2426, amended
2026-12-20, EVERY RELATIONSHIP IS OPTIONAL, NO ATTRIBUTE; tests/unit/test_relationship_left_out.py),
so these statements name the table alone."""

# Requirements: REQ-440, REQ-442, REQ-443, REQ-444, REQ-1386

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from provisa.audit.context import audit_identity_scope
from provisa.compiler.rls import RLSContext
from tests.unit.graph_session_double import empty_graph_sessions
from tests.unit.test_far_end_served import _JOIN, _ORDERS, _PRODUCTS, _ROLE, _SAID, _surfaces
from tests.unit.test_governed_sql_engine_internals import _state as _governed_state

_TOLD = _SAID.format("'Catalog:Products'")
#: REQ-2426 (amended 2026-12-20): the unserved table named alone, no hop to it -- still refused.
_HOP = "MATCH (p:Products) RETURN count(*)"


@pytest.fixture
def far(monkeypatch, bind_org) -> Any:
    bind_org("org_a")
    with recorded(_surfaces(), monkeypatch) as held:
        yield held


@contextmanager
def recorded(surfaces: Any, monkeypatch: Any) -> Iterator[Any]:
    """The state a role of ``surfaces`` is served from, and the audit records its statements
    write."""
    import provisa.api.app as app_mod
    from provisa.pgwire import governed_plan

    state = _governed_state(["sales"])
    state.contexts = {_ROLE: surfaces.ctx}
    state.rls_contexts = {_ROLE: RLSContext.empty()}
    state.roles = {_ROLE: surfaces.role}
    state.tables = surfaces.tables
    state.schema_build_cache = {"tables": surfaces.tables, "relationships": [], "column_types": {}}
    state.cypher_label_maps = {}
    state.model_db = state.tenant_db = None
    state.org_id = "org_a"
    records: list[tuple] = []

    async def _write_audit(pending: Any, status: int, _state: Any = None, **_outcome: Any) -> None:
        records.append((status, pending.user_id, pending.surface, pending.role_id, pending))

    monkeypatch.setattr("provisa.audit.pipeline.write_audit", _write_audit)
    monkeypatch.setattr(app_mod, "state", state, raising=False)
    monkeypatch.setattr(governed_plan, "_rebuild_in_progress", lambda: False)
    empty_graph_sessions(monkeypatch)
    with audit_identity_scope("alice", "surface"):
        yield SimpleNamespace(state=state, records=records)


def _assert_one_denial(far: Any, statement: str = _HOP) -> None:
    (record,) = far.records
    *who, pending = record
    assert who == [403, "alice", "surface", _ROLE]
    assert pending.table_ids == [_ORDERS, _PRODUCTS]
    assert pending.query_text == statement


async def test_the_sql_join_writes_the_record_the_others_are_held_to(far):
    from provisa.pgwire._pipeline import _govern_and_route

    with pytest.raises(PermissionError, match="is served no column of 'catalog.products'"):
        await _govern_and_route(_JOIN, _ROLE)
    _assert_one_denial(far, _JOIN)


def _request() -> MagicMock:
    request = MagicMock()
    request.state.role = _ROLE
    request.headers = {}
    return request


async def _http(statement: str) -> tuple[int, dict]:
    from provisa.api.rest.cypher_router import CypherRequest, cypher_query

    answer = await cypher_query(
        CypherRequest(query=statement), _request(), query_id=None, x_provisa_stats=None
    )
    return answer.status_code, json.loads(bytes(answer.body))


_CALLS = "CALL { MATCH (p:Products) RETURN count(*) AS a } RETURN a"


@pytest.mark.parametrize("statement", [_HOP, _CALLS], ids=["hop", "independent CALL"])
async def test_http(far, statement):
    assert await _http(statement) == (
        403,
        {
            "detail": _TOLD,
            "code": "cypher.access_violations",
            "params": {"count": 1},
            "violations": [{"code": "V002", "message": _TOLD}],
        },
    )
    _assert_one_denial(far, statement)


async def test_http_explain(far):
    from provisa.api.rest.cypher_router import CypherRequest, planned_read

    answer: Any = await planned_read(CypherRequest(query=_HOP), _request(), explain=False)
    assert answer.status_code == 403
    _assert_one_denial(far)


async def test_bolt(far):
    from provisa.bolt.run_failure import FORBIDDEN, client_failure
    from provisa.bolt.session import _execute_cypher

    with pytest.raises(PermissionError) as refused:
        await _execute_cypher(_HOP, {}, _ROLE)
    assert client_failure(refused.value, None) == (FORBIDDEN, f"[V002] {_TOLD}")
    _assert_one_denial(far)


async def test_flight(far):
    from provisa.api.flight.server import ProvisaFlightServer

    server = ProvisaFlightServer.__new__(ProvisaFlightServer)
    server._state = far.state
    loop = asyncio.get_running_loop()

    def _run_on_loop(coro, *, timeout=None):  # noqa: ARG001  # mirrors the real signature
        return asyncio.run_coroutine_threadsafe(coro, loop).result()

    server._run_on_loop = _run_on_loop  # type: ignore[method-assign]
    with pytest.raises(Exception) as refused:
        await asyncio.to_thread(server._do_get_cypher, {"query": _HOP, "role": _ROLE})
    assert str(refused.value) == f"[V002] {_TOLD}"
    assert isinstance(refused.value.__cause__, PermissionError)
    _assert_one_denial(far)


async def test_neo4j_query_api(far):
    from provisa.api.rest.neo4j_compat_router import QueryV2Request, neo4j_query_v2

    answer = await neo4j_query_v2("neo4j", QueryV2Request(statement=_HOP), _request())
    (error,) = json.loads(bytes(answer.body))["errors"]
    assert error == {
        "message": f"[V002] {_TOLD}",
        "code": "Neo.ClientError.Statement.Forbidden",
    }
    _assert_one_denial(far)


async def test_nl(far):
    from provisa.nl.executor import execute

    with pytest.raises(PermissionError, match="is served no column of"):
        await execute(_HOP, "cypher", _ROLE, far.state, deliver=None)
    _assert_one_denial(far)


async def test_the_mcp_graph_check_tells_the_refusal_and_runs_nothing(far):
    from provisa.api.mcp.cypher_check import check_graph_read

    named = "MATCH (p:Products) RETURN p"
    assert (await check_graph_read(far.state, _ROLE, named)).problem == f"[V002] {_TOLD}"
    assert far.records == []
