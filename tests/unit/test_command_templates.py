# Copyright (c) 2026 Kenneth Stott
# Canary: 0c94e7ab-58d1-4e36-97f2-a1b36d5e082c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2466: a command may name a template, one HTML file, for its result. The requirement's own
example: change_map, whose template needs initiative, group and severity. What a browser does with
the page (the calls it blocks) is provisa-ui/e2e/command-template.spec.ts."""

# Requirements: REQ-2466

from __future__ import annotations

import json
import re
import tomllib
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from provisa.api.admin import actions_router
from provisa.api.data import action_exec
from provisa.api.errors import ApiError
from provisa.api.mcp import result_templates
from provisa.core.command_bindings import CommandBindingRefused, check_declared
from provisa.core.models import CommandBinding, DatasetColumn, Function
from provisa.core.repositories import function as function_repo
from provisa.core.repositories.command_template import TemplateColumnNotReturned
from provisa.core.store_config import store_model
from tests.unit.test_mask_rules import plane  # noqa: F401
from tests.unit.test_mcp_tools_by_role import (  # noqa: F401
    _command,
    _nothing_owed,
    _serving,
    _state,
    bearer,
)

COLUMNS = ["initiative", "group", "severity"]
HTML = "<!doctype html><title>Changes</title><div id=map></div><script>/* </script> */</script>"
TEMPLATE = {"name": "change_map.html", "html": HTML, "columns": COLUMNS}
BINDINGS = {"mcp": {"template": TEMPLATE}}
ADDRESS = "ui://provisa/commands/change_map"
ROWS = [
    {"initiative": "Billing | core", "group": "Ops", "severity": 3, "due": date(2027, 1, 5)},
    {"initiative": "Claims", "group": None, "severity": 1, "due": None},
]


# -- what a template is ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"name": "change_map.js"}, "one HTML file"),
        ({"name": "../change_map.html"}, "one HTML file"),
        ({"html": " \n"}, "is empty"),
        ({"columns": ["initiative", ""]}, "a column with no name"),
    ],
)
def test_what_is_no_template_is_refused(change, said):
    with pytest.raises(ValidationError, match=said):
        CommandBinding(template={**TEMPLATE, **change})


def test_a_command_left_out_of_mcp_has_no_template():
    with pytest.raises(ValidationError, match="not both"):
        CommandBinding(exclude=True, template=TEMPLATE)


def test_a_template_is_named_on_the_mcp_binding_alone():
    with pytest.raises(CommandBindingRefused, match="not on its cypher one"):
        check_declared("change_map", {"cypher": {"template": TEMPLATE}})


# -- saving ----------------------------------------------------------------------------------


def _function(returned: list[str], **over: Any) -> Function:
    return Function(
        **{
            "name": "change_map",
            "source_id": "pg",
            "function_name": "change_map",
            "returns": "",
            "domain_id": "sales",
            "kind": "query",
            "output_columns": [DatasetColumn(name=c, type="text") for c in returned],
            "language_bindings": BINDINGS,
            **over,
        }
    )


async def test_a_template_is_kept_and_written_with_its_command(plane):  # noqa: F811
    async with plane.acquire() as conn:
        await function_repo.upsert_function(conn, _function(COLUMNS))
        stored = await function_repo.get_function(conn, "change_map")
        model = await store_model(conn)
    assert stored is not None and stored["language_bindings"] == BINDINGS
    (written,) = [f for f in model["functions"] if f["name"] == "change_map"]
    assert written["language_bindings"] == BINDINGS
    assert Function(**written).language_bindings["mcp"].template is not None


async def test_the_store_refuses_a_template_needing_a_column_not_returned(plane):  # noqa: F811
    async with plane.acquire() as conn:
        with pytest.raises(TemplateColumnNotReturned, match="'severity'"):
            await function_repo.upsert_function(conn, _function(["initiative", "group"]))
        assert await function_repo.get_function(conn, "change_map") is None


async def test_a_column_is_needed_by_the_name_the_rows_carry(plane):  # noqa: F811
    renamed = [
        DatasetColumn(name="initiative", type="text"),
        DatasetColumn(name="group", type="text"),
        DatasetColumn(name="sev", type="integer", alias="severity"),
    ]
    async with plane.acquire() as conn:
        await function_repo.upsert_function(conn, _function([], output_columns=renamed))
        renamed[2] = DatasetColumn(name="severity", type="integer", alias="sev")
        with pytest.raises(TemplateColumnNotReturned, match="'severity'"):
            await function_repo.upsert_function(conn, _function([], output_columns=renamed))


async def test_a_command_that_declares_no_columns_returns_none_a_template_can_need(
    plane,  # noqa: F811
):
    async with plane.acquire() as conn:
        with pytest.raises(TemplateColumnNotReturned, match="'initiative'"):
            await function_repo.upsert_function(conn, _function([], output_columns=None))


async def test_a_statements_columns_are_its_own(plane):  # noqa: F811
    def _statement(sql: str) -> Function:
        return _function([], output_columns=None, impl_kind="statement", binding={"sql": sql})

    async with plane.acquire() as conn:
        await function_repo.upsert_function(
            conn, _statement("SELECT 'a' AS initiative, 'b' AS \"group\", 1 AS severity")
        )
        with pytest.raises(TemplateColumnNotReturned, match="'severity'"):
            await function_repo.upsert_function(
                conn, _statement("SELECT 'a' AS initiative, 'b' AS \"group\"")
            )


async def test_the_forms_save_is_refused_naming_the_column(plane):  # noqa: F811
    async with plane.acquire() as conn:
        await function_repo.upsert_function(conn, _function(COLUMNS))
    request = MagicMock()

    def _body(name: str) -> actions_router.FunctionInput:
        return actions_router.FunctionInput(
            name=name,
            sourceId="pg",
            functionName=name,
            domainId="sales",
            kind="query",
            outputColumns=[{"name": c, "type": "text"} for c in COLUMNS[:2]],
            languageBindings=BINDINGS,
        )

    for call in (
        actions_router.create_function(request, _body("other_map")),
        actions_router.update_function(request, "change_map", _body("change_map")),
    ):
        with pytest.raises(ApiError) as refused:
            await call
        assert refused.value.status_code == 422
        assert refused.value.code == "actions.template_column_not_returned"
        assert refused.value.params["column"] == "severity"
    async with plane.acquire() as conn:
        stored = await function_repo.get_function(conn, "change_map")
        assert stored is not None and len(stored["output_columns"]) == len(COLUMNS)


# -- an MCP client ---------------------------------------------------------------------------


@pytest.fixture
def served(bearer, monkeypatch):  # noqa: F811
    """change_map, which has a template, and top_regions, which has none, for the analyst."""

    async def _dispatch(*_args: Any) -> list[dict]:
        return [dict(r) for r in ROWS]

    monkeypatch.setattr(action_exec, "dispatch_function", _dispatch)
    monkeypatch.setattr(action_exec, "_open_call", lambda *_a: None)
    return _state(
        change_map=_command("change_map", ["analyst"], language_bindings=BINDINGS, arguments=[]),
        top_regions=_command("top_regions", ["analyst"], arguments=[]),
    )


@pytest.mark.parametrize("mode", ["full", "sip"])
async def test_a_command_with_a_template_is_listed_linked_to_it(served, mode):
    async with _serving(served) as (_mcp, connect):
        async with connect(f"?tools={mode}", token="as-analyst") as session:
            tools = {t.name: t for t in (await session.list_tools()).tools}
            resources = (await session.list_resources()).resources
        async with connect(f"?tools={mode}", token="as-steward") as session:
            others = {t.name for t in (await session.list_tools()).tools}
    assert tools["change_map"].meta == {"ui": {"resourceUri": ADDRESS}}
    assert ("top_regions" in tools) is (mode == "full")
    assert [n for n, t in tools.items() if t.meta] == ["change_map"]
    assert [(str(r.uri), r.name, r.mimeType) for r in resources] == [
        (ADDRESS, "change_map.html", "text/html;profile=mcp-app")
    ]
    assert "change_map" not in others


async def test_the_template_is_read_in_a_page_whose_policy_blocks_every_address(served):
    async with _serving(served) as (_mcp, connect):
        async with connect(token="as-analyst") as session:
            (page,) = (await session.read_resource(ADDRESS)).contents
    assert page.mimeType == "text/html;profile=mcp-app"
    policy = re.search(r'Content-Security-Policy"\s+content="([^"]+)"', page.text)
    assert policy is not None
    rules = dict(rule.split(" ", 1) for rule in policy[1].split("; "))
    assert rules["default-src"] == "'none'"
    allowed = {source for sources in rules.values() for source in sources.split()}
    assert allowed == {"'none'", "'unsafe-inline'", "data:"}
    # Before anything of the template's, which cannot end the script that holds it.
    assert page.text.index(policy[0]) < page.text.index("/* \\u003c/script>")
    assert HTML not in page.text


async def test_a_template_is_read_by_those_who_see_its_command_alone(served):
    from mcp.shared.exceptions import McpError

    async with _serving(served) as (_mcp, connect):
        async with connect(token="as-steward") as session:
            said = []
            for address in (ADDRESS, "ui://provisa/commands/no_such"):
                with pytest.raises(McpError) as refused:
                    await session.read_resource(address)
                said.append((refused.value.error.code, refused.value.error.message))
            assert (await session.list_resources()).resources == []
    assert said == [
        (-32002, f"Unknown resource: {a}") for a in (ADDRESS, "ui://provisa/commands/no_such")
    ]


async def test_the_rows_are_answered_as_a_table_and_as_the_templates_data(served):
    async with _serving(served) as (_mcp, connect):
        async with connect("?tools=sip", token="as-analyst") as session:
            shown = await session.call_tool("change_map", {})
            plain = await session.call_tool("top_regions", {})
    assert not shown.isError
    assert shown.content[0].text.splitlines() == [
        "| initiative | group | severity | due |",
        "| --- | --- | --- | --- |",
        "| Billing \\| core | Ops | 3 | 2027-01-05 |",
        "| Claims |  | 1 |  |",
    ]
    rows = [{**r, "due": r["due"] and r["due"].isoformat()} for r in ROWS]
    assert shown.structuredContent == {"rows": rows}
    # A command with no template is answered as before.
    assert plain.structuredContent is None
    assert json.loads(plain.content[0].text) == {"rows": rows}


async def test_the_template_is_given_the_rows_the_caller_may_read(served, monkeypatch):
    async def _governed(
        rows: list[dict], _fn: dict, role: str, _state: Any, *, capped: bool
    ) -> tuple:
        assert role == "analyst"
        # The rows are the answer, so the role's row cap bounds them.
        assert capped
        return [{"initiative": r["initiative"]} for r in rows if r["group"] is None], None

    monkeypatch.setattr(action_exec, "govern_action_rows", _governed)
    async with _serving(served) as (_mcp, connect):
        async with connect(token="as-analyst") as session:
            shown = await session.call_tool("change_map", {})
    assert shown.structuredContent == {"rows": [{"initiative": "Claims"}]}
    assert shown.content[0].text == "| initiative |\n| --- |\n| Claims |"


def test_the_wheel_carries_the_page():
    root = Path(__file__).resolve().parents[2]
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    carried = pyproject["tool"]["setuptools"]["package-data"]["provisa.api.mcp"]
    assert "result_view.html" in carried


# -- Provisa's own chat ----------------------------------------------------------------------


async def test_the_chat_shows_the_template_and_the_model_gets_the_rows(served, monkeypatch):
    from provisa.api.mcp import chat

    monkeypatch.setattr(chat, "refuse_changing_arguments", lambda *_a: None)
    called = {"name": "change_map", "arguments": {}}
    ran = await chat._execute_tool(served, "analyst", "call_command", called, scope=None)
    kept, artifact = chat._split_artifact(ran)
    assert artifact is not None
    assert (artifact["type"], artifact["kind"], artifact["name"]) == (
        "artifact",
        "template",
        "change_map.html",
    )
    assert artifact["html"] == result_templates.page(TEMPLATE)
    assert artifact["rows"][0]["due"] == "2027-01-05"
    json.dumps(artifact)  # the chat's stream writes it as it is
    assert kept["rows"] == ROWS and "html" not in json.dumps(kept, default=str)
    plain = await chat._execute_tool(
        served, "analyst", "call_command", {**called, "name": "top_regions"}, scope=None
    )
    assert "artifact" not in plain
