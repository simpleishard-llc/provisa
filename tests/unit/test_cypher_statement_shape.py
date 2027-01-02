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
import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from provisa.compiler import sql_rewrite
from tests.unit import test_cypher_kept_plan as kept
from tests.unit.test_cypher_kept_plan import _graph_sessions, _no_rebuild  # noqa: F401
from tests.unit.test_statement_shape import ENGINE

_QUERY = "MATCH (o:Orders) WHERE o.id = {} RETURN o.amount AS amount"


def _state():
    state = kept._state()
    columns = [
        ("id", "integer"),
        ("amount", "numeric(10,2)"),
        ("region", "text"),
        ("placed", "date"),
        ("stamp", "timestamp"),
        ("instant", "timestamptz"),
        ("ref", "uuid"),
    ]
    state.schema_build_cache["column_types"] = {
        1: [
            SimpleNamespace(column_name=name, data_type=kind, subtype=None, native_type=None)
            for name, kind in columns
        ]
    }
    for ctx in (state.contexts["analyst"], state.contexts["admin"]):
        ctx.aggregate_columns = {1: columns}
    # The table's source, whose kind says how it reads a date or a timestamp (REQ-1877).
    state.tables = [{"id": 1, "source_id": "pg"}]
    state.source_types = {"pg": "postgresql"}
    return state


@pytest.fixture
def pipe(monkeypatch):
    real = sql_rewrite.make_semantic_sql
    state = _state()
    # An engine that compares a bound moment as its source does (REQ-1877).
    state.federation_engine = ENGINE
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
    body = CypherRequest(query=cypher, variables=params)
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
    ticket = {"query": cypher, "role": "analyst", "variables": params}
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


@pytest.mark.parametrize(
    "cypher",
    [
        "MATCH (o:Orders) RETURN EXISTS {{ MATCH (p:Orders) WHERE p.id = {0} }} AS h, count(*) AS n",
        "MATCH (o:Orders) RETURN COUNT {{ MATCH (p:Orders) WHERE p.region = 'r{0}' }} AS h,"
        " count(*) AS n",
        "MATCH (o:Orders) WITH EXISTS {{ MATCH (p:Orders) WHERE p.id = {0} }} AS h, count(*) AS n"
        " RETURN h, n",
        "MATCH (o:Orders) RETURN DISTINCT COUNT {{ MATCH (p:Orders) WHERE p.id = {0} }} AS h"
        " ORDER BY h",
    ],
)
async def test_one_written_value_is_at_most_one_number(pipe, cypher):
    """One value in a returned expression the translation writes twice is never two parameters."""
    for value in (1, 2, 3):
        await _bolt(pipe, cypher.format(value), {})
    last = pipe.statements[-1]
    assert len(last.params) <= 1, (last.text, last.params)


@pytest.mark.parametrize(
    "where",
    [
        "o.id = {0}",
        "o.region = 'a{0}'",
        'o.region = "x\\u00e9{0}"',
        "o.region STARTS WITH 'a{0}'",
        "o.id = -{0}",
        "o.id IN [{0}, 5]",
        "o.id = 0x{0}",
        "o.id = 0{0}",
        "o.id = {0} // = 7",
        "o.amount = {0}.5",
        "o.amount = {0}",
        "o.id = {0}.0",
        "o.region = {0}",
        "o.id = '{0}'",
        "{0} < o.id < 9",
        "NOT o.id = {0}",
        "o.region =~ 'a{0}'",
        "o.id = {0} XOR o.id = 4",
        "(o.id = {0}) = true",
        "o.id = {0} + 1",
        "o.id = {0}^2",
        "o.id <> {0} AND o.region <> 'c//{0}'",
        "o.region = 'a' + '{0}'",
        "o.id % 2 = {0}",
        "o.id = 1_{0}",
        "o.region = 'it''s{0}'",
        "o.`id` = {0}",
        "o.id = {0} /* x = 5 */ AND o.id > 0",
    ],
)
async def test_the_bound_translation_is_the_one_written(pipe, where):
    from provisa.bolt.session import _execute_cypher

    async def translated(text):
        known = len(pipe.statements)
        try:
            await _execute_cypher(text, {}, "analyst")
        except Exception as refused:  # noqa: BLE001 -- compared: a refusal is the text's own too
            return f"{type(refused).__name__}: {refused}"
        made = pipe.statements[known]
        return made.as_sent(made.text)

    texts = [f"MATCH (o:Orders) WHERE {where.format(v)} RETURN o.id" for v in (1, 2, 3, 4)]
    kept_for_shape = [await translated(text) for text in texts]
    for text, by_shape in zip(texts, kept_for_shape):
        pipe.state.schema_version += 1  # nothing kept: translated on its own text
        assert await translated(text) == by_shape


async def test_a_translation_made_with_a_replaced_context_answers_no_later_request(
    pipe, monkeypatch
):
    """A rebuild that ends between a request's reading of its context and its translation: what it
    translated with the old one is not kept for the new."""
    import dataclasses

    from provisa.api.rest import cypher_plan

    real = cypher_plan.TranslationRequest.__init__
    done = []

    def rebuilt_first(self, *args, **kwargs):
        if not done:
            done.append(1)
            contexts = pipe.state.contexts
            contexts["analyst"] = dataclasses.replace(contexts["analyst"])
            pipe.state.schema_version += 1
        real(self, *args, **kwargs)

    monkeypatch.setattr(cypher_plan.TranslationRequest, "__init__", rebuilt_first)
    for _ in range(2):
        await _bolt(pipe, _QUERY.format(1), {})
    assert done and pipe.translate.call_count == 2
    await _bolt(pipe, _QUERY.format(1), {})
    assert pipe.translate.call_count == 2


# -- a date or a timestamp is a value too (REQ-1877, amended 2026-12-14) -------------------------

_ID = "550e8400-e29b-41d4-a716-44665544000{}"


@SURFACES
@pytest.mark.parametrize(
    ("where", "values", "bound"),
    [
        (
            "o.placed = '{}'",
            ["2024-01-01", "2024-01-02", "2024-01-03"],
            [datetime.date(2024, 1, 2), datetime.date(2024, 1, 3)],
        ),
        # A date against a timestamp: its midnight.
        (
            "o.stamp > '{}'",
            ["2024-01-01", "2024-01-02", "2024-01-03"],
            [datetime.datetime(2024, 1, 2), datetime.datetime(2024, 1, 3)],
        ),
        # A date and time with no offset, which the translator writes as a TIMESTAMP cast
        # (REQ-409): the timestamp bound in its place, one plan for every value.
        (
            "o.stamp > '{}'",
            ["2024-01-01 10:00:00", "2024-01-02T10:00:00", "2024-01-03 10:00:00.5"],
            [datetime.datetime(2024, 1, 2, 10), datetime.datetime(2024, 1, 3, 10, 0, 0, 500000)],
        ),
    ],
)
async def test_a_date_is_bound_as_its_column_s_type(pipe, send, where, values, bound):
    """Bound as its column's own type, never as its text."""
    for value in values:
        await send(pipe, f"MATCH (o:Orders) WHERE {where.format(value)} RETURN o.id", {})
    assert pipe.translate.call_count == 2
    params = [list(params or ()) for _sql, params in pipe.governed[1:]]
    assert params == [[value] for value in bound]
    assert all(type(p[0]) is type(value) for p, value in zip(params, bound))


@SURFACES
@pytest.mark.parametrize(
    ("where", "values"),
    [
        (
            "o.instant >= '{}'",
            ["2024-01-01 10:00:00+05", "2024-01-01T01:00:00Z", "2024-01-01 02:00:00+00:00"],
        ),
        ("o.ref = '{}'", [_ID.format(1), _ID.format(2), _ID.format(3)]),
        # A date and time with no offset against a text column: the translator compares the text
        # with the TIMESTAMP it writes (REQ-409), which the text bound in its place is not.
        (
            "o.region = '{}'",
            ["2024-01-01 10:00:00", "2024-01-02 10:00:00", "2024-01-03 10:00:00"],
        ),
    ],
)
async def test_an_instant_or_a_uuid_stays_in_the_text(pipe, send, where, values):
    """Not every engine's driver binds a uuid or an aware datetime yet: each statement is
    translated on its own text, and none binds the value it writes. One more translation, with
    the values lifted, finds no column they decide nothing in, and keeps the shape per text."""
    for value in values:
        await send(pipe, f"MATCH (o:Orders) WHERE {where.format(value)} RETURN o.id", {})
    assert pipe.translate.call_count == len(values) + 1
    assert [list(params or ()) for _sql, params in pipe.governed] == [[] for _ in values]


@pytest.mark.parametrize(
    "where",
    [
        "o.placed = '2024-01-0{}'",
        "o.placed <= '2024-01-0{} 10:00:00'",
        "o.stamp > '2024-01-01 1{}:00:00'",
        "o.stamp <= '2024-01-0{}T00:00:00.5'",
        "o.stamp < '2024-01-01 1{}:00:00+05'",
        "o.instant >= '2024-01-01 0{}:00:00+05'",
        "o.instant >= '2024-01-01 0{}:00:00'",
        "o.ref = '550e8400-e29b-41d4-a716-44665544000{}'",
        "o.placed IN ['2024-01-0{}', '2024-01-03']",
        # A property map's: the whole statement.
        "MATCH (o:Orders {{stamp: '2024-01-0{} 00:00:00'}}) RETURN o.id",
    ],
)
async def test_a_moment_s_rows_are_its_text_s(pipe, where):
    """Each statement the pipeline is handed, run on DuckDB in a session not on UTC, answers as
    the statement of its own text does."""
    from tests.unit.test_statement_shape import _duck

    db = _duck()

    def answered(sql, params):
        try:
            return sorted(map(str, db.execute(sql, list(params or ())).fetchall()))
        except Exception as refused:  # noqa: BLE001 -- compared: a refusal is the text's own too
            return type(refused).__name__

    statement = (
        where if where.startswith("MATCH") else f"MATCH (o:Orders) WHERE {where} RETURN o.id"
    )
    texts = [statement.format(v) for v in (1, 2, 3, 4, 1)]
    for text in texts:
        await _bolt(pipe, text, {})
    by_shape = [answered(sql, params) for sql, params in pipe.governed]
    for text, rows in zip(texts, by_shape):
        pipe.state.schema_version += 1  # nothing kept: translated on its own text
        await _bolt(pipe, text, {})
        assert answered(*pipe.governed[-1]) == rows, text


@SURFACES
async def test_a_table_of_an_untyped_source_fails_the_request(pipe, send):
    """REQ-1877: a published table whose source has no known kind breaks the guarantee the build
    gives every reader; the request that reads the statement's values fails, naming it, as it does
    on every surface, and is never planned on its own text in silence."""
    from provisa.pgwire.statement_shape import UntypedSource

    pipe.state.tables.append({"id": 99, "source_id": "gone"})
    await send(pipe, _QUERY.format(1), {})  # the first is planned on its own text, unread
    for value in (2, 3):
        with pytest.raises(UntypedSource, match=r"99 \(source 'gone'\)"):
            await send(pipe, _QUERY.format(value), {})


@SURFACES
async def test_a_store_that_cannot_be_read_fails_the_request(pipe, send):
    """REQ-1877: as an untyped source does, with the store read's own error."""
    from tests.unit.test_statement_shape import StoreUnresolved, unread_store_engine

    pipe.state.federation_engine = unread_store_engine()
    query = "MATCH (o:Orders) WHERE o.placed = '2024-01-0{}' RETURN o.id"
    await send(pipe, query.format(1), {})  # the first is planned on its own text, unread
    for value in (2, 3):
        with pytest.raises(StoreUnresolved, match="store not resolved"):
            await send(pipe, query.format(value), {})


@SURFACES
@pytest.mark.parametrize(
    "cypher",
    [
        "MATCH (o:Orders {{stamp: '2024-01-0{} 10:00:00'}}) RETURN o.id",
        "MATCH (o:Orders {{stamp: '2024-01-0{0} 10:00:00'}}) WHERE o.stamp > '2024-01-0{0} 09:00:00'"
        " RETURN o.id",
    ],
)
async def test_a_zone_less_date_time_in_a_property_map_shares_one_plan(pipe, send, cypher):
    """REQ-409, REQ-1877: a property map's date and time with no offset is written as the same
    TIMESTAMP cast as a WHERE's, so it is bound as a timestamp in one plan beside it."""
    for value in (1, 2, 3):
        await send(pipe, cypher.format(value), {})
    assert pipe.translate.call_count == 2
    bound = [list(params or ()) for _sql, params in pipe.governed[1:]]
    assert all(type(value) is datetime.datetime for values in bound for value in values)
    assert [values[0] for values in bound] == [
        datetime.datetime(2024, 1, 2, 10),
        datetime.datetime(2024, 1, 3, 10),
    ]
