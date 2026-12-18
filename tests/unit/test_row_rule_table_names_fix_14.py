# Copyright (c) 2026 Kenneth Stott
# Canary: 3c9e6a1f-58d2-4b07-a4e3-91f0d7b2c865
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1366: the compile preview (api.admin.dev_queries) routes a statement as the run does --
by every table the governed statement reads, a table only a row rule reads included, and that
table's source (stage2.extract_sources) -- never by the served tables the compiler named alone."""

# Requirements: REQ-1366

from __future__ import annotations

import pytest

from provisa.api.admin.dev_queries import _apply_pipeline_transforms
from provisa.compiler.rls import RLSContext, read_rule
from provisa.compiler.sql_types import RegisteredTable
from tests.sql_text import compiled_query
from tests.unit.test_compile_preview_governed import _state, _table

pytestmark = pytest.mark.asyncio


def _with_an_entitlement_table_elsewhere():
    """The preview's state with domain ent's ``grants`` (table 3, physical ``secure.grants``)
    registered in source ``pg2`` and served to no one; the analyst's rule on orders reads it."""
    ctx, state = _state()
    grants = _table(3, "grants", ["id"])
    grants.update(domain_id="ent", schema_name="secure", source_id="pg2")
    state.tables.append(grants)
    ctx.registry = (
        *(
            RegisteredTable(m.table_id, "sales", "sales", m.table_name, "pg", m.table_name, "pg")
            for m in ctx.tables.values()
        ),
        RegisteredTable(3, "ent", "secure", "grants", "pg2", "grants", "pg2"),
    )
    state.source_types = {"pg": "postgresql", "pg2": "postgresql"}
    state.masking_rules = {}
    state.rls_contexts["analyst"] = RLSContext({1: read_rule("id IN (SELECT id FROM ent.grants)")})
    return state


async def test_the_preview_routes_by_the_source_of_a_table_a_rule_reads(monkeypatch):
    import provisa.api.app as app_mod

    state = _with_an_entitlement_table_elsewhere()
    monkeypatch.setattr(app_mod, "state", state, raising=False)
    compiled = compiled_query(
        'SELECT "t0"."id" FROM "sales"."orders" "t0"', root_field="orders", sources={"pg"}
    )
    shown, _mv, routed = await _apply_pipeline_transforms(
        compiled, state.surfaces["analyst"], "analyst", [], state
    )
    assert "grants" in shown.sql, shown.sql  # governance applied the rule
    assert shown.sources == {"pg", "pg2"}, shown.sources
    assert set(routed) == {1, 3}, routed
