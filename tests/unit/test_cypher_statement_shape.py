# Copyright (c) 2026 Kenneth Stott
# Canary: e98e184a-daa9-43cc-aa04-8f6825c208b0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Cypher statement is translated once per shape (REQ-1877): a value its text writes is bound in
the translation kept for the text without it, over HTTP, Bolt and Arrow Flight alike, and the
governed statement below is the one kept for that translation."""

# Requirements: REQ-1877, REQ-913

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from provisa.compiler import sql_rewrite
from tests.unit import test_cypher_kept_plan as kept
from tests.unit.test_cypher_kept_plan import _graph_sessions, _no_rebuild  # noqa: F401

_QUERY = "MATCH (o:Orders) WHERE o.id = {} RETURN o.amount AS amount"


def _state():
    state = kept._state()
    columns = [("id", "integer"), ("amount", "numeric(10,2)"), ("region", "text")]
    state.schema_build_cache["column_types"] = {
        1: [
            SimpleNamespace(column_name=name, data_type=kind, subtype=None, native_type=None)
            for name, kind in columns
        ]
    }
    for ctx in (state.contexts["analyst"], state.contexts["admin"]):
        ctx.aggregate_columns = {1: columns}
    return state


@pytest.fixture
def pipe(monkeypatch):
    real = sql_rewrite.make_semantic_sql
    state = _state()
    state.federation_engine = SimpleNamespace()
    made = kept._Pipeline(monkeypatch, state)
    monkeypatch.setattr(sql_rewrite, "make_semantic_sql", real)
    monkeypatch.setattr("provisa.compiler.sql_validator.validate_sql", MagicMock(return_value=[]))
    made.state = state
    return made


async def _http(_pipe, cypher, params):
    from provisa.api.rest.cypher_router import CypherRequest, cypher_query

    request = MagicMock()
    request.state.role = "analyst"
    request.headers = {}
    body = CypherRequest(query=cypher, params=params)
    response = await cypher_query(body, request, query_id=None, x_provisa_stats=None)
    assert response.status_code == 200, response.body


async def _bolt(_pipe, cypher, params):
    from provisa.bolt.session import _execute_cypher

    await _execute_cypher(cypher, params, "analyst")


async def _flight(pipe, cypher, params):
    from provisa.api.flight.server import ProvisaFlightServer

    srv = ProvisaFlightServer.__new__(ProvisaFlightServer)
    srv._state = pipe.state  # pyright: ignore[reportAttributeAccessIssue]
    srv._run_on_loop = lambda coro, *, timeout=None: asyncio.run(coro)  # pyright: ignore[reportAttributeAccessIssue]
    ticket = {"query": cypher, "role": "analyst", "params": params}
    await asyncio.to_thread(srv._do_get_cypher, ticket)


SURFACES = pytest.mark.parametrize("send", [_http, _bolt, _flight])


@SURFACES
async def test_n_values_in_the_text_are_translated_once_beside_the_proof(pipe, send):
    """The first value is translated on its own text, the second with its value bound, which is
    the proof; no later one is translated, and the pipeline is handed one statement for them."""
    for value in (1, 2, 3, 4):
        await send(pipe, _QUERY.format(value), {})
    assert pipe.translate.call_count == 2
    assert [list(params or ()) for _sql, params in pipe.governed] == [[], [2], [3], [4]]
    assert len({id(s.tree) for s in pipe.statements[1:]}) == 1
    assert len({id(s.text) for s in pipe.statements[1:]}) == 1


@SURFACES
async def test_the_statement_says_the_value_its_caller_wrote(pipe, send):
    """What audits the statement (``EntryStatement.as_sent``) reports this request's value."""
    for value in (1, 2, 3):
        await send(pipe, _QUERY.format(value), {})
    said = [s.as_sent(s.text) for s in pipe.statements]
    assert [text.rsplit(" ", 1)[1] for text in said] == ["1", "2", "3"]
    assert len({text.rsplit(" ", 1)[0] for text in said}) == 1


async def test_the_statement_s_own_parameters_keep_their_names(pipe):
    cypher = (
        "MATCH (o:Orders) WHERE o.region = '{}' AND o.id > $least AND o.amount < {} RETURN o.id"
    )
    for region, least, most in (("a", 1, 10.5), ("b", 2, 20.5), ("it's", 3, 30.25)):
        text = cypher.format(region, most).replace("'it's'", '"it\'s"')
        await _bolt(pipe, text, {"least": least})
    assert pipe.translate.call_count == 2
    last = pipe.statements[-1]
    assert sorted(map(str, last.params)) == ["3", "30.25", "it's"]
    assert "'it''s'" in last.as_sent(last.text) and "30.25" in last.as_sent(last.text)


async def test_a_property_map_s_value_is_bound(pipe):
    for value in (1, 2, 3):
        await _bolt(pipe, f"MATCH (o:Orders {{id: {value}}}) RETURN o.amount", {})
    assert pipe.translate.call_count == 2
    assert list(pipe.statements[-1].params) == [3]


@pytest.mark.parametrize(
    "cypher",
    [
        "MATCH (o:Orders) RETURN o.id LIMIT {}",
        "MATCH (o:Orders) RETURN o.id + {} AS n",
        "MATCH (o:Orders) WHERE o.id + 1 = {} RETURN o.id",
        "MATCH (o:Orders) RETURN {{n: {}}} AS m",
    ],
)
async def test_a_value_that_may_decide_the_translation_stays_in_the_text(pipe, cypher):
    for value in (1, 2, 3):
        await _bolt(pipe, cypher.format(value), {})
    assert not any(s.params for s in pipe.statements)
    assert len({s.text for s in pipe.statements}) == 3


async def test_a_role_s_translation_is_never_another_s(pipe):
    for value in (1, 2, 3):
        await _bolt(pipe, _QUERY.format(value), {})
    from provisa.bolt.session import _execute_cypher

    await _execute_cypher(_QUERY.format(4), {}, "admin")
    assert pipe.translate.call_count == 3
    assert not pipe.statements[-1].params
