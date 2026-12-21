# Copyright (c) 2026 Kenneth Stott
# Canary: a107a20f-5329-4631-ad1b-bdfaac199d87
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A view refresh that fails after it has written leaves rows that are no definition's.

The region's record (``mv_build_state.materialized_definition_version``) says what a view's stored
rows were built from. A refresh of the definition already recorded keeps that version while it
writes; one refused or failing once it has written leaves rows that are not the view's (read of a
source as it has since moved, or replaced part-way), so its record, and this process, no longer
name the view's definition for them. NULL already says rows copied in, to be accepted: the record
names them with a marker of its own, which a later build may claim over."""

# ruff: noqa: F811 -- the fixtures imported below are requested by name

# Requirements: REQ-879, REQ-1914, REQ-1922, REQ-2131

from __future__ import annotations

import pytest

from provisa.mv.coordination import (
    claim_refresh,
    commit_refresh,
    finished_build_of_another,
    release_refresh,
    unfinished_build,
)
from provisa.mv.models import MVStatus
from provisa.mv.refresh import refresh_mv, started_definition
from provisa.mv.registry import MVRegistry
from provisa.mv.view_rebuild import _settle_by
from tests.unit.test_mv_fleet_coordination import (  # noqa: F401 -- fixtures
    INST_A,
    INST_B,
    MV_ID,
    _built_through_a_stand_in_pipeline,
    _FakeEngine,
    _model_holds_orders,
    _mv,
    _row,
    store,
)

pytestmark = pytest.mark.asyncio


# --- the record -----------------------------------------------------------------------------------


async def _built(store, version: str) -> None:
    assert await claim_refresh(store, MV_ID, INST_A, "v1", definition_version=version)
    assert await commit_refresh(
        store,
        MV_ID,
        INST_A,
        row_count=1,
        input_version="v1",
        definition_version=version,
        snapshot_id=None,
    )


async def test_a_build_released_after_writing_names_no_definition(store):
    await _built(store, "d1")
    assert await claim_refresh(store, MV_ID, INST_A, "v2", definition_version="d1")
    assert await release_refresh(store, MV_ID, INST_A, "refused", written="d1")
    held = (await _row(store))["materialized_definition_version"]
    assert held == unfinished_build("d1")
    assert held not in ("d1", None)


async def test_a_build_released_before_writing_keeps_the_record(store):
    await _built(store, "d1")
    assert await claim_refresh(store, MV_ID, INST_A, "v2", definition_version="d1")
    assert await release_refresh(store, MV_ID, INST_A, "too big")
    assert (await _row(store))["materialized_definition_version"] == "d1"


@pytest.mark.parametrize("definition", ["d1", "d2"])
async def test_rows_a_build_left_unfinished_are_claimed_by_the_next(store, definition):
    """Of no finished build: any definition's claim takes them, its inputs unchanged or not, and no
    worker waits for the model stored before it does (``refresh_mv``)."""
    await _built(store, "d1")
    assert await claim_refresh(store, MV_ID, INST_A, "v1", definition_version="d1")
    assert await release_refresh(store, MV_ID, INST_A, "refused", written="d1")
    held = (await _row(store))["materialized_definition_version"]
    assert not finished_build_of_another(held, definition)
    assert await claim_refresh(store, MV_ID, INST_B, "v1", definition_version=definition)


# --- the refresh ----------------------------------------------------------------------------------


class _Engine(_FakeEngine):
    """Fails, or has the view's source move, once the build's rows are written."""

    def __init__(self, on_written=None):
        super().__init__(count=7)
        self.on_written = on_written

    async def execute_engine(self, statement, *a, **k):
        result = await super().execute_engine(statement, *a, **k)
        if self.on_written is not None and self.sqls[-1].startswith("INSERT INTO"):
            self.on_written()
        return result


def _view_moves(monkeypatch):
    """REQ-1914: the model the refresh is governed by was read before its source ``src`` moved."""
    from provisa.api import org_runtime

    rt = org_runtime.OrgRuntime(org_id="default")
    monkeypatch.setattr(
        org_runtime, "sources_of", lambda _s: org_runtime.SourcesRead(rt, 5, frozenset())
    )
    return lambda: rt.raise_source_versions({"src": 6})


def _engine_fails():
    def fail():
        raise RuntimeError("the connection was lost")

    return fail


@pytest.mark.parametrize("after_writing", ["source moved", "engine failed"])
async def test_a_refresh_failing_after_it_wrote_leaves_rows_that_are_not_the_views(
    store, monkeypatch, after_writing
):
    from provisa.api.app import state

    registry = MVRegistry()
    mv = _mv()
    registry.register(mv)
    await refresh_mv(_Engine(), mv, registry, store=store, writer=INST_A, ledger=store)
    version = started_definition(mv).version
    assert (await _row(store))["materialized_definition_version"] == version
    assert mv.holds_its_own

    fail = _view_moves(monkeypatch) if after_writing == "source moved" else _engine_fails()
    engine = _Engine(on_written=fail)
    # A refresh of the same definition, whatever its inputs read now (``mv.freshness_mode``).
    mv.last_input_token = None
    await refresh_mv(engine, mv, registry, store=store, writer=INST_A, ledger=store)

    assert any(s.startswith("INSERT INTO") for s in engine.sqls)
    assert mv.status == MVStatus.STALE
    row = await _row(store)
    assert row["status"] == "stale"
    assert row["materialized_definition_version"] == unfinished_build(version)
    # Not taken for the view's own here ...
    assert not mv.holds_its_own
    assert mv.built_for_another
    # ... nor by a worker that asks the record (a restarted one, or another of the region).
    other = MVRegistry()
    restarted = _mv()
    other.register(restarted)
    assert await _settle_by(state, store, [restarted], ours=True) == [restarted]
    assert restarted.built_for_another


async def test_the_next_refresh_builds_the_view_again(store, monkeypatch):
    registry = MVRegistry()
    mv = _mv()
    registry.register(mv)
    await refresh_mv(_Engine(), mv, registry, store=store, writer=INST_A, ledger=store)
    mv.last_input_token = None
    await refresh_mv(
        _Engine(on_written=_engine_fails()), mv, registry, store=store, writer=INST_A, ledger=store
    )
    assert mv.built_for_another

    engine = _Engine()
    await refresh_mv(engine, mv, registry, store=store, writer=INST_B, ledger=store)

    assert any(s.startswith("INSERT INTO") for s in engine.sqls)
    assert mv.status == MVStatus.FRESH
    assert mv.holds_its_own
    row = await _row(store)
    assert row["materialized_definition_version"] == started_definition(mv).version
