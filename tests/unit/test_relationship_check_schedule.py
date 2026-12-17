# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 9f64f591-bd84-46aa-a1a0-d2cd6d86c243
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2371 (amended 2026-12-03, kind checks run on demand and on a schedule): each org's
scheduler runs the relationship kind checks every ``relationships.check_interval`` seconds as the
system execution role, through the governed pipeline, and records the run's counts as the latest,
which Context Health's read returns beside the checks it runs as its reader."""

# Requirements: REQ-2371

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import insert, select

from provisa.api.admin import relationship_checks_router as router
from provisa.core import relationship_checks as checks
from provisa.core.models import Cardinality, Column, RelationKind, Relationship, Table
from provisa.core.repositories import relationship as rel_repo
from provisa.core.repositories import table as table_repo
from provisa.core.request_context import current_org
from provisa.core.schema_org import domains, registered_tables, sources
from provisa.scheduler import relationship_checks as scheduled
from provisa.scheduler.executor import background_scheduler
from provisa.security.rights import ORG_ADMIN_ROLE


def test_each_org_runs_its_checks_on_the_setting_interval():
    scheduler = background_scheduler()
    scheduled.register_org(scheduler, "a")
    scheduled.register_org(scheduler, "b")
    for org in ("a", "b"):
        job = scheduler.get_job(f"relationships:kind_checks:org_{org}")
        assert job is not None and job.args == (org,)
        assert job.trigger.interval.total_seconds() == 86400
        assert job.max_instances == 1 and job.coalesce


def test_the_operator_sets_the_interval(monkeypatch):
    monkeypatch.setenv("PROVISA_RELATIONSHIP_CHECK_INTERVAL", "600")
    scheduler = background_scheduler()
    scheduled.register_org(scheduler, "a")
    job = scheduler.get_job("relationships:kind_checks:org_a")
    assert job is not None and job.trigger.interval.total_seconds() == 600


async def test_registering_again_keeps_one_job_and_takes_a_changed_interval(monkeypatch):
    scheduler = background_scheduler()
    scheduler.start(paused=True)
    try:
        scheduled.register_org(scheduler, "a")
        scheduled.register_org(scheduler, "a")
        assert [j.id for j in scheduler.get_jobs()] == ["relationships:kind_checks:org_a"]
        monkeypatch.setenv("PROVISA_RELATIONSHIP_CHECK_INTERVAL", "900")
        scheduled.register_org(scheduler, "a")
        (job,) = scheduler.get_jobs()
        assert job.trigger.interval.total_seconds() == 900
    finally:
        scheduler.shutdown(wait=False)


def test_the_interval_setting_is_in_the_catalog_the_admin_ui_renders():
    from provisa.core.settings_catalog import DECLARED

    (setting,) = [s for s in DECLARED if s.key == scheduled.SETTING]
    assert (setting.type, setting.unit, setting.req) == ("int", "seconds", "REQ-2371")


# -- a scheduled run, against a control plane of its own --------------------------------------


def _tbl(name: str, columns: list[str], domain: str = "sales") -> Table:
    return Table(
        source_id="pg",
        domain_id=domain,
        schema_name="s",
        table_name=name,
        columns=[
            Column(name=c, data_type="varchar", visible_to=[], is_primary_key=c == columns[0])
            for c in columns
        ],
    )


@pytest.fixture
async def plane(control_plane, monkeypatch):
    """Orders referencing a status lookup, and two relationships sharing a name with different
    kinds, in sales; staff referencing a team lookup, in hr; the app state bound to this control
    plane, and the governed pipeline answered: each lookup's key ``s1`` held twice."""
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(domains).values(id="sales", description=""))
        await conn.execute_core(insert(domains).values(id="hr", description=""))
        # REQ-1387 (amended 2026-12-15): Context Health reads no derived table, so these are a data source's.
        await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
        await table_repo.upsert(conn, _tbl("statuses", ["code", "label"]))
        await table_repo.upsert(conn, _tbl("orders", ["id", "status_code"]))
        await table_repo.upsert(conn, _tbl("teams", ["code", "label"], "hr"))
        await table_repo.upsert(conn, _tbl("staff", ["id", "team_code"], "hr"))
        await rel_repo.upsert(
            conn,
            Relationship(
                id="staff-team",
                source_table_id="staff",
                target_table_id="teams",
                source_column="team_code",
                target_column="code",
                cardinality=Cardinality.many_to_one,
                alias="ON_TEAM",
                relation_kind=RelationKind.lookup,
            ),
        )
        await rel_repo.upsert(
            conn,
            Relationship(
                id="order-status",
                source_table_id="orders",
                target_table_id="statuses",
                source_column="status_code",
                target_column="code",
                cardinality=Cardinality.many_to_one,
                alias="HAS_STATUS",
                relation_kind=RelationKind.lookup,
            ),
        )
        await rel_repo.upsert(
            conn,
            Relationship(
                id="status-order",
                source_table_id="statuses",
                target_table_id="orders",
                source_column="code",
                target_column="status_code",
                cardinality=Cardinality.one_to_many,
                alias="HAS_STATUS",
                relation_kind=RelationKind.related,
            ),
        )
        ids = {
            r.table_name: r.id
            for r in await conn.execute_core(
                select(registered_tables.c.table_name, registered_tables.c.id)
            )
        }
    from provisa.api import app as app_module

    monkeypatch.setattr(app_module, "state", SimpleNamespace(model_db=db))
    ran: list[tuple[str, str, Any]] = []

    def published(state: Any, role: str, check: checks.Check):
        names = {t: f'"s"."{n}"' for n, t in ids.items()}
        return names, {end: end.column for end in check.ends}

    async def rows(sql: str, role: str) -> list[tuple]:
        ran.append((sql, role, current_org.get()))
        return [("s1",)] if "HAVING COUNT(*) > 1" in sql else []

    monkeypatch.setattr(router, "_published", published)
    monkeypatch.setattr(router, "_rows", rows)
    return SimpleNamespace(db=db, ran=ran)


async def test_a_scheduled_run_fires_and_records_each_checks_count(plane):
    scheduler = background_scheduler()
    scheduled.register_org(scheduler, "default")
    job = scheduler.get_job("relationships:kind_checks:org_default")
    assert job is not None
    before = current_org.get()
    await job.func(*job.args)
    assert current_org.get() == before
    # Each data check ran through the governed pipeline as the system role, bound to its org.
    assert plane.ran and {(role, org) for _sql, role, org in plane.ran} == {
        (ORG_ADMIN_ROLE, "default")
    }
    async with plane.db.acquire() as conn:
        latest = await checks.latest_run(conn)
    assert latest is not None and latest["ran_at"] is not None
    assert latest["counts"] == {
        checks.NAME_KINDS_DISAGREE: 1,
        checks.LOOKUP_KEY_REPEATS: 2,
        checks.LOOKUP_KEY_MISSING: 0,
        checks.HIERARCHY_CYCLE: 0,
        checks.TWO_PARENTS: 0,
        checks.ONE_TO_ONE_REPEATS: 0,
        checks.IDENTITY_ACROSS_TERMS: 0,
        checks.IDENTITY_NAMES_DISAGREE: 0,
    }
    assert latest["unread"] == 0


async def test_a_second_run_replaces_the_first(plane, monkeypatch):
    await scheduled.run_org("default")

    async def clean(sql: str, role: str) -> list[tuple]:
        return []

    monkeypatch.setattr(router, "_rows", clean)
    await scheduled.run_org("default")
    async with plane.db.acquire() as conn:
        latest = await checks.latest_run(conn)
        held = await conn.execute_core(select(checks.relationship_check_runs.c.id))
        assert [r.id for r in held] == [1]
    assert latest is not None and latest["counts"][checks.LOOKUP_KEY_REPEATS] == 0


async def test_context_health_reads_its_own_checks_and_the_latest_scheduled_counts(
    plane, monkeypatch
):
    monkeypatch.setattr(router, "_require_right", lambda request, right: None)
    monkeypatch.setattr(router, "require_active_org_id", lambda request: "default")
    request = SimpleNamespace(state=SimpleNamespace(role="steward"))
    first = await router.suspicious(request)  # type: ignore[arg-type]
    assert first["scheduled"] is None
    assert {f["check"] for f in first["suspicious"]} == {
        checks.NAME_KINDS_DISAGREE,
        checks.LOOKUP_KEY_REPEATS,
    }
    assert {role for _sql, role, _org in plane.ran} == {"steward"}
    await scheduled.run_org("default")
    second = await router.suspicious(request)  # type: ignore[arg-type]
    assert second["scheduled"]["counts"][checks.LOOKUP_KEY_REPEATS] == 2
    assert isinstance(second["scheduled"]["ran_at"], str)


async def test_the_scheduled_counts_narrow_to_the_selected_domains(plane, monkeypatch):
    """REQ-2259 (amended 2026-12-04): the latest scheduled run's counts are of the findings
    concerning a relationship in the navbar's selected domains, as the live checks are; cleared,
    they are the whole run's."""
    monkeypatch.setattr(router, "_require_right", lambda request, right: None)
    monkeypatch.setattr(router, "require_active_org_id", lambda request: "default")
    request = SimpleNamespace(state=SimpleNamespace(role="steward"))
    await scheduled.run_org("default")

    async def counts(selected: list[str] | None) -> dict[str, int]:
        read = await router.suspicious(request, selected)  # type: ignore[arg-type]
        return read["scheduled"]["counts"]

    whole = await counts(None)
    assert (whole[checks.NAME_KINDS_DISAGREE], whole[checks.LOOKUP_KEY_REPEATS]) == (1, 2)
    sales = await counts(["sales"])
    assert (sales[checks.NAME_KINDS_DISAGREE], sales[checks.LOOKUP_KEY_REPEATS]) == (1, 1)
    hr = await counts(["hr"])
    assert (hr[checks.NAME_KINDS_DISAGREE], hr[checks.LOOKUP_KEY_REPEATS]) == (0, 1)
    assert sum((await counts(["finance"])).values()) == 0
    assert await counts(None) == whole
