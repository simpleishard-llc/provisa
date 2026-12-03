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
a hub row) and whose referenced column is a name or identifier grounding of an entity, or the key
of a table holding one (the value it holds resolves to a hub row: amended 2026-12-02, a row is
located by its table's key and there is no surrogate role). An identity relationship feeds
resolution and yields no edge; a junction-backed relationship has no referenced column of its own
and yields none here.

WHICH TYPE (REQ-2371, amended 2026-12-02). The association is the edge: nothing classifies or
gates it. Its own type is its name in the Cypher convention (the type Cypher serves the
relationship under: its alias, else the name derived from its column, in upper snake case), from
the row's entity to the referenced one, with the inverse name ``INVERSE_OF_<NAME>``
(:func:`own_type`). Every association stating the same name between the same two entities states
the same type, so its edges aggregate. A type on the optional closed list whose name (or inverse
name, read the other way) is the association's own name is that type, its inverse and its
hierarchical and transitive flags included. An own name taken by another type relating other
entities is a conflict: the association yields no edges until its alias is renamed or a steward
unifies it, and waits in the review saying so.

UNIFICATION. The closed list is optional: a steward unifies several associations under one meaning
(orders and invoices both as BUYS_FROM) by accepting a listed type that connects their entities,
or marks a type hierarchical or transitive. Each listed type connecting an association's two
entities (a type from the row's entity to the referenced one by its name, the other way round by
its inverse name) is an option to unify it under; while options wait, the association is a review
item, and its edges follow under its own name until a type is accepted. The model's guess and the
hybrid score below only propose such a unification; they never gate an association's edges.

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
steward's unification), auto (applied by the score, undoable), rejected (the unification
declined: its own name stays, reversible) or proposed (a scored guess waiting). Everything else is derived when read, so changing a relationship's kind, a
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

from provisa.core.models import EDGE_KINDS, RelationKind
from provisa.core.schema_org import (
    entity_relationship_edge_log,
    entity_relationship_edges,
    org_settings,
    registered_tables,
    relationships,
)
from provisa.entities.build import Grounding, _ident, _lit, row_key_sql, value_sql
from provisa.entities.graph import KEY_END, EdgeEnd, EdgeType, _links
from provisa.entities.model import MATCHED_ROLES, Entity, EntityRefused

if TYPE_CHECKING:
    from provisa.core.database import Connection
    from provisa.entities.runner import EntityStore

#: A decision's states (``entity_relationship_edges.state``).
PROPOSED, AUTO, ACCEPTED, REJECTED = "proposed", "auto", "accepted", "rejected"
#: A derived relationship's state (REQ-2371, amended 2026-12-02): its edges follow under its own
#: name (``own``); a unification waits for review (``review``, its edges under its own name
#: meanwhile); or its own name is taken by a type relating other entities (``conflict``, no edges).
OWN, REVIEW, CONFLICT = "own", "review", "conflict"
#: The states whose relationship yields edges: every one but a name conflict.
TYPED: frozenset[str] = frozenset({OWN, REVIEW, AUTO, ACCEPTED, REJECTED})
#: The prefix of an own type's inverse name (REQ-2371: a type carries one inverse name).
INVERSE_PREFIX = "INVERSE_OF_"


def referenced_end(
    sources: Iterable[Mapping[str, Any]],
    entity: str,
    table_id: int,
    column: str,
    rules: Mapping[tuple[str, str], list[str]],
) -> EdgeEnd | None:
    """The end a foreign key referencing ``column`` of table ``table_id`` resolves through, as a
    source of ``entity`` (``groundings.entity_sources`` rows): the column's own name or identifier
    grounding, matched as one; else, where the table holds a grounding of ``entity`` and
    ``column`` is its single-column key, the row the key locates (:data:`KEY_END`, REQ-2281
    amended 2026-12-02). None when the column resolves to no hub row of ``entity``."""
    mine = [s for s in sources if s["entity"] == entity and s["table_id"] == table_id]
    for s in mine:
        if s["column_name"] == column and s["role"] in MATCHED_ROLES:
            return EdgeEnd(
                table_name=s["table_name"],
                column_name=column,
                role=s["role"],
                key_space=s["key_space"],
                column_rules=tuple(rules.get((s["table_name"], column), [])),
            )
    if mine and tuple(mine[0]["key_columns"]) == (column,):
        return EdgeEnd(table_name=mine[0]["table_name"], column_name=column, role=KEY_END)
    return None


def row_key_columns(sources: Iterable[Mapping[str, Any]], entity: str, table_id: int) -> tuple:
    """The key columns locating ``entity``'s rows of table ``table_id`` (its source rows)."""
    keys = {
        tuple(s["key_columns"])
        for s in sources
        if s["entity"] == entity and s["table_id"] == table_id
    }
    [key] = keys  # one table has one key (groundings.table_keys)
    return key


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


@dataclass(frozen=True)
class Derived:
    """An association relationship whose ends resolve to entities, with the listed types that
    could unify it (``options``) and what follows: the type its edges carry (``edge_type``, a
    type's name or inverse name; None on a name conflict), its own type (``own``, None on a
    conflict) and its state (own, review, auto, accepted, rejected or conflict)."""

    relationship: Mapping[str, Any]
    row_entity: str
    end_entity: str
    options: tuple[str, ...]
    state: str
    edge_type: str | None = None
    decision: Decision | None = None
    own: EdgeType | None = None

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
    listed = list(sources)
    rows: set[str] = set()
    ends: set[str] = set()
    for s in listed:
        if s["table_id"] == rel["table_id"] and s["role"] in MATCHED_ROLES:
            rows.add(s["entity"])
        if s["table_id"] == rel["target_table_id"] and (
            referenced_end(listed, s["entity"], s["table_id"], rel["target_column"], {}) is not None
        ):
            ends.add(s["entity"])
    return sorted(rows), sorted(ends)


def own_name(rel: Mapping[str, Any]) -> str:
    """REQ-2371 (amended 2026-12-02): an association's own type name, the type Cypher serves the
    relationship under (``core.relationship_names.effective_cypher_type``: its alias, else the
    name its column and cardinality derive) in upper snake case."""
    from provisa.core.relationship_names import derive_cypher_alias
    from provisa.gql.label_map import _upper_snake

    alias = rel.get("alias")
    named = (
        alias if alias else derive_cypher_alias(str(rel["source_column"]), str(rel["cardinality"]))
    )
    return _upper_snake(named)


def own_type(rel: Mapping[str, Any], row_entity: str, end_entity: str) -> EdgeType:
    """The association's own type: its own name from the row's entity to the referenced one, with
    the inverse name ``INVERSE_OF_<NAME>``."""
    name = own_name(rel)
    return EdgeType(name, row_entity, end_entity, f"{INVERSE_PREFIX}{name}")


def _stated_as(t: EdgeType, name: str, row_entity: str, end_entity: str) -> bool:
    """Whether ``name`` states listed type ``t`` from ``row_entity`` to ``end_entity``: its name
    that way, or its inverse name the other way."""
    if name == t.name:
        return (t.from_entity, t.to_entity) == (row_entity, end_entity)
    if name == t.inverse_name:
        return (t.from_entity, t.to_entity) == (end_entity, row_entity)
    return False


def _resolve_own(
    rel: Mapping[str, Any], row_entity: str, end_entity: str, listed: list[EdgeType]
) -> EdgeType | None:
    """The type the association's own name states: the listed type it names the right way round,
    else its own type; None when a listed type relating other entities holds the name."""
    name = own_name(rel)
    for t in listed:
        if name in (t.name, t.inverse_name):
            return t if _stated_as(t, name, row_entity, end_entity) else None
    return own_type(rel, row_entity, end_entity)


def derive(
    rels: Iterable[Mapping[str, Any]],
    sources: Iterable[Mapping[str, Any]],
    types: Iterable[EdgeType],
    decisions: Mapping[str, Decision],
) -> list[Derived]:
    """Each association relationship of ``rels`` whose ends resolve to entities, with what
    follows (see the module docstring). ``rels`` are :func:`association_relationships` rows;
    ``types`` the optional closed list."""
    listed = list(types)
    held = list(sources)
    found: list[tuple[Mapping[str, Any], str, str, EdgeType | None]] = []
    for rel in rels:
        if RelationKind(rel["relation_kind"]) not in EDGE_KINDS:
            continue
        rows, ends = _ends(rel, held)
        pairs = [(a, b) for a in rows for b in ends]
        if not pairs:
            continue
        row_entity, end_entity = pairs[0]
        found.append(
            (rel, row_entity, end_entity, _resolve_own(rel, row_entity, end_entity, listed))
        )
    # One own name states one type: associations naming it between other entities conflict.
    ends_of: dict[str, set[tuple[str, str]]] = {}
    for _, a, b, own in found:
        if own is not None and own.inverse_name.startswith(INVERSE_PREFIX):
            ends_of.setdefault(own.name, set()).add((a, b))
    inverse_taken = {t.inverse_name for t in listed} | {t.name for t in listed}
    out: list[Derived] = []
    for rel, row_entity, end_entity, own in found:
        if own is not None and (
            len(ends_of.get(own.name, ())) > 1
            or (own not in listed and own.inverse_name in inverse_taken)
        ):
            own = None
        decision = decisions.get(str(rel["id"]))
        if own is None:
            out.append(Derived(rel, row_entity, end_entity, (), CONFLICT, None, decision))
            continue
        own_names = {own.name, own.inverse_name}
        options = tuple(o for o in connecting(listed, row_entity, end_entity) if o not in own_names)
        stated = own.name if _stated_as(own, own.name, row_entity, end_entity) else own.inverse_name
        state, edge_type = _follows(decision, options, stated)
        out.append(Derived(rel, row_entity, end_entity, options, state, edge_type, decision, own))
    return out


def _follows(decision: Decision | None, options: tuple[str, ...], own: str) -> tuple[str, str]:
    """A relationship's state and the type its edges carry, from its decision and the listed
    types that could unify it (``own``: the name its own type is stated by)."""
    if (
        decision is not None
        and decision.state in (AUTO, ACCEPTED)
        and decision.edge_type in options
    ):
        return decision.state, decision.edge_type
    if decision is not None and decision.state == REJECTED:
        return REJECTED, own
    return (REVIEW if options else OWN), own


def types_in_force(listed: Iterable[EdgeType], derived: Iterable[Derived]) -> list[EdgeType]:
    """REQ-2371 (amended 2026-12-02): the types edges are built and served under: the optional
    closed list and each association's own type that is not on it, by name."""
    out = {t.name: t for t in listed}
    for d in derived:
        if d.own is not None and d.own.name not in out and d.state in TYPED:
            out[d.own.name] = d.own
    return [out[n] for n in sorted(out)]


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
    """Each source row holding a key: its row key and the value its key resolves its end by: the
    referenced row's key, or the normalized value as the referenced column's grounding compares it
    (as the edge build reads it)."""
    fk = _ident(r.fk_column)
    read = (
        f"SELECT {row_key_sql(r.row_entity, r.table_name, r.row_columns)} AS row_key, "
        f"CAST({fk} AS TEXT) AS fk FROM {r.table_ref} WHERE {fk} IS NOT NULL"
    )
    if r.end.role == KEY_END:
        located = row_key_sql(r.end_entity.name, r.end.table_name, ["fk"])
        return f"SELECT row_key, {located} AS end_value FROM ({read}) r0"
    grounding = Grounding(
        domain_id="",
        table_name=r.end.table_name,
        table_ref="",
        column_name=r.end.column_name,
        role=r.end.role,
        key_space=r.end.key_space,
        column_rules=r.end.column_rules,
    )
    return (
        f"SELECT row_key, {value_sql(r.end_entity, grounding, 'fk')} AS end_value FROM ({read}) r0"
    )


def _end_links(r: Referencing) -> str:
    """The links resolving a referenced value: the row a key locates (its row key standing as the
    value), else the referenced column's role in its kind."""
    if r.end.role == KEY_END:
        return (
            f"SELECT row_key AS norm_value, hub_key, score "
            f"FROM ({_links(r.end_entity.name, r.end_links)}) l"
        )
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
        end = referenced_end(
            sources, d.end_entity, rel["target_table_id"], rel["target_column"], rules
        )
        assert end is not None  # derived only where the end resolves (_ends)
        hierarchical = any(
            t.hierarchical for t in types if {t.name, t.inverse_name} & set(d.options)
        )
        r = Referencing(
            table_name=str(rel["table_name"]),
            table_ref=await table_ref(dict(rel)),
            fk_column=str(rel["source_column"]),
            row_entity=d.row_entity,
            row_columns=row_key_columns(sources, d.row_entity, rel["table_id"]),
            end_entity=entities[d.end_entity],
            end=end,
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
            relationships.c.relation_kind.in_([k.value for k in EDGE_KINDS]),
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


async def in_force(conn: "Connection") -> list[EdgeType]:
    """The types edges are built and served under (:func:`types_in_force`)."""
    from provisa.entities import graph_store

    listed = await graph_store.list_types(conn)
    return types_in_force(listed, await derived_relationships(conn))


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
    """The model's guess: the listed type to unify the association under (an option), or None to
    keep its own name; and its confidence."""

    choice: str | None
    confidence: float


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
    "You unify relationships between entities in a data catalog under shared meanings. Answer "
    'with one JSON object only: {"type": <name or null>, "confidence": <number from 0 to 1>}.'
)


def guess_prompt(ask: GuessAsk) -> str:
    """What the model reads (REQ-2371, amended 2026-12-02): the association's name, its two
    entities, and the closed list (each type with its inverse), told to choose the option that
    states the same meaning as the association, or none to keep the association's own name."""
    listed = "\n".join(
        f"- {t.name} (from {t.from_entity} to {t.to_entity}; inverse {t.inverse_name})"
        for t in ask.types
    )
    choose = (
        "The relationship is an entity edge under its own name. Choose the one of these names "
        "that states the same meaning from the first entity's row to the second's, to unify it "
        f"under that type: {', '.join(ask.options)}; or null to keep its own name."
    )
    return (
        f"Relationship: {ask.relationship}\n"
        f"From a row of entity {ask.row_entity!r} to the {ask.end_entity!r} it references.\n"
        f"Relationship types:\n{listed or '(none)'}\n{choose}"
    )


def parse_guess(text: str, ask: GuessAsk) -> Guess:
    """The model's answer as a guess. Refused (ValueError) when it is no JSON object of a type
    and a confidence from 0 to 1."""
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
    return Guess(choice, float(confidence))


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
        "own_type": None if d.own is None else d.own.name,
        "own_inverse": None if d.own is None else d.own.inverse_name,
        "own_name": own_name(rel),
        "state": d.state,
        "edge_type": d.edge_type,
        "guess": None if g is None else g.guess,
        "confidence": None if g is None else g.guess_confidence,
        "guess_error": None if g is None else g.guess_error,
        "signals": None if g is None or g.signals is None else dict(g.signals),
        "score": None if g is None else g.score,
        "auto_undone": False if g is None else g.auto_undone,
        "reason": None if g is None else g.reason,
    }


def review(derived: Iterable[Derived], thresholds: Thresholds) -> dict[str, list[dict]]:
    """The entity relationship review (REQ-2371, amended 2026-12-02): ``items``, the proposed
    unifications waiting by score (unscored ones after), none below the floor, and the name
    conflicts (never hidden: they yield no edges until resolved); ``applied``, the automatic
    unifications a steward may undo; ``rejected``, the declined ones, reversible; and ``typed``,
    every relationship whose edges follow, under its own name or a listed type."""
    items, applied, rejected, typed = [], [], [], []
    for d in derived:
        row = _item(d)
        if d.state in TYPED:
            typed.append(row)
        if d.state == CONFLICT:
            items.append(row)
        elif d.state == REVIEW:
            score = row["score"]
            if score is not None and score < thresholds.floor:
                continue
            items.append(row)
        elif d.state == AUTO:
            applied.append(row)
        elif d.state == REJECTED:
            rejected.append(row)
    items.sort(key=lambda r: (r["score"] is None, -(r["score"] or 0.0), r["relationship_id"]))
    return {"items": items, "applied": applied, "rejected": rejected, "typed": typed}


def relationship_state(derived: Iterable[Derived], relationship_id: str) -> dict | None:
    """What one relationship yields: its derived row, None when it is no association whose ends
    resolve to entities."""
    for d in derived:
        if d.id == relationship_id:
            return _item(d)
    return None
