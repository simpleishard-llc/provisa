# Copyright (c) 2026 Kenneth Stott
# Canary: 4d2a7c91-0e6b-4f53-9a18-b7c3e5f20d64
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Fourteenth review probes (REQ-1366, REQ-1661, REQ-2403): routing counts every table a row rule
reads (``_route_by_model``: a rule table the operator floors puts its source on its replica), and
the response cache now keeps an answer by them (``_Plan.cache_table_ids``). Residency does not:
``query_residency.make_resident`` and ``ModelAnswers.asks_residency`` judge ``_Plan.table_ids``,
the caller's statement before governance. A rule's entitlement table served from a replica is
then routed to that replica but never built, waited for or judged fresh for the reader: the rule
decides access from whatever the replica last held, so an entitlement revoked at the source keeps
granting rows until something else refreshes the copy."""

# Requirements: REQ-1366, REQ-1661, REQ-2403

from __future__ import annotations

import pytest

from provisa.compiler.directives import CacheHint
from provisa.compiler.rls import RLSContext, read_rule
from tests.sql_text import entry_statement
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.test_approval_hook_holds import two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401
from tests.unit.test_row_rule_table_names_review_10 import entitled  # noqa: F401

_SQL = "SELECT id FROM sales.orders"


async def _raw(p):
    return await p.mod._govern_and_route(_SQL, "analyst")


async def _compiled(p):
    return await p.mod._govern_and_route_compiled(
        entry_statement(_SQL),
        "analyst",
        cache_hint=CacheHint(opt_in=False, ttl=None),
        sdl_joins=True,
    )


_PLANS = {"raw": _raw, "compiled": _compiled}


@pytest.fixture
def ruled(entitled):  # noqa: F811
    """The analyst's rule on orders reads domain ent's ``grants`` (table 3), outside the surface."""
    entitled.state.rls_contexts["analyst"] = RLSContext(
        {1: read_rule("id IN (SELECT id FROM ent.grants)")}
    )
    return entitled


@pytest.mark.asyncio
@pytest.mark.parametrize("path", list(_PLANS))
async def test_a_rule_tables_replica_is_made_resident_before_the_read(ruled, path, monkeypatch):
    """The read asks residency for every table the governed statement reads: grants, which only
    the rule reads, is built and judged fresh for the reader before the rule decides access."""
    from provisa.federation import query_residency

    plan = await _PLANS[path](ruled)
    asked: list[frozenset[int]] = []

    async def _ensure_resident(state, source_ids, *, reader_role, table_ids, from_source):
        asked.append(frozenset(table_ids))
        return query_residency.Residency()

    monkeypatch.setattr(query_residency, "ensure_resident", _ensure_resident)
    await query_residency.make_resident(ruled.state, plan)
    assert asked and 3 in asked[0], asked


@pytest.mark.asyncio
@pytest.mark.parametrize("path", list(_PLANS))
async def test_the_model_asks_residency_for_a_table_only_a_rule_reads(ruled, path):
    """The model judges grants (a replica, a region's table): a plan whose rule reads it asks
    residency, as one naming it does. Answered by the statement's tables alone, the read skips
    residency and the rule reads the replica as it last stood."""
    from provisa.federation.model_answers import ModelAnswers

    plan = await _PLANS[path](ruled)
    answers = ModelAnswers(
        wakes=False,
        judged=frozenset({3}),
        row_level=False,
        fills=False,
        generation=(),
        published=(),
        registry=(),
    )
    assert answers.asks_residency(plan), plan.table_ids
