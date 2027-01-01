# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 8b2d7e40-1f63-4c9a-a5e8-62c3f09d1b47
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2371 (amended 2026-12-03): the suspicious relationships, for Context Health.

``GET /admin/relationships/suspicious`` lists each Cypher name whose relationships disagree on
kind and each identity relationship between tables grounding two different terms (REQ-2281 rule 9),
and runs each table relationship's data checks
(:mod:`provisa.core.relationship_checks`) and each identity relationship's names check
(:mod:`provisa.entities.identity_names`) through the governed pipeline as the caller's role, so a check reads only what the caller reads.
A check over a table or column the caller does not read, or reads masked, or whose source or replica cannot answer now, is not run, and counted. A check over
a table that requires a parameter is not asked: no read of it is whole (REQ-1986). It also gives the
latest scheduled run's counts (``provisa.scheduler.relationship_checks``), narrowed by the stored
relationships of each finding. Gated on
``table_registration``, the right a relationship's kind is changed with.

``GET /admin/relationships/consistency`` (REQ-2281 rules 7 and 8): the uncovered table
relationships per pair of terms, at the most specific pair and rolled up to broader concepts; the
confirmed term edges no table relationship states; the term edges between entities with no entity
edges; the relationships waiting on term approval, each with its draft class terms, and the
proposed term edges; and the keyed entities, counted as keyed
(:mod:`provisa.core.relationship_consistency`). A relationship is listed when the caller reads
both its tables and counted otherwise; a draft term is named when the caller reads it. Same right.

``GET /admin/relationships/{relationship_id}/repeats`` (REQ-1652, amended 2026-11-06): how many
values each side one relationship declares as its one side holds more than once, for its own page,
as the caller reads them; counts, never a value. Read by whoever reads the relationship.

REQ-1387 (amended 2026-12-15): none counts, lists or links a relationship joining a table of a
system domain or a derived or internal table (:mod:`provisa.core.health_scope`), for any caller.

REQ-2259 (amended 2026-12-04): the first two take the navbar's selected ``domains``
(:mod:`provisa.api.admin.view_domains`) and count only what is in them: a relationship is in a
domain of its source or its target table, a term edge in a domain of either term, an entity in its
class term's domains -- a pair spanning two domains counts when either is selected.
"""

# Requirements: REQ-2371, REQ-2281, REQ-1652

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Annotated, Any, cast

from fastapi import APIRouter, Query, Request

from provisa.api.admin._guards import require_active_org_id
from provisa.api.admin._platform_guard import _require_right
from provisa.api.admin.capabilities import require_domain_request
from provisa.api.admin.view_domains import in_view, selection
from provisa.api.errors import ApiError
from provisa.core.health_scope import health_relationship, health_scope, health_table_ids
from provisa.security.rights import Capability

if TYPE_CHECKING:
    from provisa.core.database import Connection
    from provisa.core.relationship_checks import Check, End, Suspicious
    from provisa.core.relationship_consistency import Model

log = logging.getLogger(__name__)

router = APIRouter(prefix="/admin/relationships", tags=["admin", "relationships"])


def _published(
    state: Any, role: str, check: "Check"
) -> tuple[dict[int, str], dict["End", str]] | None:
    """Each table ``check`` reads by its quoted published name and each end's published column,
    as ``role`` reads them; None when ``role`` does not read one of them, or reads it masked: a
    mask says nothing of which values repeat, and governance refuses to filter on the column
    (REQ-040)."""
    from provisa.discovery.gather import _published_as
    from provisa.security.masking import columns_masked_for

    masked = columns_masked_for(state.masking_rules, role)
    relations: dict[int, str] = {}
    columns: dict[End, str] = {}
    for end in check.ends:
        published = _published_as(state, role, end.table_id)
        if (
            published is None
            or end.column not in published[1]
            or (end.table_id, end.column) in masked
        ):
            return None
        relations[end.table_id], exposed = published
        columns[end] = exposed[end.column]
    return relations, columns


async def _askable(state: Any, conn: "Connection", planned: list["Check"]) -> list["Check"]:
    """Those of ``planned`` whose every table is read whole: none over a table that requires a
    parameter and keeps no rows of its own (REQ-1986), which refuses a read without one."""
    from provisa.discovery.gather import tables_never_read

    never = await tables_never_read(
        state, conn, sorted({e.table_id for c in planned for e in c.ends})
    )
    return [c for c in planned if not any(e.table_id in never for e in c.ends)]


async def _rows(sql: str, role: str) -> list[tuple]:
    from provisa.pgwire._pipeline import _govern_and_route
    from provisa.profiler import run as profiler

    return (await profiler._execute(await _govern_and_route(sql, role)))[1]


async def run_checks(
    state: Any, role: str, viewed: frozenset[str] | None = None
) -> tuple[list["Suspicious"], int]:
    """Every check, as ``role`` reads: the names disagreeing on kind, the identity relationships
    across terms, and what each table relationship's data checks find through the governed
    pipeline; with the number of data checks not run for want of a read right, or for a source or
    replica that cannot answer now. Context Health's read and the scheduled run both run this.
    ``viewed`` (None: every relationship) limits them to the checks of those relationships and the
    names serving any of them."""
    from provisa.core import relationship_checks as checks
    from provisa.core import relationship_consistency as rc
    from provisa.core.read_refusal import ReadRefused
    from provisa.entities import identity_names

    assert state.model_db is not None
    async with state.model_db.acquire() as conn:
        _conn = cast("Connection", conn)
        found = checks.name_kind_disagreements(await checks.served_names(_conn))
        model = await health_model(_conn)
        across = rc.identities_across_terms(model)
        names = await rc.term_names(_conn) if across else {}
        planned: list[Check] = [
            c for rel in await checks.checked_relationships(_conn) for c in checks.plan(rel)
        ]
        kept = {str(r["id"]) for r in model.rels}
        planned += [c for c in await identity_names.planned(_conn) if c.relationship in kept]
        planned = await _askable(state, _conn, planned)
    found += [
        checks.Suspicious(
            checks.IDENTITY_ACROSS_TERMS,
            (rel_id,),
            count=1,
            sample=((names[source], names[target]),),
        )
        for rel_id, (source, target) in across
    ]
    if viewed is not None:
        found = [f for f in found if any(r in viewed for r in f.relationships)]
        planned = [c for c in planned if c.relationship in viewed]
    unread = 0
    # Relationships onto one key ask the same statement of it: it is read once.
    read: dict[str, list[tuple]] = {}

    async def once(sql: str) -> list[tuple]:
        if sql not in read:
            read[sql] = await _rows(sql, role)
        return read[sql]

    for check in planned:
        published = _published(state, role, check)
        if published is None:
            unread += 1
            continue
        try:
            if isinstance(check, identity_names.NameCheck):
                rows = await _rows(identity_names.statement(check, *published), role)
                finding = identity_names.findings(check, rows)
            else:
                finding = checks.findings(check, await once(checks.statement(check, *published)))
        except ReadRefused as refused:
            # Every relationship is checked (REQ-1652), so one source that cannot answer now would
            # leave the others' findings unsaid: its checks are counted as not run, and logged.
            log.warning("%s of %s not run: %s", check.check, check.relationship, refused)
            unread += 1
            continue
        if finding is not None:
            found.append(finding)
    return found, unread


async def health_model(conn: "Connection") -> "Model":
    """The relationship model (:func:`provisa.core.relationship_consistency.load_model`) as
    Context Health reads it: no relationship joining a table of a system domain or a derived or
    internal table (REQ-1387, amended 2026-12-15)."""
    from dataclasses import replace

    from provisa.core import relationship_consistency as rc

    tables = await health_table_ids(conn)
    model = await rc.load_model(conn)
    return replace(model, rels=[r for r in model.rels if health_relationship(r, tables)])


async def table_domains(conn: "Connection") -> dict[int, str]:
    """Each registered table's domain."""
    from sqlalchemy import select

    from provisa.core.schema_org import registered_tables

    rows = await conn.execute_core(select(registered_tables.c.id, registered_tables.c.domain_id))
    return {r.id: r.domain_id for r in rows.fetchall()}


def relationship_in_view(
    selected: frozenset[str] | None, rel: Any, domains: dict[int, str]
) -> bool:
    """Whether relationship ``rel`` (``source_table_id``, ``target_table_id``) is in a selected
    domain: its source table's or its target table's."""
    ends = {domains[t] for t in (rel["source_table_id"], rel["target_table_id"]) if t in domains}
    return in_view(selected, ends)


async def _viewed_relationships(
    conn: "Connection", selected: frozenset[str] | None
) -> frozenset[str] | None:
    """The ids of the relationships in ``selected`` (None: no narrowing)."""
    if selected is None:
        return None
    model = await health_model(conn)
    domains = await table_domains(conn)
    return frozenset(str(r["id"]) for r in model.rels if relationship_in_view(selected, r, domains))


@router.get("/suspicious")
async def suspicious(
    request: Request, domains: Annotated[list[str] | None, Query()] = None
) -> dict:
    """The suspicious relationships (:func:`run_checks`), with the number of checks not run for want of a read right; and
    the latest scheduled run's counts (``scheduled``, None before the first). Only those of the
    navbar's selected ``domains``: the scheduled counts are of the findings concerning a
    relationship in them."""
    from provisa.api.app import state
    from provisa.core import relationship_checks as checks

    _require_right(request, Capability.TABLE_REGISTRATION.value)
    require_active_org_id(request)
    assert state.model_db is not None
    async with state.model_db.acquire() as conn:
        viewed = await _viewed_relationships(cast("Connection", conn), selection(domains))
    found, unread = await run_checks(state, request.state.role, viewed)
    async with state.model_db.acquire() as conn:
        latest = await checks.latest_run(cast("Connection", conn))
    scheduled = None
    if latest is not None:
        scheduled = {
            "ran_at": latest["ran_at"].isoformat(),
            "counts": (
                latest["counts"]
                if viewed is None
                else checks.narrowed_counts(latest["findings"], viewed)
            ),
            "unread": latest["unread"],
        }
    return {"suspicious": [f.as_dict() for f in found], "unread": unread, "scheduled": scheduled}


@router.get("/{relationship_id}/repeats")
async def repeats(request: Request, relationship_id: str) -> dict:
    """REQ-1652 (amended 2026-11-06): each side ``relationship_id`` declares as its one side that
    holds values more than once (``source`` or ``target``), with how many; and the number of sides not checked, for the caller does not read one or reads it masked."""
    from sqlalchemy import select

    from provisa.api.app import state
    from provisa.core import relationship_checks as checks
    from provisa.core.schema_org import registered_tables, relationships

    require_active_org_id(request)
    assert state.model_db is not None
    async with state.model_db.acquire() as conn:
        _conn = cast("Connection", conn)
        row = (
            await _conn.execute_core(
                select(registered_tables.c.domain_id)
                .join(relationships, relationships.c.source_table_id == registered_tables.c.id)
                .where(relationships.c.id == relationship_id)
            )
        ).fetchone()
        if row is None:
            raise ApiError(
                404,
                "entity.edge_relationship_not_found",
                f"No relationship {relationship_id!r}",
                relationship=relationship_id,
            )
        require_domain_request(request, row.domain_id)
        held = await checks.checked_relationships(_conn, relationship_id)
        sources = {(r["source_table_id"], r["source_column"]) for r in held}
        asked = await _askable(state, _conn, [c for r in held for c in checks.repeat_checks(r)])
    role = request.state.role
    found: list[dict] = []
    unread = 0
    for check in asked:
        published = _published(state, role, check)
        if published is None:
            unread += 1
            continue
        ((count,),) = await _rows(checks.repeats_statement(check, *published), role)
        if count:
            (end,) = check.ends
            at_source = (end.table_id, end.column) in sources
            found.append({"end": "source" if at_source else "target", "count": count})
    return {"repeats": found, "unread": unread}


def _term_edge(edge: tuple[int, int, str], names: dict[int, str]) -> dict:
    a, b, rel_type = edge
    return {
        "from_term_id": a,
        "from_name": names.get(a),
        "to_term_id": b,
        "to_name": names.get(b),
        "rel_type": rel_type,
    }


def readable_ids(request: Request, model: "Model") -> set[str]:
    """The relationships whose two tables the caller reads."""
    from provisa.api.admin.read_rights import reader_for_request

    reader = reader_for_request(request)
    return {
        str(r["id"])
        for r in model.rels
        if reader.column(r["source_table_id"], None) and reader.column(r["target_table_id"], None)
    }


async def _entity_inputs(conn: "Connection") -> tuple[dict[int, str], set[tuple[int, int, str]]]:
    """Each entity's term and kind, and the term edges a table relationship stating entity
    edges is behind (:mod:`provisa.entities.edge_derivation`)."""
    from sqlalchemy import select

    from provisa.core.schema_org import entities
    from provisa.entities import edge_derivation

    kinds = {
        r.term_id: r.kind
        for r in (
            await conn.execute_core(
                select(entities.c.term_id, entities.c.kind).where(entities.c.retired.is_(False))
            )
        ).fetchall()
    }
    stated = {
        (e.from_term_id, e.to_term_id, e.rel_type)
        for d in await edge_derivation.derived_relationships(conn)
        for e in d.term_edges
    }
    return kinds, stated


@router.get("/consistency")
async def consistency(
    request: Request, domains: Annotated[list[str] | None, Query()] = None
) -> dict:
    """REQ-2281 rules 7 and 8: the consistency counts (see the module docstring), of the navbar's
    selected ``domains``."""
    from provisa.api.admin.read_rights import reader_for_request
    from provisa.api.app import state
    from provisa.core import relationship_consistency as rc
    from provisa.core.repositories.glossary import term_domains

    _require_right(request, Capability.TABLE_REGISTRATION.value)
    require_active_org_id(request)
    assert state.model_db is not None
    async with state.model_db.acquire() as conn:
        _conn = cast("Connection", conn)
        model = await health_model(_conn)
        kinds, stated = await _entity_inputs(_conn)
        names = await rc.term_names(_conn)
        tables = await table_domains(_conn)
        scopes = await term_domains(_conn)
    selected = selection(domains)

    def term_held(term: int) -> bool:
        return health_scope(scopes.get(term, set()))

    def term_viewed(term: int) -> bool:
        return term_held(term) and in_view(selected, scopes.get(term, set()))

    def edges_viewed(edges: Any) -> list:
        # REQ-1387 (amended 2026-12-15): an edge to a term of the system domains only is left out.
        return [
            e
            for e in edges
            if term_held(e[0]) and term_held(e[1]) and (term_viewed(e[0]) or term_viewed(e[1]))
        ]

    viewed = {str(r["id"]) for r in model.rels if relationship_in_view(selected, r, tables)}
    readable = readable_ids(request, model)
    reader = reader_for_request(request)
    specific = {
        p: kept
        for p, ids in rc.uncovered(model).items()
        if (kept := [i for i in ids if i in viewed])
    }
    rolled = rc.rolled_up(specific, model.closure(up=True))
    waiting = {i: d for i, d in rc.waiting_on_approval(model).items() if i in viewed}
    return {
        "uncovered": {
            "count": sum(len(ids) for ids in specific.values()),
            "pairs": [
                {
                    "terms": list(p),
                    "names": [names.get(t) for t in p],
                    "specific": p in specific,
                    "count": len(ids),
                    "relationships": [i for i in ids if i in readable],
                }
                for p, ids in rolled.items()
            ],
        },
        "unstated": [_term_edge(e, names) for e in edges_viewed(rc.unstated_edges(model))],
        "no_entity_edges": [
            _term_edge(e, names)
            for e in edges_viewed(rc.edges_without_entity_edges(model.edges, kinds, stated))
        ],
        "waiting": {
            "count": len(waiting),
            # Each with its draft class terms; one the caller does not read is not named.
            "relationships": [
                {
                    "id": i,
                    "terms": [
                        {"id": t, "name": names[t]}
                        for t in drafts
                        if reader.term(scopes.get(t, set()))
                    ],
                }
                for i, drafts in waiting.items()
                if i in readable
            ],
        },
        "proposed": [_term_edge(e, names) for e in edges_viewed(rc.proposed_edges(model))],
        "keyed": sorted(
            names[t] for t, kind in kinds.items() if kind == "keyed" and term_viewed(t)
        ),
    }
