# Copyright (c) 2026 Kenneth Stott
# Canary: 4f1d7a62-93c8-4e05-b2a7-6c18e0d95b3a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-11-30): entities form a graph, its nodes hub rows and its edges typed
from a closed list.

TYPES. The closed list of entity relationship types is kept in the Entities domain. Each type names its from and to entity (possibly the same), its inverse name
(``PARENT_OF`` and ``CHILD_OF``), and whether it is hierarchical (acyclic, walked as a tree) and
transitive. A name and an inverse name share one namespace, so a declaration may name either.
REQ-2371 (amended 2026-12-02): names follow the Cypher convention for relationship types, an
upper snake case verb phrase read from the from entity to the to entity; the name is the Cypher
type its edges are served under, and the inverse name reads the same edges the other way round.

DECLARATIONS (amended 2026-12-01). An edge is declared on a registered relationship (a foreign
key such as customers.sub to customers.id) by a steward of its source table's domain, who maps it
to a type or its inverse, or -- where a column of the source table holds the relationship kind
(GLEIF level 2 relationship types) -- maps each kind value to a type on the list. A value mapped to
a type's inverse name states the edge the other way round.

EDGES. Each source domain keeps the edges it states in its own entity edge table: a from hub key,
a type, a to hub key, a score, an origin (declared, found or curated), its source domain and row,
and valid from and to. One end is the source row's hub row (through its entity's links of the
row); the other is the hub row of the value the foreign key holds: where it references its
table's key (declared or inferred) the value locates that row, whatever its column type, and the
row's hub row is the end (REQ-2281 amended 2026-12-02: rows are located by their table's key, and
there is no surrogate role); where it references a name or identifier grounding the value matches
as one. The referencing column needs no grounding. An edge
scores the product of its ends' link scores. An excluded edge, and every edge of an excluded hub
row, is never written. A hierarchical type refuses a cycle by name (:func:`find_cycle`).
"""

# Requirements: REQ-2281

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from provisa.compiler.naming import entity_relationship_type
from provisa.entities.build import (
    Exclusion,
    Grounding,
    _create,
    _ident,
    _in_list,
    _lit,
    row_key_sql,
    value_sql,
)
from provisa.entities.model import Entity, EntityRefused

#: An edge's origin: stated by a declaration, proposed by text scanning (REQ-2282), or curated.
ORIGINS: frozenset[str] = frozenset({"declared", "found", "curated"})

#: The columns of each domain's entity edge table.
EDGE_COLUMNS: tuple[tuple[str, str], ...] = (
    ("from_key", "TEXT"),
    ("type", "TEXT"),
    ("to_key", "TEXT"),
    ("score", "DOUBLE PRECISION"),
    ("origin", "TEXT"),
    ("source_domain", "TEXT"),
    ("source_table", "TEXT"),
    # The governance discriminator: which declaration stated the edge ("<table>#<id>").
    ("source_ref", "TEXT"),
    # The source row's from, to (and kind) values, joined by ROW_SEPARATOR.
    ("source_row", "TEXT"),
    ("valid_from", "TIMESTAMP"),
    ("valid_to", "TIMESTAMP"),
)

#: What joins a source row's values in ``source_row``: a character no identifier value holds.
ROW_SEPARATOR = "␟"

#: REQ-2371 (amended 2026-12-02): a type's name and inverse name, upper snake case (PARENT_OF).
TYPE_NAME = re.compile(r"^[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)*$")


@dataclass(frozen=True)
class EdgeType:
    """A relationship type on the closed list."""

    name: str
    from_entity: str
    to_entity: str
    inverse_name: str
    hierarchical: bool = False
    transitive: bool = False
    description: str | None = None

    @property
    def cypher_type(self) -> str:
        """The Cypher type its edges are served under: its name (REQ-2371)."""
        return self.name

    @property
    def inverse_cypher_type(self) -> str:
        """The Cypher type its edges are served under read the other way round: its inverse
        name (REQ-2371)."""
        return self.inverse_name


def _bad_name(name: str) -> EntityRefused | None:
    if TYPE_NAME.match(name):
        return None
    return EntityRefused(
        f"A relationship type's name is upper snake case (PARENT_OF), not {name!r}",
        "entity.edge_type_bad_name",
        name=name,
    )


def check_type(new: EdgeType, listed: Iterable[EdgeType], entities: Iterable[str]) -> None:
    """Refuse ``new`` by name when it may not join the list ``listed`` of an org whose entities
    are ``entities``."""
    for name in (new.name, new.inverse_name):
        refused = _bad_name(name)
        if refused is not None:
            raise refused
    if new.inverse_name == new.name:
        raise EntityRefused(
            f"Relationship type {new.name!r} needs an inverse name of its own",
            "entity.edge_type_inverse_same",
            name=new.name,
        )
    known = set(entities)
    for end in (new.from_entity, new.to_entity):
        if end not in known:
            raise EntityRefused(f"No entity {end!r}", "entity.not_found", name=end)
    if (new.hierarchical or new.transitive) and new.from_entity != new.to_entity:
        raise EntityRefused(
            f"Relationship type {new.name!r} is hierarchical or transitive, so it relates an "
            f"entity to itself; it relates {new.from_entity!r} to {new.to_entity!r}",
            "entity.edge_type_not_self",
            name=new.name,
        )
    taken: dict[str, str] = {}
    for t in listed:
        taken[t.name] = t.name
        taken[t.inverse_name] = t.name
    for name in (new.name, new.inverse_name):
        if name in taken:
            raise EntityRefused(
                f"{name!r} already names relationship type {taken[name]!r}",
                "entity.edge_type_name_taken",
                name=name,
                type=taken[name],
            )
    # An entity's generated relationship to its hub is served as IS_<ENTITY>.
    for name in (new.name, new.inverse_name):
        for entity in known:
            if name == entity_relationship_type(entity):
                raise EntityRefused(
                    f"{name!r} is the type entity {entity!r}'s sources are related to its hub by",
                    "entity.edge_type_name_taken",
                    name=name,
                    type=entity_relationship_type(entity),
                )


@dataclass(frozen=True)
class Typing:
    """One way a declaration types its edges: ``type`` stated from the declared from column to
    the declared to column, or the other way round (``inverted``: a value mapped to the type's
    inverse name), for the rows whose kind is one of ``kinds`` (None: every row)."""

    type: EdgeType
    inverted: bool
    kinds: tuple[str, ...] | None = None

    @property
    def from_column_entity(self) -> str:
        return self.type.to_entity if self.inverted else self.type.from_entity

    @property
    def to_column_entity(self) -> str:
        return self.type.from_entity if self.inverted else self.type.to_entity


def _by_name(types: Iterable[EdgeType]) -> dict[str, tuple[EdgeType, bool]]:
    out: dict[str, tuple[EdgeType, bool]] = {}
    for t in types:
        out[t.name] = (t, False)
        out[t.inverse_name] = (t, True)
    return out


def typings(
    *,
    edge_type: str | None,
    kind_column: str | None,
    kind_map: Mapping[str, str] | None,
    types: Iterable[EdgeType],
) -> list[Typing]:
    """The typings of a declaration of one type (``edge_type``) or of a kind column's values
    (``kind_column`` and ``kind_map``: value -> a type's name or inverse name). Refused by name
    when it names no type on the list, is both or neither, or relates its two columns' values as
    different entities by different values."""
    listed = _by_name(types)
    if (edge_type is None) == (kind_column is None):
        raise EntityRefused(
            "A declaration states one relationship type, or maps a kind column's values to types",
            "entity.edge_declaration_typing",
        )
    if kind_column is not None and not kind_map:
        raise EntityRefused(
            f"Kind column {kind_column!r} maps no value to a relationship type",
            "entity.edge_declaration_typing",
        )
    if kind_column is None and kind_map:
        raise EntityRefused(
            "A declaration of one relationship type maps no kind values",
            "entity.edge_declaration_typing",
        )
    named = {"": edge_type} if edge_type is not None else dict(kind_map or {})
    grouped: dict[tuple[str, bool], list[str]] = {}
    by_type: dict[str, EdgeType] = {}
    for value, name in sorted(named.items()):
        if name not in listed:
            raise EntityRefused(
                f"{name!r} is no relationship type on the list",
                "entity.edge_type_not_found",
                name=name,
            )
        t, inverted = listed[name]
        by_type[t.name] = t
        grouped.setdefault((t.name, inverted), []).append(value)
    out = [
        Typing(by_type[name], inverted, None if kind_column is None else tuple(values))
        for (name, inverted), values in sorted(grouped.items())
    ]
    ends = {(t.from_column_entity, t.to_column_entity) for t in out}
    if len(ends) > 1:
        raise EntityRefused(
            "Every type a declaration maps to relates its from column's values as one entity and "
            "its to column's as one entity: " + ", ".join(f"{f} -> {t}" for f, t in sorted(ends)),
            "entity.edge_declaration_mixed_entities",
        )
    return out


#: REQ-2281 (amended 2026-12-02): an end whose foreign key references its table's key: the value
#: locates the referenced row (``build.row_key_sql``), whose hub row is the end.
KEY_END = "key"


@dataclass(frozen=True)
class EdgeEnd:
    """The referenced end of a declaration: the column its foreign key references, with that
    column's grounding role and key space (its kind; None for a name), or :data:`KEY_END` where
    the column is its table's key, and the formatting rules the column adds. A foreign key's
    value resolves to the hub row the referenced column's value resolves to: a key locates its
    row, an identifier or name matches as one."""

    table_name: str
    column_name: str
    role: str
    key_space: str | None = None
    column_rules: tuple[str, ...] = ()


@dataclass(frozen=True)
class EdgeSource:
    """A declaration as an edge build reads it (REQ-2281, amended 2026-12-01): its id, the
    registered relationship's source table (domain, registered name, SQL reference on the serving
    engine), its foreign key column, the end the key references, its typings, and the source
    table's key columns (what locates the row: ``build.row_key_sql``, REQ-2281 amended
    2026-12-02).
    Each source row is the edge's row end; the referenced row is the other."""

    id: int | str
    domain_id: str
    table_name: str
    table_ref: str
    fk_column: str
    end: EdgeEnd
    typings: tuple[Typing, ...]
    row_columns: tuple[str, ...]
    kind_column: str | None = None
    valid_from_column: str | None = None
    valid_to_column: str | None = None

    @property
    def source_ref(self) -> str:
        return f"{self.table_name}#{self.id}"

    @property
    def stated_columns(self) -> tuple[str, ...]:
        """The columns its ``source_row`` joins, in order: the foreign key and the kind."""
        return (self.fk_column,) if self.kind_column is None else (self.fk_column, self.kind_column)

    @property
    def row_entity(self) -> str:
        """The entity each source row is (every typing's agrees: :func:`typings`)."""
        return self.typings[0].from_column_entity

    @property
    def end_entity(self) -> str:
        return self.typings[0].to_column_entity

    @property
    def type_names(self) -> set[str]:
        return {t.type.name for t in self.typings}


def row_sql(columns: Iterable[str], name_of=lambda c: c) -> str:
    """The ``source_row`` of a row: its ``columns`` (each as ``name_of`` names it) as text,
    joined by :data:`ROW_SEPARATOR`."""
    sep = f" || {_lit(ROW_SEPARATOR)} || "
    return sep.join(f"CAST({_ident(name_of(c))} AS TEXT)" for c in columns)


@dataclass(frozen=True)
class EdgeExclusion:
    """An active exclusion of an edge: in one domain, or in every domain (``domain_id`` None)."""

    edge_type: str
    from_key: str
    to_key: str
    domain_id: str | None = None


#: The columns of each domain's edge observation table: each declared source row, keyed as its
#: entity keys it, with the normalized value its foreign key holds, its kind and validity.
EDGE_OBS_COLUMNS: tuple[tuple[str, str], ...] = (
    ("source_ref", "TEXT"),
    ("source_table", "TEXT"),
    ("row_key", "TEXT"),
    ("end_value", "TEXT"),
    ("kind", "TEXT"),
    ("source_row", "TEXT"),
    ("valid_from", "TIMESTAMP"),
    ("valid_to", "TIMESTAMP"),
)


def _dated(column: str | None) -> str:
    return "CAST(NULL AS TIMESTAMP)" if column is None else f"CAST({_ident(column)} AS TIMESTAMP)"


def _end_value(source: EdgeSource, entities: Mapping[str, Entity]) -> str:
    """The SQL of the value the foreign key ``fk`` (as text) resolves its end by: the referenced
    row's key (:data:`KEY_END`), else the value normalized as the referenced column's role
    compares it."""
    end = source.end
    target = entities[source.end_entity]
    if end.role == KEY_END:
        return f"CASE WHEN fk IS NULL THEN NULL ELSE {row_key_sql(target.name, end.table_name, ['fk'])} END"
    grounding = Grounding(
        domain_id=source.domain_id,
        table_name=end.table_name,
        table_ref="",
        column_name=end.column_name,
        role=end.role,
        key_space=end.key_space,
        column_rules=end.column_rules,
    )
    return value_sql(target, grounding, "fk")


def _source_observations(source: EdgeSource, entities: Mapping[str, Entity]) -> str:
    kind = (
        "CAST(NULL AS TEXT)"
        if source.kind_column is None
        else f"CAST({_ident(source.kind_column)} AS TEXT)"
    )
    read = (
        f"SELECT {row_key_sql(source.row_entity, source.table_name, source.row_columns)} AS row_key, "
        f"CAST({_ident(source.fk_column)} AS TEXT) AS fk, {kind} AS kind, "
        f"{row_sql(source.stated_columns)} AS source_row, "
        f"{_dated(source.valid_from_column)} AS valid_from, "
        f"{_dated(source.valid_to_column)} AS valid_to FROM {source.table_ref}"
    )
    return (
        f"SELECT DISTINCT {_lit(source.source_ref)} AS source_ref, "
        f"{_lit(source.table_name)} AS source_table, row_key, end_value, kind, source_row, "
        f"valid_from, valid_to FROM (SELECT row_key, {_end_value(source, entities)} "
        f"AS end_value, kind, source_row, valid_from, valid_to FROM ({read}) e0) e1 "
        "WHERE end_value IS NOT NULL"
    )


def edge_observation_select(
    sources: Iterable[EdgeSource], entities: Mapping[str, Entity], domain_id: str
) -> str | None:
    """The SELECT computing domain ``domain_id``'s edge observations from its declarations; None
    when the domain declares none. It reads the sources only, so the serving engine runs it
    wherever the store is."""
    mine = [s for s in sources if s.domain_id == domain_id]
    if not mine:
        return None
    cols = ", ".join(name for name, _ in EDGE_OBS_COLUMNS)
    union = " UNION ALL ".join(_source_observations(s, entities) for s in mine)
    return f"SELECT {cols} FROM ({union}) x"


def edge_observation_store_statements(ref: str, fresh: str | None) -> list[str]:
    """Replace edge observation table ``ref``'s rows with those ``fresh`` selects (None: none)."""
    cols = ", ".join(name for name, _ in EDGE_OBS_COLUMNS)
    out = [_create(ref, EDGE_OBS_COLUMNS), f"DELETE FROM {ref}"]
    if fresh is not None:
        out.append(f"INSERT INTO {ref} ({cols}) SELECT {cols} FROM ({fresh}) f")
    return out


def _withheld(
    domain_id: str, exclusions: Iterable[EdgeExclusion], hubs: Iterable[Exclusion]
) -> str:
    """The edges of domain ``domain_id`` the exclusions withhold, as a predicate, or ''."""
    parts: list[str] = []
    whole = sorted({e.hub_key for e in hubs if e.whole_entity})
    if whole:
        listed = _in_list(whole)
        parts.append(f"from_key IN ({listed}) OR to_key IN ({listed})")
    for e in exclusions:
        if e.domain_id is not None and e.domain_id != domain_id:
            continue
        parts.append(
            f"(type = {_lit(e.edge_type)} AND from_key = {_lit(e.from_key)} "
            f"AND to_key = {_lit(e.to_key)})"
        )
    return " OR ".join(parts)


def _links(entity: str, link_refs: Iterable[str]) -> str:
    """The links of ``entity`` that resolve a row (an exact or name match), across ``link_refs``."""
    return " UNION ALL ".join(
        f"SELECT row_key, hub_key, role, key_space, norm_value, score FROM {ref} "
        f"WHERE entity = {_lit(entity)} AND match IN ('exact', 'name')"
        for ref in sorted(set(link_refs))
    )


def _typing_edges(
    source: EdgeSource, typing: Typing, obs_ref: str, link_refs: Mapping[str, list[str]]
) -> str:
    """The edges ``source`` states under ``typing``: each source row's hub row (through its
    entity's links of the row) to the hub row of the value its foreign key holds (the row it
    locates by its key, or through the referenced column's role in its kind), the other way round
    where ``typing`` is inverted. An edge scores the product of the two ends' link scores."""
    end = source.end
    if end.role == KEY_END:
        end_on = "t.row_key = e.end_value"
    else:
        space = (
            "t.key_space IS NULL"
            if end.key_space is None
            else f"t.key_space = {_lit(end.key_space)}"
        )
        end_on = f"t.role = {_lit(end.role)} AND {space} AND t.norm_value = e.end_value"
    row_hub, end_hub = "f.hub_key", "t.hub_key"
    from_key, to_key = (end_hub, row_hub) if typing.inverted else (row_hub, end_hub)
    kinds = "" if typing.kinds is None else f" AND e.kind IN ({_in_list(typing.kinds)})"
    return (
        f"SELECT DISTINCT {from_key} AS from_key, {_lit(typing.type.name)} AS type, "
        f"{to_key} AS to_key, CAST(f.score * t.score AS DOUBLE PRECISION) AS score, "
        f"'declared' AS origin, {_lit(source.domain_id)} AS source_domain, "
        f"e.source_table, e.source_ref, e.source_row, e.valid_from, e.valid_to "
        f"FROM {obs_ref} e "
        f"JOIN ({_links(source.row_entity, link_refs[source.row_entity])}) f "
        "ON f.row_key = e.row_key "
        f"JOIN ({_links(source.end_entity, link_refs[source.end_entity])}) t "
        f"ON {end_on} "
        f"WHERE e.source_ref = {_lit(source.source_ref)}{kinds}"
    )


def edge_statements(
    sources: Iterable[EdgeSource],
    domain_id: str,
    *,
    edge_ref: str,
    obs_ref: str,
    link_refs: Mapping[str, list[str]],
    exclusions: Iterable[EdgeExclusion] = (),
    hub_exclusions: Iterable[Exclusion] = (),
) -> list[str]:
    """Replace the declared edges of domain ``domain_id``'s edge table ``edge_ref`` with those its
    declarations state, read from its edge observations ``obs_ref`` and the link tables
    ``link_refs`` (by entity) of the store. Edges of another origin stay; an excluded edge, and
    every edge of an excluded hub row, is never written."""
    cols = ", ".join(name for name, _ in EDGE_COLUMNS)
    out = [_create(edge_ref, EDGE_COLUMNS), f"DELETE FROM {edge_ref} WHERE origin = 'declared'"]
    mine = [s for s in sources if s.domain_id == domain_id]
    parts = [
        _typing_edges(s, typing, obs_ref, link_refs)
        for s in mine
        for typing in s.typings
        if link_refs.get(s.row_entity) and link_refs.get(s.end_entity)
    ]
    if not parts:
        return out
    select = f"SELECT {cols} FROM ({' UNION ALL '.join(parts)}) x"
    withheld = _withheld(domain_id, exclusions, hub_exclusions)
    if withheld:
        select = f"{select} WHERE NOT ({withheld})"
    out.append(f"INSERT INTO {edge_ref} ({cols}) {select}")
    return out


def edge_pairs_sql(refs: Iterable[str], type_name: str) -> str:
    """Every (from, to) key pair of type ``type_name`` across the edge tables ``refs``."""
    return " UNION ".join(
        f"SELECT from_key, to_key FROM {ref} WHERE type = {_lit(type_name)}" for ref in refs
    )


def find_cycle(pairs: Iterable[tuple[str, str]]) -> list[str] | None:
    """A cycle among the directed edges ``pairs``, as the keys it walks (first repeated last), or
    None when they are acyclic."""
    graph: dict[str, list[str]] = {}
    for a, b in pairs:
        graph.setdefault(a, []).append(b)
        graph.setdefault(b, [])
    state: dict[str, int] = {}  # 1: on the walk, 2: done
    for root in sorted(graph):
        if root in state:
            continue
        walk: list[str] = [root]
        stack = [iter(sorted(graph[root]))]
        state[root] = 1
        while stack:
            nxt = next(stack[-1], None)
            if nxt is None:
                state[walk.pop()] = 2
                stack.pop()
                continue
            seen = state.get(nxt)
            if seen == 1:
                return [*walk[walk.index(nxt) :], nxt]
            if seen is None:
                state[nxt] = 1
                walk.append(nxt)
                stack.append(iter(sorted(graph[nxt])))
    return None


class EdgeCycle(EntityRefused):
    """A hierarchical type's edges form a cycle: refused by the type's name and the keys of the
    cycle."""

    def __init__(self, type_name: str, cycle: list[str]) -> None:
        super().__init__(
            f"Relationship type {type_name!r} is hierarchical, and its edges form a cycle: "
            + " -> ".join(cycle),
            "entity.edge_cycle",
            type=type_name,
            cycle=" -> ".join(cycle),
        )
