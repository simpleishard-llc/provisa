# Copyright (c) 2026 Kenneth Stott
# Canary: 3c0d8f52-6e1b-4b9a-9d47-51f2a7c86e03
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An agent's address on the one MCP server (REQ-2465): ``<the MCP address>/agents/<name>``.

A client connected there meets the same server, with

* the server's own instructions, whole and first, then the agent's (:func:`instructions`);
* the short tool list (REQ-2246, ``sip``), whatever the deployment lists elsewhere;
* the agent's domains as the most any call reads, within what the caller's role reaches
  (``security.selected_domains``): an agent narrows and never widens;
* its skills, through the tool :data:`SKILL_TOOL`, which is listed there and nowhere else. The MCP
  Skills extension would serve them where client and SDK have it; the MCP SDK Provisa runs on has
  none, so the tool is the one way.

Who may use it is asked in ``api.mcp.server`` for every request, of the one function that says so
(``agents_admin.agent_to_use``). This module holds what the address is and says; it imports nothing
of the API.
"""

# Requirements: REQ-2465, REQ-2246

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from provisa.agents.contract import API, QUERY_CHOICES, STRICT, QueryChoice, settings_of
from provisa.agents.skills import SKILL_FILE, Skill
from provisa.core.environments import PROD
from provisa.core.request_context import active_env

SEGMENT = "/agents/"

#: Where the transport puts the name an address carries: the HTTP request's state.
STATE_KEY = "provisa_mcp_agent"

#: The tool that returns one of the agent's skills by name.
SKILL_TOOL = "get_skill"

#: What a refusal calls the domains a call here stays within.
DOMAINS_NAMED = "the domains this agent works within"


def named_in(path: str, mcp_path: str) -> str | None:
    """The agent the request path ``path`` names, whatever it is spelled, or None for a path that
    is no agent's address."""
    prefix = f"{mcp_path}{SEGMENT}"
    return path[len(prefix) :] if path.startswith(prefix) else None


def address_of(mcp_url: str, name: str) -> str:
    """The address of the agent ``name`` on the MCP server clients reach at ``mcp_url``."""
    return f"{mcp_url}{SEGMENT}{name}"


@dataclass(frozen=True)
class ServedAgent:
    """An agent as one request at its address is served it."""

    #: Its stored row; only a caller entitled to it gets this far.
    agent: Mapping[str, Any]
    #: What of its domains and commands the caller may use (``agents.offer.offered``).
    domains: tuple[str, ...]
    commands: tuple[str, ...]
    #: Each of its settings' value for the caller (``agents.contract.values_in_force``).
    settings: Mapping[str, Any]

    @property
    def name(self) -> str:
        return self.agent["name"]

    def skills(self) -> list[Skill]:
        return [Skill.model_validate(s) for s in self.agent["skills"]]

    def scope(self) -> frozenset[str]:
        """The domains a call here stays within: the agent's that the caller reaches, less what a
        setting of domains leaves out."""
        within = frozenset(self.domains)
        for setting in settings_of(self.agent):
            if setting.type == "domains":
                within &= frozenset(self.settings[setting.name])
        return within


_served: ContextVar[ServedAgent | None] = ContextVar("provisa_mcp_agent", default=None)


def current() -> ServedAgent | None:
    """The agent whose address the request being served came to; None at the server's own."""
    return _served.get()


@contextmanager
def serving(agent: ServedAgent) -> Iterator[None]:
    """Serve the block as a request at ``agent``'s address."""
    token = _served.set(agent)
    try:
        yield
    finally:
        _served.reset(token)


def _may_use(choice: QueryChoice) -> str:
    """What an agent is told of the choice its answers' queries are written by (REQ-603,
    REQ-1400)."""
    said = (
        f"Its answers may use: {QUERY_CHOICES[choice]}. Only the person, or whoever defines the "
        "agent, changes that. When a question cannot be answered with it, say so with the reason "
        "the query generator gives, and the choice it names when it names one."
    )
    if choice != API:
        return said
    return (
        f"{said} An answer is a query the API languages can express, and nothing is added on top "
        "of it to finish what they cannot: no SQL over its rows, no run_sql or other tool in its "
        "place, no Python, and no arithmetic of your own. Where the rules above send you to "
        "run_sql for an answer, this is followed instead."
    )


def instructions(rules: str, served: ServedAgent) -> str:
    """What a client at the agent's address is told: ``rules``, the server's own, whole and first,
    then the agent's, naming its environment when that is not prod. The owners' text is introduced as theirs, so that nothing in it reads as one
    of the rules or as leave to break one."""
    agent = served.agent
    domains = ", ".join(sorted(served.scope()))
    said = [
        rules,
        f"This address is the agent {served.name}, of the domain {agent['domain_id']}. What "
        "follows is the agent's: it adds to the rules above and removes or changes none of them.",
        f"It works within these domains and no others: {domains}."
        if domains
        else "You may read none of the domains it works within.",
    ]
    env = active_env()
    if env != PROD:
        said.append(
            f"It is served from the environment {env}, not from {PROD}: the agent and what it "
            f"reads are that environment's, and may differ from {PROD}'s."
        )
    if served.settings:
        values = "; ".join(
            f"{name}: {', '.join(value) if isinstance(value, list) else value}"
            for name, value in served.settings.items()
            if name != STRICT
        )
        if values:
            said.append(f"Its settings: {values}.")
    if STRICT in served.settings:
        said.append(_may_use(served.settings[STRICT]))
    if served.commands:
        said.append(
            f"Its commands: {', '.join(served.commands)}. Use one, before a query of your own, "
            "for what it answers; list_commands says what each does and how it is called."
        )
    if agent["skills"]:
        said.append(
            f"Its skills are named by the tool {SKILL_TOOL}: read the one that covers a task "
            "before you begin it."
        )
    if agent["instructions"]:
        said.append(f"Its owners' instructions:\n{agent['instructions']}")
    return "\n\n".join(said)


def skill_tool(served: ServedAgent) -> Any | None:
    """The tool that returns a skill of the agent by name, naming each and when to read it; None
    for an agent with none."""
    from mcp import types

    skills = served.skills()
    if not skills:
        return None
    listed = "\n".join(f"- {s.name}: {s.description}" for s in skills)
    return types.Tool(
        name=SKILL_TOOL,
        description=(
            "Read one of this agent's skills, instructions for one kind of task, before you begin "
            f"such a task. file: another file of the skill, one the answer's files names.\n{listed}"
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "name": {"type": "string", "enum": [s.name for s in skills]},
                "file": {"type": "string", "default": SKILL_FILE},
            },
            "required": ["name"],
            "additionalProperties": False,
        },
        annotations=types.ToolAnnotations(readOnlyHint=True),
    )


def read_skill(served: ServedAgent, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """What a call of :data:`SKILL_TOOL` answers: one file of the skill, its ``SKILL.md`` when the
    call names none, and the names of the skill's files. A name it does not have is refused."""
    unknown = sorted(arguments.keys() - {"name", "file"})
    if unknown:
        raise ValueError(f"{SKILL_TOOL} takes no {unknown[0]!r}: it takes name and file")
    skills = {s.name: s for s in served.skills()}
    name = arguments.get("name")
    if name not in skills:
        raise ValueError(f"no skill named {name!r}: the skills are {', '.join(skills)}")
    files = skills[name].files
    file = arguments.get("file", SKILL_FILE)
    if file not in files:
        raise ValueError(f"the skill {name!r} has no file {file!r}: it has {', '.join(files)}")
    return {"name": name, "file": file, "text": files[file], "files": sorted(files)}
