# Copyright (c) 2026 Kenneth Stott
# Canary: 5b1f0c7e-93a4-4d2e-8f61-0c7a2e9d4b35
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913: a Flight SQL statement is read once where it arrives, and the pipeline entry is handed
that tree as written (``sql_validator.READ``) instead of parsing the text again, as pgwire's
``ClientStatement`` hands it (``parsed=``). Both entries: the Describe a GetSchema or
CreatePreparedStatement asks (``describe_pgwire_statement``) and the execution a ticket asks
(``govern_batch_final_plan_with_fn``)."""

# Requirements: REQ-913

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from provisa.api.flight.server import ProvisaFlightServer
from tests.unit.test_req_913_pipeline_view_trees import _statement_parses, reader  # noqa: F401
from tests.unit.test_table_read_as_caller import _Routed
from tests.helpers import stand_in_plan

_READ = 'SELECT id FROM "sales"."orders" LIMIT 5'


def _server(state: Any) -> ProvisaFlightServer:
    """A Flight server object over ``state`` that runs its loop coroutines on this thread and
    names the caller ``r``, without a listening port."""
    server = ProvisaFlightServer.__new__(ProvisaFlightServer)
    server._state = state  # pyright: ignore[reportAttributeAccessIssue]
    return server


def _sync_loop(server: ProvisaFlightServer):
    import asyncio

    return patch.object(
        server, "_run_on_loop", side_effect=lambda coro, **_kw: asyncio.run(coro), create=True
    )


def _as_caller(server: ProvisaFlightServer):
    return patch.object(
        server, "_as_ticket_caller", side_effect=lambda _request, body: body(), create=True
    )


def _caller():
    return patch.object(
        ProvisaFlightServer,
        "_caller_request",
        staticmethod(lambda _context, query: {"query": query, "role": "r"}),
    )


def test_describe_is_handed_the_arrived_tree():
    """GetSchema's Describe reaches the pipeline with the statement's tree as written."""
    seen: dict[str, Any] = {}

    async def _describe(statement, role_id, *, as_of=None):
        from provisa.pgwire._pipeline import _Described

        seen["sql"], seen["parsed"] = statement.text, statement.reading(statement.text)
        return _Described([("id", "INTEGER")], None)

    server = _server(MagicMock())
    with (
        _caller(),
        _sync_loop(server),
        _as_caller(server),
        patch("provisa.pgwire._pipeline.describe_pgwire_statement", _describe),
    ):
        server._described_schema(MagicMock(), _READ)
    assert seen["sql"] == _READ
    assert seen["parsed"] is not None
    # REQ-1897: a reading, asked only where the pipeline does not keep the statement governed
    assert seen["parsed"]().sql(dialect="postgres") == _READ


def test_execution_is_handed_the_arrived_tree():
    """A statement ticket's execution reaches the pipeline with the statement's tree as
    written."""
    seen: dict[str, Any] = {}

    async def _govern(statement, role_id, state=None, *, deliver, as_of=None, **_kw):
        seen["sql"], seen["parsed"] = statement.text, statement.reading(statement.text)
        raise PermissionError("stop at the pipeline entry")

    server = _server(MagicMock())
    with (
        _sync_loop(server),
        patch("provisa.pgwire._pipeline.govern_batch_final_plan_with_fn", _govern),
        pytest.raises(Exception, match="stop at the pipeline entry"),
    ):
        server._do_get_sql_governed({"query": _READ, "role": "r"})
    assert seen["sql"] == _READ
    assert seen["parsed"] is not None
    # REQ-1897: a reading, asked only where the pipeline does not keep the statement governed
    assert seen["parsed"]().sql(dialect="postgres") == _READ


@pytest.mark.asyncio
async def test_a_flight_statement_is_parsed_once_through_governance(reader):  # noqa: F811
    """The arrived tree, governed to routing through Flight's execution entry: one parse."""

    from provisa.pgwire import _pipeline
    from provisa.pgwire.client_statement import ClientStatement

    async def _route(*args, **kwargs):
        raise _Routed(str(args[0]))

    async def _governed(statement: ClientStatement) -> str:
        with patch.object(_pipeline, "_optimize_and_route", new=AsyncMock(side_effect=_route)):
            with pytest.raises(_Routed) as routed:
                await _pipeline.govern_batch_final_plan_with_fn(
                    statement, "r", reader, deliver=None
                )
        return routed.value.sql

    await _governed(ClientStatement(_READ))  # the modules' templates, read
    with _statement_parses() as counts:
        governed = await _governed(ClientStatement(_READ))
    assert '"orders"' in governed
    assert counts[_READ] == 1, dict(counts)
    assert sum(counts.values()) == 1, dict(counts)


@pytest.mark.asyncio
async def test_a_batch_s_statements_are_parsed_as_themselves(reader):  # noqa: F811
    """A tree of the whole batch is no statement's own: each is governed from its text."""
    from provisa.pgwire import _pipeline
    from provisa.pgwire.client_statement import ClientStatement

    batch = f"{_READ}; {_READ}"
    governed: list[Any] = []

    async def _govern(sql, role_id, *, parsed=None, **_kw):
        governed.append((sql, parsed))
        return stand_in_plan()

    with (
        patch.object(_pipeline, "_govern_and_route", new=_govern),
        patch.object(_pipeline, "_execute_plan", new=AsyncMock()),
    ):
        await _pipeline.govern_batch_final_plan(
            batch, "r", reader, deliver=None, parsed=ClientStatement(batch).reading(batch)
        )
    assert governed == [(_READ, None), (_READ, None)]
