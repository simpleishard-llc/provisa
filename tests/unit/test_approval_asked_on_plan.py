# Copyright (c) 2026 Kenneth Stott
# Canary: 6e1f0b7a-93c4-4d2e-a5b8-1c7d9e2f4a60
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A plan says whether the approval hook was asked for its statement (REQ-203, REQ-204), so a read
kept for the compiled adapter (REQ-2404) is one the hook does not cover, and one it covers stays
Python's on every request: through a view, a join or the response cache too. The scope ``all``
covers every read."""

# Requirements: REQ-203, REQ-204, REQ-2404

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.api import kept_reads
from provisa.auth.approval_hook import ApprovalHookConfig
from provisa.compiler.directives import NO_CACHE_HINT
from provisa.transpiler.router import Route
from tests.sql_text import entry_statement
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.test_approval_hook_holds import (  # noqa: F401
    _cached_compiled,
    _Hook,
    _install,
    two,
    viewed,
)
from tests.unit.test_cache_before_route import pipe  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401

_ORDERS, _PAYMENTS = 1, 2


async def _compiled(p, sql):
    return await p.mod._govern_and_route_compiled(
        entry_statement(sql), "analyst", cache_hint=NO_CACHE_HINT, sdl_joins=True
    )


async def _raw(p, sql):
    return await p.mod._govern_and_route(sql, "analyst")


_PATHS = {"compiled": _compiled, "raw": _raw}
_every_path = pytest.mark.parametrize("path", list(_PATHS))


@pytest.mark.asyncio
@_every_path
async def test_a_read_the_hook_does_not_cover_is_not_asked_for(two, path):  # noqa: F811
    hook = _install(two.state, _Hook(), tables=(_PAYMENTS,))
    plan = await _PATHS[path](two, "SELECT id FROM sales.orders")
    assert plan.approval_asked is False
    assert hook.asked == []
    kept_reads.check_answer(plan, cached=False)  # nothing of the hook keeps it Python's


#: A read of the flagged table, by the path it is read on. Raw SQL joins only along an approved
#: relationship, which these two tables have none of; a compiled statement's join is one.
_FLAGGED = [
    ("compiled", "SELECT id FROM sales.payments"),
    ("raw", "SELECT id FROM sales.payments"),
    ("compiled", "SELECT o.id FROM sales.orders o JOIN sales.payments p ON p.id = o.id"),
    ("compiled", "SELECT id FROM sales.orders WHERE id IN (SELECT id FROM sales.payments)"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "sql"), _FLAGGED, ids=["itself", "itself-raw", "joined", "in a subquery"]
)
async def test_a_read_of_a_flagged_table_is_asked_for(two, path, sql):  # noqa: F811
    hook = _install(two.state, _Hook(), tables=(_PAYMENTS,))
    plan = await _PATHS[path](two, sql)
    assert plan.approval_asked is True
    assert len(hook.asked) == 1
    with pytest.raises(kept_reads.Pythons, match="approval_asked"):
        kept_reads.check_answer(plan, cached=False)


@pytest.mark.asyncio
@_every_path
async def test_a_read_of_a_flagged_source_is_asked_for(two, path):  # noqa: F811
    hook = _install(two.state, _Hook(), tables=())
    source = next(t["source_id"] for t in two.state.tables if t["id"] == _ORDERS)
    two.state.source_approval_hooks = {source: True}
    plan = await _PATHS[path](two, "SELECT id FROM sales.orders")
    assert plan.approval_asked is True
    assert len(hook.asked) == 1


@pytest.mark.asyncio
@_every_path
async def test_the_scope_all_asks_for_every_read(two, path):  # noqa: F811
    hook = _install(two.state, _Hook(), tables=(), scope="all")
    plan = await _PATHS[path](two, "SELECT id FROM sales.orders")
    assert plan.approval_asked is True
    assert len(hook.asked) == 1


@pytest.mark.asyncio
@_every_path
async def test_no_hook_asks_for_nothing(two, path):  # noqa: F811
    _install(two.state, None)
    plan = await _PATHS[path](two, "SELECT id FROM sales.orders")
    assert plan.approval_asked is False


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize(("flagged", "asked"), [(_ORDERS, True), (_PAYMENTS, False)])
async def test_a_view_is_asked_for_as_the_tables_it_reads(viewed, path, flagged, asked):  # noqa: F811
    p = viewed("plain")
    hook = _install(p.state, _Hook(), tables=(flagged,))
    plan = await _PATHS[path](p, "SELECT id FROM sales.v")
    assert plan.approval_asked is asked
    assert len(hook.asked) == int(asked)


@pytest.mark.asyncio
@pytest.mark.parametrize(("flagged", "asked"), [(_ORDERS, True), (_PAYMENTS, False)])
async def test_a_cached_answer_says_whether_it_was_asked_for(pipe, flagged, asked):  # noqa: F811
    _install(pipe.state, _Hook(), tables=(flagged,))
    await pipe.mod._execute_plan(await _cached_compiled(pipe), pipe.state)
    plan = await _cached_compiled(pipe)
    assert plan.route == Route.CACHE, "the repeat was not a cached answer: it proves nothing"
    assert plan.approval_asked is asked
    if asked:
        plan.cache_hit = None  # as the adapter's field holds it: the entry is read apart
        with pytest.raises(kept_reads.Pythons, match="approval_asked"):
            kept_reads.check_answer(plan, cached=True)


def test_a_hook_set_leaves_the_deployment_able_to_keep_reads():
    """Which reads the hook is asked for is each plan's to say: a deployment with one keeps the
    reads it does not cover."""
    state = SimpleNamespace(
        approval_hook=object(),
        approval_hook_config=ApprovalHookConfig(),
        security_high=False,
    )
    kept_reads.check_deployment(state)
