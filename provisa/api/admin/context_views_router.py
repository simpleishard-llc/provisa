# Copyright (c) 2026 Kenneth Stott
# Canary: c54dd29e-89c1-4525-aac6-082ce93900ae
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The read-only Tags and Classification pages of the Context group (REQ-2259).

* ``GET /admin/context/tags`` -- per tag, the tables, columns and domains it is applied to, what
  depends on it: the row filters keyed on it and the classification kinds whose acceptance
  assigns it.
* ``GET /admin/context/classification`` -- each classification kind and the columns it was
  detected on (an accepted decision).
* ``GET /admin/context/tags/lost`` -- the tag losses confirmed this period (REQ-2145), for Context
  Health's Tags lost card.
* ``GET /admin/context/source-losses`` -- the registered tables and columns missing at their source
  (REQ-1387), for Context Health's Missing at source card.
* ``GET /admin/context/coverage`` -- the ontology coverage of the non-technical columns in four
  states (REQ-1387, COVERAGE STATES), for Context Health's Coverage card.

All are gated on ``glossary_read``. Only the tables and columns the caller reads are named
(:func:`provisa.api.admin.read_rights.reader_for_request`, REQ-2152), and only the domains whose
tags it reads (:func:`provisa.api.admin.schema_query.readable_tag_assignments`); one it does not
is counted and never named. Editing stays where it is: the tags in Admin, the decisions in the table editor.
"""

# Requirements: REQ-2259, REQ-1387

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Annotated, Any, cast

from fastapi import APIRouter, Query, Request
from sqlalchemy import func, select

from provisa.api.admin._guards import require_active_org_id
from provisa.api.admin._platform_guard import _require_right
from provisa.api.admin.view_domains import in_view, selection
from provisa.core.health_scope import health_tables
from provisa.security.rights import Capability

if TYPE_CHECKING:
    from provisa.core.database import Connection, Database

router = APIRouter(prefix="/admin/context", tags=["admin", "context"])

# The tag an accepted sensitive classification assigns (profiler.classifications.accept_effects).
CLASSIFICATION_TAG = "pii"

ColumnReadable = Callable[[int, "str | None"], bool]


async def _pool() -> "Database":
    from provisa.api.app import state

    assert state.model_db is not None
    return state.model_db


def _require_glossary_read(request: Request) -> None:
    _require_right(request, Capability.GLOSSARY_READ.value)


def placed(rows: Iterable[dict], readable: ColumnReadable) -> tuple[list[dict], int]:  # REQ-2259
    """The ``rows`` (each with ``table_id``, ``table_ref`` and ``column_name``; a column of None
    is the table itself) the caller reads, named, and the number it does not, counted."""
    named: list[dict] = []
    hidden = 0
    for r in rows:
        if readable(r["table_id"], r["column_name"]):
            named.append(
                {"tableId": r["table_id"], "tableRef": r["table_ref"], "column": r["column_name"]}
            )
        else:
            hidden += 1
    return named, hidden


def tag_usages(
    tag_ids: Iterable[str],
    assignments: Iterable[dict],
    row_filters: dict[str, int],
    sensitive_kinds: list[dict],
    readable: ColumnReadable,
    on_domains: Iterable[dict],
    reaches: Callable[[str], bool],
) -> list[dict]:  # REQ-2259
    """Per tag, where it is applied on tables, columns and domains (named when readable, else counted)
    and what depends on it: the number of row filters keyed on it and the classification kinds
    whose acceptance assigns it (``sensitive_kinds``, each with its id, label and whether it is
    custom: a custom kind's label is the org's, a shipped one's is translated by its id).
    ``assignments`` are table and column assignments with ``base_tag_id``; ``on_domains`` the
    domain ones (REQ-1375), each named where the caller ``reaches`` its domain."""
    by_tag: dict[str, list[dict]] = {}
    for a in assignments:
        by_tag.setdefault(a["base_tag_id"], []).append(a)
    domains_of: dict[str, list[str]] = {}
    for a in on_domains:
        domains_of.setdefault(a["base_tag_id"], []).append(a["domain_id"])
    out = []
    for tag_id in tag_ids:
        named, hidden = placed(by_tag.get(tag_id, []), readable)
        tagged = domains_of.get(tag_id, [])
        reached = sorted({d for d in tagged if reaches(d)})
        out.append(
            {
                "id": tag_id,
                "usages": named,
                "domains": reached,
                "hiddenUsages": hidden + len({d for d in tagged if not reaches(d)}),
                "rowFilters": row_filters.get(tag_id, 0),
                "classificationKinds": sensitive_kinds if tag_id == CLASSIFICATION_TAG else [],
            }
        )
    return out


def kind_detections(
    kinds: Iterable[Any],
    disabled: frozenset[str],
    accepted: Iterable[dict],
    readable: ColumnReadable,
    term_ids: dict[str, list[int]],
) -> list[dict]:  # REQ-2259
    """Each classification kind, with the columns it was detected on (``accepted``: rows with
    ``kind``, ``table_id``, ``table_ref`` and ``column_name``), named when readable, else counted,
    and the ids of its term (``term_ids``, by term name: REQ-2147, amended 2026-12-21)."""
    from provisa.profiler.classifications import kind_doc
    from provisa.profiler.kind_terms import term_name

    by_kind: dict[str, list[dict]] = {}
    for a in accepted:
        by_kind.setdefault(a["kind"], []).append(a)
    out = []
    for k in kinds:
        named, hidden = placed(by_kind.get(k.id, []), readable)
        out.append(
            {
                **kind_doc(k, k.id not in disabled),
                # REQ-2147 (amended 2026-12-21): a kind no column carries has no term.
                "termIds": term_ids.get(term_name(k), []),
                "detections": named,
                "hiddenDetections": hidden,
            }
        )
    return out


def _table_ref(r: Any) -> str:
    return f"{r.source_id}.{r.schema_name}.{r.table_name}"


@router.get("/tags")
async def tags_in_context(request: Request) -> dict:
    _require_glossary_read(request)
    require_active_org_id(request)
    from provisa.api.admin.read_rights import reader_for_request
    from provisa.api.admin.schema_query import readable_tag_assignments
    from provisa.core.repositories import tag as tag_repo
    from provisa.core.schema_org import rls_rules
    from provisa.profiler import classifications

    reader = reader_for_request(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        tags = await tag_repo.list_all(_conn)
        assigned = await tag_repo.list_assignments(_conn)
        assignments = [
            a
            for a in assigned
            if a["object_type"] in ("table", "column") and a["table_id"] is not None
        ]
        on_domains = [a for a in assigned if a["object_type"] == "domain"]
        reached = {
            a["domain_id"] for a in await readable_tag_assignments(request, _conn, on_domains)
        }
        filters = (
            await _conn.execute_core(
                select(rls_rules.c.tag_id, func.count())
                .where(rls_rules.c.tag_id.is_not(None))
                .group_by(rls_rules.c.tag_id)
            )
        ).fetchall()
    sensitive = [
        {"id": k.id, "label": k.label, "custom": k.custom}
        for k in await classifications.org_kinds(pool)
        if k.sensitive
    ]
    return {
        "tags": tag_usages(
            [t["id"] for t in tags],
            assignments,
            {r[0]: r[1] for r in filters},
            sensitive,
            reader.column,
            on_domains,
            reached.__contains__,
        )
    }


@router.get("/classification")
async def classification_in_context(request: Request) -> dict:
    _require_glossary_read(request)
    require_active_org_id(request)
    from provisa.api.admin.read_rights import reader_for_request
    from provisa.core.schema_org import profiler_classifications as pc
    from provisa.core.schema_org import registered_tables as rt
    from provisa.profiler import classifications, kind_terms

    reader = reader_for_request(request)
    pool = await _pool()
    settings = await classifications.read_settings(pool)
    async with pool.acquire() as conn:
        rows = (
            await cast("Connection", conn).execute_core(
                select(
                    pc.c.kind,
                    pc.c.table_id,
                    pc.c.physical_column,
                    rt.c.source_id,
                    rt.c.schema_name,
                    rt.c.table_name,
                )
                .join(rt, rt.c.id == pc.c.table_id)
                .where(pc.c.status == "accepted", rt.c.retired.is_(False))
                .order_by(rt.c.table_name, pc.c.physical_column)
            )
        ).fetchall()
        terms = await kind_terms.term_ids(cast("Connection", conn))
    accepted = [
        {
            "kind": r.kind,
            "table_id": r.table_id,
            "table_ref": _table_ref(r),
            "column_name": r.physical_column,
        }
        for r in rows
    ]
    return {
        "kinds": kind_detections(settings.kinds, settings.disabled, accepted, reader.column, terms),
        **classifications.kind_choices(),
    }


def awaiting_by_table(
    suggested: Iterable[dict], decided: set[tuple[int, str, str]], readable: ColumnReadable
) -> tuple[list[dict], int]:  # REQ-2259
    """The classification detections awaiting a decision, per table: ``suggested`` rows (each
    with ``table_id``, ``table_ref``, ``column_name`` -- the physical column -- and ``kind``)
    from each table's latest profile run, less those ``decided`` since (``(table_id, column,
    kind)``). A detection on a column the caller reads is counted under its table, named; one on
    a column it does not is counted in the second value, its table never named."""
    named: dict[int, dict] = {}
    hidden = 0
    for r in suggested:
        if (r["table_id"], r["column_name"], r["kind"]) in decided:
            continue
        if not readable(r["table_id"], r["column_name"]):
            hidden += 1
            continue
        entry = named.setdefault(
            r["table_id"], {"tableId": r["table_id"], "tableRef": r["table_ref"], "awaiting": 0}
        )
        entry["awaiting"] += 1
    return sorted(named.values(), key=lambda e: e["tableRef"]), hidden


@router.get("/classification/awaiting")
async def classification_awaiting(
    request: Request, domains: Annotated[list[str] | None, Query()] = None
) -> dict:
    """REQ-2259 (Context Health): the detections of each table's latest measured profile run that
    no one has accepted or rejected, counted per table the caller reads; a detection on a column
    it does not read is counted, never named. A table never profiled has no detections. Amended
    2026-12-04: only the tables of the navbar's selected ``domains``."""
    _require_glossary_read(request)
    require_active_org_id(request)
    from sqlalchemy import text

    from provisa.api.admin.read_rights import reader_for_request
    from provisa.core.schema_org import profiler_classifications as pc
    from provisa.core.schema_org import registered_tables as rt
    from provisa.profiler.declared import measured
    from provisa.profiler.schema import (
        is_result_table_name,
        parse_result_table_name,
        result_sa_table,
    )

    reader = reader_for_request(request)
    selected = selection(domains)
    pool = await _pool()
    suggested: list[dict] = []
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        tables = {
            r.id: r
            for r in (
                await _conn.execute_core(
                    select(
                        rt.c.id, rt.c.source_id, rt.c.schema_name, rt.c.table_name, rt.c.domain_id
                    ).where(rt.c.retired.is_(False), health_tables(rt))
                )
            ).fetchall()
            if in_view(selected, {r.domain_id})
        }
        # The result relations that exist: a table a profiler has not run on has none.
        relations = (
            await _conn.execute_core(
                text(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = current_schema() AND table_type = 'BASE TABLE'"
                )
            )
        ).fetchall()
        held = {parse_result_table_name(r[0]) for r in relations if is_result_table_name(r[0])}
        for table_id, row in tables.items():
            name = row.table_name
            if (name, table_id, "runs") not in held or (
                name,
                table_id,
                "classifications",
            ) not in held:
                continue
            runs = result_sa_table(name, table_id, "runs")
            latest = (
                await _conn.execute_core(
                    select(runs.c.run_id)
                    .where(runs.c.status == "succeeded", measured(runs))
                    .order_by(runs.c.run_time.desc())
                    .limit(1)
                )
            ).fetchone()
            if latest is None:
                continue
            found = result_sa_table(name, table_id, "classifications")
            for r in (
                await _conn.execute_core(
                    select(found.c.physical_column, found.c.kind).where(
                        found.c.run_id == latest[0], found.c.status == "suggested"
                    )
                )
            ).fetchall():
                suggested.append(
                    {
                        "table_id": table_id,
                        "table_ref": _table_ref(row),
                        "column_name": str(r.physical_column),
                        "kind": str(r.kind),
                    }
                )
        decided = {
            (r.table_id, r.physical_column, r.kind)
            for r in (
                await _conn.execute_core(select(pc.c.table_id, pc.c.physical_column, pc.c.kind))
            ).fetchall()
        }
    named, hidden = awaiting_by_table(suggested, decided, reader.column)
    return {"tables": named, "hidden": hidden}


def losses_this_period(
    rows: Iterable[dict], readable: ColumnReadable
) -> tuple[list[dict], int]:  # REQ-2259
    """The confirmed tag losses ``rows`` (each with ``table_id``, ``table_ref``, ``column_name``,
    ``tag_id``, ``term_id``, ``term_name``, ``confirmed_by`` and ``confirmed_at``), those on a
    column the caller reads named, the rest counted in the second value."""
    named: list[dict] = []
    hidden = 0
    for r in rows:
        if not readable(r["table_id"], r["column_name"]):
            hidden += 1
            continue
        named.append(
            {
                "tableId": r["table_id"],
                "tableRef": r["table_ref"],
                "column": r["column_name"],
                "tag": r["tag_id"],
                "termId": r["term_id"],
                "term": r["term_name"],
                "confirmedBy": r["confirmed_by"],
                "confirmedAt": r["confirmed_at"].isoformat(),
            }
        )
    return named, hidden


@router.get("/tags/lost")
async def tags_lost(request: Request, domains: Annotated[list[str] | None, Query()] = None) -> dict:
    """REQ-2259 (Context Health), REQ-2145: the tag losses confirmed this period -- since the
    period the grounding drift is measured from (:func:`provisa.core.term_drift.period_cutoff`)
    -- newest first. A loss on a column the caller reads is named; one on a column it does not is
    counted in ``hidden``, never named. ``count`` is both. Amended 2026-12-04: only the losses on
    tables of the navbar's selected ``domains``; a loss whose table is gone has no domain to be
    selected by, so it is counted only with no narrowing."""
    _require_glossary_read(request)
    require_active_org_id(request)
    from datetime import UTC, datetime

    from provisa.api.admin.read_rights import reader_for_request
    from provisa.core.schema_org import glossary_tag_losses as gtl
    from provisa.core.schema_org import registered_tables as rt
    from provisa.core.term_drift import period_cutoff

    reader = reader_for_request(request)
    cutoff = period_cutoff(datetime.now(UTC))
    pool = await _pool()
    async with pool.acquire() as conn:
        rows = (
            await cast("Connection", conn).execute_core(
                select(
                    gtl.c.table_id,
                    gtl.c.table_ref,
                    gtl.c.column_name,
                    gtl.c.tag_id,
                    gtl.c.term_id,
                    gtl.c.term_name,
                    gtl.c.confirmed_by,
                    gtl.c.confirmed_at,
                    rt.c.domain_id,
                )
                .select_from(gtl.outerjoin(rt, rt.c.id == gtl.c.table_id))
                # REQ-1387 (amended 2026-12-15): none on a system or derived table; a loss whose
                # table is gone has none to tell, and is kept.
                .where(gtl.c.confirmed_at >= cutoff, rt.c.id.is_(None) | health_tables(rt))
                .order_by(gtl.c.confirmed_at.desc(), gtl.c.id.desc())
            )
        ).fetchall()
    selected = selection(domains)
    viewed = [
        dict(r._mapping)
        for r in rows
        if selected is None or (r.domain_id is not None and in_view(selected, {r.domain_id}))
    ]
    named, hidden = losses_this_period(viewed, reader.column)
    return {
        "cutoff": cutoff.isoformat(),
        "count": len(named) + hidden,
        "losses": named,
        "hidden": hidden,
    }


@router.get("/source-losses")
async def source_losses(
    request: Request, domains: Annotated[list[str] | None, Query()] = None
) -> dict:
    """REQ-1387 (amended 2026-11-14, A SOURCE LOSS IS A FINDING): the tables and columns in service
    that are missing at their source, on tables of the navbar's selected ``domains``, each with
    when it was first found; ``column`` is null for a table missing whole. One the caller reads
    is named, the rest counted in ``hidden``; ``count`` is both. It is no longer listed once its
    source has it again, or once a person takes it out of the model."""
    _require_glossary_read(request)
    require_active_org_id(request)
    from provisa.api.admin.read_rights import reader_for_request
    from provisa.core.repositories import source_loss

    reader = reader_for_request(request)
    selected = selection(domains)
    pool = await _pool()
    async with pool.acquire() as conn:
        rows = await source_loss.listed(cast("Connection", conn), health_tables())
    named: list[dict] = []
    hidden = 0
    for r in rows:
        if not in_view(selected, {r.domain_id}):
            continue
        column = None if r.column_name == source_loss.WHOLE_TABLE else r.column_name
        if not reader.column(r.table_id, column):
            hidden += 1
            continue
        named.append(
            {
                "tableId": r.table_id,
                "tableRef": _table_ref(r),
                "column": column,
                "foundAt": r.found_at.isoformat(),
            }
        )
    return {"count": len(named) + hidden, "losses": named, "hidden": hidden}


def uncovered_named(
    rows: "Iterable[Any]", readable: ColumnReadable
) -> tuple[list[dict], int]:  # REQ-1387
    """The uncovered columns of ``rows`` (provisa.core.column_coverage.ColumnCoverage) the caller
    reads, named, and the number it does not, counted."""
    named: list[dict] = []
    hidden = 0
    for r in rows:
        if r.state != "uncovered":
            continue
        if not readable(r.table_id, r.column):
            hidden += 1
            continue
        named.append(
            {
                "tableId": r.table_id,
                "tableRef": r.table_ref,
                "column": r.column,
                "described": r.described,
            }
        )
    return named, hidden


#: The operator's coverage target (provisa.core.settings_catalog).
COVERAGE_TARGET = "context_health.coverage_target"


@router.get("/coverage")
async def column_coverage_in_context(
    request: Request, domains: Annotated[list[str] | None, Query()] = None
) -> dict:
    """REQ-1387 (amended 2026-12-07, COVERAGE STATES): the four coverage counts of the
    non-technical columns of tables of the navbar's selected ``domains`` -- covered, provisional,
    not modeled, and uncovered described and undescribed -- the coverage percentage (covered and
    provisional over the columns that are not not-modeled; null when there is none), the
    operator's target (null unless set), and the uncovered columns: named where the caller reads
    them, the rest counted in ``hidden``."""
    _require_glossary_read(request)
    require_active_org_id(request)
    from provisa.api.admin.read_rights import reader_for_request
    from provisa.core import settings_registry
    from provisa.core.column_coverage import column_coverage, tally

    reader = reader_for_request(request)
    selected = selection(domains)
    pool = await _pool()
    async with pool.acquire() as conn:
        rows = await column_coverage(cast("Connection", conn))
    viewed = [r for r in rows if in_view(selected, {r.domain_id})]
    counts = tally(viewed)
    named, hidden = uncovered_named(viewed, reader.column)
    return {
        "counts": {
            "covered": counts.covered,
            "provisional": counts.provisional,
            "notModeled": counts.not_modeled,
            "uncoveredDescribed": counts.uncovered_described,
            "uncoveredUndescribed": counts.uncovered_undescribed,
        },
        "percent": counts.percent,
        "target": settings_registry.value(COVERAGE_TARGET),
        "uncovered": named,
        "hidden": hidden,
    }
