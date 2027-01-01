# Copyright (c) 2026 Kenneth Stott
# Canary: 0f3ab84d-54e3-4819-a4d9-cd2969edd1fd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Ask your data, the agent Provisa ships (REQ-2465).

It is defined as any agent is, by the parts every agent has, and nothing in Provisa treats it apart
once it is served: a copy of it answers as it does. Its page is a layout of the shared blocks, its
steps are the query generator (the tool generate_explore_queries) and its instructions, and its
settings are the domains it works in, what its queries may use (REQ-603), and the languages they
are written in.

What sets it apart is where it is kept. It is no row of the organization's model, so no export,
deploy or import carries it, and its name is taken. It is made when it is served: it works within
every domain of the model, and is granted to every role. What a person reads through it is still
theirs alone: a domain they do not reach is not offered to them (``agents.offer``), and a list of
the agents they may use can leave it out (REQ-2219).
"""

# Requirements: REQ-2465, REQ-2469

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from provisa.agents.contract import API, LANGUAGES, QUERY_CHOICES, QUERY_LANGUAGES, STRICT
from provisa.agents.plan import reasoning

if TYPE_CHECKING:
    from provisa.core.database import Connection

NAME = "ask_your_data"

#: Provisa's own domain, where what it ships sits, as its commands do (core/system_commands.yaml).
DOMAIN = "meta"

_PURPOSE = (
    "Answer a question about the data in plain words, with its rows, its queries and how it was "
    "answered."
)

_INSTRUCTIONS = """\
You answer questions from data, and change nothing.

A question about data is answered in these steps:
1. Call generate_explore_queries with the question exactly as the person wrote it. A question that \
builds on an earlier one is first written out as a whole question of its own: what it asks, with \
every condition of the earlier ones that still holds.
2. It writes the query, runs it and returns the rows, and those rows are the answer. Never write or \
change a query yourself in its place, and never run its query again.
3. Then call update_results at once. answer is that step's number alone, the integer 1 for the \
result that begins Step 1. summary says in one to three plain sentences what the rows say, with no \
digit in it: a value is named by its row, counted from 0, and its column as the result spells it, \
so {{answer.0.total}} is the column total of the first row, and a number that is in no row is left \
out.
4. Say no more in the chat than a sentence.

When it returns an error there is no answer: say so plainly with its reason, and how the question \
might be put instead. When a question could mean two different things, ask which before you call it. \
A question about an answer already given, or about what data there is, is answered in the chat alone."""

_CONTRACT = {
    "ask": [],
    "results": [
        {
            "name": "answer",
            "type": "rows",
            "description": "The rows that answer the question.",
            "source": None,
        },
        {
            "name": "summary",
            "type": "text",
            "description": "What the rows say, in plain words.",
            "source": None,
        },
    ],
}


def _setting(name: str, type_: str, default: Any = None, options: Iterable[str] = ()) -> dict:
    return {
        "name": name,
        "type": type_,
        "default": default,
        "options": list(options),
        "setter": "person",
    }


_SETTINGS = [
    _setting("domains", "domains"),
    _setting(STRICT, "choice", API, QUERY_CHOICES),
    _setting(LANGUAGES, "choices", list(QUERY_LANGUAGES), QUERY_LANGUAGES),
]


def _block(widget: str, width: str = "whole", **parameters: Any) -> dict[str, Any]:
    return {"widget": widget, "width": width, "parameters": parameters}


_LAYOUT = [
    _block("guidance", folded=True),
    _block("question_box"),
    _block("setting", setting="domains", in_box=True),
    _block("role", in_box=True),
    _block("setting", setting=STRICT, in_box=True),
    _block("setting", setting=LANGUAGES, in_box=True),
    _block("suggested_questions", source="model"),
    _block("answer_heading"),
    _block("text", result="summary"),
    _block("chart", "half", result="answer", table_switch=True),
    _block("explanation", "half", expanded=True),
    _block("queries", expanded=True),
    _block("conversation", place="follow_up"),
]


def _granted_to(roles: Iterable[str]) -> list[str]:
    """Those of ``roles`` a grant can name. A runtime's roles hold beside them the ephemeral role a
    set of held roles acts as (REQ-1620), which is never listed: its members reach the agent."""
    from provisa.security.rights import is_meta_role_id

    return [role for role in roles if not is_meta_role_id(role)]


def definition(domains: Iterable[str], roles: Iterable[str]) -> dict[str, Any]:
    """The agent as a stored one is read, over ``domains`` and granted to ``roles``."""
    return {
        "name": NAME,
        "domain_id": DOMAIN,
        "roles": _granted_to(roles),
        "purpose": _PURPOSE,
        "contract": _CONTRACT,
        "other_domains": [d for d in domains if d != DOMAIN],
        "commands": [],
        "hints": {},
        "instructions": _INSTRUCTIONS,
        "skills": [],
        "settings": _SETTINGS,
        "update_when": "Any question whose answer is rows of data.",
        "plan": [step.model_dump() for step in reasoning()],
        "chat_page": True,
        "layout": _LAYOUT,
        "views": ["results", "chat"],
        "opening_message": None,
        "suggested_questions": [],
        # REQ-2468: no application's page embeds its chat.
        "sites": [],
    }


def ref(roles: Iterable[str]) -> tuple[str, str, tuple[str, ...]]:
    """The agent as an entitlement list can name it (``repositories.agent.refs``)."""
    return NAME, DOMAIN, tuple(_granted_to(roles))


async def _shipped(conn: "Connection", roles: Iterable[str]) -> dict[str, Any]:
    from provisa.core.repositories import domain as domain_repo

    return definition([d["id"] for d in await domain_repo.list_all(conn)], roles)


async def held(conn: "Connection", name: str, roles: Iterable[str]) -> dict[str, Any] | None:
    """The agent ``name`` a person may be offered: the organization's own, or the shipped one,
    which every one of ``roles`` is granted."""
    from provisa.core.repositories import agent as agent_repo

    return await (_shipped(conn, roles) if name == NAME else agent_repo.get(conn, name))


async def all_held(conn: "Connection", roles: Iterable[str]) -> list[dict[str, Any]]:
    """Every agent a person may be offered, the shipped one first."""
    from provisa.core.repositories import agent as agent_repo

    return [await _shipped(conn, roles), *await agent_repo.list_all(conn)]
