# Copyright (c) 2026 Kenneth Stott
# Canary: 4f763fb9-4984-4450-9eb0-04c31cb7324d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A text search answers each source as it finishes, and a cancelled one leaves no statement
running (REQ-2282, SEARCH STREAMS BY DATABASE).

Three databases hold a tagged column each: one answers at once, one fails, one runs until its
statement is cancelled. The statements block their thread as a driver's do, and register the cancel
a driver registers (REQ-1905). Asked over HTTP (the streaming route behind the app's own thread and
transport layers), over MCP and in SQL."""

# Requirements: REQ-2282, REQ-1905, REQ-1882

from __future__ import annotations

import asyncio
import functools
import json
import threading
import time
from contextlib import aclosing
from types import SimpleNamespace
from collections.abc import Callable
from typing import Any

import pytest
from sqlglot import exp

from provisa.core import request_deadline
from provisa.pgwire.client_statement import ClientStatement
from provisa.entities.text import patterns as pl
from provisa.vector import by_source, name_vocabulary, text_runtime, text_search
from provisa.vector.by_source import Piece, Room, as_sources_finish
from tests.live_deadlines import end_those_left, live_deadlines

QUESTION = "late payment"
SECRET = 'relation "payroll.salaries" does not exist'
# A statement nothing cancels ends by itself after this long, and the test fails.
_RUNAWAY_S = 20.0


class Databases:
    """The three databases: the statements running on each, how many began, and how many were
    cancelled."""

    def __init__(self) -> None:
        self.running: set[str] = set()
        self.began: list[str] = []
        self.cancelled: list[str] = []
        self.slow_began = threading.Event()
        self.tables = {"quick_notes": "quick", "broken_notes": "broken", "slow_notes": "slow"}
        self.failure: Exception = RuntimeError(SECRET)
        self.kinds = {
            "quick": ("postgresql", {}),
            "broken": ("postgresql", {}),
            "slow": ("mysql", {}),
        }
        # The tables whose read the role is refused before it runs (its rights, the approval hook).
        self.refused: set[str] = set()
        # The sources whose read the role is refused as it runs.
        self.denied: set[str] = set()
        # The sources deleted from the model store, which this process's model still holds.
        self.deleted: set[str] = set()
        self.answers_at_once = False
        self.pipeline: Any = None
        # The names Provisa holds, as one model build read them (REQ-2282 KEYWORD SEARCH): none.
        self.names = name_vocabulary.HeldNames.of(pl.build([], [], []), {})

    def _wait_cancelled(self, source: str) -> None:
        ended = threading.Event()

        def cancel() -> None:
            self.cancelled.append(source)
            ended.set()

        self.running.add(source)
        try:
            with request_deadline.cancel_on_deadline(cancel):
                self.slow_began.set()
                assert ended.wait(_RUNAWAY_S), "the statement was never cancelled"
                raise RuntimeError("canceling statement due to user request")
        finally:
            self.running.discard(source)

    async def execute_sql_batch(
        self, sql: str, role: str, state: Any, buffered: bool, **sent: Any
    ) -> Any:
        if "search_text(" in sql:  # the call itself, not a read it makes
            return await self.pipeline(sql, role, state, buffered=buffered, **sent)
        source = next(s for t, s in self.tables.items() if t in sql)
        self.began.append(source)
        if source in self.denied:
            await asyncio.sleep(0.2)  # the store has answered by then
            raise PermissionError(SECRET)
        if self.answers_at_once:
            return SimpleNamespace(rows=[(1, "a late payment"), (2, "the payment")])
        if source == "slow":
            self._wait_cancelled(source)
        if source == "broken":
            raise self.failure
        return SimpleNamespace(rows=[(1, "a late payment"), (2, "the payment")])

    async def admit_read(self, sql: str, role: str, state: Any) -> None:
        if any(table in sql for table in self.refused):
            raise PermissionError(SECRET)

    async def source_kinds(self, _conn: Any, ids: Any) -> dict[str, tuple[str, dict]]:
        return {source: self.kinds[source] for source in ids if source not in self.deleted}

    def none_running(self) -> bool:
        ends = time.monotonic() + 5
        while (self.running or by_source.ROOM.taken) and time.monotonic() < ends:
            time.sleep(0.01)
        return not self.running and by_source.ROOM.taken == 0


class _Pool:
    def acquire(self) -> Any:
        class Held:
            async def __aenter__(self) -> object:
                return object()

            async def __aexit__(self, *exc: object) -> bool:
                return False

        return Held()


def _target(table_id: int, name: str, source: str) -> SimpleNamespace:
    return SimpleNamespace(
        table_id=table_id,
        domain_id="sales",
        table_name=name,
        column_name="body",
        source_id=source,
        schema_name="public",
        sections=False,
    )


@pytest.fixture
def databases(monkeypatch) -> Databases:
    from provisa.api import catalog_commands
    from provisa.api.mcp import column_state, tools
    from provisa.entities.text import scope
    from provisa.pgwire import _pipeline

    dbs = Databases()

    async def load_targets(_conn: Any) -> list[Any]:
        return [
            _target(n, name, source) for n, (name, source) in enumerate(dbs.tables.items(), start=1)
        ]

    async def declared_keys(_conn: Any, _ids: Any) -> dict[int, list[str]]:
        return {1: ["id"], 2: ["id"], 3: ["id"]}

    async def no_model(_state: Any) -> None:
        return None

    monkeypatch.setattr(scope, "load_targets", load_targets)
    monkeypatch.setattr(text_runtime, "declared_keys", declared_keys)

    async def no_library(_conn: Any) -> dict[str, dict[str, int]]:
        return {}

    monkeypatch.setattr(text_runtime, "library_tables", no_library)
    monkeypatch.setattr(text_runtime, "companion_store", lambda state: None)
    monkeypatch.setattr(column_state, "column_state", lambda gov, tid, col: "plain")
    monkeypatch.setattr(catalog_commands, "_role_governance", lambda state, role: None)
    monkeypatch.setattr(tools, "enabled_embedding_model", no_model)
    dbs.pipeline = _pipeline.execute_sql_batch
    monkeypatch.setattr(_pipeline, "execute_sql_batch", dbs.execute_sql_batch)
    monkeypatch.setattr(_pipeline, "admit_read", dbs.admit_read)
    monkeypatch.setattr(text_runtime, "source_kinds", dbs.source_kinds)

    async def held(_state: Any) -> name_vocabulary.HeldNames:
        return dbs.names

    monkeypatch.setattr(name_vocabulary, "held", held)
    return dbs


@pytest.fixture
def state(databases) -> Any:
    from provisa.core.builtin_commands import declared

    fn = next(f for f in declared() if f["name"] == "provisa.search_text")
    fn["visible_to"] = ["analyst"]
    names = list(databases.tables)
    context = SimpleNamespace(
        tables={
            n: SimpleNamespace(table_id=n, domain_id="sales", display_name=t, field_name=t)
            for n, t in enumerate(names, start=1)
        },
        physical_to_sql={(n, c): c for n in (1, 2, 3) for c in ("id", "body")},
    )
    return SimpleNamespace(
        model_db=_Pool(),
        # The build's registered tables: no entity view (REQ-2281, amended 2026-12-01) among them.
        tables=[],
        contexts={"analyst": context},
        schemas={"analyst": object(), "outsider": object()},
        tracked_functions={"provisa.search_text": fn},
        tracked_webhooks={},
        org_registry={},  # no model is built: an error names no physical table
        roles={
            "analyst": {
                "id": "analyst",
                "capabilities": ["catalog_read"],
                "domain_access": ["sales", "meta"],
            },
            "outsider": {"id": "outsider", "capabilities": [], "domain_access": ["sales"]},
        },
    )


def _limit(monkeypatch, seconds: float) -> None:
    monkeypatch.setenv("PROVISA_TEXT_SEARCH_TIME_LIMIT", str(seconds))


# -- one final answer: SQL and MCP ---------------------------------------------------------------


_CALL = f"select * from provisa.search_text('{QUESTION}')"


@pytest.fixture
async def searched_before(databases, state) -> None:
    """A process that has searched once. Its first search also imports what a search runs on and
    reads the dictionary of word forms: the process's own start, longer the busier the machine,
    and no part of the time a search is given. A test that times a search asks for this."""
    from provisa.pgwire.function_call import maybe_invoke_registered_function

    databases.answers_at_once = True
    assert await maybe_invoke_registered_function(ClientStatement(_CALL), "analyst", state)
    databases.answers_at_once = False
    assert databases.none_running() and databases.cancelled == []


_UNFINISHED = {
    "broken_notes": text_search.FAILED,
    "slow_notes": text_search.TOO_SLOW,
}


async def test_sql_gives_one_ranked_answer_within_the_limit(
    databases, state, searched_before, monkeypatch
):
    from provisa.pgwire.function_call import maybe_invoke_registered_function

    _limit(monkeypatch, 1)
    began = time.monotonic()
    result = await maybe_invoke_registered_function(ClientStatement(_CALL), "analyst", state)
    assert time.monotonic() - began < 5
    assert result is not None
    rows = [dict(zip(result.column_names, r)) for r in result.rows]
    assert [(r["table"], r["row_key"]) for r in rows if r["not_searched"] is None] == [
        ("quick_notes", "1"),
        ("quick_notes", "2"),
    ]
    assert {r["table"]: r["not_searched"] for r in rows if r["not_searched"]} == _UNFINISHED
    assert SECRET not in str(rows)
    assert databases.none_running() and databases.cancelled == ["slow"]


async def test_the_dictionary_is_read_before_the_time_limit_starts(databases, state, monkeypatch):
    """The first search of a process reads the dictionary of word forms: that read is the
    process's, not any database's, and is never counted against the time each database is given
    to answer."""
    from provisa.core.inflection import word_forms

    def slow_forms(word: str) -> tuple[str, ...]:
        time.sleep(0.6)  # a dictionary read for the first time, on a busy machine
        return word_forms(word)

    _limit(monkeypatch, 1)
    monkeypatch.setattr(text_search, "word_forms", slow_forms)
    text_search._forms.cache_clear()
    try:
        found = await text_runtime.search_as(state, "analyst", QUESTION, k=3)
    finally:
        text_search._forms.cache_clear()
    assert [h["row_key"] for h in found["hits"]] == ["1", "2"]
    assert {n["table"]: n["reason"] for n in found["not_searched"]} == _UNFINISHED
    assert databases.none_running()


async def test_the_mcp_tool_names_the_unfinished(databases, state, monkeypatch):
    from provisa.api.mcp.chat import _dispatch_tool

    _limit(monkeypatch, 1)
    found = await _dispatch_tool(
        state, "analyst", "search_text", {"question": QUESTION}, scope=None
    )
    assert [h["row_key"] for h in found["hits"]] == ["1", "2"]
    assert {n["table"]: n["reason"] for n in found["not_searched"]} == _UNFINISHED
    assert SECRET not in json.dumps(found)
    assert databases.none_running()


async def test_a_search_leaves_its_request_time_to_answer(
    databases, state, searched_before, monkeypatch
):
    _limit(monkeypatch, 60)
    with request_deadline.within(2) as deadline:
        found = await text_runtime.search_as(state, "analyst", QUESTION, k=3)
        assert not deadline.fired
    assert {n["table"]: n["reason"] for n in found["not_searched"]} == _UNFINISHED
    assert databases.none_running()


async def test_a_search_no_database_answers_fails(databases, state):
    with pytest.raises(text_search.SearchFailed) as failed:
        await text_runtime.search_as(
            state, "analyst", QUESTION, tables=frozenset({"broken_notes"}), k=3
        )
    assert SECRET not in str(failed.value)


async def test_a_read_the_role_is_refused_is_never_named(databases, state):
    databases.failure = PermissionError(SECRET)
    found = await text_runtime.search_as(
        state, "analyst", QUESTION, tables=frozenset({"quick_notes", "broken_notes"}), k=3
    )
    assert len(found["hits"]) == 2 and found["not_searched"] == []
    alone = await text_runtime.search_as(
        state, "analyst", QUESTION, tables=frozenset({"broken_notes"}), k=3
    )
    assert alone == {"hits": [], "not_searched": [], "corrected": []}


def test_the_limit_is_an_operator_setting():
    from provisa.core import settings_registry
    from provisa.core.settings_catalog import DECLARED

    setting = next(s for s in DECLARED if s.key == "search.text_time_limit")
    assert (setting.card, setting.unit, setting.effect) == ("limits", "seconds", "live")
    assert settings_registry.value(setting.key) == 30.0


# -- the streaming route --------------------------------------------------------------------------


class _Client:
    """One HTTP connection to the app: its request body, what it was sent, and its leaving."""

    def __init__(self, body: dict) -> None:
        self._body = json.dumps(body).encode()
        self._asked = False
        self.left = asyncio.Event()
        self.status = 0
        self.headers: dict[str, str] = {}
        self.raw = b""
        self.got = asyncio.Event()

    async def receive(self) -> dict:
        if not self._asked:
            self._asked = True
            return {"type": "http.request", "body": self._body, "more_body": False}
        await self.left.wait()
        return {"type": "http.disconnect"}

    async def send(self, message: Any) -> None:
        if message["type"] == "http.response.start":
            self.status = message["status"]
            self.headers = {k.decode(): v.decode() for k, v in message["headers"]}
        elif message["type"] == "http.response.body":
            self.raw += message.get("body", b"")
            self.got.set()
            if not message.get("more_body"):
                self.left.set()

    @property
    def messages(self) -> list[dict]:
        return [
            json.loads(part.removeprefix(b"data: ")) for part in self.raw.split(b"\n\n") if part
        ]

    async def until(self, count: int) -> None:
        async with asyncio.timeout(10):
            while len(self.messages) < count:
                self.got.clear()
                await self.got.wait()


@pytest.fixture
def app(state, monkeypatch) -> Any:
    """The route behind the layers the app serves it through."""
    from fastapi import FastAPI

    from provisa.api import app as app_module
    from provisa.api.data.endpoint_dev import router as sql_router
    from provisa.api.data.text_search_stream import router
    from provisa.api.middleware.request_transport import RequestTransportMiddleware
    from provisa.core.request_thread import RequestThreadMiddleware

    monkeypatch.setattr(app_module, "state", state)
    inner = FastAPI()
    inner.include_router(router)
    inner.include_router(sql_router)
    return RequestThreadMiddleware(RequestTransportMiddleware(inner))


def _ask(
    app: Any, body: dict, role: str = "analyst", path: str = "/data/sql/search_text"
) -> tuple[_Client, "asyncio.Task[None]"]:
    client = _Client(body)
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"data.example"),
            (b"content-type", b"application/json"),
            (b"x-provisa-role", role.encode()),
        ],
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", 8000),
        "state": {},
    }
    return client, asyncio.ensure_future(app(scope, client.receive, client.send))


async def test_each_source_is_sent_as_it_finishes_and_a_cancel_stops_the_rest(databases, app):
    client, request = _ask(app, {"question": QUESTION})
    await client.until(3)
    assert client.status == 200
    assert client.headers["content-type"].startswith("text/event-stream")
    start, *answered = client.messages
    assert start == {
        "type": "start",
        "sources": ["PostgreSQL 1", "PostgreSQL 2", "MySQL"],
        "rows": [],
    }
    by_name = {m["source"]: m for m in answered}
    assert set(by_name) == {"PostgreSQL 1", "PostgreSQL 2"}
    assert [r["row_key"] for r in by_name["PostgreSQL 1"]["rows"]] == ["1", "2"]
    (broken,) = by_name["PostgreSQL 2"]["rows"]
    assert broken["table"] == "broken_notes" and broken["not_searched"] == text_search.FAILED
    assert answered[-1]["remaining"] == ["MySQL"]
    assert SECRET.encode() not in client.raw
    # The slow database is still at it when the caller cancels.
    await asyncio.to_thread(databases.slow_began.wait, 5)
    assert databases.running == {"slow"}
    client.left.set()
    await asyncio.wait({request}, timeout=10)
    assert request.done()
    assert await asyncio.to_thread(databases.none_running)
    assert databases.cancelled == ["slow"]


class _Clock:
    """The search's clock: it stands still while ``turns`` sources answer, however long the machine
    takes, and has then moved on by ``then`` seconds. It is read once as the search begins and
    once before each wait for a source."""

    def __init__(self, turns: int, then: float) -> None:
        self._still = 1 + turns
        self._then = then
        self._read = 0

    def monotonic(self) -> float:
        self._read += 1
        return 0.0 if self._read <= self._still else self._then


async def test_the_stream_ends_with_the_request_time_naming_the_unfinished(
    databases, app, monkeypatch
):
    monkeypatch.setattr("provisa.core.limits.request_timeout_for", lambda transport: 60.0)
    monkeypatch.setattr(by_source, "time", _Clock(turns=2, then=60.0))
    client, request = _ask(app, {"question": QUESTION})
    await asyncio.wait_for(request, 30)
    *_, slow, done = client.messages
    assert slow["source"] == "MySQL" and slow["remaining"] == []
    assert [r["not_searched"] for r in slow["rows"]] == [text_search.TOO_SLOW]
    assert done == {"type": "done"}
    assert await asyncio.to_thread(databases.none_running)


async def test_a_request_time_over_before_the_first_message_is_one_timeout(
    databases, app, monkeypatch
):
    """The request's time ends as the search is being set up: the answer is the time-out alone, no
    database is asked, and no deadline of the search is left live."""
    kinds = databases.source_kinds
    before = live_deadlines()

    async def the_last_of_the_time(conn: Any, ids: Any) -> Any:
        deadline = request_deadline.current()
        assert deadline is not None
        deadline.spent()
        return await kinds(conn, ids)

    monkeypatch.setattr(text_runtime, "source_kinds", the_last_of_the_time)
    client, request = _ask(app, {"question": QUESTION})
    await asyncio.wait_for(request, 10)
    assert client.status == 504, client.raw
    (answer,) = client.messages
    assert answer["code"] == "data.query_timeout"
    assert databases.began == []
    assert end_those_left(before) == []


async def test_a_stream_no_database_answers_ends_in_an_error(databases, app):
    client, request = _ask(app, {"question": QUESTION, "tables": "broken_notes"})
    await asyncio.wait_for(request, 10)
    assert [m["type"] for m in client.messages] == ["start", "source", "error"]
    assert SECRET.encode() not in client.raw


def _payment_term(databases: Databases, state: Any) -> None:
    """The glossary term Payment, of the sales domain, and the analyst reading the glossary."""
    databases.names = name_vocabulary.HeldNames.of(
        pl.build([], [pl.GlossaryTerm(4, "Payment")], []), {4: {"sales"}}
    )
    state.roles["analyst"]["capabilities"].append("glossary_read")


async def test_the_stream_says_first_which_words_it_corrected(databases, app, state):
    """REQ-2282 KEYWORD SEARCH: a word close to a name the reader sees is searched for as that
    name too, and the start says so before any source answers."""
    _payment_term(databases, state)
    client, request = _ask(app, {"question": "late paymnet", "tables": "quick_notes"})
    await asyncio.wait_for(request, 10)
    start, quick, done = client.messages
    (said,) = start["rows"]
    assert (said["typed"], said["searched_as"]) == ("paymnet", "payment")
    assert said["row_key"] is None and said["not_searched"] is None
    assert [r["row_key"] for r in quick["rows"]] == ["1", "2"]
    assert all(r["typed"] is None for r in quick["rows"])
    assert done == {"type": "done"}


async def test_the_stream_corrects_to_no_term_the_reader_may_not_read(databases, app, state):
    _payment_term(databases, state)
    state.roles["analyst"]["capabilities"].remove("glossary_read")
    client, request = _ask(app, {"question": "late paymnet", "tables": "quick_notes"})
    await asyncio.wait_for(request, 10)
    start, *_ = client.messages
    assert start["rows"] == []
    assert b'"payment"' not in client.raw


async def test_a_source_whose_every_read_is_refused_is_not_named(databases, app):
    """Nothing sent tells of it, the numbering of those alike included."""
    databases.refused = {"broken_notes"}
    client, request = _ask(app, {"question": QUESTION, "tables": "quick_notes,broken_notes"})
    await asyncio.wait_for(request, 10)
    start, quick, done = client.messages
    assert start == {"type": "start", "sources": ["PostgreSQL"], "rows": []}
    assert (quick["source"], quick["remaining"]) == ("PostgreSQL", [])
    assert done == {"type": "done"}
    assert databases.began == ["quick"]
    assert b"broken" not in client.raw


async def test_a_source_with_one_read_refused_is_named_for_the_others(databases, app):
    databases.tables = {"quick_notes": "quick", "broken_notes": "quick"}
    databases.refused = {"quick_notes"}
    client, request = _ask(app, {"question": QUESTION})
    await asyncio.wait_for(request, 10)
    start, quick, _done = client.messages
    assert start["sources"] == ["PostgreSQL"]
    assert {r["table"] for r in quick["rows"]} == {"broken_notes"}


async def test_a_source_refused_once_the_search_began_is_named_no_more(databases, app):
    databases.failure = PermissionError(SECRET)
    client, request = _ask(app, {"question": QUESTION, "tables": "broken_notes"})
    await asyncio.wait_for(request, 10)
    assert [m["type"] for m in client.messages] == ["start", "done"]
    assert SECRET.encode() not in client.raw


async def test_an_error_after_the_start_is_redacted_as_any_other(databases, app, monkeypatch):
    """REQ-2087: the embedding service fails once the stream has begun."""
    import httpx

    from provisa.api.mcp import tools
    from provisa.vector import providers

    class Service:
        async def embed(self, texts: Any, model: Any) -> Any:
            httpx.Response(
                500, request=httpx.Request("POST", "http://embed.internal:8080/v1?key=abc")
            ).raise_for_status()

    async def model(_state: Any) -> Any:
        return SimpleNamespace(provider="held", id="m")

    monkeypatch.setattr(tools, "enabled_embedding_model", model)
    monkeypatch.setattr(providers, "get_provider", lambda name: Service())
    client, request = _ask(app, {"question": QUESTION})
    await asyncio.wait_for(request, 10)
    start, error = client.messages
    assert (start["type"], error["type"]) == ("start", "error")
    assert error["detail"].startswith("a source answered 500 Internal Server Error")
    assert b"embed.internal" not in client.raw and b"key=abc" not in client.raw


async def test_a_role_that_may_not_call_the_command_is_refused(databases, app):
    client, request = _ask(app, {"question": QUESTION}, role="outsider")
    await asyncio.wait_for(request, 10)
    assert client.status >= 400
    assert b"notes" not in client.raw and databases.began == []


async def test_a_source_deleted_since_the_model_was_built_is_left_out(databases, app):
    databases.deleted = {"broken"}
    client, request = _ask(app, {"question": QUESTION, "tables": "quick_notes,broken_notes"})
    await asyncio.wait_for(request, 10)
    assert client.status == 200, client.raw
    start, quick, done = client.messages
    assert start["sources"] == ["PostgreSQL"]
    assert (quick["source"], len(quick["rows"]), quick["remaining"]) == ("PostgreSQL", 2, [])
    assert done == {"type": "done"}
    assert databases.began == ["quick"]
    assert b"broken" not in client.raw


async def test_a_search_of_deleted_sources_alone_finds_nothing(databases, app):
    databases.deleted = set(databases.kinds)
    client, request = _ask(app, {"question": QUESTION})
    await asyncio.wait_for(request, 10)
    assert client.messages == [{"type": "start", "sources": [], "rows": []}, {"type": "done"}]
    assert databases.began == []


async def test_sql_leaves_out_a_source_deleted_since_the_model_was_built(databases, state):
    """search_as, the SQL form of the search, leaves a deleted source out as the stream does, the
    model that still holds it not rebuilt yet."""
    from provisa.pgwire.function_call import maybe_invoke_registered_function

    databases.deleted = {"broken"}
    sql = f"select * from provisa.search_text('{QUESTION}', 3, '', 'quick_notes,broken_notes')"
    result = await maybe_invoke_registered_function(ClientStatement(sql), "analyst", state)
    assert result is not None
    rows = [dict(zip(result.column_names, r)) for r in result.rows]
    assert [(r["table"], r["row_key"], r["not_searched"]) for r in rows] == [
        ("quick_notes", "1", None),
        ("quick_notes", "2", None),
    ]
    assert databases.began == ["quick"]


async def test_the_mcp_tool_leaves_out_a_source_deleted_since_the_model_was_built(databases, state):
    from provisa.api.mcp.chat import _dispatch_tool

    databases.deleted = {"broken"}
    found = await _dispatch_tool(
        state,
        "analyst",
        "search_text",
        {"question": QUESTION, "tables": ["quick_notes", "broken_notes"]},
        scope=None,
    )
    assert [(h["table"], h["row_key"]) for h in found["hits"]] == [
        ("quick_notes", "1"),
        ("quick_notes", "2"),
    ]
    assert found["not_searched"] == []
    assert databases.began == ["quick"]


async def test_sql_over_deleted_sources_alone_finds_nothing(databases, state):
    databases.deleted = set(databases.kinds)
    found = await text_runtime.search_as(state, "analyst", QUESTION, k=3)
    assert found == {"hits": [], "not_searched": [], "corrected": []}
    assert databases.began == []


# -- a column whose embeddings table does not stand yet ---------------------------------------------


@pytest.fixture
async def embeddings(databases, monkeypatch, tmp_path) -> Any:
    """A vector model, and the embedded store holding ``quick_notes``'s embeddings table alone:
    ``new_notes`` is tagged and its table is not made yet."""
    from provisa.api.mcp import tools
    from provisa.entities.runner import BrokerStore
    from provisa.federation.materialize_broker import get_broker
    from provisa.vector import providers
    from provisa.vector.text_embedding import Companion, Embedded, declare, write

    class Service:
        async def embed(self, texts: Any, model: Any) -> Any:
            return [[1.0, 0.0] for _ in texts]

    async def model(_state: Any) -> Any:
        return SimpleNamespace(provider="held", id="m")

    def address(*, source_id: str, schema_name: str, table_name: str) -> Any:
        return SimpleNamespace(schema=schema_name, table=table_name)

    broker = get_broker(str(tmp_path / "store.duckdb"))
    store = text_runtime.MaterializationStore(
        BrokerStore(SimpleNamespace(replica_address=address), broker, reason="test"),
        pgvector=False,
    )
    quick = Companion(1, "sales", "quick_notes", "body")
    await declare(store, quick)
    made = [("1", "h1", [1.0, 0.0]), ("2", "h2", [0.0, 1.0])]
    now = "2026-12-14 12:00:00"
    await write(store, quick, "m", Embedded(made, []), held=[], held_refused=[], now=now)
    databases.tables = {"quick_notes": "quick", "new_notes": "slow"}
    databases.answers_at_once = True
    monkeypatch.setattr(text_runtime, "companion_store", lambda state: store)
    monkeypatch.setattr(tools, "enabled_embedding_model", model)
    monkeypatch.setattr(providers, "get_provider", lambda name: Service())
    return store


#: What the store's own error of a table that is not there says.
_RAW = ("Catalog Error", "__body_embedding", "does not exist")


def _says_nothing_raw(text: str) -> None:
    assert not [part for part in _RAW if part in text]


async def test_the_stream_answers_from_the_embedded_columns_and_names_the_other(embeddings, app):
    client, request = _ask(app, {"question": QUESTION})
    await asyncio.wait_for(request, 10)
    start, *answered, done = client.messages
    assert start["sources"] == ["PostgreSQL", "MySQL"] and done == {"type": "done"}
    rows = {m["source"]: m["rows"] for m in answered}
    assert [(r["row_key"], r["ranked_by"]) for r in rows["PostgreSQL"]] == [
        ("1", "meaning+keyword"),
        ("2", "meaning+keyword"),
    ]
    assert [(r["table"], r["not_searched"]) for r in rows["MySQL"]] == [
        ("new_notes", text_search.NOT_READY)
    ]
    _says_nothing_raw(client.raw.decode())


async def test_the_search_pages_sql_answers_from_the_embedded_columns(embeddings, app):
    sql = f"select * from provisa.search_text('{QUESTION}')"
    client, request = _ask(app, {"sql": sql, "role": "analyst"}, path="/data/sql")
    await asyncio.wait_for(request, 10)
    assert client.status == 200, client.raw
    rows = json.loads(client.raw)["data"]["sql"]
    assert [r["row_key"] for r in rows if r["not_searched"] is None] == ["1", "2"]
    assert {r["table"]: r["not_searched"] for r in rows if r["not_searched"]} == {
        "new_notes": text_search.NOT_READY
    }
    _says_nothing_raw(client.raw.decode())


async def test_a_search_of_columns_none_of_which_is_embedded_yet_does_not_fail(embeddings, app):
    client, request = _ask(app, {"question": QUESTION, "tables": "new_notes"})
    await asyncio.wait_for(request, 10)
    assert [m["type"] for m in client.messages] == ["start", "source", "done"]
    (row,) = client.messages[1]["rows"]
    assert (row["table"], row["not_searched"]) == ("new_notes", text_search.NOT_READY)
    _says_nothing_raw(client.raw.decode())


@pytest.mark.parametrize("question", [QUESTION, "a b"])  # "a b": no word to search by keyword
async def test_a_column_not_ready_that_the_role_is_refused_is_never_named(
    databases, embeddings, state, question
):
    databases.denied = {"slow"}
    found = await text_runtime.search_as(state, "analyst", question, k=2)
    assert found["not_searched"] == []
    assert "new_notes" not in str(found)


async def test_a_store_error_over_a_standing_table_is_still_an_error(embeddings, state):
    """Only a table that is not there is a column not ready."""
    await embeddings.run(
        exp.Drop(tables=[embeddings.table("sales", "quick_notes__body_embedding")], kind="TABLE")
    )
    await embeddings.run(
        exp.Create(
            this=exp.Schema(
                this=embeddings.table("sales", "quick_notes__body_embedding"),
                expressions=[
                    exp.ColumnDef(this=exp.to_identifier("other"), kind=exp.DataType.build("TEXT"))
                ],
            ),
            kind="TABLE",
        )
    )
    with pytest.raises(text_search.SearchFailed, match=text_search.FAILED):
        await text_runtime.search_as(
            state, "analyst", QUESTION, tables=frozenset({"quick_notes"}), k=2
        )


# -- the parts ------------------------------------------------------------------------------------


def test_a_source_is_called_what_the_picker_calls_its_type():
    kinds = {
        "a-1": ("postgresql", {}),
        "a-2": ("graphql_remote", {"brand": "github"}),
        "a-3": ("postgresql", {}),
        "a-4": ("files", {"kaggle_owner": "o", "kaggle_ref": "r"}),
        "provisa-admin": ("postgresql", {}),
    }
    assert text_runtime.display_names(kinds) == {
        "a-1": "PostgreSQL 1",
        "a-2": "GitHub",
        "a-3": "PostgreSQL 2",
        "a-4": "Kaggle",
        "provisa-admin": "Provisa",
    }


async def test_a_sources_type_and_brand_are_read_from_the_model_store(tmp_path):
    from sqlalchemy import insert

    from provisa.core import schema_org
    from provisa.core.database import Database, create_engine_from_url

    store = Database(
        create_engine_from_url(f"sqlite+pysqlite:///{tmp_path / 'store.db'}"), name="search-names"
    )
    with store.engine.begin() as conn:
        schema_org.metadata.create_all(conn, tables=[schema_org.sources])
    async with store.acquire() as conn:
        for row in (
            {"id": "code", "type": "graphql_remote", "federation_hints": {"brand": "github"}},
            {"id": "crm", "type": "postgresql", "federation_hints": {}},
            {"id": "other", "type": "mysql", "federation_hints": {}},
            {"id": "gone", "type": "mysql", "federation_hints": {}, "retired": True},
        ):
            await conn.execute_core(insert(schema_org.sources).values(**row))
        assert await text_runtime.source_kinds(conn, ["code", "crm", "gone"]) == {
            "code": ("graphql_remote", {"brand": "github"}),
            "crm": ("postgresql", {}),
        }


async def test_a_source_holds_only_its_own_places(monkeypatch):
    """With room for two of a source and three in all, a source with five waiting columns leaves
    another's column its place, and never reads more than two at once."""
    monkeypatch.setattr(by_source, "ROOM", Room(2, 3))
    lock = threading.Lock()
    inside = {"crowd": 0, "most": 0}
    release = threading.Event()
    # Two of the crowd are reading: the other source answers only then, so its answer cannot
    # release the first before a second thread has started.
    two_inside = threading.Event()

    async def crowd() -> None:
        with lock:
            inside["crowd"] += 1
            inside["most"] = max(inside["most"], inside["crowd"])
            if inside["crowd"] == 2:
                two_inside.set()
        assert release.wait(10)
        with lock:
            inside["crowd"] -= 1

    async def alone() -> str:
        assert two_inside.wait(10)
        return "answered"

    pieces = [*(Piece("crowd", crowd) for _ in range(5)), Piece("alone", alone)]
    finished = []
    async with aclosing(as_sources_finish(pieces, 10)) as answers:
        async for answer in answers:
            finished.append(answer.source)
            release.set()
    assert finished == ["alone", "crowd"]
    assert inside["most"] == 2


async def test_a_waiting_column_never_starts_after_a_cancel(monkeypatch):
    monkeypatch.setattr(by_source, "ROOM", Room(1, 1))
    began = []
    ended = threading.Event()

    async def held() -> None:
        began.append("held")
        with request_deadline.cancel_on_deadline(ended.set):
            assert ended.wait(_RUNAWAY_S)

    async def quick() -> None:
        began.append("quick")

    async with aclosing(
        as_sources_finish([Piece("a", quick), Piece("b", held), Piece("b", held)], 10)
    ) as answers:
        assert (await anext(answers)).source == "a"
    ends = time.monotonic() + 5
    while by_source.ROOM.taken and time.monotonic() < ends:
        await asyncio.sleep(0.01)
    assert by_source.ROOM.taken == 0
    assert began.count("held") <= 1


async def test_a_search_begun_after_its_request_time_leaves_no_deadline_live():
    """No column is asked for, and none has a deadline left live."""
    began = []

    async def column() -> None:
        began.append("column")

    before = live_deadlines()
    with request_deadline.within(30) as deadline:
        deadline.spent()
        with pytest.raises(TimeoutError) as failed:
            async with aclosing(
                as_sources_finish([Piece("a", column), Piece("b", column)], 10)
            ) as (answers):
                await anext(answers)
    # ``failed`` holds the search's frames, and so each of its deadlines, for this to find.
    assert end_those_left(before) == [], failed
    assert began == [] and by_source.ROOM.taken == 0


async def test_a_request_that_ends_as_its_columns_are_asked_for_asks_for_no_more(monkeypatch):
    with request_deadline.within(30) as deadline:

        class EndsTheRequest(Room):
            def ask(self, *asked: Any) -> None:
                super().ask(*asked)
                deadline.expire("the client disconnected")

        monkeypatch.setattr(by_source, "ROOM", EndsTheRequest(2, 3))
        began = []

        async def column(name: str) -> None:
            began.append(name)
            ended = threading.Event()
            with request_deadline.cancel_on_deadline(ended.set):
                assert ended.wait(_RUNAWAY_S)

        before = live_deadlines()
        pieces = [Piece(name, functools.partial(column, name)) for name in ("a", "b")]
        with pytest.raises(TimeoutError) as failed:
            async with aclosing(as_sources_finish(pieces, 10)) as answers:
                await anext(answers)
        assert end_those_left(before) == [], failed
    assert "b" not in began and by_source.ROOM.taken == 0


def test_a_request_that_ends_early_ends_the_tighter_budget_inside_it():
    """A role's own statement limit binds a budget inside the request's, and its statement's cancel
    there: a client that leaves stops that statement too."""
    cancels: list[int] = []
    with request_deadline.within(30) as outer, request_deadline.within(10) as inner:
        assert inner is not outer
        with pytest.raises(TimeoutError):
            with request_deadline.cancel_on_deadline(lambda: cancels.append(1)):
                outer.expire("the client disconnected")
        assert inner.fired
    assert cancels == [1]


async def _search_as(org: str, pieces: list[Piece], seconds: float) -> list[Any]:
    from provisa.core.request_context import current_org

    current_org.set(org)
    async with aclosing(as_sources_finish(pieces, seconds)) as answers:
        return [answer async for answer in answers]


async def test_another_org_gets_places_while_one_holds_them_all(monkeypatch):
    """Two orgs share the room: the first, alone, takes every place with slow columns; the second
    then gets places at once and answers, while the first still holds what it took."""
    monkeypatch.setattr(by_source, "ROOM", Room(4, 4))
    lock = threading.Lock()
    inside = {"slow": 0, "most": 0}
    full = threading.Event()
    release = threading.Event()

    async def slow() -> None:
        with lock:
            inside["slow"] += 1
            inside["most"] = max(inside["most"], inside["slow"])
            if inside["slow"] == 4:
                full.set()
        assert release.wait(10)
        with lock:
            inside["slow"] -= 1

    async def quick() -> str:
        return "answered"

    first = asyncio.create_task(
        _search_as("first-org", [Piece(f"db{n}", slow) for n in range(6)], 10)
    )
    try:
        assert await asyncio.to_thread(full.wait, 5), "the org alone never took every place"
        began = time.monotonic()
        answers = await _search_as("second-org", [Piece("crm", quick), Piece("erp", quick)], 2)
        took = time.monotonic() - began
        assert [sorted(a.answered.values()) for a in answers] == [["answered"], ["answered"]]
        assert [a.unfinished for a in answers] == [[], []]
        assert took < 1.5
        assert not release.is_set()
    finally:
        release.set()
        await first
    assert inside["most"] == 4


def test_a_place_freed_goes_to_the_org_holding_fewest():
    """With the room full, an org below its share enters at once; past its share it waits, and the
    places freed go to the org holding fewest until the shares are even."""
    room = Room(10, 4)
    started: list[str] = []

    def start(org: str) -> Callable[[], None]:
        return lambda: started.append(org)

    for _ in range(6):
        room.ask("a", ("a", None, "db"), start("a"))
    assert started == ["a"] * 4
    room.ask("b", ("b", None, "db"), start("b"))
    room.ask("b", ("b", None, "db"), start("b"))
    room.ask("b", ("b", None, "db"), start("b"))
    # Its share of four between two orgs is two: those two start at once, the third waits.
    assert started == ["a"] * 4 + ["b"] * 2
    for _ in range(2):
        room.leave("a", ("a", None, "db"))
    # Four inside, a still past its share: the places freed go to nobody yet.
    assert started == ["a"] * 4 + ["b"] * 2
    room.leave("a", ("a", None, "db"))
    # Three inside, a holding one and b two: the free place goes to a, holding fewest.
    assert started == ["a"] * 4 + ["b"] * 2 + ["a"]
    room.leave("b", ("b", None, "db"))
    # Even again at two each: the place b freed goes to b's waiting column, holding fewest.
    assert started == ["a"] * 4 + ["b"] * 2 + ["a", "b"]
    assert room.taken == 4
