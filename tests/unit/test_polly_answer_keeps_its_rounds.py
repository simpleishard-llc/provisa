# Copyright (c) 2026 Kenneth Stott
# Canary: 1d9f671e-92ff-4131-99e3-9da164876211
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An answer keeps the record of the calls the server made for it (issue 471): its end carries
their rounds, which the browser sends again with later questions, so a later answer knows what this
one ran and read. An agent's are left out for a person who may not open the Explore pages.

The model and the data are faked, on both vendor paths."""

# Requirements: REQ-2114, REQ-2469

from __future__ import annotations

import json

import pytest

from provisa.api.mcp.polly_person import Person
from tests.unit.test_agents_chat_page import (
    _a_configured_vendor_key,  # noqa: F401 - autouse
    SALES,
    _say,
    _turn,
    data,  # noqa: F401 - a fixture
    model,  # noqa: F401 - a fixture
)

QUESTION = {"role": "user", "content": "How are sales?"}


def _done(events: list[dict]) -> dict:
    assert [e["type"] for e in events].count("done") == 1
    return events[-1]


async def test_an_answers_end_carries_what_the_server_ran_for_it(model, data):  # noqa: F811
    model.script([SALES], "The north leads.")
    asked, told = _done(await _say(None, [QUESTION]))["prior_messages"]
    [call] = [b for b in asked["content"] if b["type"] == "tool_use"]
    assert (asked["role"], call["name"], call["input"]) == ("assistant", *SALES)
    assert (told["role"], told["content"][0]["tool_use_id"]) == ("user", call["id"])
    assert "north" in told["content"][0]["content"]


async def test_the_next_answer_is_sent_them_back(model, data):  # noqa: F811
    model.script([SALES], "The north leads.")
    rounds = json.loads(json.dumps(_done(await _say(None, [QUESTION]))["prior_messages"]))
    model.script("Yes: one statement.")
    await _say(
        None,
        [
            QUESTION,
            *rounds,
            {"role": "assistant", "content": "The north leads."},
            {"role": "user", "content": "Did you run a statement?"},
        ],
    )
    assert "SELECT region, total FROM sales.orders" in json.dumps(
        model.calls()[0].messages, default=str
    )


async def test_an_answer_that_ran_nothing_ends_with_no_rounds(model):  # noqa: F811
    model.script("Hello.")
    assert _done(await _say(None, "hi")) == {"type": "done"}


@pytest.mark.parametrize("explores", [True, False])
async def test_an_agents_statements_go_only_to_who_may_open_explore(
    model,  # noqa: F811
    data,  # noqa: F811
    monkeypatch,
    explores,
):
    monkeypatch.setattr(Person, "explores", lambda _self: explores)
    model.script([SALES], "The north leads.")
    events = await _say(_turn(), [QUESTION])
    assert ("prior_messages" in _done(events)) is explores
    # In nothing the page is sent, whether it draws it or not.
    sent = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
    assert ("SELECT" in sent) is explores
