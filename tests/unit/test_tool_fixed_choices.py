# Copyright (c) 2026 Kenneth Stott
# Canary: f3a7a57d-3d83-4f3c-909f-3d5e4219e3da
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A tool field that takes one of a fixed list says the list (REQ-1835, REQ-1387).

Polly was told to relate terms by 'broader', 'narrower' or 'synonym', none of them a type, and
learned the real ones only from the refusal of each guess.
"""

# Requirements: REQ-1835, REQ-1387, REQ-1857

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from provisa.api.mcp import chat, model_tool_specs
from provisa.core.glossary import TERM_EDGE_MEANINGS, TERM_EDGE_TYPES
from provisa.profiler.constraints import CONSTRAINT_KINDS
from provisa.profiler.schema import RESULT_KINDS

_POLLY = {t["name"]: t for t in [*chat._TOOLS, *model_tool_specs.SPECS]}

_CHOICES = {
    ("add_glossary_term_edge", "rel_type"): TERM_EDGE_TYPES,
    ("remove_glossary_term_edge", "rel_type"): TERM_EDGE_TYPES,
    ("decide_profile_constraint", "kind"): CONSTRAINT_KINDS,
    ("get_table_profile", "kinds"): RESULT_KINDS,
}


async def _served() -> dict[str, dict]:
    """Each MCP tool's description and input schema, as a client is sent them."""
    from provisa.api.mcp.server import build_mcp_server

    tools = await build_mcp_server(SimpleNamespace()).list_tools()
    return {t.name: {"description": t.description, "input_schema": t.inputSchema} for t in tools}


def _enum(schema: dict) -> list[str] | None:
    """The list a field offers: its own, its items', or that of the one it is when not null."""
    for part in (schema, *schema.get("anyOf", ())):
        found = part.get("enum") or part.get("items", {}).get("enum")
        if found:
            return found
    return None


@pytest.mark.parametrize(("tool", "field"), _CHOICES)
async def test_polly_and_the_mcp_server_offer_the_fixed_list(tool: str, field: str) -> None:
    for tools in (_POLLY, await _served()):
        offered = _enum(tools[tool]["input_schema"]["properties"][field])
        assert offered == list(_CHOICES[(tool, field)])


async def test_who_adds_a_relationship_is_told_what_each_type_says_and_its_direction() -> None:
    for tools in (_POLLY, await _served()):
        said = tools["add_glossary_term_edge"]["input_schema"]["properties"]["rel_type"][
            "description"
        ]
        assert "X the term_id and Y the to_term_id" in said
        for name, meaning in TERM_EDGE_MEANINGS.items():
            assert f"{name}: {meaning}" in said


async def test_no_tool_names_a_relationship_type_that_is_none() -> None:
    for tools in (_POLLY, await _served()):
        for name in ("add_glossary_term_edge", "remove_glossary_term_edge"):
            text = json.dumps(tools[name]).lower()
            for word in ("broader", "narrower", "'synonym'", "inventing"):
                assert word not in text, (name, word)
