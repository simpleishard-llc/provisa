# Copyright (c) 2027 Kenneth Stott
# Canary: ff61d9b5-ddf0-4c11-9a8e-948911ca0cec
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What the walks of the default demo answer, counted from its own rows (tests/demo_walk.py), and
that a role held to the approved relationships may ask them: a walk is checked hop by hop from a
start whose table registers its primary key (REQ-603), as the demo's pets and users do."""

# Requirements: REQ-348, REQ-603, REQ-751

from __future__ import annotations

import json
from pathlib import Path

import pytest

from provisa.core.config_loader import read_config_with_includes
from tests import demo_walk

_REPO = Path(__file__).resolve().parents[2]
#: The default demo, and the named demos that hold its tables.
_DEMOS = (
    "config/provisa-install.yaml",
    "demo/named/perf/config.yaml",
    "demo/named/starthere/config.yaml",
)
_KEY = "is_primary_key"


def test_the_paths_from_an_inquiry_to_an_employee():
    walked = demo_walk.paths("Inquiries", "Employees", 5)
    assert len(walked) == demo_walk.INQUIRY_TO_EMPLOYEE_PATHS
    assert demo_walk.nodes_by_label(walked) == demo_walk.INQUIRY_TO_EMPLOYEE_NODES


def test_each_of_an_employees_names_near_another_persons_is_found():
    """REQ-2475: Robert Martinez of the shelter, near the store's customer Bob."""
    rows = demo_walk.demo_rows()
    near = demo_walk.suggested(demo_walk.people(rows))
    assert near == {("Employees", 12): "bob@example.com"}


@pytest.mark.parametrize("path", _DEMOS)
def test_the_demos_pets_and_users_register_their_keys(path):
    tables = {t["table"]: t for t in read_config_with_includes(_REPO / path)["tables"]}
    for table in ("pets", "users"):
        keys = [c["name"] for c in tables[table]["columns"] if c.get(_KEY)]
        assert keys == ["id"], table


def _refused(path: str, cypher: str) -> list:
    """What governance refuses of ``cypher`` over the demo at ``path``, for a role that sees every
    row and column and is held to the approved relationships."""
    from provisa.compiler.context import build_context
    from provisa.compiler.rls import RLSContext
    from provisa.compiler.schema_gen import SchemaInput
    from provisa.compiler.sql_validator import validate_sql
    from provisa.compiler.stage2 import build_governance_context
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.graph_rewriter import apply_graph_rewrites
    from provisa.gql.label_map import CypherLabelMap
    from provisa.gql.translator import cypher_to_sql
    from tests.unit.test_named_demo_tour import _schema_rows

    config = json.loads(json.dumps(read_config_with_includes(_REPO / path), default=str))
    rows, column_types, rels = _schema_rows(config)
    keys = {(t["table"], c["name"]) for t in config["tables"] for c in t["columns"] if c.get(_KEY)}
    for row in rows:
        for column in row["columns"]:
            column[_KEY] = (row["table_name"], column["column_name"]) in keys
    role = {"id": "all", "capabilities": [], "domain_access": ["*"]}
    ctx = build_context(
        SchemaInput(
            tables=rows,
            relationships=rels,
            column_types=column_types,
            naming_rules=config.get("naming", {}).get("rules", []),
            role=role,
            domains=config["domains"],
            domain_prefix=config.get("naming", {}).get("domain_prefix", False),
        )
    )
    lm = CypherLabelMap.from_schema(ctx, domain_access=["*"])
    sql, _, graph_vars = cypher_to_sql(parse_cypher(cypher, lm), lm, {})
    gov = build_governance_context("all", RLSContext.empty(), {}, ctx, rows, role, rels)
    return validate_sql(apply_graph_rewrites(sql, graph_vars, lm), ctx, gov, role, rows)


@pytest.mark.parametrize("path", _DEMOS)
@pytest.mark.parametrize(
    "walk",
    [
        "(u:PetStore:Users)-[*1..3]-(p:PetStore:Pets)",
        "(p:PetStore:Pets)-[*1..2]-(u:PetStore:Users)",
        "(u:PetStore:Users)-[*1..2]-(g)",
    ],
)
def test_a_role_held_to_the_relationships_walks_from_pets_and_users(path, walk):
    assert _refused(path, f"MATCH {walk} RETURN count(*) AS n") == []
