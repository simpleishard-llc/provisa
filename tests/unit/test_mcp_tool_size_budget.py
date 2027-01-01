# Copyright (c) 2026 Kenneth Stott
# Canary: 3b8e6f20-5c1a-4d97-b2e4-91f0a7c6d835
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The MCP server's tool definitions stay within a size budget.

A client is sent every tool's name, description and schemas on every model call, so their size is
paid on every turn. Measured as ``scripts/mcp_tool_size.py`` measures it.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from scripts.mcp_tool_size import estimate_tokens, mcp_tool_sizes, polly_tool_sizes, report

_REPO = Path(__file__).resolve().parents[2]

# Total serialized characters of tools/list. Set a little above the measured size (43,777 chars,
# 88 tools, 2026-11-13). Raise it only deliberately, for a tool or text worth its cost.
# Raised from 45_000 deliberately: the six tag-edit tools (assign, unassign, cite and uncite for
# an assignment and for a definition) add 3,167 chars, condensed to the least a model needs.
# Raised from 48_000 deliberately (REQ-2147, amended 2026-11-25): the four classification-kind
# tools (list, create, change, delete) bring the measured size to 50,535 chars; a custom kind's
# pattern, check, ignore, threshold, mask and term are each a field a model must fill.
# Raised from 51_000 deliberately (REQ-2281, amended 2026-12-01): the seven entity tools (list,
# describe, resolve, references, neighbors, and the exclusion and grounding requests) add 3,072
# chars, bringing the measured size to 53,607 chars.
# Raised from 54_000 deliberately (REQ-2282, amended 2026-12-02): search_text adds 744 chars (the
# list was 53,969, its question, domains, tables and k, and when to use it over search_catalog and
# search_reference_library), bringing the measured size to 54,713 chars.
# Raised from 55_000 deliberately (REQ-2411, 2026-12-16): the five channel tools (create, invite,
# post, read, list) add 1,834 chars, bringing the measured size to 56,829 chars; read_channel's
# description carries when to check channels, for clients that ignore the server's instructions.
# Raised from 57_000 deliberately (REQ-1835, 2026-12-27): the fixed lists a caller chooses from (the
# ten term relationship types with what each says and its direction, the profile result kinds and
# the constraint kinds) add 1,062 chars, bringing the measured size to 57,985 chars; without them an
# agent guessed a type and learned the real ones from each refusal.
BUDGET_CHARS = 58_500


async def test_tool_definitions_fit_the_budget(monkeypatch):
    # jev_evaluate is listed only with a Jev key; the budget is for the default tool list.
    monkeypatch.delenv("TYPESAFEAI_API_KEY", raising=False)
    sizes = await mcp_tool_sizes()
    total = sum(sizes.values())
    largest = sorted(sizes.items(), key=lambda kv: -kv[1])[:5]
    assert total <= BUDGET_CHARS, (
        f"The MCP tool definitions are {total:,} chars (~{estimate_tokens(total):,} tokens), over "
        f"the {BUDGET_CHARS:,} budget; every client pays this on every model call. Condense "
        f"descriptions to what a model needs to pick and call the tool (see "
        f"scripts/mcp_tool_size.py for per-tool sizes; largest: {largest}), or raise "
        f"BUDGET_CHARS deliberately in {__file__}."
    )


def _run_script(*args: str) -> str:
    # A process of its own, as the budget's failure message has people run it: nothing has imported
    # the API layer there. The Jev key is set to show the measured list does not depend on it.
    done = subprocess.run(
        [sys.executable, str(_REPO / "scripts" / "mcp_tool_size.py"), *args],
        cwd=_REPO,
        env={**os.environ, "TYPESAFEAI_API_KEY": "not-a-key"},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.rstrip("\n")


async def test_the_script_prints_the_budgeted_sizes_on_its_own(monkeypatch):
    monkeypatch.delenv("TYPESAFEAI_API_KEY", raising=False)
    assert _run_script() == report("MCP server tools/list", await mcp_tool_sizes())


def test_the_script_prints_pollys_sizes_on_its_own():
    assert _run_script("--polly") == report("Polly (chat.py _TOOLS)", polly_tool_sizes())


async def test_no_schema_carries_a_title(monkeypatch):
    monkeypatch.delenv("TYPESAFEAI_API_KEY", raising=False)
    from types import SimpleNamespace

    from provisa.api.mcp.server import build_mcp_server

    for tool in await build_mcp_server(SimpleNamespace()).list_tools():
        assert '"title"' not in tool.model_dump_json(by_alias=True, exclude_none=True), tool.name


def test_drop_titles_keeps_a_property_named_title():
    from provisa.api.mcp.server import _drop_titles

    schema = {
        "title": "fArguments",
        "type": "object",
        "properties": {
            "title": {"title": "Title", "type": "string", "default": {"title": "kept"}},
            "items": {"anyOf": [{"title": "X", "type": "integer"}, {"type": "null"}]},
        },
        "$defs": {"title": {"title": "T", "type": "object"}},
    }
    _drop_titles(schema)
    assert schema == {
        "type": "object",
        "properties": {
            "title": {"type": "string", "default": {"title": "kept"}},
            "items": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        },
        "$defs": {"title": {"type": "object"}},
    }
