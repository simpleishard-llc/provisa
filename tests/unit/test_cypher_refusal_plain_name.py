# Copyright (c) 2026 Kenneth Stott
# Canary: 0c7e5a92-3d41-4b86-9f1a-62d8e4b7c035
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A refusal of a Cypher statement names a table's parameter by its plain name (REQ-2518, THE NAME
IS ONE THING): Cypher does not know the column's stored name (``_nf_petId``), so a message saying it
tells the person nothing they can write. SQL, GraphQL and SPARQL are refused by the stored name, as
before. The binding step raises one refusal for every language (REQ-1986); the pipeline's compiled
entry names it for the statement's own."""

# Requirements: REQ-2518, REQ-1986

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
import sqlglot

from provisa.compiler.params import entry_statement
from provisa.core.parameter_binding import (
    ParameterBindingRefused,
    ParameterByEqualityOnly,
    ParameterCallsOverCap,
    ParameterConflict,
    ParameterRequired,
    ParameterUnbound,
    ParameterWrongType,
    refused_by_plain_name,
)
from tests.unit.test_far_end_refusal_surfaces import _http, _request, recorded
from tests.unit.test_far_end_served import _ROLE, _surfaces
from tests.unit.test_govern_and_route_nf_args import _fake_state

_NAMING = [
    (ParameterByEqualityOnly("_nf_petId", ">"), ParameterByEqualityOnly("petId", ">")),
    (ParameterUnbound("_nf_petId"), ParameterUnbound("petId")),
    (ParameterConflict("_nf_petId", 3, "4"), ParameterConflict("petId", 3, "4")),
    # A value spelled as the column is the person's own, and is said as they gave it.
    (
        ParameterWrongType("_nf_petId", "integer", "_nf_petId"),
        ParameterWrongType("petId", "integer", "_nf_petId"),
    ),
]


@pytest.mark.parametrize("stored, plain", _NAMING, ids=lambda r: r.code)
def test_a_cypher_refusal_says_the_plain_name_in_its_message_and_its_params(stored, plain):
    with pytest.raises(type(stored)) as refused:
        with refused_by_plain_name(cypher=True):
            raise stored
    assert (str(refused.value), refused.value.params) == (str(plain), plain.params)
    assert refused.value.__cause__ is stored


@pytest.mark.parametrize("stored", [s for s, _ in _NAMING], ids=lambda r: r.code)
def test_another_languages_refusal_is_raised_as_it_is(stored):
    with pytest.raises(type(stored)) as refused:
        with refused_by_plain_name(cypher=False):
            raise stored
    assert refused.value is stored


@pytest.mark.parametrize(
    "refusal",
    [
        ParameterRequired("get_pet_by_id", ["petId"]),
        ParameterCallsOverCap("get_pet_by_id", 3, 2),
        ParameterByEqualityOnly("petId", ">"),
    ],
    ids=lambda r: r.code,
)
def test_a_refusal_that_says_no_stored_name_is_raised_as_it_is(refusal):
    with pytest.raises(type(refusal)) as refused:
        with refused_by_plain_name(cypher=True):
            raise refusal
    assert refused.value is refusal


# --- The binding step's own refusals, through the pipeline ----------------------------------------


async def _refused(monkeypatch, condition: str, *, cypher: bool) -> ParameterBindingRefused:
    import provisa.api.app as app_mod
    from provisa.compiler.directives import NO_CACHE_HINT
    from provisa.pgwire import _pipeline

    monkeypatch.setattr(app_mod, "state", _fake_state(), raising=False)
    tree = sqlglot.parse_one(
        f'SELECT n."id" FROM "petstore-api"."public"."get_pet_by_id" AS n WHERE {condition}',
        read="postgres",
    )
    with pytest.raises(ParameterBindingRefused) as refused:
        await _pipeline._govern_and_route_compiled(
            entry_statement(tree, [], cypher=cypher),
            "analyst",
            cache_hint=NO_CACHE_HINT,
            sdl_joins=False,
        )
    return refused.value


@pytest.mark.parametrize("cypher, name", [(True, "petId"), (False, "_nf_petId")])
@pytest.mark.parametrize(
    "condition, code",
    [
        ('n."_nf_petId" > 3', "data.parameter_by_equality_only"),
        ("n.\"_nf_petId\" = 'abc'", "data.parameter_wrong_type"),
        ('n."_nf_petId" = 3 AND n."_nf_petId" = 4', "data.parameter_conflict"),
        ('n."_nf_petId" = 3 OR n."id" = \'a\'', "data.parameter_unbound_on_branch"),
    ],
)
async def test_the_pipeline_names_the_parameter_as_the_statements_language_does(
    monkeypatch, condition, code, cypher, name
):
    refusal = await _refused(monkeypatch, condition, cypher=cypher)
    assert refusal.code == code
    assert refusal.params["parameter"] == name
    assert ("_nf_" in str(refusal)) is not cypher


async def test_a_statement_routed_after_a_cache_miss_is_refused_by_the_plain_name():
    from provisa.pgwire.governed_plan import ModelView
    from provisa.pgwire._pipeline import _routed_when_missed

    async def _route() -> Any:
        raise ParameterByEqualityOnly("_nf_petId", ">")

    view = ModelView(_fake_state(), "analyst", "SELECT 1")
    for cypher, name in ((True, "petId"), (False, "_nf_petId")):
        with pytest.raises(ParameterByEqualityOnly) as refused:
            await _routed_when_missed(_route, view, [], cypher)
        assert refused.value.params == {"parameter": name, "form": ">"}


# --- Every surface that runs Cypher ---------------------------------------------------------------

_READ = "MATCH (o:Orders) RETURN o.id AS a"
_PLAIN = str(ParameterByEqualityOnly("region", ">"))


@pytest.fixture
def refusing(monkeypatch, bind_org) -> Any:
    """The pipeline's compiled entry, whose binding step refuses every statement."""
    from provisa.pgwire import _pipeline

    async def _refuse(*_a: Any, **_k: Any) -> Any:
        raise ParameterByEqualityOnly("_nf_region", ">")

    bind_org("org_a")
    monkeypatch.setattr(_pipeline, "_govern_and_route_compiled_planned", _refuse)
    with recorded(_surfaces(), monkeypatch) as held:
        yield held


@pytest.mark.parametrize(
    "statement", [_READ, f"CALL {{ {_READ} }} RETURN a"], ids=["read", "independent CALL"]
)
async def test_http(refusing, statement):
    status, body = await _http(statement)
    assert (status, body["code"]) == (400, "data.parameter_by_equality_only")
    assert (body["detail"], body["params"]) == (_PLAIN, {"parameter": "region", "form": ">"})


async def test_bolt(refusing):
    from provisa.bolt.run_failure import STATEMENT_REFUSED, client_failure
    from provisa.bolt.session import _execute_cypher

    with pytest.raises(ParameterByEqualityOnly) as refused:
        await _execute_cypher(_READ, {}, _ROLE)
    assert client_failure(refused.value, None) == (STATEMENT_REFUSED, _PLAIN)


async def _over_flight(state: Any, query: str) -> None:
    from provisa.api.flight.server import ProvisaFlightServer

    server = ProvisaFlightServer.__new__(ProvisaFlightServer)
    server._state = state
    loop = asyncio.get_running_loop()

    def _run_on_loop(coro, *, timeout=None):  # noqa: ARG001  # mirrors the real signature
        return asyncio.run_coroutine_threadsafe(coro, loop).result()

    server._run_on_loop = _run_on_loop  # type: ignore[method-assign]
    await asyncio.to_thread(server._do_get_cypher, {"query": query, "role": _ROLE})


async def test_flight(refusing):
    with pytest.raises(Exception) as refused:
        await _over_flight(refusing.state, _READ)
    assert _PLAIN in str(refused.value)
    assert "_nf_" not in str(refused.value)


async def test_neo4j_query_api(refusing):
    from provisa.api.rest.neo4j_compat_router import QueryV2Request, neo4j_query_v2

    answer = await neo4j_query_v2("neo4j", QueryV2Request(statement=_READ), _request())
    (error,) = json.loads(bytes(answer.body))["errors"]
    assert _PLAIN in error["message"]


async def test_nl(refusing):
    from provisa.nl.executor import execute

    with pytest.raises(ParameterByEqualityOnly) as refused:
        await execute(_READ, "cypher", _ROLE, refusing.state, deliver=None)
    assert str(refused.value) == _PLAIN


@pytest.mark.parametrize("surface", ["http", "neo4j", "nl", "flight"])
async def test_a_surface_tells_nodes_apart_by_the_key_its_role_reads_masked(
    refusing, monkeypatch, surface
):
    """REQ-394: a WITH carries the key a node is counted by apart from the mask, on every surface
    that runs Cypher, as its label map knows the role's masks."""
    from provisa.api.rest.neo4j_compat_router import QueryV2Request, neo4j_query_v2
    from provisa.nl.executor import execute
    from provisa.pgwire import _pipeline
    from provisa.security.masking import MaskingRule, MaskType

    sent: list[str] = []

    async def _take(statement: Any, *_a: Any, **_k: Any) -> Any:
        sent.append(statement.tree.sql(dialect="postgres"))
        raise ParameterByEqualityOnly("_nf_region", ">")

    monkeypatch.setattr(_pipeline, "_govern_and_route_compiled_planned", _take)
    (orders,) = (t["id"] for t in refusing.state.tables if t["table_name"] == "orders")
    rule = MaskingRule(mask_type=MaskType.constant, value=None)
    refusing.state.masking_rules = {(orders, _ROLE): {"id": (rule, "integer")}}
    query = "MATCH (o:Orders) WITH o RETURN count(DISTINCT o) AS n"
    if surface == "http":
        await _http(query)
    elif surface == "neo4j":
        await neo4j_query_v2("neo4j", QueryV2Request(statement=query), _request())
    elif surface == "flight":
        with pytest.raises(Exception, match="region"):
            await _over_flight(refusing.state, query)
    else:
        with pytest.raises(ParameterByEqualityOnly):
            await execute(query, "cypher", _ROLE, refusing.state, deliver=None)
    assert sent and all("__told_by_id" in text for text in sent)
