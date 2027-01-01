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

FOUND NAMES (``text_entity_names``). REQ-2282: each name the model found, under its type's key
(:mod:`.builtin`), normalized by the type's name rules, with its count and a few examples. ``add``
approves it at once; ``review`` offers it to the review list, where a steward approves or rejects
it. Either way it is marked found by the model. (Amended 2026-12-27) An approved name is a row of
the entity its type's names are rows of (:mod:`.type_entities`), which the first one makes; its hub
resolves it as a name observation (``build.found_observations``).

FOUND EDGES (``entity_text_edges``). The ontology's found edges, aggregated from the row-level
mentions: from a scanned text column (a mention in a share of its rows: the share is the score,
the rows the count) or from one section of a library sections table (its mentions: the best score,
their count) to an entity's hub row, a term, a table or a column. A found edge enters no review
queue; a steward promotes one to curated or excludes it, and an excluded edge is kept so no scan
finds it again. Each drills down to its rows in the link table.

FOUND NAMES' TEXTS (``text_entity_sources``). REQ-2281 (amended 2026-12-14, WHO SEES AN ENTITY'S
VALUES): a found name records no text it was found in, so every text column a scan found a name of
its type in is recorded and kept once the column is no longer scanned; the type's found names are
judged by every one of them. A name says whether its text was recorded (``text_recorded``): one
found before texts were came from a text not known, so it is shown to nobody and is no row. A scan
finding it again records it anew from that text.
"""

# Requirements: REQ-2282

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from sqlalchemy import and_, delete, select, update

from provisa.core.schema_org import (
    entities,
    entity_text_edges,
    text_entity_names,
    text_entity_sources,
)
from provisa.entities.text.builtin import BY_ENTITY, BY_KEY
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
    """What recording a scan's proposals changed: the entities that gained a name (their hubs are
    refreshed), the (type's entity key, normalized name) pairs that are not linked as proposed (a
    steward rejected the name or gave it to other entities, the entity it was to be given to can not
    hold it, or its type has none yet), the entity each type's names are rows of, by the type's
    entity key, and whether an entity gained a source its rules do not read yet (``sourced``)."""

    added: frozenset[str]
    rejected: frozenset[tuple[str, str]]
    own: Mapping[str, str] = field(default_factory=dict)
    sourced: bool = False


async def record_proposals(
    conn: "Connection",
    proposals: Iterable[Proposal],
    normalized: dict[tuple[str, str], str | None],
    target: ScanTarget | None = None,
) -> Recorded:
    """Record each proposal under its normalized name: a new name is added (approved when its
    type is handled ``add``), a known one counts one more mention, keeps its best confidence and
    gains the text as an example while it has fewer than three. A name that normalizes to nothing
    is not recorded. A new name proposed for an entity the type resolves against
    (``Proposal.given``) is made a row of that one instead; one it can not hold waits for a steward
    (REQ-2282, amended 2026-12-26). The first name approved makes its type's entity, and one waits
    where that takes a steward's decision (amended 2026-12-27, :func:`.type_entities.ensure`).

    REQ-2281 (amended 2026-12-14, WHO SEES AN ENTITY'S VALUES): ``target``, the text column the
    proposals were found in, is recorded first as a source of each entity's found names, so they
    are judged by it once it is scanned no more, built or not. With no target told, it is any
    text scanned now, so every one is recorded."""
    from provisa.entities import store
    from provisa.entities.build import FOUND_SOURCE
    from provisa.entities.text import type_entities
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
    own = {BY_KEY[key].entity: name for key, name in (await type_entities.in_service(conn)).items()}
    sourced = False

    async def feed(entity: str, name: str) -> None:
        """Record the texts of type ``entity``'s names as sources of the entity ``name``."""
        nonlocal sourced
        columns = (await found_sources(conn))[entity]
        sourced |= await store.add_value_sources(conn, name, FOUND_SOURCE, columns)

    async def takes(entity: str, surface: str) -> bool:
        """Whether the type's own entity, made or restored if need be, takes ``surface``."""
        name = await type_entities.ensure(conn, BY_ENTITY[entity])
        if name is None or await store.row_name(conn, name, surface) is None:
            return False
        own[entity] = name
        await feed(entity, name)
        return True

    for entity in sorted(named & own.keys()):
        await feed(entity, own[entity])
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
            given = p.given if told else None
            if given is not None and await store.row_name(conn, given, p.surface) is None:
                given = None
            if given is not None:
                await feed(p.entity, given)
            approved = p.handling == ADD and p.given is None
            if approved and told:
                approved = await takes(p.entity, p.surface)
            if given is None and not approved and (p.given is not None or p.handling == ADD):
                rejected.add((p.entity, norm))
            decided = approved or given is not None
            await conn.execute_core(
                text_entity_names.insert().values(
                    entity=p.entity,
                    norm_value=norm,
                    display_value=p.surface,
                    confidence=p.confidence,
                    mentions=1,
                    examples=[p.surface],
                    approved=approved,
                    resolved_to=[] if given is None else [{"entity": given}],
                    found_by=MODEL_FINDER,
                    decided_by=MODEL_FINDER if decided else None,
                    decided_at=_now() if decided else None,
                    first_found=_now(),
                    text_recorded=told,
                )
            )
            if given is not None:
                added.add(given)
            elif approved and told:
                added.add(own[p.entity])
            continue
        if (
            held.rejected
            or (
                held.resolved_to if p.given is None else {"entity": p.given} not in held.resolved_to
            )
            or (p.given is None and p.handling == ADD and not held.approved)
        ):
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
            if held.approved and await takes(p.entity, p.surface):
                added.add(own[p.entity])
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
    return Recorded(frozenset(added), frozenset(rejected), own, sourced)


async def found_values(conn: "Connection", entity: str | None = None) -> list[dict]:
    stmt = select(text_entity_names).order_by(
        text_entity_names.c.entity, text_entity_names.c.norm_value
    )
    if entity is not None:
        stmt = stmt.where(text_entity_names.c.entity == entity)
    rows = [dict(r._mapping) for r in (await conn.execute_core(stmt)).fetchall()]
    in_service = select(entities.c.name).where(entities.c.retired.is_(False))
    held = {r.name for r in (await conn.execute_core(in_service)).fetchall()}
    for r in rows:
        # A name given to an entity since retired waits to be decided again.
        r["resolved_to"] = [t for t in r["resolved_to"] if t["entity"] in held]
    return rows


async def names_given(conn: "Connection", entity: str) -> list[str]:
    """REQ-2282: the names found in text that are rows of ``entity``, as displayed: those made rows
    of it, by a steward or with no review (amended 2026-12-26), and the approved names of the type
    whose names are its rows (amended 2026-12-27). One whose text is not known is none (REQ-2281)."""
    return [display for display, _by_model in await _rows_given(conn, entity)]


async def guessed_names(conn: "Connection", entity: str) -> tuple[list[str], list[str]]:
    """REQ-2282 (amended 2026-12-27, SCANNING): the names :func:`names_given` lists that a scan
    added to ``entity`` and no steward decided, and those a steward did, as displayed."""
    rows = await _rows_given(conn, entity)
    return [d for d, by_model in rows if by_model], [d for d, by_model in rows if not by_model]


async def _rows_given(conn: "Connection", entity: str) -> list[tuple[str, bool]]:
    """Each name found in text that is a row of ``entity``, and whether a scan alone made it one."""
    of_type = (
        await conn.execute_core(select(entities.c.text_type).where(entities.c.name == entity))
    ).scalar()
    own = None if of_type is None else BY_KEY[of_type].entity
    rows = (
        await conn.execute_core(
            select(text_entity_names)
            .where(text_entity_names.c.text_recorded.is_(True))
            .order_by(text_entity_names.c.entity, text_entity_names.c.norm_value)
        )
    ).fetchall()
    return [
        (r.display_value, r.decided_by == MODEL_FINDER)
        for r in rows
        if (r.approved and r.entity == own)
        or any(t["entity"] == entity and "canonical" not in t for t in r.resolved_to)
    ]


async def name_aliases(conn: "Connection", entity: str) -> dict[str, str]:
    """REQ-2282 (amended 2026-12-26): each approved name of the type under ``entity`` that is an
    alias of another of its approved names, both as displayed. One whose other name is approved no
    more stands for itself."""
    rows = (
        await conn.execute_core(
            select(
                text_entity_names.c.norm_value,
                text_entity_names.c.display_value,
                text_entity_names.c.alias_of,
            ).where((text_entity_names.c.entity == entity) & text_entity_names.c.approved.is_(True))
        )
    ).fetchall()
    standing = {r.norm_value: r.display_value for r in rows if r.alias_of is None}
    return {r.display_value: standing[r.alias_of] for r in rows if r.alias_of in standing}


async def found_sources(conn: "Connection") -> dict[str, set[tuple[int, str]]]:
    """The texts recorded for each type's names, by its entity key (``text_entity_sources``):
    (table id, column)."""
    out: dict[str, set[tuple[int, str]]] = {}
    for r in (await conn.execute_core(select(text_entity_sources))).fetchall():
        out.setdefault(r.entity, set()).add((int(r.table_id), r.column_name))
    return out


async def record_found_sources(
    conn: "Connection", entity: str, texts: Iterable[tuple[int, str]]
) -> None:
    """Add ``texts``, text columns a scan found names in, to those the names of the type under
    ``entity`` were read from; a column recorded is never removed."""
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    held = (await found_sources(conn)).get(entity, set())
    for table_id, column in sorted(set(texts) - held):
        await conn.execute_core(
            pg_insert(text_entity_sources)
            .values(entity=entity, table_id=table_id, column_name=column)
            .on_conflict_do_nothing()
        )


async def found_texts(conn: "Connection") -> list[tuple[int, str]]:
    """Every text column a found name of any type may have come from: each scanned now and each
    recorded by a scan (:func:`found_sources`)."""
    from provisa.entities.text.scope import load_targets

    out = {(t.table_id, t.column_name) for t in await load_targets(conn)}
    for texts in (await found_sources(conn)).values():
        out |= texts
    return sorted(out)


async def decide_value(
    conn: "Connection", entity: str, norm_value: str, *, approve: bool, by: str | None
) -> bool:
    """A steward approves a name as one of its type, or rejects it; False when there is none. What
    was decided of it before no longer stands (:mod:`.decisions` withdraws an alias it was made)."""
    result = await conn.execute_core(
        update(text_entity_names)
        .where(
            (text_entity_names.c.entity == entity) & (text_entity_names.c.norm_value == norm_value)
        )
        .values(
            approved=approve,
            rejected=not approve,
            alias_of=None,
            resolved_to=[],
            decided_by=by,
            decided_at=_now(),
        )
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
