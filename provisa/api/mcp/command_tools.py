# Copyright (c) 2026 Kenneth Stott
# Canary: 7f3c2a91-4d6e-4b8a-9c15-e2a0b7d4f613
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Each command a role may use, as its own MCP tool (REQ-2246).

A command visible to the role, where its MCP command binding offers it (REQ-2168), is listed as a
tool named by that binding, its input schema built from the command's arguments. The list is read
from the commands the role sees now (``list_visible_commands``, the source ``list_commands``
projects), so a command registered or retired changes the list at the next tools/list. A call runs
through the one command invocation every surface uses (``invoke_tracked_function``): admitted for
the role, its arguments bound by name, approval, recording and governance of its rows as on SQL,
GraphQL, gRPC and REST.

In Polly's chat a command that changes data is not run by the model's call: it is shown to the
person, whose own browser session sends it once they confirm (REQ-2114, :func:`change`).
"""

from __future__ import annotations

from typing import Any

from mcp import types

from provisa.agents.contract import image_of

# The surface language a command's MCP tool is named in.
LANGUAGE = "mcp"


def mcp_name(command: dict) -> str | None:
    """The MCP tool ``command`` is called as: its MCP command binding (REQ-2168), or, for a system
    command whose binding is excluded because an MCP tool is its face (core/system_commands.yaml),
    that tool. None for a command excluded from MCP."""
    from provisa.api.mcp import tool_commands
    from provisa.core.command_bindings import binding_name

    bound = binding_name(command, LANGUAGE)
    if bound is not None:
        return bound
    return tool_commands.TOOL_OF.get(command["name"])


def cypher_only(state: Any, role: str) -> dict[str, dict]:
    """The system commands ``role`` may use that Cypher alone calls -- the graph algorithms
    (``gds.pageRank.stream``) and Neo4j's and APOC's own procedures -- by their Cypher name: each
    is offered as no MCP tool, so it is called by the name its ``CALL`` takes. A deployment's own
    command excluded from MCP is not one: its owner took it from agents."""
    from provisa.api.data.action_exec import usable_commands
    from provisa.core.builtin_commands import is_system

    return {
        name: command
        for name, command in usable_commands(state, role, language="cypher").items()
        if is_system(command) and mcp_name(command) is None
    }


def visible(state: Any, role: str) -> list[dict]:
    """The commands ``role`` sees, each by its MCP command binding."""
    from provisa.api.data.action_exec import list_visible_commands

    return list_visible_commands(state, role, LANGUAGE)


def input_schema(arguments: list[dict]) -> dict[str, Any]:
    """A command's arguments as a tool's input schema: each a property stating its declared type
    (and its JSON type where JSON Schema has one); one that declares no default is required."""
    from provisa.core.argument_defaults import json_type

    properties: dict[str, Any] = {}
    for argument in arguments:
        declared = str(argument["type"])
        prop: dict[str, Any] = {"description": declared}
        kind = json_type(declared)
        if kind is not None:
            prop["type"] = kind
        if "default" in argument:
            prop["default"] = argument["default"]
        properties[argument["name"]] = prop
    required = [a["name"] for a in arguments if "default" not in a]
    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        schema["required"] = required
    return schema


def tool_of(command: dict) -> types.Tool:
    """The MCP tool a visible command is listed as."""
    return types.Tool(
        name=command["name"],
        description=command["description"].strip() or f"The command {command['command']}.",
        inputSchema=input_schema(command["arguments"]),
        annotations=hint_annotations(command),
    )


def hint_annotations(command: dict) -> types.ToolAnnotations:
    """What a visible command says of itself, as the annotations MCP defines (REQ-2478): a query
    command changes nothing, a mutation may; and of what its author declared, whether calling it
    twice does no more than once, whether what it does can be undone, and whether it reaches
    outside. What is not declared is not sent."""
    hints = command["hints"]
    undone = hints["reversible"]
    said = {
        "idempotentHint": hints["idempotent"],
        "destructiveHint": None if undone is None else not undone,
        "openWorldHint": hints["reaches_outside"],
    }
    return types.ToolAnnotations(
        readOnlyHint=command["kind"] == "query",
        **{k: v for k, v in said.items() if v is not None},
    )


def as_image(rows: list[dict]) -> list[types.ContentBlock] | None:
    """``rows`` as MCP's own image and its caption where they are one (REQ-2478), else None."""
    image = image_of(rows)
    if image is None:
        return None
    return [
        types.ImageContent(type="image", data=image["content"], mimeType=image["media_type"]),
        types.TextContent(type="text", text=image["caption"]),
    ]


def tools_for(state: Any, role: str) -> list[types.Tool]:
    """The tools of the commands ``role`` sees."""
    return [tool_of(c) for c in visible(state, role)]


class UnknownTool(LookupError):
    """A tool name the session's list does not offer."""

    def __init__(self, name: str) -> None:
        super().__init__(f"Unknown tool: {name}")


async def call(state: Any, role: str, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Run the command whose MCP tool is ``name`` as ``role``, with ``arguments`` by name. A name
    no command visible to the role is bound to is refused by name, as an unknown tool."""
    command = next((c for c in visible(state, role) if c["name"] == name), None)
    if command is None:
        raise UnknownTool(name)
    return await _invoked(state, role, name, command["command"], command["arguments"], arguments)


async def call_cypher_only(
    state: Any, role: str, name: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    """Run the command whose Cypher ``CALL`` name is ``name`` (``cypher_only``) as ``role``, with
    ``arguments`` by name, in the graph session bound now. A function is no ``CALL``: it is
    refused by name, saying where it is written."""
    command = cypher_only(state, role)[name]
    if command["impl_kind"] == "sql_expression":
        raise ValueError(f"{name} is a function: write it in a Cypher expression, not as a call")
    return await _invoked(state, role, name, command["name"], command["arguments"], arguments)


def served(state: Any, role: str, name: str) -> dict | None:
    """The registered command ``call_command`` runs for ``name`` as ``role``, or None when it
    serves the role no command of that name."""
    from provisa.api.mcp import tool_commands
    from provisa.security.mutation_authz import command_reachable

    by_cypher = cypher_only(state, role).get(name)
    if by_cypher is not None:
        return by_cypher
    if name in tool_commands.COMMAND_OF:
        command = state.tracked_functions.get(tool_commands.COMMAND_OF[name])
        acting = state.roles.get(role)
        if command is None or acting is None or not command_reachable(command, acting):
            return None
        return command
    listed = next((c for c in visible(state, role) if c["name"] == name), None)
    if listed is None:
        return None
    return registered(state, listed["command"])


def registered(state: Any, name: str) -> dict:
    """The command registered as ``name``. A webhook is a command too (REQ-872); a function of the
    name is found first, as a call finds it."""
    if name in state.tracked_functions:
        return state.tracked_functions[name]
    return state.tracked_webhooks[name]


def is_no_query(command: dict) -> bool:
    """Whether ``command`` is of any kind but a query. One that declares no kind is a mutation, as
    list_visible_commands lists it."""
    return command.get("kind", "mutation") != "query"


def is_change(command: dict) -> bool:
    """Whether running ``command`` is a change the person confirms first in Polly's chat
    (REQ-2114): every kind but a query (:func:`is_no_query`), except one that acts on the caller's
    own graph session alone (``caller_scoped``)."""
    return not command.get("caller_scoped") and is_no_query(command)


def name_offered(state: Any, role: str, command: dict) -> str | None:
    """The name ``call_command`` takes for the registered ``command`` as ``role``, or None when it
    serves the role none."""
    name = mcp_name(command)
    return name if name is not None and served(state, role, name) is command else None


def change(state: Any, role: str, name: str) -> dict | None:
    """The command ``name`` calls as ``role`` when running it is a change the person confirms
    first (:func:`is_change`). None for one that runs at once, and for a name the role is served
    no command by, which the call itself refuses."""
    command = served(state, role, name)
    return command if command is not None and is_change(command) else None


# The route the person's browser sends a confirmed command to (status.py).
CONFIRMED_PATH = "/admin/mcp/call-command"


def as_admin_request(
    command: dict, name: str, arguments: dict[str, Any], domains: frozenset[str] | None
) -> dict[str, Any]:
    """The admin_request that runs ``command`` as ``name`` once the person confirms it: what it
    does in a sentence, and the call as its body. ``domains`` are the ones the turn works within
    (REQ-2253), None for no selection. Arguments the command does not take are refused here,
    before the person is asked."""
    _check(name, command.get("arguments") or [], arguments)
    does = (command.get("description") or "").strip().partition(". ")[0].rstrip(".")
    body: dict[str, Any] = {"name": name, "arguments": arguments}
    if domains is not None:
        body["domains"] = sorted(domains)
    return {
        "method": "POST",
        "path": CONFIRMED_PATH,
        "body": body,
        "summary": f"Run the command {name}: {does}." if does else f"Run the command {name}.",
    }


def _check(name: str, declared: list[dict], arguments: dict[str, Any]) -> None:
    """Refuse ``arguments`` that are not those ``declared``, naming the command."""
    import jsonschema

    try:
        jsonschema.validate(instance=arguments, schema=input_schema(declared))
    except jsonschema.ValidationError as exc:
        raise ValueError(f"{name}: {exc.message}") from None


async def _invoked(
    state: Any,
    role: str,
    name: str,
    command: str,
    declared: list[dict],
    arguments: dict[str, Any],
) -> dict[str, Any]:
    """The rows of the registered ``command``, called as ``name`` with ``arguments`` checked
    against those it declares, through the one command invocation."""
    from provisa.api.data.action_exec import bind_named_args, invoke_tracked_function

    _check(name, declared, arguments)
    args = bind_named_args(command, arguments, state, role)
    return {"rows": await invoke_tracked_function(command, args, state, role)}


async def call_served(
    state: Any, role: str, name: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    """Run the command whose MCP tool is ``name`` (``mcp_name``) as ``role``: a system command's
    tool face calls it as that tool does (``tool_commands.call``), any other name is a command's
    own tool (``call``). Both are the one command invocation, admitted for ``role``."""
    from provisa.api.mcp import tool_commands

    if name in tool_commands.COMMAND_OF:
        return {"rows": await tool_commands.call(state, role, name, arguments)}
    return await call(state, role, name, arguments)
