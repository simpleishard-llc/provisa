# Copyright (c) 2026 Kenneth Stott
# Canary: b9acade6-1da5-4a80-9f90-a28729e11dc3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An image is one more kind of result of an agent (REQ-2478 (11)): a chart Provisa draws from a
result of the same answer, or what a command the agent uses returns. Its bytes never pass through
the model."""

# Requirements: REQ-2478

# ruff: noqa: F811  (a fixture imported from another test file is named by its argument)
from __future__ import annotations

import base64
import json
from typing import Any

import pytest

from provisa.agents.contract import image_of
from provisa.api.data import action_exec
from provisa.api.mcp import command_tools
from provisa.api.mcp import tools as mcp_tools
from provisa.core.models import Agent
from tests.unit.improvement_news import no_improvement_news  # noqa: F401  (autouse)
from tests.unit.test_agent_as_command import (  # noqa: F401  (fixtures)
    WHOLE,
    _As,
    _call,
    _function,
    _stored,
    desk,
)
from tests.unit.test_agents_chat_page import (  # noqa: F401  (fixtures)
    CONTRACT,
    ROWS,
    data,
    model,
)
from tests.unit.test_agents_entitlement_kind import org  # noqa: F401
from tests.unit.test_entitlements_api import api  # noqa: F401
from tests.unit.test_mcp_chat import _a_configured_vendor_key  # noqa: F401  (autouse)

DRAWN = b"\x89PNG drawn"
CHART = {"chart": {"result": "sales", "category": "region", "measure": "total"}}
PLOT = {
    "media_type": "image/webp",
    "content": base64.b64encode(b"plotted elsewhere").decode(),
    "caption": "Sales on a map",
}


def _contract(source: dict | None) -> dict[str, Any]:
    picture = {"name": "picture", "type": "image", "source": source}
    return {"results": [*CONTRACT["results"], picture]}


@pytest.fixture
def drawn(monkeypatch):
    """What the renderer was asked to draw."""
    asked: list[tuple] = []

    def render_chart(rows: list[dict], category: str, measure: str) -> bytes:
        asked.append((rows, category, measure))
        return DRAWN

    monkeypatch.setattr(mcp_tools, "render_chart", render_chart)
    return asked


@pytest.mark.parametrize(
    ("source", "commands", "refusal"),
    [
        (None, [], "says where it comes from"),
        ({}, [], "name one"),
        ({**CHART, "command": "plot"}, ["plot"], "name one"),
        ({"chart": {**CHART["chart"], "result": "summary"}}, [], "no result of rows"),
        ({"command": "plot"}, [], "which it does not use"),
    ],
)
def test_an_image_says_where_it_comes_from(source, commands, refusal):
    with pytest.raises(ValueError, match=refusal):
        _stored(contract=_contract(source), commands=commands)


def test_only_an_image_has_a_source():
    with pytest.raises(ValueError, match="has no source"):
        _stored(contract={"results": [{"name": "sales", "type": "rows", "source": CHART}]})


async def test_a_chart_is_drawn_from_the_rows_of_the_same_answer(desk, model, data, drawn):
    await desk.store(contract=_contract(CHART))
    model.script(*WHOLE)
    with _As():
        [picture] = await _call(desk, result="picture")
    assert picture == {
        "media_type": "image/png",
        "content": base64.b64encode(DRAWN).decode(),
        "caption": "total by region",
    }
    assert drawn == [(ROWS, "region", "total")]
    sent = model.calls()
    update = sent[0].tools["update_results"]
    schema = update.get("input_schema") or update["parameters"]
    assert "picture" not in schema["properties"]["results"]["properties"]
    assert picture["content"] not in json.dumps([c.messages for c in sent], default=str)


async def test_a_chart_of_a_column_the_rows_lack_is_told_to_the_agent(desk, model, data, drawn):
    chart = {"chart": {**CHART["chart"], "measure": "margin"}}
    await desk.store(contract=_contract(chart))
    model.script(*WHOLE)
    with _As(), pytest.raises(Exception, match="sales_desk"):
        await _call(desk, result="picture")
    assert "has the columns region, total" in json.dumps(
        [c.messages for c in model.calls()], default=str
    )
    assert drawn == []


async def test_an_image_of_a_command_is_taken_from_the_call_and_never_said_to_the_model(
    desk, model, data, monkeypatch
):
    plot = _function(name="plot", kind="query", hints={})
    tool = command_tools.mcp_name(plot)
    await desk.store(contract=_contract({"command": "plot"}), commands=["plot"])
    desk.state.tracked_functions["plot"] = plot
    invoke = action_exec.invoke_tracked_function

    async def _invoke(name: str, *args: Any, **given: Any) -> list:
        return [PLOT] if name == "plot" else await invoke(name, *args, **given)

    monkeypatch.setattr(action_exec, "invoke_tracked_function", _invoke)
    first, *rest = WHOLE
    model.script([*first, ("call_command", {"name": tool, "arguments": {}})], *rest)
    with _As():
        assert await _call(desk, result="picture") == [PLOT]
    sent = json.dumps([c.messages for c in model.calls()], default=str)
    assert PLOT["caption"] in sent
    assert PLOT["content"] not in sent


async def test_an_image_of_a_command_that_was_not_called_is_missing(desk, model, data):
    await desk.store(contract=_contract({"command": "plot"}), commands=["plot"])
    model.script(*WHOLE)
    with _As(), pytest.raises(Exception, match="sales_desk"):
        await _call(desk, result="picture")
    assert "call it first" in json.dumps([c.messages for c in model.calls()], default=str)


def test_mcp_returns_it_as_an_image_and_its_caption():
    picture, caption = command_tools.as_image([PLOT]) or ()
    assert (picture.type, picture.mimeType, picture.data) == (
        "image",
        "image/webp",
        PLOT["content"],
    )
    assert caption.text == PLOT["caption"]
    assert command_tools.as_image(ROWS) is None


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [PLOT, PLOT],
        [{**PLOT, "id": 1}],
        [{**PLOT, "media_type": "text/html"}],
        [{"a": 1}],
        None,
    ],
)
def test_other_rows_are_no_image(rows):
    assert image_of(rows) is None


def test_a_chart_draws_numbers():
    with pytest.raises(ValueError, match="draws numbers"):
        mcp_tools.render_chart([{"region": "north", "total": "much"}], "region", "total")


def test_the_layout_may_show_it():
    layout = [{"widget": "image", "parameters": {"result": "picture"}}]
    assert Agent.model_validate(_stored(contract=_contract(CHART), layout=layout)).layout
    with pytest.raises(ValueError, match="draws a result of type image"):
        _stored(
            contract=_contract(CHART),
            layout=[{"widget": "image", "parameters": {"result": "sales"}}],
        )
