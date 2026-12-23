# Copyright (c) 2026 Kenneth Stott
# Canary: 3c8e1f52-7a4d-4b9e-9d06-2e5f8a1c7b34
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Review probes of perf/hook-asks-only-flagged (REQ-203, REQ-204, REQ-2404): a read the approval
hook covers is never kept for the compiled adapter -- whatever shape its statement takes, on the
raw and the compiled path, from the response cache too -- and a hook that denies, is down or
falls back is asked on every request and never leaves a plan that may be kept. pgwire's own kept
plans stay off wherever a hook is set."""

# Requirements: REQ-203, REQ-204, REQ-2404

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.api import kept_reads
from provisa.auth.approval_hook import (
    ApprovalHookConfig,
    ApprovalResponse,
    FallbackPolicy,
    create_hook,
)
from provisa.compiler.directives import NO_CACHE_HINT
from provisa.transpiler.router import Route
from tests.sql_text import entry_statement
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.test_approval_hook_holds import (  # noqa: F401
    _cached_compiled,
    _cached_raw,
    _Hook,
    _install,
    two,
    viewed,
)
from tests.unit.test_cache_before_route import pipe  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401

_ORDERS, _PAYMENTS = 1, 2


async def _compiled(p, sql, params=None):
    return await p.mod._govern_and_route_compiled(
        entry_statement(sql, params), "analyst", cache_hint=NO_CACHE_HINT, sdl_joins=True
    )


def _never_kept(plan, *, cached: bool = False) -> None:
    assert plan.approval_asked is True
    with pytest.raises(kept_reads.Pythons, match="approval_asked"):
        kept_reads.check_answer(plan, cached=cached)


# --- the flagged table, in every place a compiled statement can read it ----------------------------

_SHAPES = {
    "exists": (
        "SELECT o.id FROM sales.orders o WHERE EXISTS "
        "(SELECT 1 FROM sales.payments p WHERE p.id = o.id)"
    ),
    "cte": "WITH x AS (SELECT id FROM sales.payments) SELECT id FROM x",
    "union": "SELECT id FROM sales.orders UNION ALL SELECT id FROM sales.payments",
    "scalar subquery": "SELECT (SELECT max(id) FROM sales.payments) AS m FROM sales.orders",
    "left join": "SELECT o.id FROM sales.orders o LEFT JOIN sales.payments p ON p.id = o.id",
}


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", list(_SHAPES))
async def test_a_flagged_table_anywhere_in_the_statement_is_asked_for(two, shape):  # noqa: F811
    hook = _install(two.state, _Hook(), tables=(_PAYMENTS,))
    plan = await _compiled(two, _SHAPES[shape])
    assert len(hook.asked) == 1
    assert str(_PAYMENTS) in hook.asked[0].tables
    _never_kept(plan)


@pytest.mark.asyncio
async def test_a_by_key_read_of_a_flagged_table_is_asked_for_each_key(two):  # noqa: F811
    hook = _install(two.state, _Hook(), tables=(_PAYMENTS,))
    for key in (1, 2):
        plan = await _compiled(two, "SELECT id FROM sales.payments WHERE id = $1", [key])
        _never_kept(plan)
    assert len(hook.asked) == 2


# --- a source flag, through a view -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_view_over_a_table_of_a_flagged_source_is_asked_for(viewed):  # noqa: F811
    p = viewed("plain")
    hook = _install(p.state, _Hook(), tables=())
    source = next(t["source_id"] for t in p.state.tables if t["id"] == _ORDERS)
    p.state.source_approval_hooks = {source: True}
    plan = await _compiled(p, "SELECT id FROM sales.v")
    assert len(hook.asked) == 1
    _never_kept(plan)


# --- the response cache on the raw path, and scope all from the cache ---------------------------------


@pytest.mark.asyncio
async def test_a_raw_cached_answer_of_a_covered_read_is_never_kept(pipe):  # noqa: F811
    hook = _install(pipe.state, _Hook(), tables=(_ORDERS,))
    await pipe.mod._execute_plan(await _cached_raw(pipe), pipe.state)
    plan = await _cached_raw(pipe)
    assert plan.route == Route.CACHE, "the repeat was not a cached answer: it proves nothing"
    assert len(hook.asked) == 2
    plan.cache_hit = None  # as the adapter's field holds it: the entry is read apart
    _never_kept(plan, cached=True)


@pytest.mark.asyncio
async def test_a_cached_answer_under_the_scope_all_is_never_kept(pipe):  # noqa: F811
    hook = _install(pipe.state, _Hook(), tables=(), scope="all")
    await pipe.mod._execute_plan(await _cached_compiled(pipe), pipe.state)
    plan = await _cached_compiled(pipe)
    assert plan.route == Route.CACHE, "the repeat was not a cached answer: it proves nothing"
    assert len(hook.asked) == 2
    plan.cache_hit = None
    _never_kept(plan, cached=True)


# --- a hook that denies, is down, or falls back -------------------------------------------------------


@pytest.mark.asyncio
async def test_a_denial_refuses_the_covered_read_every_time(two):  # noqa: F811
    hook = _install(two.state, _Hook(approved=False), tables=(_PAYMENTS,))
    for _ in range(3):
        with pytest.raises(two.mod.ApprovalDenied):
            await _compiled(two, "SELECT id FROM sales.payments")
    assert len(hook.asked) == 3


def _down(fallback: FallbackPolicy) -> ApprovalHookConfig:
    """A webhook at a port nothing listens on: the service gives no answer."""
    import socket

    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        port = held.getsockname()[1]
    return ApprovalHookConfig(
        url=f"http://127.0.0.1:{port}/evaluate",
        timeout_ms=200,
        fallback=fallback,
        circuit_breaker_threshold=1,
        circuit_breaker_cooldown_s=60.0,
    )


@pytest.mark.asyncio
async def test_a_hook_that_is_down_refuses_the_covered_read_every_time(two):  # noqa: F811
    config = _down(FallbackPolicy.DENY)
    _install(two.state, _Hook(), tables=(_PAYMENTS,))
    two.state.approval_hook = create_hook(config)
    two.state.approval_hook_config = config
    # The first call fails; the breaker is then open and the rest are its fallback.
    for _ in range(3):
        with pytest.raises(two.mod.ApprovalDenied):
            await _compiled(two, "SELECT id FROM sales.payments")
    # The read it does not cover is not asked for, and is as keepable as without a hook.
    plan = await _compiled(two, "SELECT id FROM sales.orders")
    assert plan.approval_asked is False


@pytest.mark.asyncio
async def test_a_fallback_allow_leaves_the_covered_read_pythons(two):  # noqa: F811
    """An operator's fallback of allow lets the read run, but never keeps it: when the service
    answers again, its answer is the next request's."""
    config = _down(FallbackPolicy.ALLOW)
    _install(two.state, _Hook(), tables=(_PAYMENTS,))
    two.state.approval_hook = create_hook(config)
    two.state.approval_hook_config = config
    plan = await _compiled(two, "SELECT id FROM sales.payments")
    _never_kept(plan)
    # The service is back, and denies: the next request is refused.
    hook = _install(two.state, _Hook(approved=False), tables=(_PAYMENTS,))
    with pytest.raises(two.mod.ApprovalDenied):
        await _compiled(two, "SELECT id FROM sales.payments")
    assert len(hook.asked) == 1


class _Remembers(_Hook):
    """A hook that answers from what it remembered."""

    async def evaluate(self, request):
        self.asked.append(request)
        answer = ApprovalResponse(True, "remembered")
        answer.remembered = True
        return answer


@pytest.mark.asyncio
async def test_a_remembered_answer_is_still_an_ask(two):  # noqa: F811
    _install(two.state, _Remembers(), tables=(_PAYMENTS,))
    plan = await _compiled(two, "SELECT id FROM sales.payments")
    assert plan.approval_remembered is True
    _never_kept(plan)


@pytest.mark.asyncio
async def test_a_filter_from_the_hook_is_never_kept(two):  # noqa: F811
    _install(two.state, _Hook(additional_filter="id < 2"), tables=(_PAYMENTS,))
    plan = await _compiled(two, "SELECT id FROM sales.payments")
    _never_kept(plan)


# --- pgwire's own kept plans --------------------------------------------------------------------------


def test_pgwire_keeps_no_plan_wherever_a_hook_is_set():
    from provisa.pgwire import served_plan

    state = SimpleNamespace(approval_hook=object(), security_high=False)
    assert served_plan._serves(state) is False
    assert served_plan.slot(state, "analyst", "SELECT 1", None, None, None) is None
