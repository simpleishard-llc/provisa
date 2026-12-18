# Copyright (c) 2026 Kenneth Stott
# Canary: 9b1f6e2a-47c3-4d8e-a5b0-3c2d7e8f9a14
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Fifteenth review probes (REQ-1366, REQ-031, REQ-910): a row rule may read a registered table
kept in another source, and the statement then federates (``stage2.extract_sources`` counts the
rule's table). A read does. A write does not: ``router.decide_route`` routes a mutation DIRECT to
``next(iter(sources))``, one source of the set, whatever else the statement reads. A write whose
rule reads a table of another source is then sent whole to one source: the rule's subquery names
``sales.payments``'s relation there, which is not the registered table (the other source holds
it), so the rule decides the write by whatever that source holds at the same name, or the write
runs on the source that holds only the rule's table."""

# Requirements: REQ-1366, REQ-031, REQ-910

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from provisa.compiler.rls import RLSContext, read_rule
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.test_approval_hook_holds import _PATHS, two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, _route, pipeline  # noqa: F401
from tests.unit.test_rule_tables_outside_the_surface import _writable

_RULE = "id IN (SELECT id FROM sales.payments)"

_WRITES = {
    "update": "UPDATE sales.orders SET note = 'x' WHERE id > 0",
    "delete": "DELETE FROM sales.orders WHERE id > 0",
}


@pytest.fixture
def elsewhere(two):  # noqa: F811
    """``two`` with ``sales.payments`` (table 2), which the analyst is served, kept in source
    ``other``; ``sales.orders`` (table 1) stays in ``pg``."""
    import dataclasses

    state = two.state
    state.tables[1]["source_id"] = "other"
    ctx = state.contexts["analyst"]
    ctx.tables["payments"] = dataclasses.replace(ctx.tables["payments"], source_id="other")
    state.source_types = {"pg": "postgresql", "other": "postgresql"}
    state.source_dialects = {"pg": "postgres", "other": "postgres"}
    return two


async def _routed(p, path: str, sql: str):
    """The route the router decides for ``sql`` on ``path``, given the sources the governed
    statement reads, as ``_optimize_and_route`` hands them to it."""
    from provisa.compiler.stage2 import extract_sources
    from provisa.transpiler.router import decide_route

    seen: list[tuple] = []

    async def _capture(exec_sql, governed_sql, gov_ctx, ctx, state, **kwargs):
        seen.append((governed_sql, gov_ctx, ctx, kwargs))
        return await _route(exec_sql, governed_sql, gov_ctx, ctx, state, **kwargs)

    with patch.object(p.mod, "_optimize_and_route", AsyncMock(side_effect=_capture)):
        await _PATHS[path](p, sql)
    assert seen, "the statement was never routed"
    governed_sql, gov_ctx, ctx, kwargs = seen[-1]
    sources = extract_sources(kwargs["governed_tree"], gov_ctx, ctx)
    decision = decide_route(
        sources=set(sources),
        source_types=p.state.source_types,
        source_dialects=p.state.source_dialects,
        statement=governed_sql,
        tree=kwargs["governed_tree"],
        is_mutation=kwargs["is_mutation"],
        operator_floor={},
    )
    return sources, decision


@pytest.mark.asyncio
@pytest.mark.parametrize("path", list(_PATHS))
async def test_a_read_whose_rule_reads_another_source_federates(elsewhere, path):
    """The read's rule reads ``sales.payments`` of source ``other``: the read is routed to the engine,
    which reads both sources."""
    from provisa.transpiler.router import Route

    elsewhere.state.rls_contexts["analyst"] = RLSContext({1: read_rule(_RULE)})
    sources, decision = await _routed(elsewhere, path, "SELECT id FROM sales.orders")
    assert sources == {"pg", "other"}, sources
    assert decision.route is not Route.DIRECT, decision


@pytest.mark.asyncio
@pytest.mark.parametrize("path", list(_PATHS))
@pytest.mark.parametrize("by", ["grant rows", "U or D rule"])
@pytest.mark.parametrize("op", list(_WRITES))
async def test_a_write_whose_rule_reads_another_source_is_never_sent_to_one_source(
    elsewhere, op, by, path
):
    """The write's rule reads ``sales.payments`` of source ``other``. The write is refused by
    name, or carried out so that the rule reads ``other``'s table -- never sent whole, DIRECT, to
    one of the two sources, where the rule's subquery reads whatever that source holds at the
    same relation name."""
    from provisa.transpiler.router import Route

    _writable(elsewhere, _RULE, by)
    try:
        sources, decision = await _routed(elsewhere, path, _WRITES[op])
    except PermissionError as refused:  # refused by name: the other acceptable answer
        assert "payments" in str(refused) or "source" in str(refused), refused
        return
    assert sources == {"pg", "other"}, sources
    assert decision.route is not Route.DIRECT, (
        f"a write reading sources {sorted(sources)} sent DIRECT to {decision.source_id!r}"
    )


def test_every_plan_of_the_pipeline_names_the_tables_it_reads():
    """Every ``_Plan`` the pipeline builds sets ``read_table_ids``: residency and the live caps
    assert it, so a constructor that left it out fails the read rather than judging fewer
    tables."""
    import ast
    import inspect

    from provisa.pgwire import _pipeline

    tree = ast.parse(inspect.getsource(_pipeline))
    built = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_Plan"
    ]
    assert built, "no _Plan constructor found"
    missing = [
        node.lineno for node in built if not any(k.arg == "read_table_ids" for k in node.keywords)
    ]
    assert not missing, f"_Plan built without read_table_ids at lines {missing}"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", list(_PATHS))
async def test_a_write_whose_own_where_reads_another_source_is_never_sent_to_one_source(
    elsewhere, path
):
    """The same write with the subquery in its own WHERE, no rule: it reads both sources, and is
    refused by name or carried out so that ``other``'s table is read -- never sent DIRECT to one."""
    from provisa.transpiler.router import Route

    _writable(elsewhere, "id > 0", "grant rows")
    sql = "UPDATE sales.orders SET note = 'x' WHERE id IN (SELECT id FROM sales.payments)"
    try:
        sources, decision = await _routed(elsewhere, path, sql)
    except PermissionError as refused:  # refused by name: the other acceptable answer
        assert "payments" in str(refused) or "source" in str(refused), refused
        return
    assert sources == {"pg", "other"}, sources
    assert decision.route is not Route.DIRECT, (
        f"a write reading sources {sorted(sources)} sent DIRECT to {decision.source_id!r}"
    )
