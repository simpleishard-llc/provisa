# Copyright (c) 2026 Kenneth Stott
# Canary: 8b3f1d6e-27c4-4a90-b5e2-6c1d9f0a4e73
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Thirteenth review probes (REQ-1366, REQ-544): routing now counts every table a row rule reads
(stage2.read_table_ids), but an opted-in answer is kept by the tables the caller's statement
names (``_Plan.table_ids``, audit.pipeline.resolve_table_ids of the statement before governance).
An answer filtered by a rule that reads an entitlement table is then indexed under the governed
table alone: a write that revokes the entitlement (api.data.table_written ->
cache.tenancy.invalidate_tables) drops nothing, and the role keeps reading, from the cache, the
rows the rule now withholds until the entry's TTL runs out. Nor is the entitlement table's own
source asked whether its rows may be cached (``_response_cache_policy``)."""

# Requirements: REQ-1366, REQ-544

from __future__ import annotations

import pytest

from provisa.compiler.directives import CacheHint
from provisa.compiler.rls import RLSContext, read_rule
from tests.sql_text import entry_statement
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.test_approval_hook_holds import two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401
from tests.unit.test_row_rule_table_names_review_10 import entitled  # noqa: F401

_OPT_IN = CacheHint(opt_in=True, ttl=None)
_SQL = "SELECT id FROM sales.orders"


async def _raw(p):
    return await p.mod._govern_and_route("-- @provisa cache=true\n" + _SQL, "analyst")


async def _compiled(p):
    return await p.mod._govern_and_route_compiled(
        entry_statement(_SQL), "analyst", cache_hint=_OPT_IN, sdl_joins=True
    )


_PLANS = {"raw": _raw, "compiled": _compiled}


@pytest.fixture
def cacheable(entitled):  # noqa: F811
    state = entitled.state
    state.response_cache_default_ttl = 300
    state.source_cache = {}
    state.table_cache = {}
    state.rls_contexts["analyst"] = RLSContext({1: read_rule("id IN (SELECT id FROM ent.grants)")})
    return entitled


@pytest.mark.asyncio
@pytest.mark.parametrize("path", list(_PLANS))
async def test_a_kept_answer_is_dropped_by_a_write_to_a_table_its_rule_reads(cacheable, path):
    """A rule on orders reads domain ent's ``grants`` (table 3). The opted-in answer is indexed
    under grants too, so revoking a grant (a write to grants) drops it: kept under orders alone,
    the role is answered from the cache with the orders the rule now withholds."""
    plan = await _PLANS[path](cacheable)
    policy = cacheable.mod._response_cache_policy(plan, cacheable.state)
    assert policy is not None, "the opted-in answer is not kept at all"
    _, indexed = policy
    assert 3 in indexed, indexed


@pytest.mark.asyncio
@pytest.mark.parametrize("path", list(_PLANS))
async def test_a_rule_tables_source_that_caches_nothing_keeps_the_answer_out(cacheable, path):
    """The entitlement table's source disables caching: an answer its rule decided is not kept,
    exactly as one reading that source's table by name is not."""
    state = cacheable.state
    state.tables[2]["source_id"] = "pg2"
    ctx = state.contexts["analyst"]
    from provisa.compiler.sql_types import RegisteredTable

    ctx.registry = tuple(
        RegisteredTable(h.table_id, h.domain_id, h.schema, h.table, "pg2", h.physical, "pg2")
        if h.table_id == 3
        else h
        for h in ctx.registry
    )
    state.source_dialects = {**state.source_dialects, "pg2": "postgres"}
    state.source_types = {**state.source_types, "pg2": "postgresql"}
    state.source_cache = {"pg2": {"cache_enabled": False}}
    plan = await _PLANS[path](cacheable)
    assert cacheable.mod._response_cache_policy(plan, state) is None
