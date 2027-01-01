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
entity ``lei`` made from a grounded term, fed by GLEIF level 1's LEI (an identifier of kind lei)
and legal name (a name) and level 2's child (an identifier), ``CHILD_OF`` stated from child to
parent by every row of level 2's registered relationship and read both ways (B2 parent of A1, C3
parent of B2, A1 parent of Z9).

* resolve_entity normalizes a name by the entity's name rules, and an identifier by its kind's, to
  its hub key, and scores a near name by similarity when asked;
* entity_references names A1's links to the analyst, who reads GLEIF, and counts them for the hub
  reader, who does not; with the entity's disclosure hidden, not even the count;
* entity_neighbors walks from A1 to its ancestors and its branch with path confidence for the
  analyst; for the hub reader A1's edges are counted, never walked, and with disclosure hidden
  not counted;
* request_entity_grounding raises an entity_grounding request and grounds nothing.

Lands on the TEST instance only: one real server over a database the harness creates."""

# Requirements: REQ-2281, REQ-2375

from __future__ import annotations

import asyncio
import json

import pytest

from tests.integration.test_entity_graph_e2e import (  # noqa: F401
    _admin_graphql,
    _keys,
    _sql,
    _steward,
    graph,
    server,
)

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
    by_name = _ok(
        graph,
        "resolve_entity",
        {"entity": "lei", "value": "  Alpha, LTD. ", "role": "gleif_analyst"},
    )
    assert by_name["normalized"] == "alpha"
    assert [(m["hub_key"], m["display_name"], m["score"]) for m in by_name["matches"]] == [
        (k["A1"], "Alpha Ltd", 1.0)
    ]
    by_lei = _ok(
        graph,
        "resolve_entity",
        {"entity": "lei", "value": " a-1 ", "kind": "lei", "role": "gleif_analyst"},
    )
    assert by_lei["normalized"] == "A1"
    assert [m["hub_key"] for m in by_lei["matches"]] == [k["A1"]]
    near = _ok(
        graph,
        "resolve_entity",
        {"entity": "lei", "value": "Alpho", "min_score": 0.75, "role": "gleif_analyst"},
    )
    assert [(m["hub_key"], m["score"]) for m in near["matches"]] == [(k["A1"], 0.8)]


def test_resolve_entity_matches_no_row_of_a_source_the_role_does_not_read(graph):  # noqa: F811
    # REQ-2281 (amended 2026-12-14): the hub's names and identifiers are GLEIF's.
    for asked in (
        {"value": "Alpha Ltd"},
        {"value": "A1", "kind": "lei"},
        {"value": "Alpho", "min_score": 0.75},
        {"value": "Nobody"},
    ):
        found = _ok(graph, "resolve_entity", {"entity": "lei", "role": "hub_reader", **asked})
        assert found["matches"] == [], asked


def _places(found: dict) -> set[tuple[str, str, str]]:
    return {
        (table, column, item["raw_value"])
        for by_table in found.values()
        for table, by_column in by_table.items()
        for column, items in by_column.items()
        for item in items
    }


def test_entity_references_names_values_to_a_domain_reader_and_counts_them_otherwise(graph):  # noqa: F811
    k = _keys(graph)
    args = {"entity": "lei", "hub_key": k["A1"]}
    seen = _ok(graph, "entity_references", {**args, "role": "gleif_analyst"})
    assert set(seen["references"]) == {"gleif"}
    places = _places(seen["references"])
    assert {("level1", "lei", "A1"), ("level1", "legal_name", "Alpha Ltd")} <= places
    assert seen["mentions"] == {} and seen["hidden_count"] == 0
    # REQ-2375: each source row says the rule, the evidence and the score it belongs by.
    told = [
        (r["table_name"], r["rule"], r["key_space"], e["column_name"], e["value"])
        for r in seen["rows"]
        for e in (seen["spellings"][i] for i in r["evidence"])
    ]
    assert ("level1", "identifier", "lei", "lei", "A1") in told, seen["rows"]
    assert all(0 < r["score"] <= 1 for r in seen["rows"])
    counted = _ok(graph, "entity_references", {**args, "role": "hub_reader"})
    assert counted["rows"] == counted["spellings"] == []
    assert counted["references"] == {} and counted["mentions"] == {}
    assert counted["hidden_count"] == len(places)
    assert "level1" not in json.dumps(counted)


def test_the_rules_a_catalog_is_told_are_counted_by_a_governed_read(graph):  # noqa: F811
    """REQ-2375: the read a catalog's record rules are made of, by the server's own pipeline."""
    from provisa.api.mcp.entity_tools import _domain_table, _hub, _values
    from provisa.entities.record_rules import RULES_READ, rules_sql
    from provisa.entities.served import link_table

    links, columns = _domain_table(link_table("gleif")), {"level1": {"lei", "legal_name"}}
    rows = _sql(
        graph,
        "ana",
        "gleif_analyst",
        rules_sql(links, (_hub("lei"), _values("lei")), "lei", columns),
    )
    assert all(set(r) == set(RULES_READ) for r in rows), rows
    counted = {(r["source_table"], r["decided_by"], r["rung"]): r for r in rows}
    told = counted[("level1", "lei", "identifier")]
    assert told["rung_key_space"] == "lei" and told["aliased"] is False
    assert told["matched_rows"] >= 1 and 0 < told["least"] <= told["greatest"] <= 1
    # A reader not served the hub and its values is given the same counts without them.
    plain = _sql(graph, "ana", "gleif_analyst", rules_sql(links, None, "lei", columns))
    assert [r["matched_rows"] for r in plain] == [r["matched_rows"] for r in rows]


def test_entity_neighbors_walks_the_graph_with_path_confidence(graph):  # noqa: F811
    k = _keys(graph)
    walked = _ok(
        graph,
        "entity_neighbors",
        {"entity": "lei", "hub_key": k["A1"], "depth": 2, "role": "gleif_analyst"},
    )
    # Neighbors come by depth, then by hub key (opaque), so the expectation is sorted the same way.
    assert sorted(
        (n["depth"], n["display_name"], n["confidence"]) for n in walked["neighbors"]
    ) == [
        (1, "Beta Holdings", 1.0),
        (1, "Zeta Branch", 1.0),
        (2, "Gamma Group", 1.0),
    ]
    assert [n["depth"] for n in walked["neighbors"]] == [1, 1, 2]
    # One name read both ways (REQ-2281, amended 2026-12-03: no inverse names are served): Z9 is
    # A1's child, so A1 reaches it against Z9's CHILD_OF edge.
    paths = {
        n["display_name"]: [(s["rel"], s["direction"]) for s in n["path"]]
        for n in walked["neighbors"]
    }
    assert paths == {
        "Beta Holdings": [("CHILD_OF", "out")],
        "Zeta Branch": [("CHILD_OF", "in")],
        "Gamma Group": [("CHILD_OF", "out"), ("CHILD_OF", "out")],
    }
    assert walked["hidden_edges"] == 0
    hidden = _ok(
        graph,
        "entity_neighbors",
        {"entity": "lei", "hub_key": k["A1"], "depth": 2, "role": "hub_reader"},
    )
    # A1's two edges (to its parent B2 and its branch Z9) are counted; the walk stops at them.
    assert hidden["neighbors"] == [] and hidden["hidden_edges"] == 2


def test_hidden_disclosure_hides_the_counts(graph):  # noqa: F811
    k = _keys(graph)
    args = {"entity": "lei", "hub_key": k["A1"], "role": "hub_reader"}
    _steward(graph, "PATCH", "/admin/entities/lei", {"disclosure": "hidden"})
    try:
        references = _ok(graph, "entity_references", args)
        neighbors = _ok(graph, "entity_neighbors", {**args, "depth": 2})
    finally:
        _steward(graph, "PATCH", "/admin/entities/lei", {"disclosure": "count"})
    assert references["references"] == {} and references["hidden_count"] is None
    assert neighbors["neighbors"] == [] and neighbors["hidden_edges"] is None


def test_request_entity_grounding_raises_an_entity_grounding_request(graph):  # noqa: F811
    tables = {
        t["tableName"]: t["id"]
        for t in _admin_graphql(graph, "{ tables { id tableName } }")["tables"]
    }
    asked = _ok(
        graph,
        "request_entity_grounding",
        {
            "entity": "lei",
            "table_id": tables["level2"],
            "column": "parent",
            "reason": "the parent is an LEI too",
            "grounding_role": "identifier",
            "key_space": "lei",
            "role": "gleif_analyst",
        },
    )
    assert asked["status"] == "pending" and "create_relationship" in asked["message"]
    # Nothing is grounded until a steward approves it: level 2's parent feeds no entity yet.
    columns = _steward(graph, "GET", "/admin/entities/columns")
    assert "parent" not in columns.get(str(tables["level2"]), {})
