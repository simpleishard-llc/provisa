# Copyright (c) 2026 Kenneth Stott
# Canary: e1b47c3d-58a2-4f96-b7d0-2c9e6a1f4b85
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A BI source's proposals, kept for a person to accept (REQ-2495).

:func:`discover` reads a BI source's models (its type's ``bi_models``, provisa/core/
source_type_descriptor.py) and keeps what :func:`provisa.discovery.bi_model.propose` makes of
them, each where proposals of its kind are already reviewed:

- a relationship as a relationship candidate (``relationship_candidates``, scope ``bi:<source>``),
  accepted as any candidate is (provisa/discovery/candidates.py);
- a glossary term as a draft of a scan of the source (``glossary_term_drafts``), accepted as any
  draft is (provisa/term_finding/review.py);
- a backing table or a metric as a ``bi_proposals`` row. A metric is accepted here
  (:func:`accept`): it is saved under its proposed name with its SQL expression, the measure as
  the tool writes it kept as its definition for AI consumers. A backing table is accepted once it
  is registered on its source (Register Table); accepting one that is not yet is refused by name.

A proposal that is unresolved (provisa/discovery/bi_model.py) is kept with its reason and cannot be
accepted. Reading the source again updates its suggested proposals; a decided ``bi_proposals`` row
keeps its decision, and a rejected relationship stays rejected until Clear Rejections.
"""

# Requirements: REQ-2495, REQ-2451, REQ-2452
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import select, update

from provisa.compiler.naming import apply_gql_name
from provisa.core.schema_org import bi_proposals as proposals_t
from provisa.core.schema_org import registered_tables, sources, table_columns
from provisa.discovery.analyzer import RelationshipCandidate
from provisa.discovery.bi_model import (
    BIModel,
    MetricProposal,
    Proposals,
    RegisteredSource,
    RegisteredTable,
    as_dict,
    propose,
)

if TYPE_CHECKING:
    from provisa.core.database import Connection

#: The scope a BI source's relationship candidates are kept under.
SCOPE_PREFIX = "bi:"
SUGGESTED = "suggested"
ACCEPTED = "accepted"
REJECTED = "rejected"
#: The category a description's term is proposed under (provisa/term_finding/scan.py CATEGORIES).
TERM_CATEGORY = "business concept"


class ProposalRefused(ValueError):
    """A proposal that cannot be decided as asked, by why."""


@dataclass(frozen=True)
class Kept:
    """What one reading of a source kept: the relationship candidates' ids, the glossary scan
    holding its terms (None: no description proposed one), and the ``bi_proposals`` ids."""

    relationships: tuple[int, ...]
    term_scan: int | None
    proposals: tuple[int, ...]
    unresolved: tuple[dict[str, Any], ...]


def metric_name(proposal: MetricProposal) -> str:
    """The name a measure's metric is proposed under, by the naming authority."""
    return apply_gql_name(proposal.name, "snake")


async def registered(conn: Connection) -> tuple[list[RegisteredSource], list[RegisteredTable]]:
    """The registered sources and tables a model is proposed against."""
    held = (
        await conn.execute_core(select(sources.c.id, sources.c.host, sources.c.database))
    ).fetchall()
    rows = (
        await conn.execute_core(
            select(
                registered_tables.c.id,
                registered_tables.c.source_id,
                registered_tables.c.schema_name,
                registered_tables.c.table_name,
                registered_tables.c.alias,
            )
        )
    ).fetchall()
    columns: dict[int, set[str]] = {}
    for c in (
        await conn.execute_core(select(table_columns.c.table_id, table_columns.c.column_name))
    ).fetchall():
        columns.setdefault(int(c.table_id), set()).add(c.column_name)
    return (
        [RegisteredSource(s.id, s.host, s.database) for s in held],
        [
            RegisteredTable(
                int(r.id),
                r.source_id,
                r.schema_name,
                r.table_name,
                r.table_name if r.alias is None else r.alias,
                frozenset(columns.get(int(r.id), set())),
            )
            for r in rows
        ],
    )


async def _keep_proposal(
    conn: Connection, source_id: str, model: str, kind: str, name: str, payload: dict, why: Any
) -> int:
    held = (
        await conn.execute_core(
            select(proposals_t.c.id, proposals_t.c.status).where(
                proposals_t.c.source_id == source_id,
                proposals_t.c.model == model,
                proposals_t.c.kind == kind,
                proposals_t.c.name == name,
            )
        )
    ).fetchone()
    if held is None:
        row_id = await conn.upsert_returning(
            proposals_t,
            {
                "source_id": source_id,
                "model": model,
                "kind": kind,
                "name": name,
                "payload": payload,
                "unresolved": why,
            },
            index_elements=["source_id", "model", "kind", "name"],
            returning="id",
            update_columns=["payload", "unresolved"],
        )
        assert row_id is not None
        return int(row_id)
    if held.status == SUGGESTED:
        await conn.execute_core(
            update(proposals_t)
            .where(proposals_t.c.id == held.id)
            .values(payload=payload, unresolved=why)
        )
    return int(held.id)


async def _keep_terms(
    conn: Connection, source_id: str, model: BIModel, found: Proposals, by: str | None
) -> int | None:
    from provisa.discovery.runs import this_launch
    from provisa.term_finding import queue
    from provisa.term_finding.scan import EXPLICIT, Candidate

    if not found.terms:
        return None
    scan_id = await queue.start_scan(
        conn,
        document_id=None,
        document_title=f"{model.name} ({source_id})",
        document_source=f"{SCOPE_PREFIX}{source_id}",
        domains=[],
        started_by=by,
        model=None,
        launch=this_launch(),
    )
    candidates = [
        Candidate(
            name=t.name,
            category=TERM_CATEGORY,
            sense=f"the {t.of} {t.of_name} of the {t.model} model",
            definition=t.definition,
            definition_kind=EXPLICIT,
            passages=[
                {
                    "ordinal": i,
                    "section": t.of_name,
                    "page": None,
                    "quote": t.definition,
                    "explicit": True,
                    "role": "definition",
                }
            ],
            variants=[],
            conflicts=[],
        )
        for i, t in enumerate(found.terms)
    ]
    summary = {"source": source_id, "model": model.name, "terms": len(candidates)}
    await queue.finish_scan(conn, scan_id, candidates, summary)
    return scan_id


async def keep(conn: Connection, model: BIModel, found: Proposals, by: str | None) -> Kept:
    """Keep what ``model`` proposed (``found``)."""
    from provisa.discovery.candidates import store_candidates

    source_id = model.source_id
    rel_ids = await store_candidates(
        conn,
        [
            RelationshipCandidate(
                source_table_id=r.source_table_id,
                source_column=r.source_column,
                target_table_id=r.target_table_id,
                target_column=r.target_column,
                cardinality=r.cardinality,
                confidence=1.0,
                reasoning=r.reasoning,
            )
            for r in found.relationships
        ],
        f"{SCOPE_PREFIX}{source_id}",
        keep_rejected=True,
    )
    ids: list[int] = []
    for t in found.tables:
        ids.append(
            await _keep_proposal(
                conn, source_id, model.name, "table", t.name, as_dict(t), t.unresolved
            )
        )
    for m in found.metrics:
        ids.append(
            await _keep_proposal(
                conn, source_id, model.name, "metric", metric_name(m), as_dict(m), m.unresolved
            )
        )
    scan_id = await _keep_terms(conn, source_id, model, found, by)
    return Kept(tuple(rel_ids), scan_id, tuple(ids), tuple(as_dict(u) for u in found.unresolved))


async def keep_models(conn: Connection, models: tuple[BIModel, ...], by: str | None) -> list[Kept]:
    """Propose and keep each of ``models`` against what is registered now."""
    held_sources, held_tables = await registered(conn)
    return [await keep(conn, m, propose(m, held_sources, held_tables), by) for m in models]


async def discover(state: Any, conn: Connection, source_id: str, by: str | None) -> list[Kept]:
    """Read the BI source ``source_id``'s models and keep what they propose; refused by name
    when its type reads no BI model."""
    from provisa.core.source_type_descriptor import descriptor, resolve

    row = (
        await conn.execute_core(select(sources.c.type).where(sources.c.id == source_id))
    ).fetchone()
    if row is None:
        raise ProposalRefused(f"no source {source_id}")
    reader = descriptor(row.type).bi_models
    if reader is None:
        raise ProposalRefused(f"a {row.type} source reads no BI model")
    models = await resolve(reader)(state, source_id)
    return await keep_models(conn, models, by)


async def listed(conn: Connection, source_id: str | None = None) -> list[dict[str, Any]]:
    """The ``bi_proposals`` rows, of ``source_id`` or of every source."""
    query = select(proposals_t).order_by(proposals_t.c.id)
    if source_id is not None:
        query = query.where(proposals_t.c.source_id == source_id)
    out = []
    for r in (await conn.execute_core(query)).fetchall():
        row = dict(r._mapping)
        if isinstance(row["payload"], str):
            row["payload"] = json.loads(row["payload"])
        out.append(row)
    return out


async def _held(conn: Connection, proposal_id: int) -> dict[str, Any]:
    found = [r for r in await listed(conn) if r["id"] == proposal_id]
    if not found:
        raise ProposalRefused(f"no proposal {proposal_id}")
    row = found[0]
    if row["status"] != SUGGESTED:
        raise ProposalRefused(f"proposal {proposal_id} was already {row['status']}")
    return row


async def _decide(conn: Connection, proposal_id: int, status: str, by: str | None) -> None:
    await conn.execute_core(
        update(proposals_t)
        .where(proposals_t.c.id == proposal_id)
        .values(status=status, decided_by=by, decided_at=datetime.now(UTC))
    )


def _same(a: str, b: str) -> bool:
    return a.lower() == b.lower()


async def _table_registered(conn: Connection, payload: dict[str, Any]) -> bool:
    """Whether the backing table a table proposal names is registered on its source now."""
    _sources, held_tables = await registered(conn)
    backing = payload["backing"]
    return any(
        t.source_id == payload["source_id"]
        and _same(t.table_name, backing["table"])
        and (backing["schema"] is None or _same(t.schema_name, backing["schema"]))
        for t in held_tables
    )


async def accept(conn: Connection, proposal_id: int, by: str | None) -> dict[str, Any]:
    """Accept a proposal: a metric is saved; a backing table must be registered by now."""
    from provisa.core.models import Metric
    from provisa.core.repositories import metric as metric_repo

    row = await _held(conn, proposal_id)
    if row["unresolved"] is not None:
        raise ProposalRefused(f"proposal {proposal_id} cannot be accepted: {row['unresolved']}")
    payload = row["payload"]
    async with conn.transaction():
        if row["kind"] == "metric":
            await metric_repo.upsert(
                conn,
                Metric(
                    name=row["name"],
                    expression=payload["expression"],
                    description=payload["description"],
                    ai_context=(
                        f"Defined in the {payload['model']} model as the {payload['language']} "
                        f"measure {payload['name']}: {payload['definition']}"
                    ),
                ),
            )
        elif not await _table_registered(conn, payload):
            raise ProposalRefused(
                f"proposal {proposal_id}: register {payload['backing']['table']} on "
                f"{payload['source_id']} first"
            )
        await _decide(conn, proposal_id, ACCEPTED, by)
    return {"id": proposal_id, "status": ACCEPTED, "kind": row["kind"], "name": row["name"]}


async def reject(conn: Connection, proposal_id: int, by: str | None) -> None:
    await _held(conn, proposal_id)
    await _decide(conn, proposal_id, REJECTED, by)
