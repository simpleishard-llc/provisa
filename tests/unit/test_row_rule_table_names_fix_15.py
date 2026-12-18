# Copyright (c) 2026 Kenneth Stott
# Canary: 335c8e31-b5cd-4213-aa65-5b241961fbfe
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1366, REQ-1909: a plan carries every table the governed statement reads, a row rule's
included (``_Plan.read_table_ids``), beside the statement's own (``table_ids``, the audit's).
Residency judges the first; so does the live-read cap: a capped source read live only through a
table a rule reads holds its permit, as one the statement names does."""

# Requirements: REQ-1366, REQ-1909

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.compiler.rls import RLSContext, read_rule
from provisa.transpiler.router import Route
from tests.helpers import stand_in_plan
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.test_approval_hook_holds import two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401
from tests.unit.test_row_rule_table_names_review_10 import entitled  # noqa: F401
from tests.unit.test_row_rule_table_names_review_14 import _PLANS


@pytest.fixture
def ruled(entitled):  # noqa: F811
    """The analyst's rule on orders reads domain ent's ``grants`` (table 3), outside the surface."""
    entitled.state.rls_contexts["analyst"] = RLSContext(
        {1: read_rule("id IN (SELECT id FROM ent.grants)")}
    )
    return entitled


@pytest.mark.asyncio
@pytest.mark.parametrize("path", list(_PLANS))
async def test_a_plan_reads_its_rule_tables_and_audits_its_own(ruled, path):
    """grants, which only the rule reads, is among the tables the plan reads; the statement's own
    tables, which the audit records, are orders alone."""
    plan = await _PLANS[path](ruled)
    assert plan.read_table_ids is not None and 3 in plan.read_table_ids, plan.read_table_ids
    assert 1 in plan.read_table_ids, plan.read_table_ids
    assert 3 not in plan.table_ids, plan.table_ids


def _capped_pg():
    return SimpleNamespace(
        id="pg", type=SimpleNamespace(value="postgresql"), max_live_concurrency=3
    )


@pytest.mark.asyncio
async def test_a_capped_source_read_live_only_through_a_rule_table_holds_its_permit(monkeypatch):
    """Source ``pg``: table 1, which the statement names, is on its replica; table 2, which only
    the statement's row rule reads, is read in place. The engine reads ``pg`` live, so the read
    holds ``pg``'s permit."""
    from provisa.federation import live_concurrency as lc
    from provisa.federation import registry_view
    from provisa.federation.replica_address import ReplicaRoutes

    async def _sources(_state):
        return [_capped_pg()]

    monkeypatch.setattr(registry_view, "registered_sources", _sources)
    connectors = {"postgresql": SimpleNamespace(reads_in_place=True, mechanism="ATTACH_X")}
    state = SimpleNamespace(
        federation_engine=SimpleNamespace(connectors=connectors),
        replica_routes=ReplicaRoutes(floored={1: ("pg", "replicate")}, unfloored={2: "pg"}),
    )
    plan = stand_in_plan(
        route=Route.ENGINE,
        source_id="",
        sources=frozenset({"pg"}),
        table_ids=(1,),
        read_table_ids=(1, 2),
    )
    assert (await lc.live_caps_for_plan(state, plan))[1] == [("pg", 3)]
