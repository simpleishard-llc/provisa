# Copyright (c) 2026 Kenneth Stott
# Canary: 4c339d82-a6c5-4451-8807-dcd22a5e5436
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A statement's scratch tables are dropped when routing fails after landing them (REQ-1986).

Routing a read of a table kept for no time lands its rows in a scratch table for the one
statement; its plan carries the table to the terminal, which drops it. Routing that fails once
the table is landed makes no plan, so the pipeline drops it itself, on every protocol: raw SQL,
GraphQL (held for the response cache or routed at once) and Cypher. The drop runs on a background
worker, under no request deadline."""

# Requirements: REQ-1986

from __future__ import annotations

from typing import Any

import pytest

from provisa.api.data import materialization as mat
from provisa.compiler.directives import NO_CACHE_HINT
from provisa.core import connection_loop, request_deadline
from tests.sql_text import entry_statement
from tests.unit.test_cache_before_route import _OPT_IN, _PLAIN, pipe  # noqa: F401 -- the fixture

pytestmark = pytest.mark.asyncio

_TABLE = ("loc", "scratch__landed")


class _Drops:
    """The scratch tables dropped, each with the request deadline its drop ran under."""

    def __init__(self, monkeypatch: Any) -> None:
        self.drops: list[tuple[str, Any]] = []
        self.spawned: list[Any] = []
        spawn = connection_loop.spawn_background

        async def _drop(scratch: Any, state: Any) -> None:
            self.drops += [(table, request_deadline.current()) for _loc, table in scratch]

        def _spawn(coro: Any, *, name: str) -> Any:
            self.spawned.append(spawn(coro, name=name))
            return self.spawned[-1]

        monkeypatch.setattr(mat, "drop_scratch", _drop)
        monkeypatch.setattr(connection_loop, "spawn_background", _spawn)

    def dropped(self) -> list[tuple[str, Any]]:
        for drop in self.spawned:
            drop.result(timeout=20)  # it runs on a background worker
        return self.drops


def _landing(pipe: Any, fails: bool) -> None:  # noqa: F811
    """Routing lands one scratch table, then fails when fails."""
    route = pipe.mod._optimize_and_route.side_effect

    async def _landed(*args: Any, **kwargs: Any) -> Any:
        mat._STATEMENT_SCRATCH.get().append(_TABLE)
        if fails:
            raise RuntimeError("the source refused the statement")
        return await route(*args, **kwargs)

    pipe.mod._optimize_and_route.side_effect = _landed


async def _sql(pipe: Any) -> Any:  # noqa: F811
    return await pipe.mod._govern_and_route(_PLAIN, "analyst", params=[7])


async def _graphql(pipe: Any) -> Any:  # noqa: F811
    return await pipe.mod.govern_graphql_stream(
        entry_statement(_PLAIN, [7]), "analyst", state=pipe.state, cache_hint=NO_CACHE_HINT
    )


async def _graphql_held(pipe: Any) -> Any:  # noqa: F811
    held = await pipe.mod.govern_graphql_stream(
        entry_statement(_PLAIN, [7]), "analyst", state=pipe.state, cache_hint=_OPT_IN
    )
    assert held.route_when_missed is not None
    return await pipe.mod.route_held(held, pipe.state)


async def _cypher(pipe: Any) -> Any:  # noqa: F811
    return await pipe.mod._govern_and_route_compiled(
        entry_statement(_PLAIN, [7]),
        "analyst",
        state=pipe.state,
        cache_hint=NO_CACHE_HINT,
        sdl_joins=False,
    )


_PROTOCOLS = pytest.mark.parametrize(
    "routed", [_sql, _graphql, _graphql_held, _cypher], ids=["sql", "graphql", "held", "cypher"]
)


@_PROTOCOLS
async def test_a_routed_plan_carries_its_table_to_its_terminal(pipe, monkeypatch, routed):  # noqa: F811
    drops = _Drops(monkeypatch)
    _landing(pipe, fails=False)
    plan = await routed(pipe)
    assert plan.scratch == (_TABLE,)
    assert drops.dropped() == []  # the terminal's to drop


@_PROTOCOLS
async def test_routing_that_fails_once_a_table_is_landed_drops_it(pipe, monkeypatch, routed):  # noqa: F811
    drops = _Drops(monkeypatch)
    _landing(pipe, fails=True)
    with pytest.raises(RuntimeError, match="refused the statement"):
        await routed(pipe)
    assert drops.dropped() == [("scratch__landed", None)]


@_PROTOCOLS
async def test_binding_the_plans_caps_that_fails_drops_its_table(pipe, monkeypatch, routed):  # noqa: F811
    """The org's tier ceilings are bound to the routed plan (REQ-1044): it is not yet run."""
    drops = _Drops(monkeypatch)
    _landing(pipe, fails=False)

    async def _refused(plan: Any, state: Any) -> Any:
        if plan.route_when_missed is not None:
            return plan  # a held plan is bound its ceilings once routed
        raise RuntimeError("the org's ceilings could not be read")

    monkeypatch.setattr(pipe.mod, "_attach_tier_caps", _refused)
    with pytest.raises(RuntimeError, match="ceilings"):
        await routed(pipe)
    assert drops.dropped() == [("scratch__landed", None)]
