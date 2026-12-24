# Copyright (c) 2026 Kenneth Stott
# Canary: c2a7e6d4-81f3-4b59-a0de-6f3b9714e5c8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The lookups one reply of Polly's model asks for run at the same time (REQ-2470, part 1), on
every vendor path. The tools are faked to block their thread, as a statement does (REQ-1882): on
one event loop they would run one after another."""

import asyncio
import json
import threading
import time
from types import SimpleNamespace

import pytest

from provisa.api.mcp import chat as chat_mod
from provisa.api.mcp import polly_lookups, tool_commands
from provisa.core import request_deadline
from provisa.core.builtin_commands import declared
from provisa.core.connection_loop import run_on_own_thread
from provisa.security import selected_domains
from tests.unit.test_mcp_chat import (  # the chat's fakes, and the key its vendor is configured with
    _a_configured_vendor_key,  # noqa: F401  (autouse fixture: the readiness check needs a key)
    _block,
    _install_fake_aisuite,
    _install_fake_anthropic,
    _state,
)

# How long a test waits for what it says happens; never how long anything takes.
SOON = 20.0
CHANGE = "discover_relationships"


def look(tag, **args):
    return ("list_tables", {"schema": tag, **args})


@pytest.fixture(params=["anthropic", "openai"])
def ask(request, monkeypatch):
    """A turn whose first model reply asks for the calls given and whose second answers; with the
    messages each model call was sent."""

    def _ask(*calls, **kwargs):
        if request.param == "anthropic":
            rounds = [
                SimpleNamespace(
                    content=[
                        _block(type="tool_use", name=n, input=a, id=f"t{i}")
                        for i, (n, a) in enumerate(calls)
                    ],
                    stop_reason="tool_use",
                ),
                SimpleNamespace(
                    content=[_block(type="text", text="Here it is.")], stop_reason="end_turn"
                ),
            ]
            holder = _install_fake_anthropic(monkeypatch, rounds)
        else:

            async def _vendor(_state):
                return "openai"

            async def _model(_state):
                return "gpt-x"

            async def _routing(_state, _vendor, _model):
                return "openai:gpt-x", {"openai": {"api_key": "k"}}

            async def _ready(_state):
                return True, ""

            monkeypatch.setattr(chat_mod, "_resolve_vendor", _vendor)
            monkeypatch.setattr(chat_mod, "_resolve_model", _model)
            monkeypatch.setattr(chat_mod, "_resolve_aisuite_routing", _routing)
            monkeypatch.setattr(chat_mod, "_llm_configured", _ready)
            asked = [
                SimpleNamespace(
                    id=f"t{i}", function=SimpleNamespace(name=n, arguments=json.dumps(a))
                )
                for i, (n, a) in enumerate(calls)
            ]
            rounds = [
                SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            message=SimpleNamespace(content=None, tool_calls=asked),
                            finish_reason="tool_calls",
                        )
                    ]
                ),
                SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            message=SimpleNamespace(content="Here it is.", tool_calls=None),
                            finish_reason="stop",
                        )
                    ]
                ),
            ]
            holder = _install_fake_aisuite(monkeypatch, rounds)
        turn = chat_mod.run_chat(
            _state(), "analyst", [{"role": "user", "content": "compare them"}], **kwargs
        )

        def told():
            """The tool results the model was given, in order, as (id, content)."""
            made = (holder["client"].messages if "client" in holder else holder["provider"]).calls
            found = []
            for m in made[1]["messages"]:
                if m["role"] == "tool":
                    found.append((m["tool_call_id"], m["content"]))
                elif isinstance(m["content"], list):
                    found += [
                        (b["tool_use_id"], b["content"])
                        for b in m["content"]
                        if isinstance(b, dict) and b.get("type") == "tool_result"
                    ]
            return found

        return turn, told

    return _ask


@pytest.fixture
def tools(monkeypatch):
    """Fakes every tool's body with ``work(name, args)``, which blocks the thread it runs on."""

    def _fake(work):
        async def _dispatch(_state, _role, name, args, **_kw):
            return work(name, args)

        monkeypatch.setattr(chat_mod, "_dispatch_tool", _dispatch)

    return _fake


def strip(events):
    """The tool strip's events: which call began, which ended, and how."""
    return [
        (e["type"], e["id"], *([e["is_error"]] if e["type"] == "tool_result" else []))
        for e in events
        if e["type"] in ("tool_use", "tool_result")
    ]


async def test_three_slow_lookups_take_the_time_of_the_slowest(ask, tools):
    spans = {}

    def _work(_name, args):
        began = time.monotonic()
        time.sleep(args["seconds"])
        spans[args["schema"]] = began, time.monotonic()
        return args["schema"]

    tools(_work)
    turn, told = ask(look("a", seconds=0.9), look("b", seconds=0.6), look("c", seconds=0.3))
    events = [e async for e in turn]
    took = max(end for _, end in spans.values()) - min(began for began, _ in spans.values())
    assert 0.9 <= took < 1.8  # one after another they take 1.8 or more
    # Each start and each end reaches the browser, the first to end first; the model is given the
    # results in the order it asked.
    assert strip(events) == [
        ("tool_use", "t0"),
        ("tool_use", "t1"),
        ("tool_use", "t2"),
        ("tool_result", "t2", False),
        ("tool_result", "t1", False),
        ("tool_result", "t0", False),
    ]
    assert told() == [("t0", '"a"'), ("t1", '"b"'), ("t2", '"c"')]


async def test_they_run_together_on_the_request_s_own_loop(ask, tools):
    """As a chat request is served: a connection loop, whose executor runs work inline."""
    met = threading.Barrier(3)
    tools(lambda _name, args: (met.wait(SOON), args["schema"])[1])
    turn, told = ask(look("a"), look("b"), look("c"))

    async def _served():
        return [e async for e in turn]

    events = await asyncio.wrap_future(run_on_own_thread(_served, name="a chat request"))
    assert [e[2] for e in strip(events) if e[0] == "tool_result"] == [False] * 3
    assert told() == [("t0", '"a"'), ("t1", '"b"'), ("t2", '"c"')]


async def test_no_more_than_the_fixed_number_run_at_once(ask, tools):
    lock, inside, most = threading.Lock(), 0, 0
    full = threading.Barrier(polly_lookups.AT_ONCE)

    def _work(_name, args):
        nonlocal inside, most
        with lock:
            inside += 1
            most = max(most, inside)
        full.wait(SOON)
        with lock:
            inside -= 1
        return args["schema"]

    tools(_work)
    count = polly_lookups.AT_ONCE * 2
    turn, told = ask(*(look(str(i)) for i in range(count)))
    events = [e async for e in turn]
    assert most == polly_lookups.AT_ONCE
    assert len(strip(events)) == 2 * count
    assert told() == [(f"t{i}", f'"{i}"') for i in range(count)]


async def test_a_tool_that_changes_something_runs_alone_in_its_order(ask, tools):
    lock, log = threading.Lock(), []

    def _work(name, args):
        tag = args.get("schema", name)
        with lock:
            log.append(("began", tag))
        time.sleep(0.05)
        with lock:
            log.append(("ended", tag))
        return tag

    tools(_work)
    turn, told = ask(look("a"), look("b"), (CHANGE, {}), (CHANGE, {}), look("c"), look("d"))
    async for _ in turn:
        pass
    assert {tag for _, tag in log[:4]} == {"a", "b"}
    assert log[4:8] == [("began", CHANGE), ("ended", CHANGE)] * 2
    assert {tag for _, tag in log[8:]} == {"c", "d"}
    assert [i for i, _ in told()] == ["t0", "t1", "t2", "t3", "t4", "t5"]


async def test_one_that_fails_says_why_and_the_others_finish(ask, tools):
    def _work(_name, args):
        if args["schema"] == "b":
            raise ValueError("no such schema")
        return args["schema"]

    tools(_work)
    turn, told = ask(look("a"), look("b"), look("c"))
    ends = {e[1]: e[2] for e in strip([e async for e in turn]) if e[0] == "tool_result"}
    assert ends == {"t0": False, "t1": True, "t2": False}
    assert told() == [("t0", '"a"'), ("t1", "Error: no such schema"), ("t2", '"c"')]


async def test_a_name_that_is_no_tool_is_refused_and_the_others_finish(ask, monkeypatch):
    dispatch = chat_mod._dispatch_tool

    async def _dispatch(state, role, name, args, **kw):
        if name == "list_tables":
            return args["schema"]
        return await dispatch(state, role, name, args, **kw)

    monkeypatch.setattr(chat_mod, "_dispatch_tool", _dispatch)
    turn, told = ask(look("a"), ("made_up", {}), look("b"))
    async for _ in turn:
        pass
    assert told() == [("t0", '"a"'), ("t1", "Error: unknown tool 'made_up'"), ("t2", '"b"')]


async def test_each_works_within_the_turn_s_domains_and_the_mcp_timeout(ask, tools):
    seen = []

    def _work(_name, args):
        deadline = request_deadline.current()
        seen.append((selected_domains.current(), deadline.transport, deadline.timeout))
        return args["schema"]

    tools(_work)
    turn, _ = ask(look("a"), look("b"), domains=["meta"])
    async for _ in turn:
        pass
    from provisa.core.limits import request_timeout_for

    assert seen == [(frozenset({"meta"}), "mcp", request_timeout_for("mcp"))] * 2


async def test_what_a_lookup_shows_reaches_the_browser_and_not_the_model(ask, tools):
    tools(lambda _n, a: {"rows": 1, "artifact": {"kind": "file", "name": a["schema"]}})
    turn, told = ask(look("a"), look("b"))
    events = [e async for e in turn]
    for i, event in enumerate(events):
        if event["type"] == "artifact":  # each just before its own call's end
            assert events[i + 1]["id"] == {"a": "t0", "b": "t1"}[event["name"]]
    assert sum(e["type"] == "artifact" for e in events) == 2
    assert [json.loads(content) for _, content in told()] == [{"rows": 1}] * 2


class _Statements:
    """Statements that run until their driver's cancel ends them."""

    def __init__(self, count):
        self.running = threading.Barrier(count + 1)
        self.over = threading.Semaphore(0)
        self.began = []

    def work(self, _name, args):
        self.began.append(args["schema"])
        cancelled = threading.Event()
        try:
            with request_deadline.cancel_on_deadline(cancelled.set):
                self.running.wait(SOON)
                assert cancelled.wait(SOON), "the statement was never cancelled"
        finally:
            if cancelled.is_set():
                self.over.release()

    def all_over(self, count):
        return all(self.over.acquire(timeout=SOON) for _ in range(count))


async def test_stopping_the_answer_stops_them_all(ask, tools):
    n = polly_lookups.AT_ONCE
    statements = _Statements(n)
    tools(statements.work)
    turn, _ = ask(*(look(str(i)) for i in range(n + 1)))

    async def _read():
        async for _ in turn:
            pass

    reading = asyncio.create_task(_read())
    await asyncio.to_thread(statements.running.wait, SOON)
    reading.cancel()  # as Starlette cancels the response of a client that left
    with pytest.raises(asyncio.CancelledError):
        await reading
    assert await asyncio.to_thread(statements.all_over, n)
    assert len(statements.began) == n  # the one still waiting for its turn never began


async def test_an_answer_closed_between_two_events_stops_them_too(ask, tools):
    statements = _Statements(2)
    tools(statements.work)
    turn, _ = ask(look("a"), look("b"))
    began = 0
    async for event in turn:
        began += event["type"] == "tool_use"
        if began == 2:
            break
    await asyncio.to_thread(statements.running.wait, SOON)
    await turn.aclose()
    assert await asyncio.to_thread(statements.all_over, 2)


async def test_a_lookup_that_waits_on_its_own_loop_is_stopped(ask, monkeypatch):
    waiting, over = threading.Barrier(3), threading.Semaphore(0)

    async def _dispatch(*_a, **_kw):
        waiting.wait(SOON)
        try:
            await asyncio.Event().wait()
        finally:
            over.release()

    monkeypatch.setattr(chat_mod, "_dispatch_tool", _dispatch)
    turn, _ = ask(look("a"), look("b"))

    async def _read():
        async for _ in turn:
            pass

    reading = asyncio.create_task(_read())
    await asyncio.to_thread(waiting.wait, SOON)
    reading.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reading
    assert await asyncio.to_thread(lambda: all(over.acquire(timeout=SOON) for _ in range(2)))


# -- the table -----------------------------------------------------------------------------------


def test_the_build_is_refused_for_a_tool_not_said_to_only_read_or_not():
    names = set(chat_mod._TOOL_NAMES)
    polly_lookups.check(names)
    with pytest.raises(RuntimeError, match="only read or not.*a_new_tool"):
        polly_lookups.check(names | {"a_new_tool"})
    with pytest.raises(RuntimeError, match="does not have.*refresh_mv"):
        polly_lookups.check(names - {"refresh_mv"})


def test_a_tool_that_only_reads_calls_a_command_that_is_a_query():
    kinds = {c["name"]: c["kind"] for c in declared()}
    shared = tool_commands.COMMAND_OF.keys() & polly_lookups.ONLY_READS.keys()
    assert {"run_table_profile", "search_catalog"} <= shared
    for tool in shared:
        reads = kinds[tool_commands.COMMAND_OF[tool]] == "query"
        assert polly_lookups.ONLY_READS[tool] is reads, tool
