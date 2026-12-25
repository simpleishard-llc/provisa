# Copyright (c) 2026 Kenneth Stott
# Canary: e3f6b2d8-91a7-4c05-b84e-6d2c70f9a51b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A command's template, served as an MCP App (REQ-2466).

A template is one HTML file, named on the command's MCP binding with the output columns it needs.
The command's tool links to it (``_meta.ui.resourceUri``), a client that supports MCP Apps reads it
as a resource and opens it with the tool's result, and Provisa's own chat opens the same page.

What is served is ``result_view.html``, which holds the template in a frame of its own. That page
alone speaks to the client: it gives the template the rows the command returned, passes on nothing
the template asks for, and its content policy, which covers the frame, blocks every address.

Every client is answered the same rows twice: as a table in the result's text, which is what one
that cannot show the template has, and as data, which the template is given.
"""

# Requirements: REQ-2466

from __future__ import annotations

import json
from functools import cache
from importlib.resources import files
from typing import Any
from urllib.parse import quote

from provisa.core.command_bindings import template_of

#: The MCP Apps specification's type for a page (2026-01-26).
MIME_TYPE = "text/html;profile=mcp-app"

_ADDRESS = "ui://provisa/commands/"
_PLACE = "__TEMPLATE__"


@cache
def _view() -> str:
    text = (files("provisa.api.mcp") / "result_view.html").read_text(encoding="utf-8")
    if text.count(_PLACE) != 1:
        raise RuntimeError(f"result_view.html names {_PLACE} {text.count(_PLACE)} times, not once")
    return text


def page(template: dict) -> str:
    """The page ``template`` is served as."""
    # Written inside a <script>: a "<" that could end it is written as its escape.
    return _view().replace(_PLACE, json.dumps(template["html"]).replace("<", "\\u003c"))


def address(tool: str) -> str:
    """The resource address of the template of the command whose tool is ``tool``."""
    return f"{_ADDRESS}{quote(tool, safe='')}"


def visible(state: Any, role: str) -> dict[str, dict]:
    """The template of each command ``role`` sees that has one, by the command's tool."""
    from provisa.api.mcp import command_tools

    found: dict[str, dict] = {}
    for listed in command_tools.visible(state, role):
        template = template_of(command_tools.registered(state, listed["command"]))
        if template is not None:
            found[listed["name"]] = template
    return found


def linked(tool: Any) -> Any:
    """The MCP ``tool`` of a command with a template, linked to it."""
    return tool.model_copy(update={"meta": {"ui": {"resourceUri": address(tool.name)}}})


def resources(templates: dict[str, dict]) -> list[Any]:
    """The ``templates`` as MCP resources."""
    from mcp import types
    from pydantic import AnyUrl

    return [
        types.Resource(
            uri=AnyUrl(address(tool)),
            name=template["name"],
            description=f"How the result of {tool} is shown.",
            mimeType=MIME_TYPE,
        )
        for tool, template in templates.items()
    ]


def read(uri: str, templates: dict[str, dict]) -> str | None:
    """The page at ``uri``, or None when none of ``templates`` is there."""
    for tool, template in templates.items():
        if address(tool) == uri:
            return page(template)
    return None


def _cell(value: Any) -> str:
    from provisa.api.json_response import dumps_plain

    if value is None:
        return ""
    text = value if isinstance(value, str) else dumps_plain(value)
    return " ".join(text.replace("\\", "\\\\").replace("|", "\\|").split())


def table(rows: list[dict]) -> str:
    """``rows`` as a Markdown table, a column for each name any of them carries."""
    if not rows:
        return "No rows."
    columns = list(dict.fromkeys(name for row in rows for name in row))
    lines = [
        [_cell(c) for c in columns],
        ["---"] * len(columns),
        *([_cell(row.get(c)) for c in columns] for row in rows),
    ]
    return "\n".join(f"| {' | '.join(line)} |" for line in lines)


def answer(result: dict[str, Any]) -> tuple[list[Any], dict[str, Any]]:
    """What a call of a command with a template answers: its rows as a table, with what else the
    call says (its warnings) as text beside it, and all of it as data."""
    import pydantic_core
    from mcp import types

    data = json.loads(pydantic_core.to_json(result, fallback=str))
    said = [types.TextContent(type="text", text=table(data["rows"]))]
    beside = {k: v for k, v in data.items() if k != "rows"}
    if beside:
        said.append(types.TextContent(type="text", text=json.dumps(beside, ensure_ascii=False)))
    return said, data


def artifact(command: dict, rows: list[dict]) -> dict[str, Any] | None:
    """What Provisa's chat opens for an answer ``rows`` of the registered ``command``: its
    template's page and the rows it is given; None for a command with no template."""
    from provisa.api.json_response import dumps_plain

    template = template_of(command)
    if template is None:
        return None
    return {
        "kind": "template",
        "name": template["name"],
        "html": page(template),
        "rows": json.loads(dumps_plain(rows)),
    }
