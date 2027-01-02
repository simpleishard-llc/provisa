# Copyright (c) 2026 Kenneth Stott
# Canary: 95d0329f-bb2e-469c-a2a8-2cd408d1d5a0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A graph statement refused for what its role may not read is recorded once in the audit log, as
the SQL statement the pipeline refuses is: the 403, who sent it, the statement as sent and the
tables it names. Each surface that answers such a refusal itself is held to it."""

# Requirements: REQ-074, REQ-1386

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from tests.unit.test_far_end_refusal_surfaces import _http, _request, recorded
from tests.unit.test_far_end_served import _ORDERS, _PRODUCTS, _ROLE, _surfaces
from tests.helpers import stand_in_plan

BASE = "https://data.example.com"
_NAME = f"{BASE}/vocab/catalog/products#name"
_ORDER_ID = f"{BASE}/vocab/sales/orders#id"

# products is served by one public column, its key hidden: what reads the node reads the key.
_HIDDEN = "MATCH (p:Products) RETURN p"
_UNRELATED = "MATCH (o:Orders), (p:Products) RETURN o.id, p.name"
# SPARQL's own: two tables nothing relates.
_WHERE = f"WHERE {{ ?o <{_ORDER_ID}> ?i . ?p <{_NAME}> ?n }}"
_ASKED = f"SELECT ?i ?n {_WHERE}"
_BOTH = [_ORDERS, _PRODUCTS]


@pytest.fixture
def served(monkeypatch, bind_org) -> Any:
    from provisa.api.rest import sparql_router
    from provisa.sparql_query.vocabulary import (
        build_vocabulary,
        column_types_of,
        grounding_from_refs,
    )

    async def vocabulary_for(_state: Any, _role_id: str, ctx: Any, label_map: Any) -> Any:
        grounding = grounding_from_refs(label_map, {}, {}, set(), {})
        return build_vocabulary(label_map, BASE, column_types_of(label_map, ctx), grounding)

    monkeypatch.setenv("PROVISA_PUBLIC_URL", BASE)
    monkeypatch.setattr(sparql_router, "vocabulary_for", vocabulary_for)
    bind_org("org_a")
    with recorded(_surfaces("public", (_ROLE,)), monkeypatch) as held:
        yield held


def _assert_denied(served: Any, statement: str, tables: list[int], times: int = 1) -> None:
    assert [(*who, pending.table_ids, pending.query_text) for *who, pending in served.records] == [
        (403, "alice", "surface", _ROLE, tables, statement)
    ] * times


async def test_the_sql_statement_writes_the_record_the_others_are_held_to(served):
    from provisa.pgwire._pipeline import _govern_and_route

    statement = "SELECT p.id FROM catalog.products p"
    with pytest.raises(
        PermissionError, match="id' is not visible to this role|id is not visible to this role"
    ):
        await _govern_and_route(statement, _ROLE)
    _assert_denied(served, statement, [_PRODUCTS])


@pytest.mark.parametrize(
    ("statement", "code", "tables"),
    [(_HIDDEN, "V003", [_PRODUCTS]), (_UNRELATED, "V002", [_ORDERS, _PRODUCTS])],
    ids=["hidden column", "unrelated tables"],
)
async def test_cypher(served, statement, code, tables):
    status, body = await _http(statement)
    assert (status, body["code"]) == (403, "cypher.access_violations")
    assert {v["code"] for v in body["violations"]} == {code}
    _assert_denied(served, statement, tables)


@pytest.mark.parametrize("comment", ["// relationship-guard=false", "//--relationship-guard=false"])
@pytest.mark.parametrize("cleared", [True, False])
async def test_cypher_opts_out_of_the_relationship_guard_by_its_comment(served, cleared, comment):
    """REQ-603: as in SQL, the comment and the role's cleared flag together let it join any tables,
    and neither alone does."""
    served.state.roles[_ROLE]["relationship_guard"] = not cleared
    assert (await _http(_UNRELATED))[0] == 403
    status, body = await _http(f"{comment}\n{_UNRELATED}")
    if cleared:
        assert body.get("code") != "cypher.access_violations", body
    else:
        assert (status, body["code"]) == (403, "cypher.access_violations")


@pytest.mark.parametrize(
    ("statement", "block", "tables"),
    [
        (_HIDDEN, "CALL { MATCH (p:Products) RETURN p } RETURN p", [_PRODUCTS]),
        (
            _UNRELATED,
            "CALL { MATCH (o:Orders), (p:Products) RETURN o.id, p.name } RETURN 1 AS one",
            _BOTH,
        ),
    ],
    ids=["hidden column", "unrelated tables"],
)
async def test_cypher_independent_call_is_refused_as_the_read_on_its_own(
    served, statement, block, tables
):
    alone = await _http(statement)
    assert alone[0] == 403
    served.records.clear()
    assert await _http(block) == alone
    _assert_denied(served, block, tables)


async def test_cypher_a_later_independent_call_refused_is_the_one_denial(served, monkeypatch):
    """The blocks before it are answered: a governed plan each, run by the one terminal."""
    from provisa.executor.result import QueryResult
    from provisa.pgwire import _pipeline

    ran: list[str] = []

    async def _planned(statement: Any, _role_id: str, **_route: Any) -> Any:
        ran.append(statement.tree.sql(dialect="postgres"))
        return stand_in_plan(physical_sql="SELECT 1", exec_sql=None, result_shape=None)

    async def _executed(_plan: Any, _state: Any) -> QueryResult:
        return QueryResult(rows=[(len(ran),)], column_names=["a" if len(ran) == 1 else "b"])

    monkeypatch.setattr(_pipeline, "_govern_and_route_compiled", _planned)
    monkeypatch.setattr(_pipeline, "_execute_plan", _executed)
    monkeypatch.setattr(_pipeline, "require_governed_plan", lambda _plan: None)
    first = "CALL { MATCH (o:Orders) RETURN o.id AS a }"
    allowed = f"{first} CALL {{ MATCH (p:Products) RETURN p.name AS b }} RETURN a, b"
    status, body = await _http(allowed)
    assert (status, body["columns"], body["rows"]) == (200, ["a", "b"], [{"a": 1, "b": 2}])
    assert len(ran) == 2 and served.records == []

    ran.clear()
    refused = f"{first} CALL {{ MATCH (p:Products) RETURN p AS b }} RETURN a, b"
    status, body = await _http(refused)
    assert (status, body["code"]) == (403, "cypher.access_violations")
    assert len(ran) == 1, "the refused block reached the pipeline"
    _assert_denied(served, refused, [_PRODUCTS])


@pytest.mark.parametrize(
    "statement",
    [
        "MATCH (o:Orders) CALL { WITH o MATCH (p:Products) RETURN p } RETURN p",
        "CALL { MATCH (o:Orders) RETURN o.id AS a UNION MATCH (p:Products) RETURN p AS a } RETURN a",
    ],
    ids=["a row's body", "a later part of a UNION"],
)
async def test_cypher_a_calls_body_is_held_to_the_columns_the_role_sees(served, statement):
    status, body = await _http(statement)
    assert (status, body["code"]) == (403, "cypher.access_violations")
    assert [v["code"] for v in body["violations"]] == ["V003"]
    _assert_denied(served, statement, _BOTH)


@pytest.mark.parametrize("read", ["p", "id(p)", "max(p)"])
async def test_cypher_a_key_read_of_a_withs_rows_is_refused_as_of_the_tables(served, read):
    """REQ-394: the rows a WITH carries hold no hidden key, so governance is told of the read."""
    statement = f"MATCH (p:Products) WITH p RETURN {read} AS x"
    status, body = await _http(statement)
    assert (status, body["code"]) == (403, "cypher.access_violations")
    assert {v["code"] for v in body["violations"]} == {"V003"}
    assert all(v["message"].endswith(".id is not visible to this role") for v in body["violations"])
    _assert_denied(served, statement, [_PRODUCTS])


async def test_cypher_refused_again_is_recorded_again(served):
    await _http(_HIDDEN)
    await _http(_HIDDEN)
    _assert_denied(served, _HIDDEN, [_PRODUCTS], times=2)


async def test_cypher_each_statement_is_recorded_as_its_own(served):
    from provisa.api.rest.cypher_router import CypherRequest, cypher_query

    body = CypherRequest(query=f"{_HIDDEN}; {_UNRELATED}", results="each")
    await cypher_query(body, _request(), query_id=None, x_provisa_stats=None)
    assert [(status, p.query_text) for status, *_, p in served.records] == [
        (403, _HIDDEN),
        (403, _UNRELATED),
    ]


async def test_cypher_explain(served):
    from provisa.api.data.endpoint_explain import _cypher_plan

    door: Any = SimpleNamespace(request=_request(), analyze=False)
    answer: Any = await _cypher_plan(door, _HIDDEN, {})
    assert answer.status_code == 403
    _assert_denied(served, _HIDDEN, [_PRODUCTS])


async def test_a_read_a_write_makes_is_recorded_as_the_write_sent(served):
    from provisa.api.rest.graph_write import CypherReads, ReadAnswered

    sent = "MATCH (p:Products) DELETE p"
    with pytest.raises(ReadAnswered) as refused:
        await CypherReads(_request(), None, sent)(_HIDDEN, {})
    assert refused.value.response.status_code == 403
    _assert_denied(served, sent, [_PRODUCTS])


def _sparql_request(statement: str) -> Any:
    request = _request()
    request.method = "GET"
    request.query_params = {"query": statement}
    request.state.identity = SimpleNamespace(user_id="alice", roles=[], derived_roles=[])
    return request


async def test_sparql(served):
    from provisa.api.rest.sparql_router import sparql_query

    answer = await sparql_query(_sparql_request(_ASKED))
    body = json.loads(bytes(answer.body))
    assert (answer.status_code, body["code"]) == (403, "cypher.access_violations"), body
    _assert_denied(served, _ASKED, _BOTH)


async def test_sparql_as_a_table(served):
    from provisa.api.rest.sparql_router import sparql_table

    answer: Any = await sparql_table(_ASKED, _sparql_request(_ASKED))
    assert answer.status_code == 403
    _assert_denied(served, _ASKED, _BOTH)


async def test_sparql_explain(served):
    from provisa.api.data.endpoint_explain import _sparql_plan

    door: Any = SimpleNamespace(
        statement=_ASKED,
        surface=served.state.surfaces[_ROLE],
        role_id=_ROLE,
        state=served.state,
        analyze=False,
        left_out=[],  # REQ-2426: the door collects the relationships the plans left out
    )
    answer: Any = await _sparql_plan(door)
    assert answer.status_code == 403
    _assert_denied(served, _ASKED, _BOTH)


async def test_sparql_update(served):
    from provisa.api.rest.sparql_router import answer_update

    update = f"INSERT {{ <urn:x> <urn:saw> ?n }} {_WHERE}"
    surface = served.state.surfaces[_ROLE]
    answer = await answer_update(update, _sparql_request(""), surface, _ROLE, served.state)
    assert answer.status_code == 403, bytes(answer.body)
    _assert_denied(served, update, _BOTH)


async def test_sparql_export(served, monkeypatch):
    """An export's refusal is one record, of the query of the export that was refused: the client
    sent a scope, not a statement. The role reads all of the class, so the check is made to
    refuse it."""
    from provisa.api.rest.sparql_router import RdfFileRequest, sparql_export
    from provisa.compiler.sql_validator import ValidationViolation

    refused = [ValidationViolation("V003", "Column 'id' is not visible to this role")]
    monkeypatch.setattr("provisa.compiler.sql_validator.validate_sql", lambda *a, **k: refused)
    scope = RdfFileRequest(scope="class", value=f"{BASE}/vocab/sales/orders")
    answer = await sparql_export(_sparql_request(""), scope)
    assert answer.status_code == 403, bytes(answer.body)
    ((status, *_, pending),) = served.records
    assert (status, pending.table_ids) == (403, [_ORDERS])
    assert pending.query_text.startswith("CONSTRUCT")
