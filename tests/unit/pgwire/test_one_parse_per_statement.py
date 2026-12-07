# Copyright (c) 2026 Kenneth Stott
# Canary: 5d1e8b47-93c2-4f6a-b0d8-2e7a14c9f63b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The pgwire protocol layer reads a client's statement once (REQ-913).

A statement is parsed where it arrives -- a Query's where the session is handed it, a Parse
message's where the message arrives -- and every step after is handed that one tree: syntax
refusal at Parse, catalog classification, current_query(), the result's cast typing, and the
Describe and every Execute of a prepared statement. The pipeline is stubbed here: what is counted
is the protocol layer's own reads of the statement.
"""

# Requirements: REQ-913

from __future__ import annotations

import threading
import time
import uuid
from unittest.mock import MagicMock, patch

import asyncpg
import pytest
import pytest_asyncio
import sqlglot.parser

from provisa.executor.result import QueryResult as EngineResult
from provisa.pgwire.server import ProvisaConnection, ProvisaServer


@pytest_asyncio.fixture(scope="module")
async def pgwire_port():
    from provisa.core.port_lease import lease_port

    port = lease_port()
    server = ProvisaServer(("127.0.0.1", port), ProvisaConnection(), ssl_ctx=None)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    time.sleep(0.1)
    yield port
    server.shutdown()


@pytest.fixture
def trust_state():
    state = MagicMock()
    ctx = MagicMock()
    ctx.tables = {}
    state.contexts = {"analyst": ctx}
    state.schema_build_cache = {"column_types": {}}
    state.auth_config = {"provider": "none"}
    state.auth_middleware_active = False
    state.multitenancy = False
    state.admin_db = None
    return state


class _Parses:
    """sqlglot's parses of statement text, on every thread, while counting."""

    def __init__(self) -> None:
        self.texts: list[str] = []
        self.counting = False

    def install(self, monkeypatch) -> None:
        real = sqlglot.parser.Parser.parse

        def parse(parser, raw_tokens, sql=None):
            if self.counting:
                self.texts.append(sql or "")
            return real(parser, raw_tokens, sql)

        monkeypatch.setattr(sqlglot.parser.Parser, "parse", parse)


@pytest.fixture
def parses(monkeypatch) -> _Parses:
    counter = _Parses()
    counter.install(monkeypatch)
    return counter


def _pipeline(governed: list[str]):
    async def govern(sql, role_id, params=None, wire_formats=None, *, deliver, as_of=None):
        governed.append(sql)
        return EngineResult(rows=[("said", 7)], column_names=["q", "n"])

    async def describe(sql, role_id, *, as_of=None):
        from provisa.pgwire._pipeline import _Described

        return _Described([("q", "TEXT"), ("n", "INTEGER")], None)

    return govern, describe


async def _connect(port: int) -> asyncpg.Connection:
    return await asyncpg.connect(
        host="127.0.0.1", port=port, user="analyst", password="x", database="provisa"
    )


@pytest.mark.asyncio
async def test_a_prepared_statement_is_parsed_once_for_its_parse_describe_and_executes(
    pgwire_port, trust_state, parses
):
    """Parse, Describe and two Executes of one prepared statement: one read of its text. Its
    current_query() is answered, its kind classified and its result's casts typed on that read."""
    governed: list[str] = []
    govern, describe = _pipeline(governed)
    sql = f"SELECT current_query() AS q, n::int AS n FROM orders_{uuid.uuid4().hex} WHERE n = $1"
    with (
        patch("provisa.api.app.state", trust_state),
        patch("provisa.pgwire._pipeline.govern_pgwire_plan", govern),
        patch("provisa.pgwire._pipeline.describe_pgwire_statement", describe),
    ):
        conn = await _connect(pgwire_port)
        try:
            parses.counting = True
            statement = await conn.prepare(sql)
            first = await statement.fetch(7)
            second = await statement.fetch(8)
            parses.counting = False
        finally:
            await conn.close()
    assert first == second == [("said", 7)]
    assert len(governed) == 2
    # current_query() answered on the tree: the statement as the client said it.
    assert governed[0].startswith("SELECT CAST('SELECT current_query() AS q,")
    assert parses.texts == [sql]


@pytest.mark.asyncio
async def test_a_query_s_statement_is_parsed_once(pgwire_port, trust_state, parses):
    """A Query's statement (the simple protocol) is read once where the session is handed it."""
    governed: list[str] = []
    govern, describe = _pipeline(governed)
    sql = f"SELECT current_query() AS q, n::int AS n FROM orders_{uuid.uuid4().hex}"
    with (
        patch("provisa.api.app.state", trust_state),
        patch("provisa.pgwire._pipeline.govern_pgwire_plan", govern),
        patch("provisa.pgwire._pipeline.describe_pgwire_statement", describe),
    ):
        conn = await _connect(pgwire_port)
        try:
            parses.counting = True
            await conn.execute(sql)
            parses.counting = False
        finally:
            await conn.close()
    assert len(governed) == 1
    assert parses.texts == [sql]
