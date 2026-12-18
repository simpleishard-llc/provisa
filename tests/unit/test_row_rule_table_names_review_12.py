# Copyright (c) 2026 Kenneth Stott
# Canary: 5d7e2a91-4b3c-4f86-9e10-c2a8f6d4b937
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Twelfth review probes (REQ-1366, REQ-039): a rule's table outside the role's surface is lowered
to its own catalog-physical relation (sql_rewrite.physical_relations), but routing counts the
sources of the role's surface only (stage2.extract_sources reads ``ctx.tables``). A rule reading
an entitlement table kept in another source routes the statement DIRECT to the governed table's
source, which drops every catalog (sql_rewrite.strip_catalog_tree): the rule's subquery is then
answered by whatever that source holds at the same ``schema.table`` -- never the table governance
and the save-time validator named."""

# Requirements: REQ-1366, REQ-039

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from provisa.compiler.rls import RLSContext, read_rule
from provisa.compiler.sql_types import RegisteredTable
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.test_approval_hook_holds import _PATHS, _every_path, two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, _route, pipeline  # noqa: F401
from tests.unit.test_row_rule_table_names_review_10 import entitled  # noqa: F401


@pytest.fixture
def elsewhere(entitled):  # noqa: F811
    """``entitled`` with domain ent's ``grants`` (table 3, physical ``secure.grants``) kept in
    source ``pg2``, catalog ``pg2``: an entitlement table in its own database."""
    state = entitled.state
    state.tables[2]["source_id"] = "pg2"
    state.source_dialects = {**state.source_dialects, "pg2": "postgres"}
    state.source_types = {**state.source_types, "pg2": "postgresql"}
    ctx = state.contexts["analyst"]
    ctx.registry = tuple(
        RegisteredTable(h.table_id, h.domain_id, h.schema, h.table, "pg2", h.physical, "pg2")
        if h.table_id == 3
        else h
        for h in ctx.registry
    )
    return entitled


@pytest.mark.asyncio
@_every_path
async def test_a_rule_reading_a_table_in_another_source_routes_to_that_source(elsewhere, path):
    """A rule on orders reads domain ent's ``grants``, kept in source ``pg2``. The engine-bound
    statement reads ``pg2.secure.grants``, so the sources the statement is routed by include
    ``pg2``: routed DIRECT to ``pg`` alone, every catalog is dropped and the rule reads ``pg``'s
    own ``secure.grants`` -- whatever that holds -- admitting the orders it was written to
    withhold."""
    from provisa.compiler.stage2 import extract_sources

    routed: list[tuple[str, set[str]]] = []

    async def _capture(exec_sql, governed_sql, gov_ctx, ctx, state, **kwargs):
        routed.append(
            (
                exec_sql.sql(dialect="postgres"),
                extract_sources(kwargs["governed_tree"], gov_ctx, ctx),
            )
        )
        return await _route(exec_sql, governed_sql, gov_ctx, ctx, state, **kwargs)

    elsewhere.state.rls_contexts["analyst"] = RLSContext(
        {1: read_rule("id IN (SELECT id FROM ent.grants)")}
    )
    # patch.object, never monkeypatch: see test_row_rule_table_names_review_9.engine_bound.
    with patch.object(elsewhere.mod, "_optimize_and_route", AsyncMock(side_effect=_capture)):
        await _PATHS[path](elsewhere, "SELECT id FROM sales.orders")
    assert routed, "the statement was never routed"
    for lowered, sources in routed:
        assert '"pg2"."secure"."grants"' in lowered, lowered
        assert "pg2" in sources, (sources, lowered)
