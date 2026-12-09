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

The pipeline entry (``govern_pgwire_plan``, ``describe_pgwire_statement``) is handed a copy of
that tree as written (``sql_validator.READ``), which ``govern_statement`` and
``prepare_front_end`` take in place of a parse of their own: the whole statement, protocol and
pipeline, is parsed once. A statement whose text changed before the pipeline is parsed there.
"""

# Requirements: REQ-913

from __future__ import annotations

import threading
import time
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import asyncpg
import pytest
import pytest_asyncio
import sqlglot.parser

from provisa.executor.result import QueryResult as EngineResult
from provisa.pgwire.client_statement import ClientStatement
from provisa.pgwire.server import ProvisaConnection, ProvisaServer
from tests.unit.test_req_913_pipeline_view_trees import _statement_parses, reader  # noqa: F401
from tests.unit.test_table_read_as_caller import _Routed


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


def _pipeline(governed: list[str], trees: list | None = None):
    async def govern(
        sql, role_id, params=None, wire_formats=None, *, deliver, as_of=None, parsed=None
    ):
        governed.append(sql)
        if trees is not None:
            # The pipeline asks the reading where it keeps the statement governed no longer.
            trees.append(None if parsed is None else parsed())
        return EngineResult(rows=[("said", 7)], column_names=["q", "n"])

    async def describe(sql, role_id, *, as_of=None, parsed=None):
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


@pytest.mark.asyncio
async def test_the_pipeline_is_handed_the_tree_read_where_the_statement_arrived(
    pgwire_port, trust_state, parses
):
    """A statement no protocol step writes reaches the pipeline with its tree as written."""
    governed: list[str] = []
    trees: list = []
    govern, describe = _pipeline(governed, trees)
    sql = f"SELECT n FROM orders_{uuid.uuid4().hex}"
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
    assert governed == [sql]
    assert trees[0] is not None and trees[0].sql(dialect="postgres") == sql
    assert parses.texts == [sql]


_READ = 'SELECT id FROM "sales"."orders" LIMIT 5'


async def _govern(statement: ClientStatement, sql: str) -> str:
    """``sql`` governed through pgwire's entry to the point routing reads it, handed the tree
    ``statement`` holds for that text."""
    from provisa.pgwire import _pipeline

    async def _route(*args, **kwargs):
        raise _Routed(str(args[0]))

    with patch.object(_pipeline, "_optimize_and_route", new=AsyncMock(side_effect=_route)):
        with pytest.raises(_Routed) as routed:
            await _pipeline.govern_pgwire_plan(
                sql, "r", deliver=None, parsed=statement.reading(sql)
            )
    return routed.value.sql


@pytest.mark.asyncio
async def test_one_parse_per_statement(reader):  # noqa: F811
    """The protocol steps and the pipeline, governing to routing: one parse of the statement."""
    await _govern(ClientStatement(_READ), _READ)  # the modules' templates, read
    with _statement_parses() as counts:
        statement = ClientStatement(_READ)
        assert statement.tree() is not None  # a protocol step reads the statement
        governed = await _govern(statement, statement.text)
    assert '"orders"' in governed
    assert counts[_READ] == 1, dict(counts)
    assert sum(counts.values()) == 1, dict(counts)


@pytest.mark.asyncio
async def test_one_parse_per_described_statement(reader, monkeypatch):  # noqa: F811
    from provisa.pgwire._pipeline import describe_pgwire_statement
    from tests.unit.test_empty_domain_access_reaches_nothing import DOMAIN_OF
    from provisa.compiler.introspect import ColumnMetadata

    # The registered columns Describe types the result by, as the role build registered them.
    column = ColumnMetadata(column_name="id", data_type="integer", is_nullable=False)
    monkeypatch.setattr(
        reader,
        "schema_build_cache",
        {**reader.schema_build_cache, "column_types": {tid: [column] for tid in DOMAIN_OF}},
        raising=False,
    )
    await describe_pgwire_statement(_READ, "r")
    with _statement_parses() as counts:
        statement = ClientStatement(_READ)
        assert statement.tree() is not None
        described = await describe_pgwire_statement(
            statement.text, "r", parsed=statement.reading(statement.text)
        )
    assert [name for name, _type in described.shape] == ["id"]
    assert sum(counts.values()) == 1, dict(counts)


@pytest.mark.asyncio
async def test_a_changed_text_is_parsed_as_itself(reader):  # noqa: F811
    """The tree is handed on only with the text it was read from."""
    statement = ClientStatement(_READ)
    changed = f"{_READ} -- @provisa no-cache"
    assert statement.as_written(changed) is None
    governed = await _govern(statement, changed)
    assert '"orders"' in governed


def test_each_step_reads_its_own_copy():
    statement = ClientStatement("SELECT explode(a) FROM t")
    as_written = statement.as_written(statement.text)
    assert as_written is not None
    assert as_written is not statement.as_written(statement.text)
    # The protocol steps read it as PostgreSQL does; the pipeline as written (sql_validator.READ).
    assert statement.tree().sql(dialect="postgres") == "SELECT UNNEST(a) FROM t"
    assert as_written.sql(dialect="postgres") == "SELECT EXPLODE(a) FROM t"


def test_a_written_statement_has_no_tree_as_written():
    import sqlglot

    tree = sqlglot.parse_one("SELECT 1", read="postgres")
    assert ClientStatement("SELECT 1", tree).as_written("SELECT 1") is None
