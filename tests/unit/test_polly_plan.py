# Copyright (c) 2026 Kenneth Stott
# Canary: d013c76f-2f2a-4b67-971b-571c9fff1b25
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Polly's plan (REQ-2455): the steps she states through show_plan stream as `plan` events of
their own, on every vendor path, and never as a tool of the strip."""

import json
from types import SimpleNamespace

import pytest

from provisa.api import search_commands
from provisa.api.mcp import chat as chat_mod
from provisa.api.mcp import polly_plan
from tests.system_commands import catalog_hit
from tests.unit.test_mcp_chat import (  # the chat's fakes, and the key its vendor is configured with
    _a_configured_vendor_key,  # noqa: F401  (autouse fixture: the readiness check needs a key)
    _block,
    _install_fake_aisuite,
    _install_fake_anthropic,
    _state,
)

RUN = {"text": "Register the table", "status": "running"}
DONE = {"text": "Register the table", "status": "done", "result": "sales.orders is registered."}
NEXT = {"text": "Chart the result", "status": "pending"}
CHARTED = {"text": "Chart the result", "status": "done", "result": "A chart of 12 months."}


def plan(*steps):
    return ("show_plan", {"steps": list(steps)})


SEARCH = ("search_catalog", {"query": "orders"})


@pytest.fixture(params=["anthropic", "openai"])
def chat(request, monkeypatch):
    """Runs a turn whose model rounds are the (text, calls) given; returns its events and the
    messages each model call was sent."""
    vendor = request.param

    async def _search(_state, _role, _query, k=5):
        return [catalog_hit("sales", "orders")]

    monkeypatch.setattr(search_commands, "search_catalog", _search)

    def anthropic_round(n, text, calls):
        content = [_block(type="text", text=text)] if text else []
        content += [
            _block(type="tool_use", name=name, input=args, id=f"t{n}_{i}")
            for i, (name, args) in enumerate(calls)
        ]
        return SimpleNamespace(content=content, stop_reason="tool_use" if calls else "end_turn")

    def openai_round(n, text, calls):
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
        reason = "tool_calls" if calls else "stop"
        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason=reason)])

    async def _run(*rounds, **kwargs):
        if vendor == "anthropic":
            holder = _install_fake_anthropic(
                monkeypatch, [anthropic_round(n, *r) for n, r in enumerate(rounds)]
            )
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
            holder = _install_fake_aisuite(
                monkeypatch, [openai_round(n, *r) for n, r in enumerate(rounds)]
            )
        convo = [{"role": "user", "content": "register orders and chart it"}]
        events = [ev async for ev in chat_mod.run_chat(_state(), "analyst", convo, **kwargs)]
        made = (holder["client"].messages if vendor == "anthropic" else holder["provider"]).calls
        return events, made

    return _run


def shown(events):
    return [e for e in events if e["type"] not in ("usage", "done")]


def plans(events):
    return [e["steps"] for e in events if e["type"] == "plan"]


async def test_the_plan_streams_as_its_own_event_before_the_work_and_never_in_the_strip(chat):
    events, made = await chat(("", [SEARCH, plan(RUN, NEXT)]), ("Registered.", []))
    # Stated after the tool in the reply, the plan is still shown before the tool runs.
    assert [e["type"] for e in shown(events)] == ["plan", "tool_use", "tool_result", "text"]
    assert events[0] == {"type": "plan", "steps": [RUN, NEXT]}
    assert {e["name"] for e in events if e["type"].startswith("tool_")} == {"search_catalog"}
    # The model is told its call was taken: every call has a result.
    sent = json.dumps(made[1]["messages"], default=str)
    assert "t0_0" in sent and "t0_1" in sent


async def test_a_step_done_carries_its_result(chat):
    events, _ = await chat(
        ("", [plan(RUN, NEXT), SEARCH]),
        ("", [plan(DONE, {**NEXT, "status": "running"}), SEARCH]),
        ("Here.", []),
    )
    assert plans(events) == [[RUN, NEXT], [DONE, {**NEXT, "status": "running"}]]


async def test_a_failed_step_carries_its_reason(chat):
    failed = {**RUN, "status": "failed", "result": "You may not register tables."}
    events, _ = await chat(("", [plan(RUN, NEXT), SEARCH]), ("", [plan(failed, NEXT)]), ("No.", []))
    assert plans(events)[-1] == [failed, NEXT]


async def test_a_step_added_or_dropped_changes_the_list(chat):
    added = {"text": "Relate it to customers", "status": "pending"}
    events, _ = await chat(
        ("", [plan(RUN, NEXT), SEARCH]),
        ("", [plan(RUN, added, NEXT), SEARCH]),
        ("", [plan(RUN, NEXT), SEARCH]),
        ("Here.", []),
    )
    assert plans(events) == [[RUN, NEXT], [RUN, added, NEXT], [RUN, NEXT]]


async def test_the_answer_written_beside_the_last_tick_ends_the_turn(chat):
    """The closing plan has no result to wait for, so its reply's text is the answer: no further
    model call is made to say it again."""
    events, made = await chat(
        ("", [plan(RUN, NEXT), SEARCH]), ("All registered and charted.", [plan(DONE, CHARTED)])
    )
    assert plans(events)[-1] == [DONE, CHARTED]
    assert [e["text"] for e in events if e["type"] == "text"] == ["All registered and charted."]
    assert len(made) == 2


async def test_text_beside_a_plan_with_steps_left_is_not_the_answer(chat):
    events, made = await chat(("Starting now.", [plan(RUN, NEXT)]), ("Here.", []))
    assert [e["text"] for e in events if e["type"] == "text"] == ["Here."]
    assert len(made) == 2


@pytest.mark.parametrize("status", ["done", "failed"])
async def test_an_ended_step_with_no_result_is_refused_to_the_model(chat, status):
    events, made = await chat(
        ("", [plan({"text": "Register the table", "status": status}, NEXT)]), ("Here.", [])
    )
    assert plans(events) == []
    assert "Register the table" in str(made[1]["messages"][-1])
    assert "needs a result" in str(made[1]["messages"][-1])


async def test_a_plan_in_a_round_that_waits_for_the_browser(chat):
    choice = ("present_choice", {"question": "Which?", "mode": "yes_no"})
    events, _ = await chat(("", [choice, plan(RUN, NEXT)]))
    assert [e["type"] for e in shown(events)] == ["plan", "tool_use", "awaiting_client_tools"]
    waiting = events[-3]
    assert [r["tool_use_id"] for r in waiting["server_tool_results"]] == ["t0_1"]


async def test_a_simple_question_shows_no_plan(chat):
    events, _ = await chat(("", [SEARCH]), ("There are 12.", []))
    assert plans(events) == []


NOT_RESTATED = "Your plan was not restated"


async def test_several_steps_worked_on_at_once_are_all_shown_running(chat):
    both = {**NEXT, "status": "running"}
    events, _ = await chat(("", [plan(RUN, both), SEARCH, SEARCH]), ("Here.", []))
    assert plans(events) == [[RUN, both]]


async def test_work_that_leaves_the_plan_unstated_is_asked_for_it(chat):
    """The list moves only when the model restates it, so a reply that works on without doing so is
    told, beside its results, what the user still sees."""
    events, made = await chat(
        ("", [plan(RUN, NEXT), SEARCH]),
        ("", [SEARCH]),
        ("", [plan(DONE, {**NEXT, "status": "running"}), SEARCH]),
        ("Here.", []),
    )
    sent = [json.dumps(m["messages"], default=str) for m in made]
    assert NOT_RESTATED not in sent[1]
    assert sent[2].count(NOT_RESTATED) == 1 and "running: Register the table." in sent[2]
    assert "orders" in str(made[2]["messages"][-1])  # the result itself is still there
    # What was sent stays as it was sent; the reply that restated it is asked nothing.
    assert sent[3].count(NOT_RESTATED) == 1
    assert len(plans(events)) == 2


async def test_no_plan_or_an_ended_one_is_not_asked_for(chat):
    _, made = await chat(
        ("", [SEARCH]), ("", [plan(DONE, CHARTED), SEARCH]), ("", [SEARCH]), ("Here.", [])
    )
    assert not any(NOT_RESTATED in json.dumps(m["messages"], default=str) for m in made)


def _wire(*rounds):
    convo = [{"role": "user", "content": "register orders and chart it"}]
    for n, (calls, results) in enumerate(rounds):
        uses = [
            {"type": "tool_use", "id": f"t{n}_{i}", "name": name, "input": args}
            for i, (name, args) in enumerate(calls)
        ]
        convo.append({"role": "assistant", "content": uses})
        convo.append(
            {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": u["id"], "content": r}
                    for u, r in zip(uses, results, strict=True)
                ],
            }
        )
    return convo


def test_the_browsers_calls_are_asked_too_and_the_conversation_is_left_as_it_is():
    picture = [{"type": "image", "source": {"type": "base64", "data": "x"}}]
    convo = _wire(([plan(RUN, NEXT), SEARCH], ["Shown.", "ok"]), ([("navigate", {})], [picture]))
    before = json.dumps(convo)
    sent = polly_plan.progress_asked(convo)
    assert json.dumps(convo) == before
    [result] = sent[-1]["content"]
    assert result["content"][0] == picture[0] and NOT_RESTATED in result["content"][1]["text"]
    # A longer conversation repeats what was sent before it, and the next question starts afresh.
    longer = [
        *convo,
        {"role": "assistant", "content": "Done."},
        {"role": "user", "content": "And?"},
    ]
    longer += _wire(([SEARCH], ["ok"]))[1:]
    again = polly_plan.progress_asked(longer)
    assert again[: len(sent)] == sent and again[len(sent) :] == longer[len(sent) :]


def test_polly_is_told_when_to_plan():
    prompt = chat_mod._SYSTEM
    assert "show_plan" in prompt
    assert "A simple question gets no plan" in prompt
    assert "never wait for approval" in prompt
    assert "several at once when you work on several" in " ".join(prompt.split())
