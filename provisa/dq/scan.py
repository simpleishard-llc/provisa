# Copyright (c) 2026 Kenneth Stott
# Canary: 5a1e8c37-9d42-4b6f-8e03-c7b2a9f4d618
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A checker table's scans, and the schedule they run on (REQ-1443, amended 2026-10-12).

A scan runs the table's contract through its checker and APPENDS the per-check rows, stamped with
the scan's id and time, to the table's result relation in the org's control-plane schema -- the
path a Data Profiler's runs take (REQ-1934). The relation is read there in place on every engine and
never replicated, so every earlier scan's rows stay beside the new ones.

Each checker table scans every ``cache_ttl`` seconds on the org's scheduler; Run now
(``runDqCheckNow``) fires the same job at once. The dry run (``dryRunDqContract``) appends nothing.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import select
from sqlalchemy.schema import CreateTable

from provisa.dq.contract import CHECKERS
from provisa.dq.results import results_sa_table

log = logging.getLogger(__name__)

_JOB_PREFIX = "checker:"


def checker_job_id(table_id: int, org_id: str) -> str:
    return f"{_JOB_PREFIX}{table_id}:org_{org_id}"


def checker_connection(mapping: dict) -> dict:
    """The pgwire endpoint a checker connects back through, from its source's ``mapping``
    (REQ-251), every reference it holds resolved here, at use."""
    from provisa.core.secrets import resolve_secrets_in_dict

    resolved = resolve_secrets_in_dict(dict(mapping))
    return {k: resolved[k] for k in ("host", "port", "database", "user", "password")}


def org_schema_ddl() -> list[Any]:
    """REQ-2006: what this module creates in an org's schema (schema_org.ddl_fingerprint): a
    checker table's result relation."""
    return [results_sa_table("checked")]


async def ensure_relation(conn: Any, table_name: str) -> None:
    """Create ``table_name``'s result relation, empty, if it does not exist, so the registered
    table compiles and reads as an empty history before its first scan."""
    await conn.execute_core(CreateTable(results_sa_table(table_name), if_not_exists=True))


async def checker_tables(conn: Any) -> list[dict]:
    """``[{id, table_name, source_id, cache_ttl}]`` of every checker table of the org."""
    from provisa.core.schema_org import registered_tables as rt
    from provisa.core.schema_org import sources

    result = await conn.execute_core(
        select(rt.c.id, rt.c.table_name, rt.c.source_id, rt.c.cache_ttl)
        .join(sources, sources.c.id == rt.c.source_id)
        # REQ-2248: a retired checker table scans nothing.
        .where(sources.c.type.in_(sorted(CHECKERS)), rt.c.retired.is_(False))
        .order_by(rt.c.id)
    )
    return [
        {"id": tid, "table_name": name, "source_id": sid, "cache_ttl": ttl}
        for tid, name, sid, ttl in result.fetchall()
    ]


async def scan_table(state: Any, table_id: int) -> dict:
    """Scan checker table ``table_id`` once and append its rows. Returns ``{scan_id, rows}``.

    Raises :class:`ValueError` for a table that is not a checker table, and the checker's own
    errors (:class:`~provisa.dq.runner.CheckerError`, :class:`~provisa.dq.contract.ContractError`)
    as they come."""
    from provisa.core.schema_org import registered_tables as rt
    from provisa.core.schema_org import sources
    from provisa.core.secrets_store import bound_to_request_org
    from provisa.dq.contract import contract_dataset, model_contexts, resolve_contract_target
    from provisa.dq.runner import run_contract

    async with state.model_db.acquire() as conn:
        row = (
            await conn.execute_core(
                select(rt.c.table_name, rt.c.dq_contract, sources.c.type, sources.c.mapping)
                .join(sources, sources.c.id == rt.c.source_id)
                .where(rt.c.id == table_id)
            )
        ).fetchone()
    if row is None:
        raise ValueError(f"no table {table_id}")
    table_name, contract, checker, mapping = row
    if checker not in CHECKERS or not contract:
        raise ValueError(f"table {table_name!r} is not a data-quality checker table")
    dataset = contract_dataset(contract, checker)
    target = resolve_contract_target(dataset, model_contexts(state))
    async with bound_to_request_org():
        connection = checker_connection(mapping)
    scan_id = str(uuid.uuid4())
    scan_time = datetime.now(UTC)
    rows = await run_contract(
        checker=checker,
        contract_text=contract,
        connection=connection,
        data_source_name=dataset.split("/")[0],
        scan_id=scan_id,
        scan_time=scan_time,
        target_table=f"{target.schema_name}.{target.table_name}",
    )
    async with state.model_db.acquire() as conn:
        await ensure_relation(conn, table_name)
        # The scan's rows and its record as the table's latest run land together or not at all.
        async with conn.transaction():
            if rows:
                await conn.execute_core_many(results_sa_table(table_name).insert(), rows)
            await record_latest_run(conn, table_id, scan_id, scan_time, rows)
    return {"scan_id": scan_id, "rows": len(rows)}


def scan_outcome(rows: list[dict]) -> str:
    """A scan's outcome as REQ-2132 shows it: ``pass`` when every check passed, ``fail``
    otherwise -- a warning, an error or a skipped check is not a pass."""
    return "pass" if all(r["outcome"] == "pass" for r in rows) else "fail"


async def failing_checks(conn: Any, table_name: str, scan_id: str) -> list[dict]:
    """The checks of checker table ``table_name``'s scan ``scan_id`` that did not pass (REQ-2180,
    QUALITY IS STATUS AND COUNTS: a product's quality names them), each its check name, the column
    it applies to (None for a table check) and its outcome, ordered by name and column."""
    relation = results_sa_table(table_name)
    rows = (
        await conn.execute_core(
            select(relation.c.check_name, relation.c.column_name, relation.c.outcome)
            .where(relation.c.scan_id == scan_id, relation.c.outcome != "pass")
            .order_by(relation.c.check_name, relation.c.column_name)
        )
    ).fetchall()
    return [
        {"name": r.check_name, "column": r.column_name or None, "outcome": r.outcome} for r in rows
    ]


async def record_latest_run(
    conn: Any, table_id: int, scan_id: str, scan_time: datetime, rows: list[dict]
) -> None:
    """Record a scan as checker table ``table_id``'s latest run (checker_latest_runs), the one
    answer the meta domain and the dq service read for it."""
    from provisa.core.schema_org import checker_latest_runs

    await conn.upsert(
        checker_latest_runs,
        {
            "table_id": table_id,
            "scan_id": scan_id,
            "scan_time": scan_time,
            "outcome": scan_outcome(rows),
        },
        index_elements=["table_id"],
        update_columns=["scan_id", "scan_time", "outcome"],
    )


async def _scheduled_scan(table_id: int, org_id: str) -> None:
    from provisa.api.app import state
    from provisa.core.request_context import reset_current_org, set_current_org

    token = set_current_org(org_id)
    try:
        await scan_table(state, table_id)
    finally:
        reset_current_org(token)


async def register_org_checkers(scheduler: Any, org_id: str) -> int:
    """Schedule every checker table of ``org_id`` to scan every ``cache_ttl`` seconds, dropping
    the jobs of tables it no longer holds. A job whose interval is unchanged is kept, so its
    clock is not restarted by an unrelated edit. The caller has bound ``org_id``. Returns how
    many are scheduled."""
    from provisa.api.app import state

    assert state.model_db is not None, "the org's model store is bound with its runtime"
    async with state.model_db.acquire() as conn:
        tables = await checker_tables(conn)
        for t in tables:
            await ensure_relation(conn, t["table_name"])
    wanted = {checker_job_id(t["id"], org_id): t for t in tables}
    suffix = f":org_{org_id}"
    for job in scheduler.get_jobs():
        if job.id.startswith(_JOB_PREFIX) and job.id.endswith(suffix) and job.id not in wanted:
            scheduler.remove_job(job.id)
    for job_id, t in wanted.items():
        seconds = t["cache_ttl"]
        # A stored checker table states its interval: registration refuses one without it.
        assert isinstance(seconds, int) and seconds > 0, f"{t['table_name']} has no scan interval"
        held = scheduler.get_job(job_id)
        if held is not None and held.trigger.interval.total_seconds() == seconds:
            continue
        scheduler.add_job(
            _scheduled_scan,
            trigger=IntervalTrigger(seconds=seconds),
            args=[t["id"], org_id],
            id=job_id,
            name=f"checker:{t['table_name']}",
            replace_existing=True,
        )
    return len(tables)


async def reschedule_org_checkers() -> None:
    """Reschedule the bound org's checker tables and its members' type checks, if this process
    runs a scheduler. Only prod's are scheduled, as a profiler's are (``register_org_triggers``)."""
    from provisa.api.app import state
    from provisa.core.environments import PROD
    from provisa.core.request_context import current_env, require_current_org

    scheduler = state._scheduler
    env = current_env.get()
    if scheduler is None or (env is not None and env != PROD):
        return
    await register_org_checkers(scheduler, require_current_org())
    # REQ-2158: and its members' type checks, which a member's or its source's cache_ttl, its
    # membership or its retirement moves.
    await register_org_type_checks(scheduler, require_current_org())


# REQ-2158 (amended 2026-11-27): the declared-logical-type promise check of every product member,
# on the same scheduler beside the checker jobs, every member cache_ttl.
_TYPE_JOB_PREFIX = "contract-types:"
# REQ-2158 (amended 2026-11-27): a member with no positive cache_ttl is checked once after each
# model build, by a one-shot job on the same scheduler. Its own prefix, so the interval jobs'
# reschedule (``register_org_type_checks``) never drops it.
_BUILT_TYPE_JOB_PREFIX = "contract-types-built:"


def type_check_job_id(table_id: int, org_id: str) -> str:
    return f"{_TYPE_JOB_PREFIX}{table_id}:org_{org_id}"


def build_type_check_job_id(table_id: int, org_id: str) -> str:
    return f"{_BUILT_TYPE_JOB_PREFIX}{table_id}:org_{org_id}"


async def _members_with_ttl(conn: Any) -> list[dict]:
    """``[{id, table_name, cache_ttl}]`` of every product member the check runs on: each member
    table, not retired, with its cache_ttl (its own, else its source's; None when neither states
    one)."""
    from provisa.core.schema_org import data_product_tables as members
    from provisa.core.schema_org import registered_tables as rt
    from provisa.core.schema_org import sources

    rows = (
        await conn.execute_core(
            select(rt.c.id, rt.c.table_name, rt.c.cache_ttl, sources.c.cache_ttl.label("src_ttl"))
            .join(sources, sources.c.id == rt.c.source_id)
            .where(
                rt.c.id.in_(select(members.c.table_id)),
                rt.c.dq_contract.is_(None),
                rt.c.retired.is_(False),
            )
            .order_by(rt.c.id)
        )
    ).fetchall()
    return [
        {
            "id": int(r.id),
            "table_name": r.table_name,
            "cache_ttl": r.cache_ttl if r.cache_ttl is not None else r.src_ttl,
        }
        for r in rows
    ]


def _has_interval(member: dict) -> bool:
    seconds = member["cache_ttl"]
    return seconds is not None and seconds > 0


async def type_checked_members(conn: Any) -> list[dict]:
    """``[{id, table_name, cache_ttl}]`` of every product member checked on an interval: those
    whose cache_ttl is a positive interval. A member with none, 0 or -1 (never expires) has no
    interval to run on (``CLOCKED_SIGNALS``: with no cache_ttl there is no clock); it is checked
    after each model build instead (:func:`build_checked_members`)."""
    return [m for m in await _members_with_ttl(conn) if _has_interval(m)]


async def build_checked_members(conn: Any) -> list[dict]:
    """``[{id, table_name, cache_ttl}]`` of every product member whose cache never expires (no
    positive cache_ttl): REQ-2158 (amended 2026-11-27) checks each once after each model build, so
    every contract carries the check. A member with an interval is not among them: its schedule
    checks it (:func:`type_checked_members`)."""
    return [m for m in await _members_with_ttl(conn) if not _has_interval(m)]


async def check_member_types(state: Any, table_id: int) -> dict:
    """Check member ``table_id``'s offer contracts against its source's columns now and record the
    result as its latest (contract_type_checks). Returns ``{outcome, failing}``; a member holding
    no contract records nothing and drops any earlier result (``outcome`` None)."""
    from provisa.api.admin.schema_query import resolve_available_columns_metadata
    from provisa.dq.contract_types import check_dataset

    async with state.model_db.acquire() as conn:
        checks = await check_dataset(conn, table_id, resolve_available_columns_metadata)
        return await record_type_check(conn, table_id, checks, datetime.now(UTC))


async def record_type_check(
    conn: Any, table_id: int, checks: dict[int, Any], checked_at: datetime
) -> dict:
    """Record ``checks`` (offer id -> :class:`~provisa.dq.contract_types.TypeCheck`) as member
    ``table_id``'s latest type check: fail when any offer's contract failed, with every failing
    column by offer. No checks (the member holds no contract) removes its row."""
    from sqlalchemy import delete

    from provisa.core.schema_org import contract_type_checks as latest

    if not checks:
        await conn.execute_core(delete(latest).where(latest.c.table_id == table_id))
        return {"outcome": None, "failing": []}
    failing = [
        {"offer_id": offer_id, "column": m.column, "declared": m.declared, "live": m.live}
        for offer_id, check in sorted(checks.items())
        for m in check.mismatches
    ]
    outcome = "fail" if failing else "pass"
    await conn.upsert(
        latest,
        {"table_id": table_id, "checked_at": checked_at, "outcome": outcome, "failing": failing},
        index_elements=["table_id"],
        update_columns=["checked_at", "outcome", "failing"],
    )
    return {"outcome": outcome, "failing": failing}


async def _scheduled_type_check(table_id: int, org_id: str) -> None:
    from provisa.api.app import state
    from provisa.core.request_context import reset_current_org, set_current_org

    token = set_current_org(org_id)
    try:
        await check_member_types(state, table_id)
    finally:
        reset_current_org(token)


async def register_org_type_checks(scheduler: Any, org_id: str) -> int:
    """Schedule every product member of ``org_id`` (:func:`type_checked_members`) for its type
    check every cache_ttl seconds, dropping the jobs of members it no longer holds. A job whose
    interval is unchanged keeps its clock. The caller has bound ``org_id``. Returns how many are
    scheduled."""
    from provisa.api.app import state

    assert state.model_db is not None, "the org's model store is bound with its runtime"
    async with state.model_db.acquire() as conn:
        tables = await type_checked_members(conn)
    wanted = {type_check_job_id(t["id"], org_id): t for t in tables}
    suffix = f":org_{org_id}"
    for job in scheduler.get_jobs():
        if job.id.startswith(_TYPE_JOB_PREFIX) and job.id.endswith(suffix) and job.id not in wanted:
            scheduler.remove_job(job.id)
    for job_id, t in wanted.items():
        held = scheduler.get_job(job_id)
        if held is not None and held.trigger.interval.total_seconds() == t["cache_ttl"]:
            continue
        scheduler.add_job(
            _scheduled_type_check,
            trigger=IntervalTrigger(seconds=t["cache_ttl"]),
            args=[t["id"], org_id],
            id=job_id,
            name=f"contract-types:{t['table_name']}",
            replace_existing=True,
        )
    return len(tables)


async def schedule_build_type_checks(scheduler: Any, org_id: str) -> int:
    """A model of ``org_id`` was just built: schedule each member whose cache never expires
    (:func:`build_checked_members`) for one type check now, the job the interval checks run
    (``_scheduled_type_check``), so its result is recorded and shown the same way. A member's job
    still pending from an earlier build is replaced: two quick builds give one check, of the newer
    model. The scheduler's holder runs it, as every org job (REQ-1900); none is scheduled on the
    sandbox tier for the deployment's org (REQ-2006). Returns how many are scheduled."""
    from provisa.api.app import state
    from provisa.core.org_ids import runs_jobs_of

    if not runs_jobs_of(org_id):
        return 0
    assert state.model_db is not None, "the org's model store is bound with its runtime"
    async with state.model_db.acquire() as conn:
        tables = await build_checked_members(conn)
    for t in tables:
        scheduler.add_job(
            _scheduled_type_check,
            trigger=DateTrigger(run_date=datetime.now(UTC)),
            args=[t["id"], org_id],
            id=build_type_check_job_id(t["id"], org_id),
            name=f"contract-types-built:{t['table_name']}",
            replace_existing=True,
        )
    return len(tables)


async def type_check_after_build(org_id: str) -> int:
    """The after-answer pass of a prod build of ``org_id`` (``app._after_answer_steps``):
    :func:`schedule_build_type_checks` on this process's scheduler. A process that runs no
    scheduler schedules nothing, as with every org job (``reschedule_org_checkers``); the boot
    build's pass runs before the scheduler starts, and the startup schedules that build's checks
    once it has (``app.lifespan``). Returns how many are scheduled."""
    from provisa.api.app import state

    scheduler = state._scheduler
    if scheduler is None:
        return 0
    return await schedule_build_type_checks(scheduler, org_id)
