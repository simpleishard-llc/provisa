# Copyright (c) 2026 Kenneth Stott
# Canary: a00f8d9c-62e4-4d47-aff7-f35cadd7f941
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-01): the MCP server's entity tools over the Streamable-HTTP MCP
transport of one real server, on the entity graph scenario's model (``test_entity_graph_e2e``):
entity ``lei`` fed by GLEIF level 1, ``parent_of`` stated by level 2 (B2 parent of A1, C3 parent
of B2).

* resolve_entity normalizes a value by the entity's rules to its hub key, and scores a near value
  by similarity when asked;
* entity_references names A1's link to the analyst, who reads GLEIF, and counts it for the hub
  reader, who does not;
* entity_neighbors walks from A1 to its ancestors with path confidence for the analyst; for the
  hub reader the edge is counted, never walked.

Lands on the TEST instance only: one real server over a database the harness creates."""

# Requirements: REQ-2281

from __future__ import annotations

import asyncio
import json

import pytest

from tests.integration.test_entity_graph_e2e import _keys, graph, server  # noqa: F401

pytestmark = [pytest.mark.integration]


def _mcp(boot, tool: str, args: dict) -> tuple[bool, str]:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def _go() -> tuple[bool, str]:
        url = f"http://127.0.0.1:{boot.ports['mcp']}/mcp"
        async with streamablehttp_client(url) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.call_tool(tool, args)
                return bool(result.isError), "".join(getattr(c, "text", "") for c in result.content)

    # Asserted by the caller: inside the client's task group a failure arrives wrapped in a group.
    return asyncio.run(_go())


def _ok(boot, tool: str, args: dict) -> dict:
    is_error, text = _mcp(boot, tool, args)
    assert not is_error, text
    return json.loads(text)


def test_resolve_entity_normalizes_a_value_to_its_hub_key(graph):  # noqa: F811
    k = _keys(graph)
    exact = _ok(graph, "resolve_entity", {"entity": "lei", "value": "  A1 ", "role": "hub_reader"})
    assert exact["normalized"] == "A1"
    assert [(m["hub_key"], m["score"]) for m in exact["matches"]] == [(k["A1"], 1.0)]
    near = _ok(
        graph,
        "resolve_entity",
        {"entity": "lei", "value": "A7", "min_score": 0.5, "role": "hub_reader"},
    )
    assert [(m["canonical_value"], m["score"]) for m in near["matches"]] == [("A1", 0.5)]


def test_entity_references_names_values_to_a_domain_reader_and_counts_them_otherwise(graph):  # noqa: F811
    k = _keys(graph)
    args = {"entity": "lei", "hub_key": k["A1"]}
    seen = _ok(graph, "entity_references", {**args, "role": "gleif_analyst"})
    assert seen["references"] == {"gleif": {"level1": {"lei": [{"raw_value": "A1", "score": 1.0}]}}}
    assert seen["hidden_count"] == 0
    counted = _ok(graph, "entity_references", {**args, "role": "hub_reader"})
    assert counted["references"] == {} and counted["hidden_count"] == 1
    assert "level1" not in json.dumps(counted)


def test_entity_neighbors_walks_the_graph_with_path_confidence(graph):  # noqa: F811
    k = _keys(graph)
    walked = _ok(
        graph,
        "entity_neighbors",
        {"entity": "lei", "hub_key": k["A1"], "depth": 2, "role": "gleif_analyst"},
    )
    assert [(n["canonical_value"], n["depth"], n["confidence"]) for n in walked["neighbors"]] == [
        ("B2", 1, 1.0),
        ("C3", 2, 1.0),
    ]
    assert [s["rel"] for s in walked["neighbors"][1]["path"]] == ["child_of", "child_of"]
    assert walked["hidden_edges"] == 0
    hidden = _ok(
        graph,
        "entity_neighbors",
        {"entity": "lei", "hub_key": k["A1"], "depth": 2, "role": "hub_reader"},
    )
    assert hidden["neighbors"] == [] and hidden["hidden_edges"] == 1
