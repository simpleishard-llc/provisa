# Copyright (c) 2026 Kenneth Stott
# Canary: 4a778b0b-d3cc-4e19-b276-32aa36577116
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The stats of a Cypher or SPARQL read show its SQL only to a role holding query_development.

X-Provisa-Stats: true answers the physical SQL a statement compiled to, with the role's row rules
and masks in it. Reading needs no query_development; the stats do, on /data/cypher and
/data/sparql as on GraphQL and SQL (tests/unit/test_read_needs_no_query_development.py).
"""

# Requirements: REQ-2155, REQ-2087

from __future__ import annotations

import json
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from provisa.api.rest import sparql_read, sparql_router
from provisa.pgwire._pipeline import _mint_stamp
from tests.helpers import stand_in_plan
from tests.unit.test_cypher_kept_plan import (  # noqa: F401  (the autouse fixtures apply here)
    _CYPHER,
    _graph_sessions,
    _no_rebuild,
    _Pipeline,
    _state,
)
from tests.unit.test_sparql_data_query import _SOLUTIONS, _VARIABLES, _served

_STATS = {"x-provisa-stats": "true"}


async def _cypher(monkeypatch, capabilities: list[str], role: str = "analyst"):
    from provisa.api.rest.cypher_router import CypherRequest, cypher_query

    state = _state()
    state.roles["analyst"]["capabilities"] = capabilities
    state.federation_engine = SimpleNamespace(name="duckdb")
    _Pipeline(monkeypatch, state)
    monkeypatch.setattr("provisa.pgwire.governed_plan.role_governance", MagicMock())
    monkeypatch.setattr("provisa.compiler.sql_validator.validate_sql", MagicMock(return_value=[]))
    request = MagicMock()
    request.state.role = role
    request.headers = {}
    body = CypherRequest(query=_CYPHER, variables={"min": 1})
    return await cypher_query(body, request, query_id=None, x_provisa_stats="true")


async def test_cypher_refuses_the_stats_to_a_role_without_query_development(monkeypatch):
    with pytest.raises(HTTPException) as refused:
        await _cypher(monkeypatch, [])
    assert refused.value.status_code == 403
    assert "query_development" in str(refused.value.detail)


async def test_cypher_refuses_the_stats_to_a_role_it_holds_no_record_of(monkeypatch):
    with pytest.raises(HTTPException) as refused:
        await _cypher(monkeypatch, ["query_development"], role="gone")
    assert refused.value.status_code == 403
    assert "query_development" in str(refused.value.detail)


async def test_cypher_answers_the_stats_and_their_sql_to_a_developer(monkeypatch):
    answered = await _cypher(monkeypatch, ["query_development"])
    assert answered.status_code == 200
    sources = json.loads(bytes(answered.body))["provisa_stats"]["sources"]
    assert any("orders" in entry.get("physical_sql", "") for entry in sources), sources


async def _sparql(monkeypatch, capabilities: list[str]):
    request = _served(monkeypatch)

    # The one statement that reads the solutions: its physical SQL is what the stats show.
    async def _lowered(query, compiled, read, surface, role_id, state):
        return None, {}

    async def _planned(query, statement, role_id, state, **_asked):
        return stand_in_plan(role_id=role_id, physical_sql="SELECT 1", stamp=_mint_stamp())

    async def _opened(plan, state, request):
        async def batches():
            yield [tuple(row.get(name) for name in _VARIABLES) for row in _SOLUTIONS]

        rows = SimpleNamespace(
            column_names=_VARIABLES, column_types=None, libpq_columns=None, cache_entry=None
        )
        return sparql_read.Read(plan, state, rows, batches(), live=False)

    monkeypatch.setattr(sparql_router, "answerable_statement", _lowered)
    monkeypatch.setattr(sparql_router, "planned", _planned)
    monkeypatch.setattr(sparql_read, "open_read", _opened)
    app = sys.modules["provisa.api.app"]
    app.state.roles = {"analyst": {"id": "analyst", "capabilities": capabilities}}
    app.state.federation_engine = SimpleNamespace(name="duckdb")
    request.headers = dict(_STATS)
    request.method = "GET"
    request.query_params = {"query": "SELECT ?name ?n ?site ?born WHERE {}"}
    return await sparql_router.sparql_query(request)  # type: ignore[arg-type]


async def test_sparql_refuses_the_stats_to_a_role_without_query_development(monkeypatch):
    with pytest.raises(HTTPException) as refused:
        await _sparql(monkeypatch, [])
    assert refused.value.status_code == 403
    assert "query_development" in str(refused.value.detail)


async def test_sparql_answers_the_stats_and_their_sql_to_a_developer(monkeypatch):
    answered = await _sparql(monkeypatch, ["query_development"])
    assert answered.status_code == 200
    sources = json.loads(bytes(answered.body))["provisa_stats"]["sources"]
    assert "SELECT 1" in [entry.get("physical_sql") for entry in sources], sources
