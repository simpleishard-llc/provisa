# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 7e501644-d944-410b-9b75-47b483e2d5de
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every relationship a shipped demo or sample configuration declares states its kind (REQ-2371,
amended 2026-12-01; four kinds, amended 2026-12-03): bounded by cardinality. A unique referencing
column (one-to-one) is identity, never hierarchical; a repeating one (one-to-many), a self-reference
and a junction are an edge, hierarchical or related; a self-reference to a parent is hierarchical
(cardinality gives the hierarchy its direction). A stated kind loads confirmed. The graphql-demo
source's seeded relationships (app_startup._DEMO_GRAPHQL_RELATIONSHIPS) state theirs too."""

# Requirements: REQ-2371

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from provisa.core.models import ProvisaConfig, RelationKind

_REPO = Path(__file__).resolve().parents[2]
_FILES = sorted(
    [
        *(_REPO / "config").glob("provisa*.yaml"),
        *(_REPO / "demo" / "named").glob("*/config.yaml"),
        *(_REPO / "demo" / "sources").glob("*/fragment.yaml"),
        _REPO / "scripts" / "new_demo_template" / "config.yaml",
    ]
)


def _declared(path: Path) -> list[dict]:
    return (yaml.safe_load(path.read_text()) or {}).get("relationships") or []


_EDGE = frozenset({RelationKind.hierarchical, RelationKind.related})


def _shape_kinds(rel: dict) -> frozenset[RelationKind] | None:
    """The kinds the rule allows from the relationship alone; None where it turns on whether a
    many-to-one's referencing column is a key of its table."""
    self_reference = rel["source_table_id"] == rel.get("target_table_id")
    if self_reference and "parent" in (rel.get("source_column") or ""):
        return frozenset({RelationKind.hierarchical})
    if self_reference or rel.get("via_table"):
        return _EDGE
    if rel["cardinality"] == "one-to-one":
        return frozenset({RelationKind.identity})
    if rel["cardinality"] == "one-to-many":
        return _EDGE
    return None


@pytest.mark.parametrize("path", _FILES, ids=lambda p: str(p.relative_to(_REPO)))
def test_every_shipped_relationship_states_its_kind_by_the_rule(path):
    unstated = [r["id"] for r in _declared(path) if "relation_kind" not in r]
    assert not unstated, f"{path.name}: relationships stating no kind: {unstated}"
    for rel in _declared(path):
        kind = RelationKind(rel["relation_kind"])
        allowed = _shape_kinds(rel)
        assert allowed is None or kind in allowed, (rel["id"], kind, allowed)


def test_the_graphql_demo_seed_states_each_kind():
    from provisa.api.app_startup import _DEMO_GRAPHQL_RELATIONSHIPS

    for rel_id, src, tgt, _sc, _tc, cardinality, _alias, kind in _DEMO_GRAPHQL_RELATIONSHIPS:
        allowed = _shape_kinds(
            {"source_table_id": src, "target_table_id": tgt, "cardinality": cardinality}
        )
        assert allowed is None or RelationKind(kind) in allowed, rel_id


def test_a_stated_kind_loads_confirmed_and_none_stated_loads_unstated():
    rel = {
        "id": "billing-customer",
        "source_table_id": "billing",
        "target_table_id": "customers",
        "source_column": "customer_id",
        "target_column": "id",
        "cardinality": "many-to-one",
    }
    config = ProvisaConfig.model_validate(
        {
            "sources": [],
            "domains": [],
            "tables": [],
            "roles": [],
            "relationships": [
                {**rel, "relation_kind": "related"},
                {**rel, "id": "billing-customer-2"},
            ],
        }
    )
    assert [(r.relation_kind, r.relation_kind_confirmed) for r in config.relationships] == [
        (RelationKind.related, True),
        (None, False),
    ]
