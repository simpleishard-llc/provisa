# Copyright (c) 2026 Kenneth Stott
# Canary: 3c8e1f72-5a94-4d06-b2e7-9f41a6d0c853
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-01): entity edges follow from the relationship kind (REQ-2371), with
nothing declared on the relationship.

WHICH RELATIONSHIPS. An association relationship (confirmed or suggested) from a column to a column
whose source table holds a name or identifier grounding of an entity (each of its rows resolves to
a hub row) and whose referenced column is a name, identifier or surrogate grounding of an entity
(the value it holds resolves to a hub row). An identity relationship feeds resolution and yields no
edge; a junction-backed relationship has no referenced column of its own and yields none here.

WHICH TYPE. The relationship types that connect the two entities are its options: a type from the
row's entity to the referenced one, or a type the other way round by its inverse name. Exactly one
type: its edges follow by rule, with the relationship as their source. A type relating an entity
to itself offers both its names, so its direction (PARENT_OF or CHILD_OF) is guessed and reviewed. Several or none: the
relationship waits in the entity relationship review, where the model guesses a type from the
relationship's name, the two entities and the closed list, and a steward accepts a type, one at a
time or in bulk, or adds one to the list.

THE HYBRID SCORE. A guess is scored once per relationship by the geometric mean of the signals it
has: the model's confidence; the fit of both ends to the type's entities; the fit of its shape to
the type (a hierarchical type expects a self-reference, many to one, whose edges close no cycle in
a sample); the share of its referencing rows whose ends resolve to hub rows, weighted by their link
scores; and agreement with the relationships already typed between the same two entities. The
resolution and the cycle are measured on the serving engine by SQL over the relationship's source
table and the link tables (:func:`resolution_sql`, :func:`cycle_sql`). At or above the org's auto threshold it
is applied, logged with a one-step undo; between the floor and the auto threshold it is listed in
the review by score; below the floor it is not proposed. A guess outside the options scores 0.

DECISIONS. Each relationship's decision is one row of ``entity_relationship_edges``: accepted (a
steward's type), auto (applied by the score), rejected (no edges, reversible) or proposed (a scored
guess waiting). Everything else is derived when read, so changing a relationship's kind, a
grounding or the list of types re-derives its edges.
"""

# Requirements: REQ-2281, REQ-2371

from __future__ import annotations

import json
import math
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, select, update

from provisa.core.models import RelationKind
from provisa.core.schema_org import (
    entity_relationship_edge_log,
    entity_relationship_edges,
    org_settings,
    registered_tables,
    relationships,
)
from provisa.entities.build import Grounding, _ident, _lit, row_key_sql, value_sql
from provisa.entities.graph import TYPE_NAME, EdgeEnd, EdgeType, _links
from provisa.entities.model import MATCHED_ROLES, Entity, EntityRefused

if TYPE_CHECKING:
    from provisa.core.database import Connection
    from provisa.entities.runner import EntityStore

#: A decision's states (``entity_relationship_edges.state``).
PROPOSED, AUTO, ACCEPTED, REJECTED = "proposed", "auto", "accepted", "rejected"
#: A derived relationship's state: its edges follow by rule (one type connects its entities), by
#: a decision, or it waits in the review.
RULE, REVIEW = "rule", "review"
#: The states whose relationship yields edges.
TYPED: frozenset[str] = frozenset({RULE, AUTO, ACCEPTED})

#: The roles an end resolves through: the row end through a name or identifier of its own row; the
#: referenced end through the column it references, a surrogate locating its row.
END_ROLES: frozenset[str] = frozenset({*MATCHED_ROLES, "surrogate"})

#: The org setting the thresholds are kept in (``org_settings``).
SETTINGS_KEY = "entity_edges"
#: REQ-2281 (amended 2026-12-01, "the thresholds being org settings with a UI"): the thresholds an
#: org starts with until it sets its own. Design defaults, documented here: a guess applies only
#: when every signal is strong, and one that every signal rates poorly is not proposed.
DEFAULT_AUTO_THRESHOLD = 0.9
DEFAULT_FLOOR = 0.3
#: REQ-2281 (amended 2026-12-01, "without cycles in a sample"): the cycle check walks from at most
#: this many of a relationship's row ends, at most this many steps each. Design defaults: a
#: hierarchy deeper than the walk or a cycle among rows outside the sample goes unseen here, and
#: the edge build still refuses it by name (:class:`provisa.entities.graph.EdgeCycle`).
CYCLE_SAMPLE = 1000
CYCLE_DEPTH = 16


def _now() -> datetime:
    return datetime.now(timezone.utc)


# -- thresholds ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Thresholds:
    """The org's thresholds: a score at or above ``auto`` is applied, one below ``floor`` is not
    proposed, and one between is listed in the review."""

    auto: float = DEFAULT_AUTO_THRESHOLD
    floor: float = DEFAULT_FLOOR

    def as_dict(self) -> dict[str, float]:
        return {"auto_threshold": self.auto, "floor": self.floor}


def parse_thresholds(block: Mapping[str, Any] | None) -> Thresholds:
    """The org's ``entity_edges`` block as thresholds, checked: each a number from 0 to 1, the
    floor no higher than the auto threshold. None (the org set none): the defaults."""
    if block is None:
        return Thresholds()
    raw = dict(block)
    auto = raw.get("auto_threshold", DEFAULT_AUTO_THRESHOLD)
    floor = raw.get("floor", DEFAULT_FLOOR)
    for name, value in (("auto_threshold", auto), ("floor", floor)):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
            raise EntityRefused(
                f"The {name} is a number from 0 to 1, not {value!r}",
                "entity.edge_threshold_range",
                name=name,
            )
    if floor > auto:
        raise EntityRefused(
            f"The floor ({floor}) is above the auto threshold ({auto})",
            "entity.edge_threshold_order",
        )
    return Thresholds(auto=float(auto), floor=float(floor))


async def load_thresholds(conn: "Connection") -> Thresholds:
    row = (
        await conn.execute_core(
            select(org_settings.c.value).where(org_settings.c.key == SETTINGS_KEY)
        )
    ).fetchone()
    return parse_thresholds(None if row is None else row.value)


# -- the options and the score -------------------------------------------------------------------


def connecting(types: Iterable[EdgeType], row_entity: str, end_entity: str) -> tuple[str, ...]:
    """The names that state an edge from a row of ``row_entity`` to the ``end_entity`` row it
    references: each type from the one to the other by its name, and each type the other way
    round by its inverse name. A type relating an entity to itself offers both."""
    out: list[str] = []
    for t in types:
        if (t.from_entity, t.to_entity) == (row_entity, end_entity):
            out.append(t.name)
        if (t.from_entity, t.to_entity) == (end_entity, row_entity):
            out.append(t.inverse_name)
    return tuple(out)


def type_of(types: Iterable[EdgeType], name: str) -> EdgeType | None:
    """The type ``name`` (a type's name or inverse name) states, None when it is no type's."""
    for t in types:
        if name in (t.name, t.inverse_name):
            return t
    return None


def shape_fit(
    edge_type: EdgeType, *, self_reference: bool, cardinality: str, cyclic: bool | None = None
) -> float:
    """How the relationship's shape fits ``edge_type``: a hierarchical type expects a
    self-reference, many to one (each row names one parent), whose edges close no cycle (``cyclic``
    as measured; None where it was not): edges that do fit it not at all, since the edge build
    refuses them; any other type a key relationship between two tables, many to one or one to
    many."""
    if edge_type.hierarchical:
        if cyclic:
            return 0.0
        if not self_reference:
            return 0.25
        return 1.0 if cardinality == "many-to-one" else 0.5
    if cardinality in ("many-to-one", "one-to-many"):
        return 1.0
    return 0.75 if cardinality == "one-to-one" else 0.5


def hybrid_score(signals: Mapping[str, float | None]) -> float | None:
    """The geometric mean of the signals present: a strong no from any one pulls the score down.
    None when none is present."""
    present = [v for v in signals.values() if v is not None]
    if not present:
        return None
    return round(math.prod(present) ** (1 / len(present)), 4)


# -- derivation ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Decision:
    """A relationship's stored decision (``entity_relationship_edges``)."""

    relationship_id: str
    state: str
    edge_type: str | None = None
    guess: str | None = None
    guess_confidence: float | None = None
    guess_error: str | None = None
    options: tuple[str, ...] | None = None
    signals: Mapping[str, float | None] | None = None
    score: float | None = None
    auto_undone: bool = False
    reason: str | None = None
    decided_by: str | None = None
    #: REQ-2371 (amended 2026-12-02): where no type connects the entities, the inverse name of
    #: the type the model proposes (``guess``), for a steward to confirm.
    guess_inverse: str | None = None


@dataclass(frozen=True)
class Derived:
    """An association relationship whose ends resolve to entities, with the options that connect
    them and what follows: its edges' type (``edge_type``, None when it yields none) and its state
    (rule, auto, accepted, rejected, or review)."""

    relationship: Mapping[str, Any]
    row_entity: str
    end_entity: str
    options: tuple[str, ...]
    state: str
    edge_type: str | None = None
    decision: Decision | None = None

    @property
    def id(self) -> str:
        return str(self.relationship["id"])

    @property
    def needs_score(self) -> bool:
        """Waits in the review with no guess scored against its current options."""
        if self.state != REVIEW:
            return False
        d = self.decision
        if d is None or d.options is None or d.guess_error is not None:
            return True
        return tuple(d.options) != self.options


def _ends(
    rel: Mapping[str, Any], sources: Iterable[Mapping[str, Any]]
) -> tuple[list[str], list[str]]:
    """The entities each end resolves to: the row's (a name or identifier grounding in its source
    table) and the referenced value's (the referenced column's own grounding)."""
    rows: set[str] = set()
    ends: set[str] = set()
    for s in sources:
        if s["table_id"] == rel["table_id"] and s["role"] in MATCHED_ROLES:
            rows.add(s["entity"])
        if (
            s["table_id"] == rel["target_table_id"]
            and s["column_name"] == rel["target_column"]
            and s["role"] in END_ROLES
        ):
            ends.add(s["entity"])
    return sorted(rows), sorted(ends)


def _one_option(options: tuple[str, ...]) -> str | None:
    """The option to apply by rule: the one type connecting the two entities, where it states the
    edge in one direction only. A type relating an entity to itself offers its name and its
    inverse name, so which way a row relates to the row it references (PARENT_OF or CHILD_OF) is
    the model's guess and the review's, never a rule's."""
    return options[0] if len(options) == 1 else None


def derive(
    rels: Iterable[Mapping[str, Any]],
    sources: Iterable[Mapping[str, Any]],
    types: Iterable[EdgeType],
    decisions: Mapping[str, Decision],
) -> list[Derived]:
    """Each association relationship of ``rels`` whose ends resolve to entities, with what
    follows (see the module docstring). ``rels`` are :func:`association_relationships` rows."""
    listed = list(types)
    held = list(sources)
    out: list[Derived] = []
    for rel in rels:
        if rel["relation_kind"] != RelationKind.association.value:
            continue
        rows, ends = _ends(rel, held)
        pairs = [(a, b) for a in rows for b in ends]
        if not pairs:
            continue
        with_options = [(a, b, connecting(listed, a, b)) for a, b in pairs]
        typed = [p for p in with_options if p[2]]
        row_entity, end_entity, options = (typed or with_options)[0]
        if len(typed) > 1:
            # The ends resolve to several pairs of entities that types connect: every pair's
            # options are the steward's to choose from.
            options = tuple(o for _, _, opts in typed for o in opts)
        decision = decisions.get(str(rel["id"]))
        state, edge_type = _follows(decision, options, single_pair=len(typed) <= 1)
        if edge_type is not None:
            t = type_of(listed, edge_type)
            assert t is not None  # every option is a listed type's name or inverse name
            row_entity, end_entity = (
                (t.from_entity, t.to_entity)
                if edge_type == t.name
                else (t.to_entity, t.from_entity)
            )
        out.append(Derived(rel, row_entity, end_entity, options, state, edge_type, decision))
    return out


def _follows(
    decision: Decision | None,
    options: tuple[str, ...],
    *,
    single_pair: bool,
) -> tuple[str, str | None]:
    """A relationship's state and edge type, from its decision and options."""
    if decision is not None and decision.state == REJECTED:
        return REJECTED, None
    if (
        decision is not None
        and decision.state in (AUTO, ACCEPTED)
        and decision.edge_type in options
    ):
        return decision.state, decision.edge_type
    one = _one_option(options) if single_pair else None
    if one is not None and not (decision is not None and decision.auto_undone):
        return RULE, one
    return REVIEW, None


def signals_of(
    derived: Derived,
    guess: str | None,
    confidence: float | None,
    *,
    types: Iterable[EdgeType],
    typed: Iterable[Derived],
    measured: "Measured",
) -> dict[str, float | None]:
    """The signals a guess of ``derived``'s type is scored by: the model's ``confidence``; whether
    the guess connects its two entities (``domain_fit``, 0 outside its options); its shape's fit to
    the type, with the cycle ``measured``; the share of its referencing rows resolving
    (``resolution``, as ``measured``); and the share of the relationships already ``typed`` between
    the same entities that carry the guessed type (``agreement``, None where none is typed)."""
    listed = list(types)
    t = None if guess is None else type_of(listed, guess)
    rel = derived.relationship
    same = [
        d
        for d in typed
        if d.id != derived.id
        and d.edge_type is not None
        and {d.row_entity, d.end_entity} == {derived.row_entity, derived.end_entity}
    ]
    agreement = None
    if same and t is not None:
        agreement = round(
            sum(1 for d in same if type_of(listed, d.edge_type or "") == t) / len(same), 4
        )
    return {
        "confidence": confidence,
        "domain_fit": 1.0 if guess is not None and guess in derived.options else 0.0,
        "shape_fit": None
        if t is None
        else shape_fit(
            t,
            self_reference=rel["table_id"] == rel["target_table_id"],
            cardinality=str(rel["cardinality"]),
            cyclic=measured.cyclic,
        ),
        "resolution": measured.resolution,
        "agreement": agreement,
    }


# -- the measured signals, on the serving engine --------------------------------------------------


@dataclass(frozen=True)
class Measured:
    """What the serving engine measured of a relationship's referencing rows: the share whose
    ends resolve to hub rows, weighted by their link scores (None where no row references a value,
    or an end's entity has no link table built yet: nothing to measure), and whether its edges
    close a cycle (None where not measured: its ends are different entities, or no option is a
    hierarchical type)."""

    resolution: float | None = None
    cyclic: bool | None = None


@dataclass(frozen=True)
class Referencing:
    """A relationship's referencing rows as the serving engine reads them: the source table (its
    registered name and SQL reference), its foreign key column, the entity its rows are and the
    columns grounding it there (what keys a row: ``build.row_key_sql``), the entity the referenced
    column grounds with that grounding (``end``), and the link tables of each entity in the
    store."""

    table_name: str
    table_ref: str
    fk_column: str
    row_entity: str
    row_columns: tuple[str, ...]
    end_entity: Entity
    end: EdgeEnd
    row_links: tuple[str, ...]
    end_links: tuple[str, ...]


def _referencing_rows(r: Referencing) -> str:
    """Each source row holding a key: its row key and the normalized value its key holds, as the
    referenced column's grounding compares it (as the edge build reads it)."""
    grounding = Grounding(
        domain_id="",
        table_name=r.end.table_name,
        table_ref="",
        column_name=r.end.column_name,
        role=r.end.role,
        key_space=r.end.key_space,
        column_rules=r.end.column_rules,
    )
    fk = _ident(r.fk_column)
    read = (
        f"SELECT {row_key_sql(r.row_entity, r.table_name, r.row_columns)} AS row_key, "
        f"CAST({fk} AS TEXT) AS fk FROM {r.table_ref} WHERE {fk} IS NOT NULL"
    )
    return (
        f"SELECT row_key, {value_sql(r.end_entity, grounding, 'fk')} AS end_value FROM ({read}) r0"
    )


def _end_links(r: Referencing) -> str:
    """The links resolving a referenced value: the referenced column's role in its key space."""
    space = (
        "key_space IS NULL" if r.end.key_space is None else f"key_space = {_lit(r.end.key_space)}"
    )
    return (
        f"SELECT norm_value, hub_key, score FROM ({_links(r.end_entity.name, r.end_links)}) l "
        f"WHERE role = {_lit(r.end.role)} AND {space}"
    )


def resolution_sql(r: Referencing) -> str:
    """The referencing rows (``rows_n``) and their resolved weight (``resolved``): each row weighs
    the product of its two ends' best link scores, as its edge scores, and a row whose end resolves
    to no hub row weighs 0."""
    return (
        # COALESCE: an end resolving to no hub row is the unresolved share, weight 0 by definition.
        "SELECT COUNT(*) AS rows_n, "
        "SUM(COALESCE(f.score, 0) * COALESCE(t.score, 0)) AS resolved "
        f"FROM ({_referencing_rows(r)}) e "
        "LEFT JOIN (SELECT row_key, MAX(score) AS score "
        f"FROM ({_links(r.row_entity, r.row_links)}) l GROUP BY row_key) f "
        "ON f.row_key = e.row_key "
        f"LEFT JOIN (SELECT norm_value, MAX(score) AS score FROM ({_end_links(r)}) l "
        "GROUP BY norm_value) t ON t.norm_value = e.end_value"
    )


def cycle_sql(r: Referencing, *, sample: int = CYCLE_SAMPLE, depth: int = CYCLE_DEPTH) -> str:
    """How many of a sample of the relationship's row ends reach themselves along its own edges
    (each row's hub row to the hub row its key resolves to) within ``depth`` steps. Plain joins,
    one per step, so every serving engine runs it."""
    pairs = (
        "SELECT DISTINCT f.hub_key AS from_key, t.hub_key AS to_key "
        f"FROM ({_referencing_rows(r)}) e "
        f"JOIN ({_links(r.row_entity, r.row_links)}) f ON f.row_key = e.row_key "
        f"JOIN ({_end_links(r)}) t ON t.norm_value = e.end_value"
    )
    walks = [
        "w1 AS (SELECT from_key AS start, to_key AS node FROM pairs WHERE from_key IN "
        "(SELECT from_key FROM (SELECT DISTINCT from_key FROM pairs) k "
        f"ORDER BY from_key LIMIT {int(sample)}))"
    ]
    for step in range(2, depth + 1):
        walks.append(
            f"w{step} AS (SELECT DISTINCT w.start, p.to_key AS node FROM w{step - 1} w "
            "JOIN pairs p ON p.from_key = w.node WHERE w.start <> w.node)"
        )
    reached = " UNION ALL ".join(f"SELECT start, node FROM w{step}" for step in range(1, depth + 1))
    return (
        f"WITH pairs AS ({pairs}), {', '.join(walks)} "
        f"SELECT COUNT(*) AS cyclic FROM ({reached}) x WHERE start = node"
    )


Reader = Callable[[str], Awaitable[list[tuple]]]


async def measure(r: Referencing, read: Reader, *, cycle: bool) -> Measured:
    """The relationship's resolution and, when ``cycle``, whether its edges close a cycle, each
    one query ``read`` runs on the serving engine."""
    if not r.row_links or not r.end_links:
        return Measured()
    [(rows_n, resolved)] = await read(resolution_sql(r))
    resolution = None if not rows_n else round(float(resolved) / int(rows_n), 4)
    cyclic = None
    if cycle:
        [(found,)] = await read(cycle_sql(r))
        cyclic = int(found) > 0
    return Measured(resolution, cyclic)


Measurer = Callable[["Derived"], Awaitable[Measured]]


async def engine_measurer(
    conn: "Connection",
    built: "EntityStore",
    table_ref: Callable[[dict], Awaitable[str]],
) -> Measurer:
    """The measurer of the serving engine: ``built`` is the store the link tables stand in (and
    runs each query), ``table_ref`` names a relationship's source table there. The groundings, the
    column rules, the types, the entities and their link tables are read once."""
    from provisa.entities import graph_store, store
    from provisa.entities.groundings import entity_sources
    from provisa.entities.served import link_table

    sources = await entity_sources(conn)
    rules = await store.column_rules(conn)
    types = await graph_store.list_types(conn)
    named = sorted({row["name"] for row in await store.list_entities(conn)})
    entities = {n: await store.entity_for_build(conn, n) for n in named}
    links: dict[str, tuple[str, ...]] = {}
    for n in named:
        domains = sorted({s["domain_id"] for s in sources if s["entity"] == n})
        links[n] = tuple(
            [built.ref(link_table(dm)) for dm in domains if await built.exists(link_table(dm))]
        )

    async def measured(d: Derived) -> Measured:
        rel = d.relationship
        [end] = [
            s
            for s in sources
            if s["entity"] == d.end_entity
            and s["table_id"] == rel["target_table_id"]
            and s["column_name"] == rel["target_column"]
            and s["role"] in END_ROLES
        ]
        row_columns = tuple(
            sorted(
                {
                    s["column_name"]
                    for s in sources
                    if s["entity"] == d.row_entity and s["table_id"] == rel["table_id"]
                }
            )
        )
        hierarchical = any(
            t.hierarchical for t in types if {t.name, t.inverse_name} & set(d.options)
        )
        r = Referencing(
            table_name=str(rel["table_name"]),
            table_ref=await table_ref(dict(rel)),
            fk_column=str(rel["source_column"]),
            row_entity=d.row_entity,
            row_columns=row_columns,
            end_entity=entities[d.end_entity],
            end=EdgeEnd(
                table_name=end["table_name"],
                column_name=end["column_name"],
                role=end["role"],
                key_space=end["key_space"],
                column_rules=tuple(rules.get((end["table_name"], end["column_name"]), [])),
            ),
            row_links=links[d.row_entity],
            end_links=links[d.end_entity],
        )
        return await measure(r, built.read, cycle=hierarchical and d.row_entity == d.end_entity)

    return measured


# -- the stating relationships, as the edge build reads them -------------------------------------


def stating_rows(derived: Iterable[Derived]) -> list[dict]:
    """Each relationship that yields edges, in the shape the edge build reads (its id is the
    relationship's): one type, no kind column, no validity columns."""
    out: list[dict] = []
    for d in derived:
        if d.state not in TYPED:
            continue
        rel = d.relationship
        out.append(
            {
                "id": d.id,
                "relationship_id": d.id,
                "table_id": rel["table_id"],
                "table_name": rel["table_name"],
                "source_id": rel["source_id"],
                "schema_name": rel["schema_name"],
                "domain_id": rel["domain_id"],
                "source_column": rel["source_column"],
                "target_table_id": rel["target_table_id"],
                "target_table_name": rel["target_table_name"],
                "target_column": rel["target_column"],
                "edge_type": d.edge_type,
                "kind_column": None,
                "kind_map": None,
                "valid_from_column": None,
                "valid_to_column": None,
                "origin": d.state,
                "row_entity": d.row_entity,
                "end_entity": d.end_entity,
            }
        )
    return sorted(out, key=lambda r: (r["domain_id"], r["id"]))


# -- the model store -----------------------------------------------------------------------------


async def association_relationships(conn: "Connection") -> list[dict]:
    """Every association relationship in service from one column to one column, with its source
    table's registered name, source, schema and domain and its referenced table's name."""
    source = registered_tables.alias("source_table")
    target = registered_tables.alias("target_table")
    stmt = (
        select(
            relationships.c.id,
            relationships.c.source_table_id.label("table_id"),
            relationships.c.source_column,
            relationships.c.target_table_id,
            relationships.c.target_column,
            relationships.c.cardinality,
            relationships.c.alias,
            relationships.c.relation_kind,
            relationships.c.relation_kind_confirmed,
            source.c.table_name,
            source.c.source_id,
            source.c.schema_name,
            source.c.domain_id,
            target.c.table_name.label("target_table_name"),
        )
        .join(source, relationships.c.source_table_id == source.c.id)
        .join(target, relationships.c.target_table_id == target.c.id)
        .where(
            relationships.c.relation_kind == RelationKind.association.value,
            relationships.c.retired.is_(False),
            relationships.c.via_table_id.is_(None),
            relationships.c.target_column.is_not(None),
        )
        .order_by(relationships.c.id)
    )
    rows = [dict(r._mapping) for r in (await conn.execute_core(stmt)).fetchall()]
    # A composite key relates rows, not one value to one hub row.
    return [r for r in rows if "," not in r["source_column"] and "," not in r["target_column"]]


def _json(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


def _decision(row: Any) -> Decision:
    options = _json(row.options)
    return Decision(
        relationship_id=row.relationship_id,
        state=row.state,
        edge_type=row.edge_type,
        guess=row.guess,
        guess_confidence=row.guess_confidence,
        guess_error=row.guess_error,
        guess_inverse=row.guess_inverse,
        options=None if options is None else tuple(options),
        signals=_json(row.signals),
        score=row.score,
        auto_undone=bool(row.auto_undone),
        reason=row.reason,
        decided_by=row.decided_by,
    )


async def decisions(conn: "Connection") -> dict[str, Decision]:
    rows = (await conn.execute_core(select(entity_relationship_edges))).fetchall()
    return {r.relationship_id: _decision(r) for r in rows}


async def derived_relationships(conn: "Connection") -> list[Derived]:
    """Every association relationship whose ends resolve to entities, with what follows."""
    from provisa.entities import graph_store
    from provisa.entities.groundings import entity_sources

    return derive(
        await association_relationships(conn),
        await entity_sources(conn),
        await graph_store.list_types(conn),
        await decisions(conn),
    )


async def stating_relationships(conn: "Connection") -> list[dict]:
    """Every relationship that yields entity edges, as the edge build reads it."""
    return stating_rows(await derived_relationships(conn))


async def _log(
    conn: "Connection",
    relationship_id: str,
    action: str,
    *,
    edge_type: str | None = None,
    score: float | None = None,
    reason: str | None = None,
    by: str | None = None,
) -> None:
    await conn.execute_core(
        entity_relationship_edge_log.insert().values(
            relationship_id=relationship_id,
            action=action,
            edge_type=edge_type,
            score=score,
            reason=reason,
            acted_by=by,
            acted_at=_now(),
        )
    )


async def _write(conn: "Connection", relationship_id: str, **values: Any) -> None:
    """Replace ``relationship_id``'s decision with ``values``."""
    await conn.execute_core(
        delete(entity_relationship_edges).where(
            entity_relationship_edges.c.relationship_id == relationship_id
        )
    )
    await conn.execute_core(
        entity_relationship_edges.insert().values(
            relationship_id=relationship_id, decided_at=_now(), **values
        )
    )


def _find(derived: Iterable[Derived], relationship_id: str) -> Derived:
    for d in derived:
        if d.id == relationship_id:
            return d
    raise EntityRefused(
        f"Relationship {relationship_id!r} is no association whose ends resolve to entities",
        "entity.edge_relationship_not_found",
        relationship=relationship_id,
    )


def _carried(d: Derived) -> dict[str, Any]:
    """What a decision keeps of the guess it replaces."""
    g = d.decision
    return {
        "guess": None if g is None else g.guess,
        "guess_confidence": None if g is None else g.guess_confidence,
        "guess_inverse": None if g is None else g.guess_inverse,
        "options": list(d.options),
        "signals": None if g is None else (dict(g.signals) if g.signals else None),
        "score": None if g is None else g.score,
    }


async def accept(conn: "Connection", choices: Mapping[str, str], *, by: str | None) -> list[str]:
    """Accept, for each relationship of ``choices``, the type it names (a type's name or inverse
    name among the relationship's options). Refused by name, nothing written, when one is no
    derived relationship or names a type outside its options."""
    derived = await derived_relationships(conn)
    found = [(_find(derived, rid), edge_type) for rid, edge_type in sorted(choices.items())]
    for d, edge_type in found:
        if edge_type not in d.options:
            raise EntityRefused(
                f"{edge_type!r} does not connect {d.row_entity!r} to {d.end_entity!r} "
                f"(relationship {d.id!r})",
                "entity.edge_type_not_connecting",
                relationship=d.id,
                type=edge_type,
            )
    async with conn.transaction():
        for d, edge_type in found:
            await _write(
                conn, d.id, state=ACCEPTED, edge_type=edge_type, decided_by=by, **_carried(d)
            )
            await _log(conn, d.id, "accept", edge_type=edge_type, by=by)
    return [d.id for d, _ in found]


async def reject(
    conn: "Connection", relationship_ids: Iterable[str], *, reason: str, by: str | None
) -> list[str]:
    """Reject the edges of each relationship: it yields none until reopened."""
    if not reason or not reason.strip():
        raise EntityRefused("A reason is required", "entity.reason_required")
    derived = await derived_relationships(conn)
    found = [_find(derived, rid) for rid in sorted(set(relationship_ids))]
    async with conn.transaction():
        for d in found:
            await _write(
                conn, d.id, state=REJECTED, reason=reason.strip(), decided_by=by, **_carried(d)
            )
            await _log(conn, d.id, "reject", reason=reason.strip(), by=by)
    return [d.id for d in found]


async def reopen(conn: "Connection", relationship_id: str, *, by: str | None) -> bool:
    """Reverse a rejection: the relationship's edges follow again as derived."""
    result = await conn.execute_core(
        delete(entity_relationship_edges).where(
            (entity_relationship_edges.c.relationship_id == relationship_id)
            & (entity_relationship_edges.c.state == REJECTED)
        )
    )
    if not result.rowcount:
        return False
    await _log(conn, relationship_id, "reopen", by=by)
    return True


async def undo(conn: "Connection", relationship_id: str, *, by: str | None) -> bool:
    """Undo an automatic application: the relationship returns to the review with its guess, and
    is never applied automatically again."""
    result = await conn.execute_core(
        update(entity_relationship_edges)
        .where(
            (entity_relationship_edges.c.relationship_id == relationship_id)
            & (entity_relationship_edges.c.state == AUTO)
        )
        .values(state=PROPOSED, edge_type=None, auto_undone=True, decided_by=by, decided_at=_now())
    )
    if not result.rowcount:
        return False
    await _log(conn, relationship_id, "undo", by=by)
    return True


async def edge_log(conn: "Connection", relationship_ids: Iterable[str] | None = None) -> list[dict]:
    stmt = select(entity_relationship_edge_log).order_by(entity_relationship_edge_log.c.id)
    if relationship_ids is not None:
        stmt = stmt.where(
            entity_relationship_edge_log.c.relationship_id.in_(list(relationship_ids))
        )
    return [dict(r._mapping) for r in (await conn.execute_core(stmt)).fetchall()]


# -- the model's guess and the score -------------------------------------------------------------


@dataclass(frozen=True)
class GuessAsk:
    """What the model reads to guess a relationship's type: its name, the two entities, the
    options that connect them, and the closed list."""

    relationship: str
    row_entity: str
    end_entity: str
    options: tuple[str, ...]
    types: tuple[EdgeType, ...]


@dataclass(frozen=True)
class Guess:
    """The model's guess: an option (or, where none connects the entities, the name of a type to
    add and its inverse name, REQ-2371), or None for no relationship; and its confidence."""

    choice: str | None
    confidence: float
    inverse: str | None = None


Guesser = Callable[[GuessAsk], Awaitable[Guess]]


def relationship_name(rel: Mapping[str, Any]) -> str:
    """The name the model reads: the relationship's alias where it has one, else its id, with the
    column it relates."""
    named = rel.get("alias") or rel["id"]
    return (
        f"{named} ({rel['table_name']}.{rel['source_column']} -> "
        f"{rel['target_table_name']}.{rel['target_column']})"
    )


@dataclass
class ScoreResult:
    """What one scoring pass did: the relationships it applied and the ones it listed."""

    applied: list[str] = field(default_factory=list)
    proposed: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)


async def score_pending(
    conn: "Connection",
    guesser: Guesser,
    *,
    measure: Measurer,
) -> ScoreResult:
    """Guess and score each relationship waiting in the review with no guess against its current
    options, its resolution and cycle measured on the serving engine (``measure``), and apply each
    one at or above the auto threshold (logged, undoable). A guess the model could not give, or a
    measurement the engine could not take, is recorded with its error, listed unscored."""
    from provisa.entities import graph_store

    types = await graph_store.list_types(conn)
    thresholds = await load_thresholds(conn)
    derived = await derived_relationships(conn)
    typed = [d for d in derived if d.state in TYPED]
    result = ScoreResult()
    for d in derived:
        if not d.needs_score:
            continue
        ask = GuessAsk(
            relationship_name(d.relationship), d.row_entity, d.end_entity, d.options, tuple(types)
        )
        undone = d.decision is not None and d.decision.auto_undone
        try:
            measured = await measure(d)
            guess = await guesser(ask)
        except Exception as exc:  # noqa: BLE001 -- recorded on the decision and shown in review
            await _write(
                conn,
                d.id,
                state=PROPOSED,
                guess_error=str(exc) or type(exc).__name__,
                options=list(d.options),
                auto_undone=undone,
            )
            result.failed.append(d.id)
            continue
        signals = signals_of(
            d,
            guess.choice,
            guess.confidence,
            types=types,
            typed=typed,
            measured=measured,
        )
        score = hybrid_score(signals) if d.options else None
        applies = (
            score is not None
            and score >= thresholds.auto
            and guess.choice in d.options
            and not undone
        )
        await _write(
            conn,
            d.id,
            state=AUTO if applies else PROPOSED,
            edge_type=guess.choice if applies else None,
            guess=guess.choice,
            guess_confidence=guess.confidence,
            guess_inverse=guess.inverse,
            options=list(d.options),
            signals=signals,
            score=score,
            auto_undone=undone,
        )
        if applies:
            await _log(conn, d.id, "auto", edge_type=guess.choice, score=score)
            result.applied.append(d.id)
        else:
            result.proposed.append(d.id)
    return result


_GUESS_SYSTEM = (
    "You type relationships between entities in a data catalog. Answer with one JSON object "
    'only: {"type": <name or null>, "confidence": <number from 0 to 1>}, adding '
    '"inverse": <name> when you name a type to add.'
)


def guess_prompt(ask: GuessAsk) -> str:
    """What the model reads: the relationship's name, its two entities, and the closed list (each
    type with its inverse), told to choose one of the options, its inverse among them, or none;
    where no type connects the two entities, to name the type to add."""
    listed = "\n".join(
        f"- {t.name} (from {t.from_entity} to {t.to_entity}; inverse {t.inverse_name})"
        for t in ask.types
    )
    if ask.options:
        choose = (
            "Choose the one of these names that states the relationship from the first entity's "
            f"row to the second's: {', '.join(ask.options)}; or null when none does."
        )
    else:
        choose = (
            "No type on the list connects these two entities. Name the type to add as a Cypher "
            "relationship type: an upper snake case verb phrase read from the first entity to the "
            'second (PARENT_OF, SUBSIDIARY_OF, EMPLOYS), with its "inverse", the same relationship '
            "read from the second to the first (CHILD_OF, HAS_SUBSIDIARY, EMPLOYED_BY); or null "
            "when they are not related."
        )
    return (
        f"Relationship: {ask.relationship}\n"
        f"From a row of entity {ask.row_entity!r} to the {ask.end_entity!r} it references.\n"
        f"Relationship types:\n{listed or '(none)'}\n{choose}"
    )


def parse_guess(text: str, ask: GuessAsk) -> Guess:
    """The model's answer as a guess. Refused (ValueError) when it is no JSON object of a type
    and a confidence from 0 to 1; or, where no option connects the entities, when a type it
    names to add has no inverse name of its own or either is not upper snake case (REQ-2371)."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError(f"The model's answer holds no JSON object: {text[:200]!r}")
    body = json.loads(text[start : end + 1])
    choice = body.get("type")
    confidence = body.get("confidence")
    if choice is not None and not isinstance(choice, str):
        raise ValueError(f"The model's type is no name: {choice!r}")
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        raise ValueError(f"The model's confidence is no number: {confidence!r}")
    if not 0 <= confidence <= 1:
        raise ValueError(f"The model's confidence is not from 0 to 1: {confidence!r}")
    if ask.options or choice is None:
        return Guess(choice, float(confidence))
    inverse = body.get("inverse")
    if not isinstance(inverse, str):
        raise ValueError(f"The model named type {choice!r} to add with no inverse name")
    for name in (choice, inverse):
        if not TYPE_NAME.match(name):
            raise ValueError(f"The model's name {name!r} is not upper snake case")
    if inverse == choice:
        raise ValueError(f"The model's type {choice!r} has no inverse name of its own")
    return Guess(choice, float(confidence), inverse)


async def model_guesser(pool: Any) -> Guesser:
    """The guesser of the model the org assigns to relationship inference, with its config and
    keys resolved as every org-bound model call resolves them. A model that cannot run refuses
    each guess with its problem, recorded on the decision."""
    from provisa.core.org_secrets import read_org_api_keys
    from provisa.core.org_settings import resolve_org_config
    from provisa.llm.client import ProvisaLLMClient

    client = ProvisaLLMClient(
        "relationship_inference",
        config=await resolve_org_config(pool),
        api_keys=await read_org_api_keys(pool),
    )

    async def guess(ask: GuessAsk) -> Guess:
        problem = client.key_problem()
        if problem is not None:
            raise RuntimeError(f"{client.vendor}:{client.model} cannot run: {problem}")
        return parse_guess(
            await client.complete(guess_prompt(ask), system=_GUESS_SYSTEM, max_tokens=200), ask
        )

    return guess


# -- the review ----------------------------------------------------------------------------------


def _item(d: Derived) -> dict:
    rel = d.relationship
    g = d.decision
    return {
        "relationship_id": d.id,
        "alias": rel.get("alias"),
        "domain_id": rel["domain_id"],
        "table_id": rel["table_id"],
        "table_name": rel["table_name"],
        "source_column": rel["source_column"],
        "target_table_id": rel["target_table_id"],
        "target_table_name": rel["target_table_name"],
        "target_column": rel["target_column"],
        "cardinality": rel["cardinality"],
        "relation_kind_confirmed": bool(rel["relation_kind_confirmed"]),
        "row_entity": d.row_entity,
        "end_entity": d.end_entity,
        "options": list(d.options),
        "state": d.state,
        "edge_type": d.edge_type,
        "guess": None if g is None else g.guess,
        "guess_inverse": None if g is None else g.guess_inverse,
        "confidence": None if g is None else g.guess_confidence,
        "guess_error": None if g is None else g.guess_error,
        "signals": None if g is None or g.signals is None else dict(g.signals),
        "score": None if g is None else g.score,
        "auto_undone": False if g is None else g.auto_undone,
        "reason": None if g is None else g.reason,
    }


def review(derived: Iterable[Derived], thresholds: Thresholds) -> dict[str, list[dict]]:
    """The entity relationship review: ``items`` waiting, by score (unscored and type-less ones
    after, never hidden: they wait for the model or a new type), none below the floor;
    ``applied``, the automatic applications a steward may undo; ``rejected``, reversible; and
    ``typed``, every relationship whose edges follow, by rule or decision."""
    items, applied, rejected, typed = [], [], [], []
    for d in derived:
        row = _item(d)
        if d.state == REVIEW:
            score = row["score"]
            if d.options and score is not None and score < thresholds.floor:
                continue
            items.append(row)
        elif d.state == AUTO:
            applied.append(row)
            typed.append(row)
        elif d.state == REJECTED:
            rejected.append(row)
        else:
            typed.append(row)
    items.sort(key=lambda r: (r["score"] is None, -(r["score"] or 0.0), r["relationship_id"]))
    return {"items": items, "applied": applied, "rejected": rejected, "typed": typed}


def relationship_state(derived: Iterable[Derived], relationship_id: str) -> dict | None:
    """What one relationship yields: its derived row, None when it is no association whose ends
    resolve to entities."""
    for d in derived:
        if d.id == relationship_id:
            return _item(d)
    return None
