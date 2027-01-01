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

# Requirements: REQ-2371, REQ-1652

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
from provisa.security.masking import MaskingRule, MaskType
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
    plane, and the governed pipeline answered: each lookup's key ``s1`` held twice, as is the one
    side of ``status-order``."""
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
    monkeypatch.setattr(router, "require_domain_request", lambda request, domain_id: None)
    ran: list[tuple[str, str, Any]] = []

    def published(state: Any, role: str, check: checks.Check):
        names = {t: f'"s"."{n}"' for n, t in ids.items()}
        return names, {end: end.column for end in check.ends}

    async def rows(sql: str, role: str) -> list[tuple]:
        ran.append((sql, role, current_org.get()))
        if sql.startswith("SELECT COUNT(*)"):
            return [(1,)]
        return [("s1",)] if "HAVING COUNT(*) > 1" in sql else []

    own_published = router._published
    monkeypatch.setattr(router, "_published", published)
    monkeypatch.setattr(router, "_rows", rows)
    return SimpleNamespace(db=db, ran=ran, ids=ids, published=own_published)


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
        checks.ONE_SIDE_REPEATS: 1,
        checks.IDENTITY_ACROSS_TERMS: 0,
        checks.IDENTITY_NAMES_DISAGREE: 0,
    }
    assert latest["unread"] == 0


async def test_a_second_run_replaces_the_first(plane, monkeypatch):
    await scheduled.run_org("default")

    async def clean(sql: str, role: str) -> list[tuple]:
        return [(0,)] if sql.startswith("SELECT COUNT(*)") else []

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
        checks.ONE_SIDE_REPEATS,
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


# -- one relationship's own page: REQ-1652 (amended 2026-11-06) --------------------------------


async def _add(db: Any, rel_id: str, cardinality: Cardinality, kind: RelationKind) -> None:
    """A relationship of ``kind`` and ``cardinality`` between orders and statuses."""
    from_orders = cardinality is not Cardinality.one_to_many
    async with db.acquire() as conn:
        await rel_repo.upsert(
            conn,
            Relationship(
                id=rel_id,
                source_table_id="orders" if from_orders else "statuses",
                target_table_id="statuses" if from_orders else "orders",
                source_column="status_code" if from_orders else "code",
                target_column="code" if from_orders else "status_code",
                cardinality=cardinality,
                alias=rel_id.upper(),
                relation_kind=kind,
            ),
        )


@pytest.mark.parametrize(
    ("kind", "cardinality", "ends"),
    [
        (RelationKind.related, Cardinality.many_to_one, ["target"]),
        (RelationKind.related, Cardinality.one_to_many, ["source"]),
        (RelationKind.identity, Cardinality.many_to_one, ["target"]),
        (RelationKind.identity, Cardinality.one_to_one, ["source", "target"]),
        (RelationKind.lookup, Cardinality.many_to_one, ["target"]),
        (RelationKind.lookup, Cardinality.one_to_one, ["source", "target"]),
        (RelationKind.hierarchical, Cardinality.many_to_one, ["target"]),
        (RelationKind.hierarchical, Cardinality.one_to_many, ["source"]),
    ],
)
async def test_a_relationships_page_says_which_one_side_repeats_and_how_many_values(
    plane, monkeypatch, kind, cardinality, ends
):
    monkeypatch.setattr(router, "require_active_org_id", lambda request: "default")
    await _add(plane.db, "r", cardinality, kind)
    request = SimpleNamespace(state=SimpleNamespace(role="steward"))
    read = await router.repeats(request, "r")  # type: ignore[arg-type]
    # Counts, never a value.
    assert read == {"repeats": [{"end": e, "count": 1} for e in ends], "unread": 0}
    assert all(sql.startswith("SELECT COUNT(*)") for sql, _role, _org in plane.ran)
    assert {role for _sql, role, _org in plane.ran} == {"steward"}


async def test_a_relationships_page_says_nothing_where_its_one_side_repeats_nothing(
    plane, monkeypatch
):
    monkeypatch.setattr(router, "require_active_org_id", lambda request: "default")

    async def clean(sql: str, role: str) -> list[tuple]:
        return [(0,)]

    monkeypatch.setattr(router, "_rows", clean)
    request = SimpleNamespace(state=SimpleNamespace(role="steward"))
    read = await router.repeats(request, "status-order")  # type: ignore[arg-type]
    assert read == {"repeats": [], "unread": 0}


async def test_an_unknown_relationship_is_not_found(plane, monkeypatch):
    from provisa.api.errors import ApiError

    monkeypatch.setattr(router, "require_active_org_id", lambda request: "default")
    request = SimpleNamespace(state=SimpleNamespace(role="steward"))
    with pytest.raises(ApiError) as refused:
        await router.repeats(request, "none")  # type: ignore[arg-type]
    assert refused.value.status_code == 404


async def test_a_one_side_read_masked_is_counted_unread_and_never_asked(plane, monkeypatch):
    """Governance refuses to filter on a column its reader reads masked (REQ-040), so its check is
    not run and is counted; the reader of its values runs it."""
    from provisa.api.app import state

    statuses = plane.ids["statuses"]
    context = SimpleNamespace(
        tables={name: SimpleNamespace(table_id=i, name=name) for name, i in plane.ids.items()},
        physical_to_sql={(statuses, "code"): "code"},
    )
    state.contexts = {"steward": context, "clerk": context}
    state.masking_rules = {
        (statuses, "clerk"): {
            "code": (MaskingRule(mask_type=MaskType.constant, value="x"), "varchar")
        }
    }
    monkeypatch.setattr("provisa.profiler.run._published_name", lambda tm: f"sales.{tm.name}")
    monkeypatch.setattr(router, "_published", plane.published)
    monkeypatch.setattr(router, "require_active_org_id", lambda request: "default")
    clerk = SimpleNamespace(state=SimpleNamespace(role="clerk"))
    assert await router.repeats(clerk, "status-order") == {  # type: ignore[arg-type]
        "repeats": [],
        "unread": 1,
    }
    assert plane.ran == []
    steward = SimpleNamespace(state=SimpleNamespace(role="steward"))
    assert await router.repeats(steward, "status-order") == {  # type: ignore[arg-type]
        "repeats": [{"end": "source", "count": 1}],
        "unread": 0,
    }


async def test_one_key_named_by_several_relationships_is_read_once_a_run(plane):
    await _add(plane.db, "again", Cardinality.one_to_many, RelationKind.identity)
    await scheduled.run_org("default")
    asked = [sql for sql, _role, _org in plane.ran]
    assert len(asked) == len(set(asked))
    async with plane.db.acquire() as conn:
        latest = await checks.latest_run(conn)
    assert latest is not None and latest["counts"][checks.ONE_SIDE_REPEATS] == 2


async def test_a_table_that_requires_a_parameter_is_never_asked(plane, monkeypatch):
    """REQ-1986: a read of it without its parameter is refused, so no check of it is run, on the
    relationship or for Context Health, and the others still are."""
    from sqlalchemy import update

    from provisa.core.schema_org import table_columns

    monkeypatch.setattr(router, "require_active_org_id", lambda request: "default")
    from provisa.api.data import materialization

    monkeypatch.setattr(materialization, "frozen_parameter_filters", lambda state, ids: {})
    async with plane.db.acquire() as conn:
        await conn.execute_core(
            update(table_columns)
            .where(
                table_columns.c.table_id == plane.ids["statuses"],
                table_columns.c.column_name == "label",
            )
            .values(native_filter_type="query_param", native_filter_required=True)
        )
    request = SimpleNamespace(state=SimpleNamespace(role="steward"))
    read = await router.repeats(request, "status-order")  # type: ignore[arg-type]
    assert (read, plane.ran) == ({"repeats": [], "unread": 0}, [])
    counts = await scheduled.run_org("default")
    assert plane.ran and not any("statuses" in sql for sql, _role, _org in plane.ran)
    assert (counts[checks.ONE_SIDE_REPEATS], counts[checks.LOOKUP_KEY_REPEATS]) == (0, 1)


async def test_a_source_that_cannot_answer_leaves_the_others_checked(plane, monkeypatch):
    from provisa.core.read_refusal import SourceUnavailable

    answered = router._rows

    async def one_down(sql: str, role: str) -> list[tuple]:
        if "teams" in sql:
            raise SourceUnavailable("pg")
        return await answered(sql, role)

    monkeypatch.setattr(router, "_rows", one_down)
    counts = await scheduled.run_org("default")
    assert (counts[checks.ONE_SIDE_REPEATS], counts[checks.LOOKUP_KEY_REPEATS]) == (1, 1)
    async with plane.db.acquire() as conn:
        latest = await checks.latest_run(conn)
    # The team lookup's two checks: its key's repeats, and the values it does not hold.
    assert latest is not None and latest["unread"] == 2
