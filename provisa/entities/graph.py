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

TYPES. The list of entity relationship types is kept in the Entities domain like the entity tag's
closed list. Each type names its from and to entity (possibly the same), its inverse name
(``parent_of`` and ``child_of``), and whether it is hierarchical (acyclic, walked as a tree) and
transitive. A name and an inverse name share one namespace, so a declaration may name either.

DECLARATIONS. Edges come from declarations, not tags. A steward of a source domain declares that a
table states edges from column X to column Y: of one type, or -- where a column holds the
relationship kind (GLEIF level 2 relationship types) -- of the type each of its values maps to.
A value mapped to a type's inverse name states the edge the other way round.

EDGES. Each source domain keeps the edges it states in its own entity edge table: a from hub key,
a type, a to hub key, a score, an origin (declared, found or curated), its source domain and row,
and valid from and to. A key is the hub key of the column's value normalized by its entity's rules
(:func:`provisa.entities.build.hub_key_sql`), so an edge joins the hub row of that value. An
excluded edge, and every edge of an excluded hub entity, is never written. A hierarchical type
refuses a cycle by name (:func:`find_cycle`).
"""

# Requirements: REQ-2281

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from provisa.compiler.naming import entity_relationship_type
from provisa.entities.build import Exclusion, _alias_case, _ident, _in_list, _key, _lit, _create
from provisa.entities.model import Entity, EntityRefused
from provisa.entities.normalize import effective_rules, normalize_sql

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

_NAME = re.compile(r"^[a-z][a-z0-9_]*$")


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
        """The Cypher type its edges are served under (``parent_of`` is ``PARENT_OF``)."""
        return self.name.upper()


def _bad_name(name: str) -> EntityRefused | None:
    if _NAME.match(name):
        return None
    return EntityRefused(
        f"A relationship type's name is lower snake case (parent_of), not {name!r}",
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
            if name.upper() == entity_relationship_type(entity):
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


@dataclass(frozen=True)
class EdgeSource:
    """A declaration as an edge build reads it: its id, the table it reads (domain, registered
    name and SQL reference on the serving engine), its columns, its typings, and the formatting
    rules each column adds to its entity's."""

    id: int
    domain_id: str
    table_name: str
    table_ref: str
    from_column: str
    to_column: str
    typings: tuple[Typing, ...]
    kind_column: str | None = None
    valid_from_column: str | None = None
    valid_to_column: str | None = None
    column_rules: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    @property
    def source_ref(self) -> str:
        return f"{self.table_name}#{self.id}"

    @property
    def row_columns(self) -> tuple[str, ...]:
        """The columns its ``source_row`` joins, in order."""
        cols = (self.from_column, self.to_column)
        return cols if self.kind_column is None else (*cols, self.kind_column)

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


def _side(entity: Entity, column_rules: tuple[str, ...], raw: str) -> tuple[str, str]:
    """The normalized value of ``raw`` and the predicate that drops what it may not match."""
    rules = effective_rules(entity.rules, column_rules)
    return normalize_sql(raw, rules), (
        f" AND {{n}} NOT IN ({_in_list(entity.negative_aliases)})"
        if entity.negative_aliases
        else ""
    )


def _typing_edges(source: EdgeSource, typing: Typing, entities: Mapping[str, Entity]) -> str:
    """The edges ``source`` states under ``typing``, in the edge table's columns."""
    t = typing.type
    from_col, to_col = (
        (source.to_column, source.from_column)
        if typing.inverted
        else (source.from_column, source.to_column)
    )
    fe, te = entities[t.from_entity], entities[t.to_entity]
    fn, fneg = _side(fe, source.column_rules.get(from_col, ()), "fr")
    tn, tneg = _side(te, source.column_rules.get(to_col, ()), "tr")

    def dated(column: str | None) -> str:
        return (
            "CAST(NULL AS TIMESTAMP)" if column is None else f"CAST({_ident(column)} AS TIMESTAMP)"
        )

    where = ""
    if typing.kinds is not None:
        assert source.kind_column is not None
        where = f" WHERE CAST({_ident(source.kind_column)} AS TEXT) IN ({_in_list(typing.kinds)})"
    read = (
        f"SELECT CAST({_ident(from_col)} AS TEXT) AS fr, CAST({_ident(to_col)} AS TEXT) AS tr, "
        f"{row_sql(source.row_columns)} AS source_row, "
        f"{dated(source.valid_from_column)} AS valid_from, "
        f"{dated(source.valid_to_column)} AS valid_to FROM {source.table_ref}{where}"
    )
    normalized = f"SELECT {fn} AS fn, {tn} AS tn, source_row, valid_from, valid_to FROM ({read}) e0"
    keyed = (
        f"SELECT {_alias_case(fe, 'fn')} AS fk, {_alias_case(te, 'tn')} AS tk, source_row, "
        f"valid_from, valid_to FROM ({normalized}) e1 "
        f"WHERE fn IS NOT NULL AND tn IS NOT NULL"
        f"{fneg.format(n='fn')}{tneg.format(n='tn')}"
    )
    return (
        f"SELECT DISTINCT {_key(t.from_entity, 'fk')} AS from_key, {_lit(t.name)} AS type, "
        f"{_key(t.to_entity, 'tk')} AS to_key, CAST(1.0 AS DOUBLE PRECISION) AS score, "
        f"'declared' AS origin, {_lit(source.domain_id)} AS source_domain, "
        f"{_lit(source.table_name)} AS source_table, {_lit(source.source_ref)} AS source_ref, "
        f"source_row, valid_from, valid_to FROM ({keyed}) e2"
    )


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


def edge_select(
    sources: Iterable[EdgeSource],
    entities: Mapping[str, Entity],
    domain_id: str,
    *,
    exclusions: Iterable[EdgeExclusion] = (),
    hub_exclusions: Iterable[Exclusion] = (),
) -> str | None:
    """The SELECT computing domain ``domain_id``'s declared edges from its declarations, in the
    edge table's columns; None when the domain declares none. It reads the sources only, so the
    serving engine runs it wherever the edge table is written."""
    mine = [s for s in sources if s.domain_id == domain_id]
    if not mine:
        return None
    cols = ", ".join(name for name, _ in EDGE_COLUMNS)
    union = " UNION ALL ".join(
        _typing_edges(s, typing, entities) for s in mine for typing in s.typings
    )
    out = f"SELECT {cols} FROM ({union}) x"
    withheld = _withheld(domain_id, exclusions, hub_exclusions)
    return out if not withheld else f"{out} WHERE NOT ({withheld})"


def edge_store_statements(ref: str, fresh: str | None) -> list[str]:
    """Replace the declared edges of edge table ``ref`` with the rows ``fresh`` selects (None:
    none, as when the domain's last declaration is withdrawn). Edges of another origin stay."""
    out = [_create(ref, EDGE_COLUMNS), f"DELETE FROM {ref} WHERE origin = 'declared'"]
    if fresh is not None:
        cols = ", ".join(name for name, _ in EDGE_COLUMNS)
        out.append(f"INSERT INTO {ref} ({cols}) SELECT {cols} FROM ({fresh}) f")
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
