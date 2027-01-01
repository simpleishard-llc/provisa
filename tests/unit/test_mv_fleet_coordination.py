# Copyright (c) 2026 Kenneth Stott
# Canary: 21177a51-5b44-4f8d-85a4-147af35d2030
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Cross-instance MV refresh coordination (REQ-879).

Two fleet instances of one region share its state store (a single ``mv_build_state``
table, REQ-1922: the region's build of the view). The tests drive the real CAS on that row — no
per-instance in-memory state — to prove: exactly one instance claims a given MV, a crashed instance's lease expires and is
reclaimed, a released claim frees the next refresh, a fenced commit rejects a superseded writer,
and ``refresh_mv`` consults the shared row (not the registry) so a second instance skips.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from types import SimpleNamespace

import pytest

from tests.region_launch import EU_US

from tests.helpers import RendersTrees, hold_registered_tables, build_through_a_stand_in_pipeline
from sqlalchemy import insert, select, update
from provisa.core.schema_org import materialized_views as DEFINITIONS
from provisa.core.schema_org import mv_build_state as MVT
from provisa.executor.result import QueryResult
from provisa.mv.coordination import (
    claim_holder,
    claim_refresh,
    commit_refresh,
    ensure_mv_row,
    record_build,
    release_held,
    release_refresh,
    renew_lease,
    wait_for_claim,
)
from provisa.mv.models import MVDefinition, MVStatus
from provisa.mv.refresh import refresh_mv
from provisa.mv.registry import MVRegistry

MV_ID = "mv-orders"
INST_A = "instance-a"
INST_B = "instance-b"


@pytest.fixture(autouse=True)
def _built_through_a_stand_in_pipeline(monkeypatch):
    """These are about what a refresh does with the rows it reads, not how its SELECT is
    governed (REQ-1922): the one pipeline is stood in for."""
    build_through_a_stand_in_pipeline(monkeypatch)


@pytest.fixture
async def store(control_plane):
    """The region's state store, shared by both 'instances', holding the view's build row; the
    model's definition table sits beside it (one DB plays both stores here)."""
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(MVT).values(mv_id=MV_ID, region="default", status="stale"))
    return db


async def _row(store):
    async with store.acquire() as conn:
        res = await conn.execute_core(select(MVT).where(MVT.c.mv_id == MV_ID))
        return res.fetchone()._mapping


async def _set_lease(store, *, writer, lease_until, status="refreshing"):
    async with store.acquire() as conn:
        await conn.execute_core(
            update(MVT)
            .where(MVT.c.mv_id == MV_ID)
            .values(writer=writer, lease_until=lease_until, status=status)
        )


# -- CAS claim: one wins, the concurrent other loses -------------------------------------------


@pytest.mark.asyncio
async def test_ensure_mv_row_seeds_catalog_so_claim_can_win(store):
    """Regression: the in-memory registry never writes the control-plane catalog row, so a
    shared-tier MV had no row for claim_refresh to elect on — the claim matched 0 rows and the
    MV stayed STALE forever. ensure_mv_row seeds it (idempotently) so the claim can win."""
    mv = MVDefinition(
        id="mv-unseeded",
        source_tables=["orders"],
        target_catalog="mat_store",
        target_schema="main",
        target_table="mv_unseeded",
        sql="SELECT 1",
    )
    # No catalog row yet → claim cannot win (the bug).
    assert (
        await claim_refresh(
            store, mv.id, INST_A, target_input_version=None, definition_version="d1"
        )
        is False
    )
    # Seed the row → claim now wins; a second ensure is idempotent (no duplicate/raise).
    await ensure_mv_row(store, store, mv)
    await ensure_mv_row(store, store, mv)
    assert (
        await claim_refresh(
            store, mv.id, INST_A, target_input_version=None, definition_version="d1"
        )
        is True
    )


@pytest.mark.asyncio
async def test_claim_is_exclusive_across_two_instances(store):
    won_a = await claim_refresh(
        store, MV_ID, INST_A, target_input_version="v1", definition_version="d1"
    )
    won_b = await claim_refresh(
        store, MV_ID, INST_B, target_input_version="v1", definition_version="d1"
    )
    assert won_a is True
    assert won_b is False
    row = await _row(store)
    assert row["writer"] == INST_A
    assert row["status"] == "refreshing"


@pytest.mark.asyncio
async def test_claim_dedups_on_already_materialized_version(store):
    async with store.acquire() as conn:
        await conn.execute_core(
            update(MVT)
            .where(MVT.c.mv_id == MV_ID)
            .values(materialized_input_version="v9", materialized_definition_version="d1")
        )
    # Same version already in the store → nothing to do → claim denied.
    assert (
        await claim_refresh(
            store, MV_ID, INST_A, target_input_version="v9", definition_version="d1"
        )
        is False
    )
    # A newer version → claim granted.
    assert (
        await claim_refresh(
            store, MV_ID, INST_A, target_input_version="v10", definition_version="d1"
        )
        is True
    )


@pytest.mark.asyncio
async def test_rows_of_another_definition_are_claimed_though_their_inputs_are_unchanged(store):
    assert await claim_refresh(
        store, MV_ID, INST_A, target_input_version="v9", definition_version="d1"
    )
    assert await commit_refresh(
        store,
        MV_ID,
        INST_A,
        row_count=1,
        input_version="v9",
        definition_version="d1",
        snapshot_id=None,
    )
    # Another definition's build is replaced by a claim that names it: one whose model is the
    # one stored (refresh_mv asks coordination.model_current first).
    for definition, claimed in (("d1", False), ("d2", True)):
        won = await claim_refresh(
            store,
            MV_ID,
            INST_B,
            target_input_version="v9",
            definition_version=definition,
            replaces="d1",
        )
        assert won is claimed


# -- lease expiry: a crashed refresher's claim times out ---------------------------------------


@pytest.mark.asyncio
async def test_expired_lease_is_reclaimable(store):
    # A claimed then crashed: its lease is in the past.
    stale = datetime.now(UTC) - timedelta(seconds=1)
    await _set_lease(store, writer=INST_A, lease_until=stale)
    # A live lease from B would block; the expired one from A does not.
    assert (
        await claim_refresh(
            store, MV_ID, INST_B, target_input_version="v2", definition_version="d1"
        )
        is True
    )
    row = await _row(store)
    assert row["writer"] == INST_B


@pytest.mark.asyncio
async def test_live_lease_blocks_reclaim(store):
    future = datetime.now(UTC) + timedelta(seconds=60)
    await _set_lease(store, writer=INST_A, lease_until=future)
    assert (
        await claim_refresh(
            store, MV_ID, INST_B, target_input_version="v2", definition_version="d1"
        )
        is False
    )


# -- released claim frees the next refresh -----------------------------------------------------


@pytest.mark.asyncio
async def test_released_claim_allows_next_refresh(store):
    assert (
        await claim_refresh(
            store, MV_ID, INST_A, target_input_version="v1", definition_version="d1"
        )
        is True
    )
    # B cannot claim while A holds it.
    assert (
        await claim_refresh(
            store, MV_ID, INST_B, target_input_version="v1", definition_version="d1"
        )
        is False
    )
    # A releases (refresh failed) — lease cleared, row stale.
    assert await release_refresh(store, MV_ID, INST_A, "boom") is True
    row = await _row(store)
    assert row["writer"] is None
    assert row["status"] == "stale"
    # Now B can claim.
    assert (
        await claim_refresh(
            store, MV_ID, INST_B, target_input_version="v1", definition_version="d1"
        )
        is True
    )


# -- fenced commit rejects a superseded writer -------------------------------------------------


@pytest.mark.asyncio
async def test_fenced_commit_only_for_lease_owner(store):
    assert (
        await claim_refresh(
            store, MV_ID, INST_A, target_input_version="v1", definition_version="d1"
        )
        is True
    )
    # B never owned the lease → its fenced commit is a no-op (0 rows) → discard.
    committed_b = await commit_refresh(
        store,
        MV_ID,
        INST_B,
        row_count=10,
        input_version="v1",
        definition_version="d1",
        snapshot_id="s1",
    )
    assert committed_b is False
    # A owns the live lease → its commit finalizes and clears the lease.
    committed_a = await commit_refresh(
        store,
        MV_ID,
        INST_A,
        row_count=10,
        input_version="v1",
        definition_version="d1",
        snapshot_id="s1",
    )
    assert committed_a is True
    row = await _row(store)
    assert row["status"] == "fresh"
    assert row["writer"] is None
    assert row["materialized_input_version"] == "v1"
    assert row["row_count"] == 10


@pytest.mark.asyncio
async def test_commit_fails_after_lease_expiry(store):
    assert (
        await claim_refresh(
            store, MV_ID, INST_A, target_input_version="v1", definition_version="d1"
        )
        is True
    )
    # Simulate a slow refresher: its own lease expired (reclaimed by someone else).
    await _set_lease(store, writer=INST_A, lease_until=datetime.now(UTC) - timedelta(seconds=1))
    committed = await commit_refresh(
        store,
        MV_ID,
        INST_A,
        row_count=10,
        input_version="v1",
        definition_version="d1",
        snapshot_id="s1",
    )
    assert committed is False


@pytest.mark.asyncio
async def test_renew_lease_extends_only_for_owner(store):
    assert (
        await claim_refresh(
            store, MV_ID, INST_A, target_input_version="v1", definition_version="d1"
        )
        is True
    )
    before = (await _row(store))["lease_until"]
    assert await renew_lease(store, MV_ID, INST_A) is True
    after = (await _row(store))["lease_until"]
    assert after >= before
    # A non-owner cannot renew.
    assert await renew_lease(store, MV_ID, INST_B) is False


# -- the refresh loop consults the shared row, not the per-instance registry -------------------


class _FakeEngine(RendersTrees):
    """Records SQL; answers the count/introspection probes refresh_mv issues."""

    # The engine it stands for names a catalog in its SQL (REQ-1730).
    engine = SimpleNamespace(catalog_qualified=True)

    def __init__(self, count=5):
        self.count = count
        self.sqls: list[str] = []

    # The engine seam names its SQL dialect; refresh resolves a view's settings in it.
    dialect = "duckdb"

    def engine_physical(self, tree) -> str:
        return tree.sql(
            dialect="postgres"
        )  # this stand-in reads every table where the statement names it

    async def execute_engine(self, statement, *a, **k):
        sql = self.ran(statement)
        self.sqls.append(sql)
        if "COUNT(*)" in sql:
            return QueryResult(rows=[(self.count,)], column_names=[])
        return QueryResult(rows=[], column_names=[])


@pytest.fixture(autouse=True)
def _model_holds_orders(monkeypatch):
    """The registered table these views read (a view's inputs resolve against the model)."""
    hold_registered_tables(monkeypatch, "orders")


def _mv():
    return MVDefinition(
        id=MV_ID,
        source_tables=["orders"],
        target_catalog="postgresql",
        target_schema="mv_cache",
        target_table="mv_orders",
        sql="SELECT * FROM orders",
        consistency="shared",
    )


@pytest.mark.asyncio
async def test_refresh_mv_skips_when_shared_row_already_claimed(store):
    # A concurrent instance holds a live lease on the shared row.
    await _set_lease(store, writer=INST_B, lease_until=datetime.now(UTC) + timedelta(seconds=60))
    reg = MVRegistry()
    mv = _mv()
    reg.register(mv)
    engine = _FakeEngine()

    await refresh_mv(engine, mv, reg, store=store, writer=INST_A, ledger=store)

    # No materialization SQL was issued — the shared claim gated it, not the local registry.
    assert not any("CREATE TABLE" in s or "INSERT INTO" in s for s in engine.sqls)
    assert reg.get(MV_ID).status != MVStatus.FRESH
    # The other instance's ownership is untouched.
    assert (await _row(store))["writer"] == INST_B


@pytest.mark.asyncio
async def test_refresh_mv_claims_commits_and_marks_fresh(store):
    reg = MVRegistry()
    mv = _mv()
    reg.register(mv)
    engine = _FakeEngine(count=7)

    await refresh_mv(engine, mv, reg, store=store, writer=INST_A, ledger=store)

    assert any("INSERT INTO" in s or "CREATE TABLE" in s for s in engine.sqls)
    row = await _row(store)
    assert row["status"] == "fresh"
    assert row["writer"] is None
    assert row["row_count"] == 7
    assert reg.get(MV_ID).status == MVStatus.FRESH


# -- a process that stops releases the claims it holds -----------------------------------------


@pytest.mark.asyncio
async def test_a_claim_held_when_its_process_stops_is_released_for_the_next_at_once(store):
    """A build the stopping process abandons (a scheduler job its shutdown does not wait for)
    leaves no live lease: the next process claims the view at once, not when the lease runs out.
    Integration run 50843208612 (test_demo_context_pages_e2e): a hub whose build a restart cut off
    was not built again by the restarted process."""
    assert (
        await claim_refresh(
            store, MV_ID, INST_A, target_input_version="v1", definition_version="d1"
        )
        is True
    )
    assert await release_held(store, "its process stopped") == [MV_ID]
    row = await _row(store)
    assert (row["status"], row["writer"], row["lease_until"]) == ("stale", None, None)
    assert row["last_error"] == "its process stopped"
    # Nothing was written: the rows are those the record named before the claim.
    assert row["materialized_definition_version"] == "building:d1"
    # Released once: the process holds no claim on the store now.
    assert await release_held(store, "its process stopped") == []
    assert (
        await claim_refresh(
            store, MV_ID, INST_B, target_input_version="v1", definition_version="d1"
        )
        is True
    )


@pytest.mark.asyncio
async def test_a_build_stopped_while_writing_leaves_its_rows_no_definitions(store):
    """refresh_mv, stopped while it writes the stored rows: the release records them unfinished."""
    import asyncio

    writing = asyncio.Event()

    class _Stuck(_FakeEngine):
        async def execute_engine(self, statement, *a, **k):
            sql = self.ran(statement)
            if "CREATE TABLE" in sql or "INSERT INTO" in sql:
                writing.set()
                await asyncio.Event().wait()  # the build its process abandons
            return await super().execute_engine(statement, *a, **k)

    reg = MVRegistry()
    mv = _mv()
    reg.register(mv)
    build = asyncio.ensure_future(
        refresh_mv(_Stuck(), mv, reg, store=store, writer=INST_A, ledger=store)
    )
    try:
        await asyncio.wait_for(writing.wait(), 30)
        assert (await _row(store))["writer"] == INST_A
        assert await release_held(store, "its process stopped") == [MV_ID]
    finally:
        build.cancel()
    row = await _row(store)
    assert (row["status"], row["writer"]) == ("stale", None)
    assert row["materialized_definition_version"].startswith("unfinished:")
    assert (
        await claim_refresh(
            store, MV_ID, INST_B, target_input_version="v1", definition_version="d1"
        )
        is True
    )


async def _org_db(control_plane, org_id):
    """An org of its own on the plane: its model and its state stores are its schema."""
    from provisa.core.db import init_schema
    from tests.pg_control_plane import SCHEMA_SQL

    db = control_plane.org(org_id)
    await init_schema(db, SCHEMA_SQL, org_id=org_id)
    return db


@pytest.mark.asyncio
async def test_each_region_builds_its_own_copy_of_a_view_against_its_own_state(
    control_plane, monkeypatch, region_launch
):
    """REQ-1922: one view definition in the model; each region's fleet claims, builds and records
    its own copy in its own state store, naming the region — eu building it neither blocks nor
    reports for us."""

    from provisa.mv import governed_build

    model = control_plane.org()
    eu, us = [await _org_db(control_plane, r) for r in ("eu", "us")]
    mv = _mv()

    # What the build reads is test_mv_governed_build's; here, who claims and records it.
    async def _select(view, _engine):
        import sqlglot

        return sqlglot.parse_one(view.sql, read="postgres")  # its physical tree (REQ-913)

    monkeypatch.setattr(governed_build, "view_build_sql", _select)

    async def _build(region, state, writer):
        region_launch(EU_US, requested=region)
        reg = MVRegistry()
        reg.register(mv)
        await refresh_mv(_FakeEngine(count=3), mv, reg, store=model, writer=writer, ledger=state)

    # eu holds a live claim on its copy: us still claims and builds its own.
    region_launch(EU_US, requested="eu")
    await ensure_mv_row(model, eu, mv)
    assert (
        await claim_refresh(eu, MV_ID, INST_A, target_input_version=None, definition_version="d1")
        is True
    )
    await _build("us", us, INST_B)
    built_us, held_eu = await _row(us), await _row(eu)
    assert (built_us["region"], built_us["status"], built_us["row_count"]) == ("us", "fresh", 3)
    assert (held_eu["region"], held_eu["status"], held_eu["writer"]) == ("eu", "refreshing", INST_A)
    async with model.acquire() as conn:
        definitions = (await conn.execute_core(select(DEFINITIONS.c.id))).fetchall()
    assert [d.id for d in definitions] == [MV_ID]


@pytest.mark.asyncio
async def test_a_view_naming_another_region_is_never_claimed_or_recorded_here(
    control_plane, monkeypatch, region_launch
):
    """REQ-1921: a refresh on a us node of a view naming eu is refused before anything is claimed
    or written to us's state, with the reason as the view's error."""

    model = control_plane.org()
    us = await _org_db(control_plane, "us")
    mv = _mv()
    mv.region = "eu"
    reg = MVRegistry()
    reg.register(mv)
    region_launch(EU_US, requested="us")
    engine = _FakeEngine(count=3)
    await refresh_mv(engine, mv, reg, store=model, writer=INST_A, ledger=us)
    assert engine.sqls == []
    async with us.acquire() as conn:
        assert (await conn.execute_core(select(MVT))).fetchall() == []
    assert "names region 'eu'" in (reg.get(MV_ID).last_error or "")


@pytest.mark.asyncio
async def test_a_build_is_dated_when_its_rows_were_written_not_when_found_unchanged(store):
    """REQ-1920: a read of the view's stored rows is recorded with when their build completed. A
    refresh that finds nothing to build leaves that time, by the claim and by the event loop."""

    async def committed(**said) -> None:
        assert await claim_refresh(
            store, MV_ID, INST_A, target_input_version=None, definition_version="d1"
        )
        assert await commit_refresh(
            store,
            MV_ID,
            INST_A,
            row_count=1,
            input_version=None,
            definition_version="d1",
            snapshot_id=None,
            **said,
        )

    async def dates():
        row = await _row(store)
        return row["built_at"], row["last_refresh_at"]

    await committed()
    built, refreshed = await dates()
    assert built == refreshed
    for unchanged in (
        lambda: committed(unchanged=True),
        lambda: record_build(store, MV_ID, unchanged=True),
        lambda: record_build(store, MV_ID, error="refused"),
    ):
        await unchanged()
        assert (await dates())[0] == built
    assert (await dates())[1] > refreshed
    await record_build(store, MV_ID, row_count=2)
    assert (await dates())[0] > built


# -- waiting for the refresh that holds the claim ----------------------------------------------


@pytest.mark.asyncio
async def test_only_a_live_claim_has_a_holder(store):
    assert await claim_holder(store, MV_ID) is None
    await _set_lease(store, writer=INST_A, lease_until=datetime.now(UTC) + timedelta(seconds=60))
    assert await claim_holder(store, MV_ID) == INST_A
    await _set_lease(store, writer=INST_A, lease_until=datetime.now(UTC) - timedelta(seconds=1))
    assert await claim_holder(store, MV_ID) is None


@pytest.mark.asyncio
async def test_a_claim_a_dead_process_holds_is_waited_for_until_its_lease_ends(store):
    ends = datetime.now(UTC) + timedelta(seconds=1)
    await _set_lease(store, writer=INST_A, lease_until=ends)
    await wait_for_claim(store, MV_ID)
    assert datetime.now(UTC) >= ends
    assert await claim_refresh(store, MV_ID, INST_B, "v1", definition_version="d1")
