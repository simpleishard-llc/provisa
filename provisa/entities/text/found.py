# Copyright (c) 2026 Kenneth Stott
# Canary: 45f215f9-be03-4307-8f5e-b087f888b4fc
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282: what text scanning leaves in the model store.

FOUND NAMES (``text_entity_names``). REQ-2282 (amended 2026-12-02): each name the model found for a
built-in text entity (:mod:`.builtin`), normalized by its type's name rules, with its count and a
few examples. ``add`` approves it at once (the text entity's hub then resolves it as a name
observation, ``build.found_observations``); ``review`` offers it to the review list, where a
steward approves or rejects it. Either way it is marked found by the model.

FOUND EDGES (``entity_text_edges``). The ontology's found edges, aggregated from the row-level
mentions: from a scanned text column (a mention in a share of its rows: the share is the score,
the rows the count) or from one section of a library sections table (its mentions: the best score,
their count) to an entity's hub row, a term, a table or a column. A found edge enters no review
queue; a steward promotes one to curated or excludes it, and an excluded edge is kept so no scan
finds it again. Each drills down to its rows in the link table.

FOUND NAMES' TEXTS (``text_entity_sources``). REQ-2281 (amended 2026-12-14, WHO SEES AN ENTITY'S
VALUES): a found name records no text it was found in, so every text column a scan found a name of
a built-in text entity in, and every one scanned at a build of it, is recorded and kept once the
column is no longer scanned; its found names are judged by every one of them. A name says whether
its text was recorded (``text_recorded``): one found before texts were came from a text not known,
so it is shown to nobody, and nor is any other row the entity's hub holds of found names, which do
not say which name is which. A scan finding it again records it anew from that text.
"""

# Requirements: REQ-2282

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from sqlalchemy import and_, delete, select, update

from provisa.core.schema_org import entity_text_edges, text_entity_names, text_entity_sources
from provisa.entities.text.matcher import Mention
from provisa.entities.text.mentions import TextRow
from provisa.entities.text.ner import ADD, Proposal
from provisa.entities.text.patterns import COLUMN, TABLE
from provisa.entities.text.scope import ScanTarget

if TYPE_CHECKING:
    from provisa.core.database import Connection

FOUND = "found"
CURATED = "curated"
EXCLUDED = "excluded"
MODEL_FINDER = "model"
_EXAMPLES = 3


class EdgeRefused(ValueError):
    def __init__(self, message: str, code: str, **params: str | int | None) -> None:
        super().__init__(message)
        self.code = code
        self.params = params


def _now() -> datetime:
    return datetime.now(timezone.utc)


# -- found names ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Recorded:
    """What recording a scan's proposals changed: the text entities that gained an approved name
    (their hubs are refreshed), the (entity, normalized name) pairs a steward rejected (never
    linked), and whether a name held with no text known now has one (``told``: the rules of its
    entity's hub and values tables, which withheld every found name, are read again)."""

    added: frozenset[str]
    rejected: frozenset[tuple[str, str]]
    told: bool = False


async def record_proposals(
    conn: "Connection",
    proposals: Iterable[Proposal],
    normalized: dict[tuple[str, str], str | None],
    target: ScanTarget | None = None,
) -> Recorded:
    """Record each proposal under its normalized name: a new name is added (approved when its
    type is handled ``add``), a known one counts one more mention, keeps its best confidence and
    gains the text as an example while it has fewer than three. A name that normalizes to nothing
    is not recorded.

    REQ-2281 (amended 2026-12-14, WHO SEES AN ENTITY'S VALUES): ``target``, the text column the
    proposals were found in, is recorded first as a source of each entity's found names, so they
    are judged by it once it is scanned no more, built or not. With no target told, it is any
    text scanned now, so every one is recorded."""
    from provisa.entities.text.scope import load_targets

    proposals = list(proposals)
    named = {p.entity for p in proposals if normalized[(p.entity, p.surface)] is not None}
    told = False
    if named:
        # REQ-2281 (amended 2026-12-14): a name whose text is not told may come from any text
        # scanned now, so all are recorded, which only withholds more. The scanner always tells it
        # (``_entity_text.EngineTextSource.settle``).
        read = await load_targets(conn) if target is None else [target]
        # With no text scanned now either, the names' text is not known.
        told = bool(read)
        for entity in sorted(named):
            await record_found_sources(conn, entity, [(t.table_id, t.column_name) for t in read])
    added: set[str] = set()
    rejected: set[tuple[str, str]] = set()
    retold = False
    for p in proposals:
        norm = normalized[(p.entity, p.surface)]
        if norm is None:
            continue
        held = (
            await conn.execute_core(
                select(text_entity_names).where(
                    (text_entity_names.c.entity == p.entity)
                    & (text_entity_names.c.norm_value == norm)
                )
            )
        ).fetchone()
        if held is None:
            approved = p.handling == ADD
            await conn.execute_core(
                text_entity_names.insert().values(
                    entity=p.entity,
                    norm_value=norm,
                    display_value=p.surface,
                    confidence=p.confidence,
                    mentions=1,
                    examples=[p.surface],
                    approved=approved,
                    found_by=MODEL_FINDER,
                    decided_by=MODEL_FINDER if approved else None,
                    decided_at=_now() if approved else None,
                    first_found=_now(),
                    text_recorded=told,
                )
            )
            if approved:
                added.add(p.entity)
            continue
        if held.rejected:
            rejected.add((p.entity, norm))
        at = (text_entity_names.c.entity == p.entity) & (text_entity_names.c.norm_value == norm)
        if told and not held.text_recorded:
            # What it held came from a text not known: it is this text's from now on, and the
            # hub shows it as this text writes it.
            await conn.execute_core(
                update(text_entity_names)
                .where(at)
                .values(
                    display_value=p.surface,
                    confidence=p.confidence,
                    mentions=1,
                    examples=[p.surface],
                    text_recorded=True,
                )
            )
            retold = True
            if held.approved:
                added.add(p.entity)
            continue
        examples = list(held.examples or [])
        if p.surface not in examples and len(examples) < _EXAMPLES:
            examples.append(p.surface)
        await conn.execute_core(
            update(text_entity_names)
            .where(at)
            .values(
                mentions=held.mentions + 1,
                confidence=max(held.confidence, p.confidence),
                examples=examples,
            )
        )
    return Recorded(frozenset(added), frozenset(rejected), retold)


async def found_values(conn: "Connection", entity: str | None = None) -> list[dict]:
    stmt = select(text_entity_names).order_by(
        text_entity_names.c.entity, text_entity_names.c.norm_value
    )
    if entity is not None:
        stmt = stmt.where(text_entity_names.c.entity == entity)
    return [dict(r._mapping) for r in (await conn.execute_core(stmt)).fetchall()]


async def found_sources(conn: "Connection") -> dict[str, set[tuple[int, str]]]:
    """Each built-in text entity's recorded texts (``text_entity_sources``): (table id, column)."""
    out: dict[str, set[tuple[int, str]]] = {}
    for r in (await conn.execute_core(select(text_entity_sources))).fetchall():
        out.setdefault(r.entity, set()).add((int(r.table_id), r.column_name))
    return out


async def record_found_sources(
    conn: "Connection", entity: str, texts: Iterable[tuple[int, str]]
) -> None:
    """Add ``texts``, text columns a scan found its names in or a build read, to those built-in
    text entity ``entity``'s found names were read from; a column recorded is never removed."""
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    held = (await found_sources(conn)).get(entity, set())
    for table_id, column in sorted(set(texts) - held):
        await conn.execute_core(
            pg_insert(text_entity_sources)
            .values(entity=entity, table_id=table_id, column_name=column)
            .on_conflict_do_nothing()
        )


async def found_texts(conn: "Connection") -> list[tuple[int, str]]:
    """Every text column a found name of any built-in text entity may have come from: each
    scanned now and each recorded by a scan or a build (:func:`found_sources`)."""
    from provisa.entities.text.scope import load_targets

    out = {(t.table_id, t.column_name) for t in await load_targets(conn)}
    for texts in (await found_sources(conn)).values():
        out |= texts
    return sorted(out)


async def builtin_held_rows(conn: "Connection") -> list[dict]:
    """Every built-in text entity as ``governance.held_inputs`` reads it: ``builtin.served_rows``
    with the texts recorded as its found names' sources (``value_sources``), and, while its hub
    holds a name whose text was not, that name's own source, of no column known: no reader is shown
    that name, nor reads every source whole."""
    from provisa.entities.build import FOUND_SOURCE, FOUND_UNTOLD
    from provisa.entities.text.builtin import served_rows

    recorded = await found_sources(conn)
    untold = {
        r.entity
        for r in (
            await conn.execute_core(
                select(text_entity_names.c.entity)
                .where(
                    text_entity_names.c.text_recorded.is_(False)
                    & text_entity_names.c.approved.is_(True)
                )
                .distinct()
            )
        ).fetchall()
    }
    unknown = {"ref": FOUND_UNTOLD, "table_id": None, "column_name": None}
    return [
        {
            **row,
            "value_sources": [
                {"ref": FOUND_SOURCE, "table_id": table_id, "column_name": column}
                for table_id, column in sorted(recorded.get(row["name"], ()))
            ]
            + ([unknown] if row["name"] in untold else []),
        }
        for row in served_rows()
    ]


async def approved_values(conn: "Connection", entity: str) -> list[tuple[str, str]]:
    """The approved names of text entity ``entity`` as its hub reads them: (normalized,
    display)."""
    rows = (
        await conn.execute_core(
            select(text_entity_names.c.norm_value, text_entity_names.c.display_value)
            .where((text_entity_names.c.entity == entity) & text_entity_names.c.approved.is_(True))
            .order_by(text_entity_names.c.norm_value)
        )
    ).fetchall()
    return [(r.norm_value, r.display_value) for r in rows]


async def untold_values(conn: "Connection", entity: str) -> tuple[str, ...]:
    """The normalized names of text entity ``entity`` whose text was not recorded, whatever was
    decided of them."""
    rows = (
        await conn.execute_core(
            select(text_entity_names.c.norm_value)
            .where(
                (text_entity_names.c.entity == entity)
                & text_entity_names.c.text_recorded.is_(False)
            )
            .order_by(text_entity_names.c.norm_value)
        )
    ).fetchall()
    return tuple(r.norm_value for r in rows)


async def decide_value(
    conn: "Connection", entity: str, norm_value: str, *, approve: bool, by: str | None
) -> bool:
    """A steward approves or rejects a name offered for review; False when there is none."""
    result = await conn.execute_core(
        update(text_entity_names)
        .where(
            (text_entity_names.c.entity == entity) & (text_entity_names.c.norm_value == norm_value)
        )
        .values(approved=approve, rejected=not approve, decided_by=by, decided_at=_now())
    )
    return (result.rowcount or 0) > 0


# -- found edges ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class FoundEdge:
    """One found edge: from a scanned column (``section_id`` '') or a section, to a target."""

    section_id: str
    target_kind: str
    target_key: str
    entity: str | None
    score: float
    mentions: int


def aggregate(
    target: ScanTarget, found: Iterable[tuple[TextRow, list[Mention]]]
) -> list[FoundEdge]:
    """The found edges of one scan of ``target``: a section's own edges for a sections table, a
    column's (a share of its rows) for any other."""
    listed = list(found)
    out: dict[tuple[str, str, str], FoundEdge] = {}
    if target.sections:
        for row, mentions in listed:
            section = row.section_id or ""
            for m in mentions:
                k = (section, m.key.kind, m.key.key)
                held = out.get(k)
                out[k] = FoundEdge(
                    section,
                    m.key.kind,
                    m.key.key,
                    m.key.entity,
                    max(m.score, held.score if held else 0.0),
                    (held.mentions if held else 0) + 1,
                )
        return [out[k] for k in sorted(out)]
    rows = len(listed)
    counts: dict[tuple[str, str], tuple[int, str | None]] = {}
    for _row, mentions in listed:
        for kk in {(m.key.kind, m.key.key, m.key.entity) for m in mentions}:
            n, _ = counts.get(kk[:2], (0, None))
            counts[kk[:2]] = (n + 1, kk[2])
    return [
        FoundEdge("", kind, key, entity, n / rows, n)
        for (kind, key), (n, entity) in sorted(counts.items())
    ]


async def store_edges(conn: "Connection", target: ScanTarget, edges: list[FoundEdge]) -> None:
    """Replace ``target``'s found edges with ``edges``: a curated edge keeps its origin and takes
    the new score and count, an excluded one is left as it is, and a found edge no longer found is
    removed. An update that changes nothing writes nothing."""
    where = and_(
        entity_text_edges.c.source_table_id == target.table_id,
        entity_text_edges.c.source_column == target.column_name,
    )
    held = {
        (r.section_id, r.target_kind, r.target_key): r
        for r in (await conn.execute_core(select(entity_text_edges).where(where))).fetchall()
    }
    wanted = {(e.section_id, e.target_kind, e.target_key): e for e in edges}
    gone = [r.id for k, r in held.items() if k not in wanted and r.curation_state == FOUND]
    if gone:
        await conn.execute_core(delete(entity_text_edges).where(entity_text_edges.c.id.in_(gone)))
    for k, e in wanted.items():
        row = held.get(k)
        if row is None:
            await conn.execute_core(
                entity_text_edges.insert().values(
                    source_domain=target.domain_id,
                    source_table_id=target.table_id,
                    source_table=target.table_name,
                    source_column=target.column_name,
                    section_id=e.section_id,
                    target_kind=e.target_kind,
                    target_key=e.target_key,
                    entity=e.entity,
                    score=e.score,
                    mentions=e.mentions,
                    curation_state=FOUND,
                    updated_at=_now(),
                )
            )
        elif row.curation_state != EXCLUDED and (row.score, row.mentions) != (e.score, e.mentions):
            await conn.execute_core(
                update(entity_text_edges)
                .where(entity_text_edges.c.id == row.id)
                .values(score=e.score, mentions=e.mentions, updated_at=_now())
            )


async def list_edges(conn: "Connection", *, include_excluded: bool = False) -> list[dict]:
    stmt = select(entity_text_edges).order_by(entity_text_edges.c.id)
    if not include_excluded:
        stmt = stmt.where(entity_text_edges.c.curation_state != EXCLUDED)
    return [dict(r._mapping) for r in (await conn.execute_core(stmt)).fetchall()]


async def get_edge(conn: "Connection", edge_id: int) -> dict | None:
    row = (
        await conn.execute_core(select(entity_text_edges).where(entity_text_edges.c.id == edge_id))
    ).fetchone()
    return None if row is None else dict(row._mapping)


async def decide_edge(
    conn: "Connection", edge_id: int, *, curation_state: str, reason: str | None, by: str | None
) -> None:
    """A steward promotes a found edge to curated, or excludes it (with a reason)."""
    if curation_state not in (CURATED, EXCLUDED):
        raise EdgeRefused(
            f"An edge is promoted to {CURATED} or {EXCLUDED}, not {curation_state!r}",
            "entity_text.bad_curation_state",
            curation_state=curation_state,
        )
    if curation_state == EXCLUDED and not (reason or "").strip():
        raise EdgeRefused("A reason is required", "entity_text.reason_required")
    result = await conn.execute_core(
        update(entity_text_edges)
        .where(entity_text_edges.c.id == edge_id)
        .values(
            curation_state=curation_state,
            reason=(reason or "").strip() or None,
            decided_by=by,
            decided_at=_now(),
        )
    )
    if not (result.rowcount or 0):
        raise EdgeRefused(f"No found edge {edge_id}", "entity_text.edge_not_found", id=edge_id)


async def schema_targets(conn: "Connection") -> set[str]:
    """The table and column keys any found edge names: what each role's rule on a link table
    hides the unseen ones of (:mod:`.governance`)."""
    rows = (
        await conn.execute_core(
            select(entity_text_edges.c.target_key)
            .where(entity_text_edges.c.target_kind.in_((TABLE, COLUMN)))
            .distinct()
        )
    ).fetchall()
    return {r.target_key for r in rows}
