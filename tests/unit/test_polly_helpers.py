# Copyright (c) 2026 Kenneth Stott
# Canary: 71f0a9c3-5e2d-4b86-8d17-c4e96b02fa35
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Independent parts of a request to Polly run at once and the plan shows each (REQ-2470, parts 2
to 5), on every vendor path: a named lookup for each, or a helper for each. The models are faked by
what they are asked: concurrent helpers take their replies in no fixed order."""

import asyncio
import json
import threading
import time
from types import SimpleNamespace

import pytest

from provisa.api.mcp import chat as chat_mod
from provisa.api.mcp import polly_helpers, polly_lookups
from provisa.api.mcp.polly_usage import Usage
from provisa.core import request_deadline
from provisa.core.connection_loop import run_on_own_thread
from provisa.security import llm_budget, selected_domains
from tests.unit.test_mcp_chat import (  # the chat's fakes, and the key its vendor is configured with
    _a_configured_vendor_key,  # noqa: F401  (autouse fixture: the readiness check needs a key)
    _block,
    _FakeStream,
    _state,
)

# How long a test waits for what it says happens; never how long anything takes.
SOON = 20.0
QUESTION = "show pets, vets and users"
USED = {"input": 100, "output": 10}  # what every faked model call reports


def sql(part, table=None):
    return ("run_sql", {"sql": f"SELECT * FROM s.{table or part.lower()}", "part": part})


def helpers(*names):
    return ("run_helpers", {"parts": [{"part": n, "task": f"find {n}"} for n in names]})


class Model:
    """The vendor's model: ``replies`` gives each conversation's replies, as (text, calls), by its
    first message. A reply may be a function, called on the thread that asked."""

    def __init__(self, replies):
        self._replies = replies
        self._lock = threading.Lock()
        self.asked = []  # each call: (conversation, tool names, messages, system)

    def reply(self, conversation, tools, messages, system):
        with self._lock:
            n = sum(c == conversation for c, *_ in self.asked)
            self.asked.append((conversation, tools, messages, system))
        said = self._replies[conversation][n]
        return n, said() if callable(said) else said

    def calls(self, conversation):
        return [c for c in self.asked if c[0] == conversation]


def _text(content):
    return content if isinstance(content, str) else content[0]["text"]


@pytest.fixture(params=["anthropic", "openai"])
def ask(request, monkeypatch):
    """A turn that asks QUESTION of a model which replies as given; with that model."""

    def _anthropic(model):
        def _stream(**kw):
            said = kw["messages"]
            n, (text, calls) = model.reply(
                _text(said[0]["content"]),
                {t["name"] for t in kw["tools"]},
                said,
                kw["system"][0]["text"],
            )
            content = [_block(type="text", text=text)] if text else []
            content += [
                _block(type="tool_use", name=name, input=args, id=f"t{n}_{i}")
                for i, (name, args) in enumerate(calls)
            ]
            return _FakeStream(
                SimpleNamespace(
                    content=content,
                    stop_reason="tool_use" if calls else "end_turn",
                    usage=SimpleNamespace(
                        input_tokens=USED["input"],
                        output_tokens=USED["output"],
                        cache_read_input_tokens=0,
                        cache_creation_input_tokens=0,
                    ),
                )
            )

        import anthropic

        client = SimpleNamespace(messages=SimpleNamespace(stream=_stream))
        monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda **_k: client)

    def _openai(model):
        def _create(_model_name, messages, tools=(), **_kw):
            n, (text, calls) = model.reply(
                _text(messages[1]["content"]),
                {t["function"]["name"] for t in tools},
                messages[1:],
                _text(messages[0]["content"]),
            )
            message = SimpleNamespace(
                content=text or None,
                tool_calls=[
                    SimpleNamespace(
                        id=f"t{n}_{i}",
                        function=SimpleNamespace(name=name, arguments=json.dumps(args)),
                    )
                    for i, (name, args) in enumerate(calls)
                ],
            )
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=message, finish_reason="tool_calls" if calls else "stop"
                    )
                ],
                usage=SimpleNamespace(
                    prompt_tokens=USED["input"], completion_tokens=USED["output"], cost=0.01
                ),
            )

        async def _said(value):
            return value

        from aisuite.provider import ProviderFactory

        provider = SimpleNamespace(chat_completions_create=_create)
        monkeypatch.setattr(ProviderFactory, "create_provider", staticmethod(lambda *_a: provider))
        routing = "openai:gpt-x", {"openai": {"api_key": "k"}}
        monkeypatch.setattr(chat_mod, "_resolve_vendor", lambda _s: _said("openai"))
        monkeypatch.setattr(chat_mod, "_resolve_model", lambda _s: _said("gpt-x"))
        monkeypatch.setattr(chat_mod, "_resolve_aisuite_routing", lambda *_a: _said(routing))
        monkeypatch.setattr(chat_mod, "_llm_configured", lambda _s: _said((True, "")))

    def _ask(replies, state=None, **kwargs):
        model = Model(replies)
        (_anthropic if request.param == "anthropic" else _openai)(model)
        turn = chat_mod.run_chat(
            state or _state(), "analyst", [{"role": "user", "content": QUESTION}], **kwargs
        )
        return turn, model

    _ask.vendor = request.param
    return _ask


@pytest.fixture
def tools(monkeypatch):
    """Fakes every tool's body with ``work(name, args)``, which blocks the thread it runs on."""

    def _fake(work):
        async def _dispatch(_state, _role, name, args, **_kw):
            return work(name, args)

        monkeypatch.setattr(chat_mod, "_dispatch_tool", _dispatch)

    return _fake


def rows(n):
    return {"rows": [[1]] * n, "row_count": n, "total_rows": n, "truncated": False}


def plans(events):
    return [e["steps"] for e in events if e["type"] == "plan"]


def last(events):
    return {s["text"]: s for s in plans(events)[-1]}


def results(model, conversation=QUESTION, call=1):
    """The tool results the model was given at its ``call``-th reply, by call id."""
    found = {}
    for m in model.calls(conversation)[call][2]:
        if m["role"] == "tool":
            found[m["tool_call_id"]] = m["content"]
        elif isinstance(m["content"], list):
            found |= {
                b["tool_use_id"]: b["content"]
                for b in m["content"]
                if isinstance(b, dict) and b.get("type") == "tool_result"
            }
    return found


DONE = ("Here they are.", [])


# -- parts one lookup answers ---------------------------------------------------------------------


async def test_named_lookups_are_shown_running_together_each_with_its_own_end(ask, tools):
    """The maintainer's case of 2026-12-24: pets, vets and users are three parts, run apart."""
    met = threading.Barrier(3)
    count = {"s.pets": 7, "s.vets": 4, "s.users": 10}
    wait = {"s.pets": 0.4, "s.vets": 0.0, "s.users": 0.2}

    def _work(_name, args):
        table = args["sql"].split()[-1]
        met.wait(SOON)
        time.sleep(wait[table])
        return rows(count[table])

    tools(_work)
    turn, _ = ask({QUESTION: [("", [sql("Pets"), sql("Vets"), sql("Users")]), DONE]})
    events = [e async for e in turn]
    seen = [{s["text"]: s["status"] for s in steps} for steps in plans(events)]
    assert {"Pets": "running", "Vets": "running", "Users": "running"} in seen
    # Each ends on its own, the quickest first.
    assert [list(s.values()).count("done") for s in seen][-3:] == [1, 2, 3]
    assert seen[-3]["Vets"] == "done" and seen[-1]["Pets"] == "done"
    assert {n: s["rows"] for n, s in last(events).items()} == {"Pets": 7, "Vets": 4, "Users": 10}
    assert last(events)["Pets"]["seconds"] >= 0.4 > last(events)["Vets"]["seconds"]


async def test_a_named_lookup_that_fails_fails_its_part_only(ask, tools):
    def _work(_name, args):
        if "vets" in args["sql"]:
            raise ValueError("no such table")
        return rows(2)

    tools(_work)
    turn, _ = ask(
        {QUESTION: [("", [sql("Pets"), sql("Vets")]), ("", [sql("Vets", "doctors")]), DONE]}
    )
    events = [e async for e in turn]
    failed = [s for steps in plans(events) for s in steps if s["status"] == "failed"]
    assert failed[0]["text"] == "Vets" and "no such table" in failed[0]["result"]
    # Asked again under its name, it runs in its own place and ends well.
    assert [(s["text"], s["status"]) for s in plans(events)[-1]] == [
        ("Pets", "done"),
        ("Vets", "done"),
    ]


async def test_a_part_of_two_lookups_ends_with_its_last(ask, tools):
    tools(lambda _name, args: rows(3))
    turn, _ = ask({QUESTION: [("", [sql("Pets"), sql("Pets", "cats"), sql("Vets")]), DONE]})
    events = [e async for e in turn]
    assert {n: s["rows"] for n, s in last(events).items()} == {"Pets": 6, "Vets": 3}
    assert all(len(steps) == 2 for steps in plans(events))


async def test_one_line_of_work_shows_no_plan(ask, tools):
    tools(lambda _name, args: rows(3))
    turn, _ = ask({QUESTION: [("", [sql("Pets")]), DONE]})
    assert plans([e async for e in turn]) == []


async def test_a_step_restated_keeps_its_time_and_the_plan_its_other_steps(ask, tools):
    tools(lambda _name, args: rows(3))
    steps = [
        {"text": "Pets", "status": "running"},
        {"text": "Vets", "status": "running"},
        {"text": "Chart them", "status": "pending"},
    ]
    closed = [{"text": t["text"], "status": "done", "result": "ok"} for t in steps]
    turn, _ = ask(
        {
            QUESTION: [
                ("", [("show_plan", {"steps": steps}), sql("Pets"), sql("Vets")]),
                ("Here.", [("show_plan", {"steps": closed})]),
            ]
        }
    )
    events = [e async for e in turn]
    assert [s["text"] for s in plans(events)[-1]] == ["Pets", "Vets", "Chart them"]
    assert last(events)["Pets"]["rows"] == 3 and "seconds" in last(events)["Vets"]
    assert "seconds" not in last(events)["Chart them"]


# -- helpers --------------------------------------------------------------------------------------


def found(name, table="pets"):
    """A helper's replies: one lookup, then its finding."""
    return [
        ("", [("run_sql", {"sql": f"SELECT 1 FROM s.{table}"})]),
        (f"**{name} is found.**\n\n| a |\n|---|\n| 1 |", []),
    ]


async def test_helpers_work_at_the_same_time_on_the_request_s_own_loop(ask, tools):
    """As a chat request is served: a connection loop, whose executor runs work inline."""
    met = threading.Barrier(3)
    tools(lambda _name, args: (met.wait(SOON), rows(1))[1])
    turn, model = ask(
        {
            QUESTION: [("", [helpers("Sales", "Returns", "Complaints")]), DONE],
            **{f"find {n}": found(n) for n in ("Sales", "Returns", "Complaints")},
        }
    )

    async def _served():
        return [e async for e in turn]

    events = await asyncio.wrap_future(run_on_own_thread(_served, name="a chat request"))
    running = {"Sales": "running", "Returns": "running", "Complaints": "running"}
    assert running in [{s["text"]: s["status"] for s in steps} for steps in plans(events)]
    assert {n: (s["status"], s["result"]) for n, s in last(events).items()} == {
        n: ("done", f"{n} is found.") for n in running
    }
    assert all("seconds" in s for s in last(events).values())
    # Polly is given each result with the query behind it, in the order she gave the parts out.
    told = json.loads(results(model)["t0_0"])
    assert [t["part"] for t in told] == ["Sales", "Returns", "Complaints"]
    assert told[0]["queries"] == ["SELECT 1 FROM s.pets"] and "| 1 |" in told[0]["result"]
    # The strip can tell their calls apart, though the vendor numbers each conversation alike.
    uses = [e["id"] for e in events if e["type"] == "tool_use"]
    assert len(set(uses)) == 3


async def test_a_helper_holds_its_task_alone_and_only_what_reads(ask, tools):
    tools(lambda _name, args: rows(1))
    turn, model = ask(
        {
            QUESTION: [("", [helpers("Sales", "Returns")]), DONE],
            "find Sales": found("Sales"),
            "find Returns": found("Returns"),
        }
    )
    async for _ in turn:
        pass
    conversation, offered, messages, system = model.calls("find Sales")[0]
    assert len(messages) == 1 and QUESTION not in json.dumps(messages) + system
    assert "run_sql" in offered and "run_helpers" not in offered and "show_plan" not in offered
    assert all(polly_lookups.ONLY_READS[name] for name in offered)
    assert not offered & chat_mod._CLIENT_TOOL_NAMES
    assert "run_helpers" in model.calls(QUESTION)[0][1]


@pytest.mark.parametrize(
    "name", ["create_glossary_term", "navigate", "present_choice", "call_command", "run_helpers"]
)
async def test_what_a_helper_may_not_do_is_refused_as_it_asks(ask, tools, name):
    ran = []
    tools(lambda n, args: (ran.append(n), rows(1))[1])
    asked = helpers("A", "B") if name == "run_helpers" else (name, {"name": "x", "route": "/sql"})
    turn, model = ask(
        {
            QUESTION: [("", [helpers("Sales", "Returns")]), DONE],
            "find Sales": [("", [asked]), ("I could not, but here is what I read.", [])],
            "find Returns": found("Returns"),
        }
    )
    events = [e async for e in turn]
    assert name not in ran
    assert "a helper has no tool" in results(model, "find Sales")["t0_0"]
    assert not [e for e in events if e["type"] == "awaiting_client_tools"]
    assert last(events)["Sales"]["status"] == "done"


@pytest.mark.parametrize("how", ["raises", "says so", "says nothing"])
async def test_a_helper_that_fails_fails_its_part_only(ask, tools, how):
    tools(lambda _name, args: rows(1))

    def _raise():
        raise RuntimeError("the vendor is overloaded")

    replies = {
        "raises": [_raise],
        "says so": [("FAILED: there is no table of returns", [])],
        "says nothing": [("", []), ("", [])],
    }
    why = {
        "raises": "the vendor is overloaded",
        "says so": "there is no table of returns",
        "says nothing": "The model returned no answer",
    }
    turn, model = ask(
        {
            QUESTION: [("", [helpers("Returns", "Sales")]), DONE],
            "find Returns": replies[how],
            "find Sales": found("Sales"),
        }
    )
    events = [e async for e in turn]
    assert last(events)["Returns"]["status"] == "failed"
    assert why[how] in last(events)["Returns"]["result"]
    assert last(events)["Sales"]["status"] == "done"
    told = json.loads(results(model)["t0_0"])
    assert why[how] in told[0]["failed"] and told[1]["result"].startswith("**Sales")
    assert [e["text"] for e in events if e["type"] == "text"] == ["Here they are."]


async def test_no_more_than_the_fixed_number_of_helpers_work_at_once(ask, tools):
    lock, inside, most = threading.Lock(), 0, 0
    full = threading.Barrier(polly_helpers.AT_ONCE)

    def _work(_name, args):
        nonlocal inside, most
        with lock:
            inside += 1
            most = max(most, inside)
        full.wait(SOON)
        with lock:
            inside -= 1
        return rows(1)

    tools(_work)
    names = [f"P{i}" for i in range(polly_helpers.MOST_PARTS)]
    turn, _ = ask(
        {QUESTION: [("", [helpers(*names)]), DONE], **{f"find {n}": found(n) for n in names}}
    )
    events = [e async for e in turn]
    assert polly_helpers.MOST_PARTS == 2 * polly_helpers.AT_ONCE
    assert most == polly_helpers.AT_ONCE
    assert [s["text"] for s in plans(events)[-1]] == names
    assert {s["status"] for s in plans(events)[-1]} == {"done"}


async def test_a_helper_runs_one_lookup_at_a_time(ask, tools):
    """Its siblings run theirs beside it: together they hold no more connections than Polly's own
    lookups do."""
    lock, inside, most = threading.Lock(), {"a": 0, "b": 0}, 0

    def _work(_name, args):
        nonlocal most
        who = args["schema"]
        with lock:
            inside[who] += 1
            most = max(most, inside[who])
        time.sleep(0.05)
        with lock:
            inside[who] -= 1
        return ["t"]

    tools(_work)
    three = lambda who: ("", [("list_tables", {"schema": who})] * 3)  # noqa: E731
    turn, _ = ask(
        {
            QUESTION: [("", [helpers("A", "B")]), DONE],
            "find A": [three("a"), ("A is found.", [])],
            "find B": [three("b"), ("B is found.", [])],
        }
    )
    async for _ in turn:
        pass
    assert most == 1


async def test_a_helper_s_rounds_are_fixed(ask, tools):
    tools(lambda _name, args: rows(1))
    again = ("", [("run_sql", {"sql": "SELECT 1"})])
    turn, model = ask(
        {
            QUESTION: [("", [helpers("Loop", "Sales")]), DONE],
            "find Loop": [again] * (polly_helpers.ROUNDS + 3),
            "find Sales": found("Sales"),
        }
    )
    events = [e async for e in turn]
    assert len(model.calls("find Loop")) == polly_helpers.ROUNDS
    assert last(events)["Loop"]["status"] == "failed"
    assert "most steps" in last(events)["Loop"]["result"]


@pytest.mark.parametrize(
    "args, why",
    [
        ({"parts": [{"part": "One", "task": "t"}]}, "2 to 8"),
        ({"parts": [{"part": "One", "task": "t"}, {"part": "Two"}]}, "its task"),
        ({"parts": [{"part": "One", "task": "t"}] * 2}, "name of its own"),
        ({}, "2 to 8"),
    ],
)
async def test_a_call_that_gives_out_no_parts_is_refused_saying_why(ask, args, why):
    turn, model = ask({QUESTION: [("", [("run_helpers", args)]), DONE]})
    assert plans([e async for e in turn]) == []
    assert why in results(model)["t0_0"]


async def test_each_works_within_the_turn_s_domains(ask, tools):
    seen = []
    tools(lambda _name, args: (seen.append(selected_domains.current()), rows(1))[1])
    turn, _ = ask(
        {
            QUESTION: [("", [helpers("Sales", "Returns")]), DONE],
            "find Sales": found("Sales"),
            "find Returns": found("Returns"),
        },
        domains=["meta"],
    )
    async for _ in turn:
        pass
    assert seen == [frozenset({"meta"})] * 2


# -- what they spend ------------------------------------------------------------------------------

A_CALL = USED["input"] + USED["output"]
SPENDING = {
    QUESTION: [("", [helpers("Sales", "Returns")]), DONE],
    "find Sales": found("Sales"),
    "find Returns": found("Returns"),
}


async def test_what_they_use_is_the_turn_s(ask, tools):
    tools(lambda _name, args: rows(1))
    turn, _ = ask(SPENDING)
    [used] = [e async for e in turn if e["type"] == "usage"]
    assert used["calls"] == 6  # Polly's two, and two of each helper
    assert used["input_tokens"] + used["output_tokens"] == 6 * A_CALL
    if ask.vendor == "openai":
        assert used["provider_cost_usd"] == pytest.approx(0.06)


def test_of_two_calls_that_end_together_one_passes_the_limit():
    """Each sees what had been used as its own was counted, not what the other added since."""
    seen, both = [], threading.Barrier(2)

    class _Guard:
        def over_cap(self, usage, _model):
            seen.append(usage.input_tokens)

    def _end(helper):
        both.wait(SOON)
        spent.budget(helper).over_cap(Usage(input_tokens=10), "m")

    for _ in range(200):
        seen.clear()
        spent = polly_helpers.Spent(_Guard(), Usage(input_tokens=1))
        threads = [threading.Thread(target=_end, args=(h,)) for h in (0, 1)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(SOON)
        assert sorted(seen) == [11, 21]


async def test_all_a_helper_showed_comes_before_its_end(ask, tools):
    """However slowly the browser reads, and whichever helper ended first."""
    tools(lambda _n, a: {**rows(1), "artifact": {"kind": "file", "name": a["sql"].split(".")[-1]}})
    turn, _ = ask(
        {
            QUESTION: [("", [helpers("Sales", "Returns")]), DONE],
            "find Sales": found("Sales", "sales"),
            "find Returns": found("Returns", "returns"),
        }
    )
    events = []
    async for event in turn:
        events.append(event)
        await asyncio.sleep(0.1)
    for name in ("Sales", "Returns"):
        file = next(i for i, e in enumerate(events) if e.get("name") == name.lower())
        end = next(
            i
            for i, e in enumerate(events)
            if e["type"] == "plan"
            and {"text": name, "status": "done"}.items()
            <= next(s for s in e["steps"] if s["text"] == name).items()
        )
        assert file < end


async def test_they_are_held_to_the_role_s_limit_together(ask, tools, monkeypatch):
    """Five calls pass what the role's cap allows: neither helper does alone."""
    debited = []

    async def _debit(_db, role_id, spend, now=None):
        debited.append((role_id, spend.tokens))

    async def _admit(_db, _roles, _acting, **_kw):
        cap = llm_budget.Limit(4.5 * A_CALL, "tokens")
        return llm_budget.Admitted("analyst", llm_budget.Budget(cap))

    monkeypatch.setattr(llm_budget, "debit", _debit)
    monkeypatch.setattr(llm_budget, "admit", _admit)
    tools(lambda _name, args: rows(1))
    turn, model = ask(SPENDING)
    events = [e async for e in turn]
    assert [s["status"] for s in plans(events)[-1]].count("failed") == 1
    [error] = [e["error"] for e in events if e["type"] == "error"]
    assert "caps one LLM call" in error
    assert len(model.calls(QUESTION)) == 1  # the turn ended there
    assert debited == [("analyst", 5 * A_CALL)]


# -- stopping -------------------------------------------------------------------------------------


@pytest.mark.parametrize("how", ["cancelled", "closed"])
async def test_stopping_the_answer_stops_every_helper(ask, tools, how):
    n = polly_helpers.AT_ONCE
    running, over = threading.Barrier(n + 1), threading.Semaphore(0)

    def _work(_name, args):
        cancelled = threading.Event()
        try:
            with request_deadline.cancel_on_deadline(cancelled.set):
                running.wait(SOON)
                assert cancelled.wait(SOON), "the statement was never cancelled"
        finally:  # a statement the deadline ended is raised as one
            if cancelled.is_set():
                over.release()

    tools(_work)
    names = [f"P{i}" for i in range(n + 1)]
    turn, model = ask(
        {QUESTION: [("", [helpers(*names)]), DONE], **{f"find {x}": found(x) for x in names}}
    )
    if how == "cancelled":

        async def _read():
            async for _ in turn:
                pass

        reading = asyncio.create_task(_read())
        await asyncio.to_thread(running.wait, SOON)
        reading.cancel()  # as Starlette cancels the response of a client that left
        with pytest.raises(asyncio.CancelledError):
            await reading
    else:
        uses = 0
        async for event in turn:
            uses += event["type"] == "tool_use"
            if uses == n:
                break
        await asyncio.to_thread(running.wait, SOON)
        await turn.aclose()
    assert await asyncio.to_thread(lambda: all(over.acquire(timeout=SOON) for _ in range(n)))
    await asyncio.to_thread(_none_left, "polly-helper")
    # The one waiting for its turn never began, and none asked its model again.
    assert [len(model.calls(f"find {x}")) for x in names] == [1] * n + [0]


def _none_left(name):
    for thread in threading.enumerate():
        if thread.name == name:
            thread.join(SOON)
            assert not thread.is_alive()


# -- what Polly is told ---------------------------------------------------------------------------


def test_polly_is_told_of_parts_and_of_helpers():
    prompt = chat_mod._SYSTEM
    assert "PARTS AT ONCE" in prompt and "ONE reply" in prompt
    assert "HELPERS" in prompt and "run_helpers" in prompt
    # Measured: once the plan had shown each part done, she answered "All three are done." alone.
    assert "state every finding" in prompt
