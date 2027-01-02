# Copyright (c) 2026 Kenneth Stott
# Canary: 8f14b6a0-3d27-4e59-b0c8-51a97e3d2064
#
# This source code is licensed under the Business Source License 1.1

"""Step definitions for REQ-1072 — how a metadata change reaches the external catalog.

The queue is a real PostgreSQL control plane, so the claim/complete behaviour under test is the
REQ-942 substrate's own. Only the publish is stubbed: what the scenario asserts is the lifecycle
around it, and a live catalog is exercised by the Atlas e2e instead.

One event loop is created for the scenario and reused by every step — the connections are bound
to the loop that opened them, so a per-step ``asyncio.run`` would hand the next step a connection
whose loop is closed.
"""

from __future__ import annotations

import asyncio

from datetime import datetime, timezone

import pytest

from pytest_bdd import given, scenarios, then, when
from sqlalchemy import select

from provisa.api.metadata_export import entry_schedules, publishing
from provisa.api.metadata_export.provider import AssetError, AssetRefStub, PublishResult
from provisa.core.database import Database
from provisa.core.db import init_schema
from provisa.core.schema_org import event_status
from tests.pg_control_plane import SCHEMA_SQL

scenarios("../features/REQ-1072.feature")

ORG = "acme"
OTHER_ORG = "globex"
_T0 = datetime(2026, 8, 4, 9, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def shared_data():
    loop = asyncio.new_event_loop()
    data = {"loop": loop}
    yield data
    loop.close()


def _run(shared_data, coro):
    return shared_data["loop"].run_until_complete(coro)


def _publishes_ok(published: list[str]):
    async def _publish(
        org_id: str, *, trigger: str, only: str | None = None
    ) -> dict[str, PublishResult]:  # REQ-2118: by target id
        published.append(org_id)
        result = PublishResult(provider_name="atlas")
        result.published["table"] = 3
        return {"atlas": result}

    return _publish


@given("an org whose metadata export target is configured and entitled")
def _configured_org(shared_data, control_plane, monkeypatch):
    published: list[str] = []
    monkeypatch.setattr(publishing, "publish_snapshot", _publishes_ok(published))
    shared_data["published"] = published

    async def _open(name: str) -> Database:
        # Each org's queue lives in its own schema of the test's PostgreSQL control plane.
        db = control_plane.org(name)
        await init_schema(db, SCHEMA_SQL, org_id=name)
        return db

    shared_data["dbs"] = {org: _run(shared_data, _open(org)) for org in (ORG, OTHER_ORG)}


@when("the governed model changes")
def _model_changes(shared_data):
    async def _post() -> None:
        async with shared_data["dbs"][ORG].acquire() as conn:
            for table in ("wh.public.orders", "wh.public.customers"):
                await publishing.notify_metadata_change(conn, table=table, reason="schema rebuild")

    _run(shared_data, _post())


@then("a publish is queued for that org and no other")
def _queued_for_one_org(shared_data):
    async def _counts() -> list[int]:
        out = []
        for org in (ORG, OTHER_ORG):
            async with shared_data["dbs"][org].acquire() as conn:
                result = await conn.execute_core(select(event_status.c.dependent_table))
                rows = result.fetchall()
            assert all(row[0] == publishing.EGRESS_TARGET for row in rows)
            out.append(len(rows))
        return out

    mine, theirs = _run(shared_data, _counts())
    assert mine == 2
    # The other org's queue lives in its own schema, so its drain finds nothing rather than
    # finding this org's change.
    assert theirs == 0


@then("one drain publishes the whole pending change set as a single snapshot")
def _one_publish(shared_data):
    async def _drain() -> None:
        async with shared_data["dbs"][ORG].acquire() as conn:
            result = await publishing.drain(conn, ORG, now=_T0)
            assert result is not None and all(r.ok for r in result.values())
            statuses = await conn.execute_core(select(event_status.c.claim_status))
            assert [row[0] for row in statuses.fetchall()] == ["completed", "completed"]
            # Nothing left to claim, so a second drain publishes nothing.
            assert await publishing.drain(conn, ORG, now=_T0) is None

    _run(shared_data, _drain())
    assert shared_data["published"] == [ORG]


@then("a publish the catalog rejected stays claimable instead of being completed")
def _rejected_stays_claimable(shared_data, monkeypatch):
    async def _rejecting(
        org_id: str, *, trigger: str, only: str | None = None
    ) -> dict[str, PublishResult]:
        result = PublishResult(provider_name="atlas")
        result.errors.append(AssetError(asset=AssetRefStub("wh.public.orders"), message="HTTP 500"))
        return {"atlas": result}

    monkeypatch.setattr(publishing, "publish_snapshot", _rejecting)

    async def _drain() -> None:
        async with shared_data["dbs"][ORG].acquire() as conn:
            await publishing.notify_metadata_change(conn, table="wh.public.orders", reason="edit")
            result = await publishing.drain(conn, ORG, now=_T0)
            assert result is not None and not result["atlas"].ok
            statuses = await conn.execute_core(
                select(event_status.c.claim_status).where(
                    event_status.c.claim_status != "completed"
                )
            )
            assert [row[0] for row in statuses.fetchall()] == ["claimed"]

    _run(shared_data, _drain())
    monkeypatch.setattr(publishing, "publish_snapshot", _publishes_ok(shared_data["published"]))


@then("the org's scheduled reconcile republishes the full snapshot on its own cron")
def _reconcile_is_scheduled(shared_data):
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    # The reconcile is the same publish on a cron the org sets on each entry (REQ-2247), so what is
    # asserted is that the armed job carries that org and that entry and calls that publish.
    scheduler = AsyncIOScheduler()
    entry_schedules.arm(
        scheduler, ORG, "export", publishing.reconcile_entry, {"atlas": "0 * * * *"}
    )
    job = scheduler.get_job(entry_schedules.job_id(ORG, "export", "atlas"))
    assert job is not None
    assert list(job.args) == [ORG, "atlas"]
    assert job.func is publishing.reconcile_entry

    async def _reconcile() -> None:
        result = await publishing.reconcile_entry(ORG, "atlas")
        assert result is not None and result.ok

    _run(shared_data, _reconcile())
    assert shared_data["published"][-1] == ORG
