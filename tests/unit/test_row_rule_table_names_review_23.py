# Copyright (c) 2026 Kenneth Stott
# Canary: 3e9a7c51-0d6b-4f28-a1c4-92b7e5d08f36
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Twenty-third review probes (REQ-1366, REQ-544): the merge of main into the row-rule branch
resolved ``_response_cache_policy`` to read each kept table's source from the plan's own context
(``table_sources(plan.ctx)``) -- the context governance resolved the plan's table ids against --
in place of the branch's ``state.contexts[plan.role_id]`` or main's ``plan.ctx.tables`` alone.
A table only a row rule reads is in the context's registry, not its tables; and the role's entry
in ``state.contexts`` may be gone or rebuilt by the time the answer is stored."""

# Requirements: REQ-1366, REQ-544

from __future__ import annotations

import pytest

from provisa.compiler.sql_types import RegisteredTable
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.test_approval_hook_holds import two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401
from tests.unit.test_row_rule_table_names_review_10 import entitled  # noqa: F401
from tests.unit.test_row_rule_table_names_review_13 import _PLANS, cacheable  # noqa: F401


def _rule_table_on(ctx, source: str) -> None:
    """Place table 3 (domain ent's ``grants``, read only by the analyst's row rule) on
    ``source`` in ``ctx``'s registry."""
    ctx.registry = tuple(
        RegisteredTable(h.table_id, h.domain_id, h.schema, h.table, source, h.physical, source)
        if h.table_id == 3
        else h
        for h in ctx.registry
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("path", list(_PLANS))
async def test_a_rule_tables_source_is_read_from_the_plans_own_context(cacheable, path):  # noqa: F811
    """The answer is planned on a context where the rule's table sits on ``pg2``, which caches
    nothing. The role's context is then replaced (a rebuild, or the role removed): its storing
    still asks ``pg2``, the source the answer was read from, and keeps nothing -- never the
    replacement's view of where table 3 lives, nor a KeyError for a role no longer there."""
    state = cacheable.state
    ctx = state.contexts["analyst"]
    _rule_table_on(ctx, "pg2")
    state.source_dialects = {**state.source_dialects, "pg2": "postgres"}
    state.source_types = {**state.source_types, "pg2": "postgresql"}
    state.source_cache = {"pg2": {"cache_enabled": False}}
    plan = await _PLANS[path](cacheable)
    assert plan.ctx is ctx, "the plan does not carry the context it was governed against"
    assert 3 in (plan.cache_table_ids or ()), plan.cache_table_ids
    # The role's context, as the state now holds it, is gone.
    del state.contexts["analyst"]
    assert cacheable.mod._response_cache_policy(plan, state) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("path", list(_PLANS))
async def test_a_kept_answer_is_indexed_under_its_rule_table_after_the_role_goes(cacheable, path):  # noqa: F811
    """With every source caching, the answer is indexed under the rule's table (3) from the
    plan's own context, even once ``state.contexts`` no longer holds the role: a later write to
    the rule's table still drops the entry."""
    state = cacheable.state
    plan = await _PLANS[path](cacheable)
    del state.contexts["analyst"]
    policy = cacheable.mod._response_cache_policy(plan, state)
    assert policy is not None, "the opted-in answer is not kept at all"
    _, indexed = policy
    assert 3 in indexed, indexed
