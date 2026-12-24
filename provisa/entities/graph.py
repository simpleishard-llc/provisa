# Copyright (c) 2026 Kenneth Stott
# Canary: 4f1d7a62-93c8-4e05-b2a7-6c18e0d95b3a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-11-30): entities form a graph, its nodes hub rows and its edges typed.

TYPES. REQ-2281 (amended 2026-12-23, TABLE RELATIONSHIPS ARE THE ENTITY EDGES): an edge's type is
the related or hierarchical table relationship between the two entities
(:mod:`provisa.entities.edge_derivation`), under the name the relationship is served under: a
Cypher relationship type read from the from entity to the to entity. A hierarchical relationship's,
or one a PART_OF term edge covers, is hierarchical (transitive and acyclic). The closed list of
entity relationship types, with its inverse names, is retired (REQ-2281 rule 11).

DECLARATIONS. A registered relationship (a foreign key such as customers.sub to customers.id)
states edges from its source end to its target end: from the row's end to the referenced end, or the
other way round where the relationship is declared from the referenced end (``Typing.inverted``).

EDGES. Each source domain keeps the edges it states in its own entity edge table: a from hub key,
a type, a to hub key, a score, an origin (declared, found or curated), its source domain and row,
and valid from and to. One end is the source row's hub row (through its entity's links of the
row); the other is the hub row of the value the foreign key holds: where it references its
table's key (declared or inferred) the value locates that row, whatever its column type, and the
row's hub row is the end (REQ-2281 amended 2026-12-02: rows are located by their table's key, and
there is no surrogate role); where it references a name or identifier grounding the value matches
as one. The referencing column needs no grounding. An edge
scores the product of its ends' link scores. An excluded edge, and every edge of an excluded hub
row, is never written. A junction-backed relationship (REQ-2281 rule 4) states one edge per row of
its junction table (:class:`JunctionEnd`): both ends are referenced values, the row's identity is
its key, and parallel edges between two hub rows are kept. A hierarchical type refuses a cycle by name (:func:`find_cycle`).

MENTIONS (rule 13). A document is an entity like any other, grounded on the table that holds it. A
mention the text scanner found in a document's text is an edge of the reserved type
:data:`MENTIONS` from the document's hub row to the hub row it names, with origin ``found`` and the
mention's score, span and spelling (:class:`MentionSource`, :func:`mention_statements`). It comes
from no table relationship.
"""

# Requirements: REQ-2281

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass

from sqlglot import exp

from provisa.entities.build import Exclusion
from provisa.entities.model import Entity, EntityRefused
from provisa.entities.sql_tree import (
    aliased,
    and_all,
    cast,
    col,
    concat,
    create_table,
    delete,
    derived,
    eq,
    func,
    in_list,
    insert,
    join,
    lit,
    matched_name,
    names,
    neq,
    null_of,
    or_all,
    query,
    quoted_col,
    row_key_expr,
    select,
    table_as,
    union,
    union_all,
    value_expr,
)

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
    # REQ-2281 rule 13: a MENTIONS edge's attributes beside its score (NULL on every other edge):
    # the character offsets the mention starts and ends at in its text ("12-25"), and its spelling.
    ("span", "TEXT"),
    ("spelling", "TEXT"),
)
#: The columns a declared edge fills: every one but a mention's own.
DECLARED_COLUMNS = tuple(c for c in EDGE_COLUMNS if c[0] not in ("span", "spelling"))

#: REQ-2281 rule 13: the reserved type of the edge from a document entity's hub row to the hub row
#: its text mentions: the one entity edge type no table relationship states.
MENTIONS = "MENTIONS"

#: What joins a source row's values in ``source_row``: a character no identifier value holds.
ROW_SEPARATOR = "␟"


@dataclass(frozen=True)
class EdgeType:
    """A relationship type entity edges are built and served under, between one pair of entities:
    the name of the table relationship stating them (:mod:`provisa.entities.edge_derivation`). One
    name may type edges between several pairs; a type is its name and its two entities.
    ``hierarchical``: a hierarchical relationship's, or one a PART_OF term edge covers."""

    name: str
    from_entity: str
    to_entity: str
    hierarchical: bool = False

    @property
    def cypher_type(self) -> str:
        """The Cypher type its edges are served under: its name (REQ-2281 rule 3)."""
        return self.name


@dataclass(frozen=True)
class Typing:
    """One way a declaration types its edges: ``type`` stated from the declared from column to
    the declared to column, or the other way round (``inverted``: the type reads from the referenced
    end to the row's end), for the rows whose kind is one of ``kinds`` (None: every row)."""

    type: EdgeType
    inverted: bool
    kinds: tuple[str, ...] | None = None

    @property
    def from_column_entity(self) -> str:
        return self.type.to_entity if self.inverted else self.type.from_entity

    @property
    def to_column_entity(self) -> str:
        return self.type.from_entity if self.inverted else self.type.to_entity


def typings(
    *,
    edge_type: str | None,
    kind_column: str | None,
    kind_map: Mapping[str, str] | None,
    types: Iterable[EdgeType],
) -> list[Typing]:
    """The typings of a declaration of one type (``edge_type``) or of a kind column's values
    (``kind_column`` and ``kind_map``: value -> a type's name), each stated from the declared from
    column to the declared to column. Refused by name when it names no type of ``types``, is both
    or neither, or relates its two columns' values as different entities by different values."""
    listed = {t.name: (t, False) for t in types}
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
#: locates the referenced row (``sql_tree.row_key_expr``), whose hub row is the end.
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
class JunctionEnd:
    """REQ-2281 rule 4: the first end of a junction table's rows (JUNCTION ENDS COME FROM THE
    RELATIONSHIP): the column referring to it, the end it refers to, and the junction's key
    columns, which tell its rows -- each one edge -- apart."""

    fk_column: str
    end: EdgeEnd
    key_columns: tuple[str, ...]


@dataclass(frozen=True)
class EdgeSource:
    """A declaration as an edge build reads it (REQ-2281, amended 2026-12-01): its id, the
    registered relationship's source table (domain, registered name, the table node the serving
    engine reads it by: ``EngineRuntime.read_table``, REQ-913), its foreign key column, the end the
    key references, its typings, and the source table's key columns (what locates the row:
    ``sql_tree.row_key_expr``, REQ-2281 amended 2026-12-02).
    Each source row is the edge's row end; the referenced row is the other. Where ``junction`` is
    set the source table is a junction: each of its rows is an edge, from the row
    ``junction`` refers to."""

    id: int | str
    domain_id: str
    table_name: str
    table_ref: exp.Table
    fk_column: str
    end: EdgeEnd
    typings: tuple[Typing, ...]
    row_columns: tuple[str, ...]
    kind_column: str | None = None
    valid_from_column: str | None = None
    valid_to_column: str | None = None
    junction: JunctionEnd | None = None

    @property
    def source_ref(self) -> str:
        return f"{self.table_name}#{self.id}"

    @property
    def stated_columns(self) -> tuple[str, ...]:
        """The columns its ``source_row`` joins, in order: the foreign key and the kind; a
        junction's two referring columns, its kind and its key."""
        stated = (
            (self.fk_column,) if self.kind_column is None else (self.fk_column, self.kind_column)
        )
        if self.junction is None:
            return stated
        return tuple(dict.fromkeys([self.junction.fk_column, *stated, *self.junction.key_columns]))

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


def row_expr(columns: Iterable[str], name_of: Callable[[str], str] = lambda c: c) -> exp.Expr:
    """The ``source_row`` of a row: its ``columns`` (each as ``name_of`` names it) as text,
    joined by :data:`ROW_SEPARATOR`."""
    parts: list[exp.Expr] = []
    for c in columns:
        if parts:
            parts.append(lit(ROW_SEPARATOR))
        parts.append(cast(quoted_col(name_of(c)), "TEXT"))
    return concat(parts)


@dataclass(frozen=True)
class EdgeExclusion:
    """An active exclusion of an edge: in one domain, or in every domain (``domain_id`` None)."""

    edge_type: str
    from_key: str
    to_key: str
    domain_id: str | None = None


#: The columns of each domain's edge observation table: each declared source row, keyed as its
#: entity keys it (a junction row: the value locating its first end, as ``end_value`` does its
#: other), with the normalized value its foreign key holds, its kind and validity.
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

#: The columns an observation carries through each step of its read, after its row key.
_CARRIED = ("kind", "source_row", "valid_from", "valid_to")


def _dated(column: str | None) -> exp.Expr:
    return null_of("TIMESTAMP") if column is None else cast(quoted_col(column), "TIMESTAMP")


def _end_value(end: EdgeEnd, target: Entity, fk: str) -> exp.Expr:
    """The value the foreign key ``fk`` (as text) resolves its end of entity ``target`` by: the
    referenced row's key (:data:`KEY_END`), else the value normalized as the referenced column's
    role compares it."""
    if end.role == KEY_END:
        return exp.Case(
            ifs=[exp.If(this=exp.Is(this=col(fk), expression=exp.Null()), true=exp.Null())],
            default=row_key_expr(target.name, end.table_name, [fk]),
        )
    return value_expr(target, end.role, end.key_space, end.column_rules, col(fk))


def _source_observations(source: EdgeSource, entities: Mapping[str, Entity]) -> exp.Select:
    kind = (
        null_of("TEXT")
        if source.kind_column is None
        else cast(quoted_col(source.kind_column), "TEXT")
    )
    junction = source.junction
    # REQ-2281 rule 4: a junction row is no row of an entity; its first end is resolved as its
    # other is, by the value its column refers to.
    first = (
        aliased(row_key_expr(source.row_entity, source.table_name, source.row_columns), "row_key")
        if junction is None
        else aliased(cast(quoted_col(junction.fk_column), "TEXT"), "near_fk")
    )
    row_key = (
        col("row_key")
        if junction is None
        else aliased(_end_value(junction.end, entities[source.row_entity], "near_fk"), "row_key")
    )
    resolves: exp.Expr = exp.Is(this=col("end_value"), expression=exp.Null(), negate=True)
    if junction is not None:
        both = [exp.Is(this=col("row_key"), expression=exp.Null(), negate=True), resolves]
        resolves = and_all(both)
    read = select(
        [
            first,
            aliased(cast(quoted_col(source.fk_column), "TEXT"), "fk"),
            aliased(kind, "kind"),
            aliased(row_expr(source.stated_columns), "source_row"),
            aliased(_dated(source.valid_from_column), "valid_from"),
            aliased(_dated(source.valid_to_column), "valid_to"),
        ],
        source.table_ref.copy(),
    )
    resolved = select(
        [
            row_key,
            aliased(_end_value(source.end, entities[source.end_entity], "fk"), "end_value"),
            *(col(c) for c in _CARRIED),
        ],
        derived(read, "e0"),
    )
    return select(
        [
            aliased(lit(source.source_ref), "source_ref"),
            aliased(lit(source.table_name), "source_table"),
            col("row_key"),
            col("end_value"),
            *(col(c) for c in _CARRIED),
        ],
        derived(resolved, "e1"),
        where=resolves,
        distinct=True,
    )


@dataclass(frozen=True)
class MentionSource:
    """REQ-2281 rule 13: a scanned text column whose rows are ``row_entity``'s documents: the
    text's table (domain, registered name, the node the serving engine reads it by) and column,
    and how a row of it keys its document: the columns ``row_columns`` of the text's table,
    standing for the key of ``row_table`` (the text's own table, or a domain's library documents
    table, which a section names its document in by ``document_id``)."""

    domain_id: str
    table_name: str
    table_ref: exp.Table
    text_column: str
    row_entity: str
    row_table: str
    row_columns: tuple[str, ...]

    @property
    def source_ref(self) -> str:
        """Its edges' ``source_ref``, in a declaration's form (``<table>#<id>``)."""
        return f"{self.table_name}#{self.text_column}"

    @property
    def mention_ref(self) -> str:
        """The ``source_ref`` the scanner records its mentions under (``ScanTarget``)."""
        return f"{self.table_name}.{self.text_column}"


def _mention_observations(source: MentionSource) -> exp.Select:
    """Each document row holding a text: its row key, and its text (``source_row``) with the key
    the scanner keeps the text's mentions by (``end_value``: ``text.mentions.mention_key``)."""
    read = select(
        [
            aliased(
                row_key_expr(source.row_entity, source.row_table, source.row_columns), "row_key"
            ),
            aliased(cast(quoted_col(source.text_column), "TEXT"), "source_row"),
        ],
        source.table_ref.copy(),
    )
    return select(
        [
            aliased(lit(source.source_ref), "source_ref"),
            aliased(lit(source.table_name), "source_table"),
            col("row_key"),
            aliased(func("md5", col("source_row")), "end_value"),
            aliased(null_of("TEXT"), "kind"),
            col("source_row"),
            aliased(null_of("TIMESTAMP"), "valid_from"),
            aliased(null_of("TIMESTAMP"), "valid_to"),
        ],
        derived(read, "e0"),
        where=exp.Is(this=col("source_row"), expression=exp.Null(), negate=True),
        distinct=True,
    )


def edge_observation_select(
    sources: Iterable[EdgeSource],
    entities: Mapping[str, Entity],
    domain_id: str,
    mentions: Iterable[MentionSource] = (),
) -> exp.Select | None:
    """The SELECT computing domain ``domain_id``'s edge observations from its declarations and its
    document texts (``mentions``); None when the domain has neither. It reads the sources only, so
    the serving engine runs it wherever the store is."""
    mine = [
        *(_source_observations(s, entities) for s in sources if s.domain_id == domain_id),
        *(_mention_observations(m) for m in mentions if m.domain_id == domain_id),
    ]
    if not mine:
        return None
    union = union_all(mine)
    return select(names(EDGE_OBS_COLUMNS), derived(union, "x"))


def edge_observation_store_statements(table: exp.Table, fresh: exp.Query | None) -> list[exp.Expr]:
    """Replace edge observation table ``table``'s rows with those ``fresh`` selects (None: none)."""
    out: list[exp.Expr] = [create_table(table.copy(), EDGE_OBS_COLUMNS), delete(table.copy())]
    if fresh is not None:
        rows = select(names(EDGE_OBS_COLUMNS), derived(fresh, "f"))
        out.append(insert(table.copy(), EDGE_OBS_COLUMNS, rows))
    return out


def _withheld(
    domain_id: str, exclusions: Iterable[EdgeExclusion], hubs: Iterable[Exclusion]
) -> exp.Expr | None:
    """The edges of domain ``domain_id`` the exclusions withhold, as a predicate, or None."""
    parts: list[exp.Expr] = []
    whole = sorted({e.hub_key for e in hubs if e.whole_entity})
    if whole:
        parts.append(in_list(col("from_key"), whole))
        parts.append(in_list(col("to_key"), whole))
    for e in exclusions:
        if e.domain_id is not None and e.domain_id != domain_id:
            continue
        parts.append(
            exp.Paren(
                this=and_all(
                    [
                        eq(col("type"), lit(e.edge_type)),
                        eq(col("from_key"), lit(e.from_key)),
                        eq(col("to_key"), lit(e.to_key)),
                    ]
                )
            )
        )
    return or_all(parts) if parts else None


#: The columns of a link an edge reads.
_LINK_COLUMNS = ("row_key", "hub_key", "role", "key_space", "norm_value", "score")


def _table_order(table: exp.Table) -> tuple[str, ...]:
    return tuple(part.name for part in table.parts)


def _links(entity: str, link_tables: Iterable[exp.Table], row_keys: exp.Table) -> exp.Query:
    """The links of ``entity`` that resolve a row (an exact or name match), across
    ``link_tables``, each with its row's locator, which an edge's observations know the row by, in
    place of its key (REQ-2394; ``row_keys``: the entity's, ``build.ROW_KEY_COLUMNS``)."""
    resolving = and_all(
        [
            eq(col("entity"), lit(entity)),
            exp.In(this=col("match"), expressions=[lit("exact"), lit("name")]),
        ]
    )
    linked = union_all(
        [
            select([col(c) for c in _LINK_COLUMNS], table.copy(), where=resolving.copy())
            for table in sorted(set(link_tables), key=_table_order)
        ]
    )
    return query(
        [aliased(col("locator", "r") if c == "row_key" else col(c, "l"), c) for c in _LINK_COLUMNS],
        derived(linked, "l"),
        joins=[join(table_as(row_keys.copy(), "r"), eq(col("row_key", "r"), col("row_key", "l")))],
    )


def _matched_links(entity: Entity, links: exp.Query, alias_tables: list[exp.Table]) -> exp.Query:
    """``links`` with, beside each name's link, one of the name an alias matches it as, where that
    is another: the steward's of ``entity``, then the one its column aliases and alias lists give
    (``alias_tables``: each domain's column alias table), as the build matched it
    (``build.Resolution._column_aliases``). REQ-2281 (amended 2026-12-23): a link records its row's
    own value alone, so a foreign key holding the name an alias stands for finds its row here, and
    the edge it states holds neither."""
    if not entity.aliases and not alias_tables:
        return links
    named = select(
        [
            *(col(c) for c in _LINK_COLUMNS),
            aliased(matched_name(entity, col("norm_value")), "stood_for"),
        ],
        derived(links.copy(), "k"),
        where=eq(col("role"), lit("name")),
    )
    matched: exp.Expr = col("stood_for", "n")
    joins: list[exp.Join] = []
    if alias_tables:
        listed = union_all(
            [
                select(
                    [col("alias"), col("canonical")],
                    table.copy(),
                    # One that maps to two names resolves to neither.
                    where=and_all(
                        [eq(col("entity"), lit(entity.name)), eq(col("conflict"), exp.false())]
                    ),
                )
                for table in sorted(set(alias_tables), key=_table_order)
            ]
        )
        # One row an alias, however many columns and domains list it: none multiplies an edge.
        one = query(
            [col("alias"), aliased(func("min", col("canonical")), "canonical")],
            derived(listed, "a"),
            group=[col("alias")],
        )
        joins = [join(derived(one, "p"), eq(col("alias", "p"), col("stood_for", "n")), side="LEFT")]
        matched = func("coalesce", col("canonical", "p"), matched)
    others = query(
        [aliased(matched, c) if c == "norm_value" else col(c, "n") for c in _LINK_COLUMNS],
        derived(named, "n"),
        joins=joins,
        where=neq(matched.copy(), col("norm_value", "n")),
    )
    return union_all([links, others])


def _located(end: EdgeEnd, entity: Entity, links: str, value: str) -> exp.Expr:
    """The links ``links`` of the row of ``entity`` a foreign key's value ``value`` (an
    observation's) refers to: by the row's key, or through the referenced column's role in its
    kind, a name as the one a steward's alias says it stands for."""
    if end.role == KEY_END:
        return eq(col("row_key", links), col(value, "e"))
    space = (
        exp.Is(this=col("key_space", links), expression=exp.Null())
        if end.key_space is None
        else eq(col("key_space", links), lit(end.key_space))
    )
    return and_all(
        [
            eq(col("role", links), lit(end.role)),
            space,
            eq(
                col("norm_value", links),
                matched_name(entity, col(value, "e")) if end.role == "name" else col(value, "e"),
            ),
        ]
    )


def _typing_edges(
    source: EdgeSource,
    typing: Typing,
    obs_table: exp.Table,
    link_tables: Mapping[str, list[exp.Table]],
    row_keys: Mapping[str, exp.Table],
    entities: Mapping[str, Entity],
    alias_tables: Mapping[str, list[exp.Table]],
) -> exp.Select:
    """The edges ``source`` states under ``typing``: each source row's hub row (through its
    entity's links of the row) to the hub row of the value its foreign key holds (the row it
    locates by its key, or through the referenced column's role in its kind), the other way round
    where ``typing`` is inverted. An edge scores the product of the two ends' link scores. A
    junction's first end is located as its other is, and each of its rows is one edge between two
    hub rows however many links resolve them (REQ-2281 rule 4), scored by the best."""
    junction = source.junction
    end_on = _located(source.end, entities[source.end_entity], "t", "end_value")
    near_on = (
        eq(col("row_key", "f"), col("row_key", "e"))
        if junction is None
        else _located(junction.end, entities[source.row_entity], "f", "row_key")
    )

    def links(name: str, end: EdgeEnd | None) -> exp.Query:
        """The links of entity ``name`` its ``end`` is found among (None: by its row's key)."""
        own = _links(name, link_tables[name], row_keys[name])
        if end is None or end.role != "name":
            return own
        return _matched_links(entities[name], own, alias_tables.get(name, []))

    row_hub, end_hub = col("hub_key", "f"), col("hub_key", "t")
    from_key, to_key = (end_hub, row_hub) if typing.inverted else (row_hub, end_hub)
    where: exp.Expr = eq(col("source_ref", "e"), lit(source.source_ref))
    if typing.kinds is not None:
        where = and_all([where, in_list(col("kind", "e"), typing.kinds)])
    observations = obs_table.copy()
    observations.set("alias", exp.TableAlias(this=exp.to_identifier("e")))
    score: exp.Expr = exp.Mul(this=col("score", "f"), expression=col("score", "t"))
    if junction is not None:
        score = func("max", score)
    stated = [
        col(c, "e") for c in ("source_table", "source_ref", "source_row", "valid_from", "valid_to")
    ]
    edges = select(
        [
            aliased(from_key, "from_key"),
            aliased(lit(typing.type.name), "type"),
            aliased(to_key, "to_key"),
            aliased(cast(score, "DOUBLE PRECISION"), "score"),
            aliased(lit("declared"), "origin"),
            aliased(lit(source.domain_id), "source_domain"),
            *stated,
        ],
        observations,
        joins=[
            (
                derived(links(source.row_entity, None if junction is None else junction.end), "f"),
                near_on,
            ),
            (derived(links(source.end_entity, source.end), "t"), end_on),
        ],
        where=where,
        distinct=junction is None,
    )
    if junction is not None:
        keys = [from_key, to_key, *stated]
        edges.set("group", exp.Group(expressions=[k.copy() for k in keys]))
    return edges


def declared_edges_delete(table: exp.Table, type_name: str | None = None) -> exp.Delete:
    """Delete edge table ``table``'s declared edges (of type ``type_name``; None: of every
    type)."""
    declared = eq(col("origin"), lit("declared"))
    if type_name is None:
        return delete(table, declared)
    return delete(table, and_all([eq(col("type"), lit(type_name)), declared]))


def edge_statements(
    sources: Iterable[EdgeSource],
    domain_id: str,
    *,
    edge_table: exp.Table,
    obs_table: exp.Table,
    link_tables: Mapping[str, list[exp.Table]],
    row_keys: Mapping[str, exp.Table],
    entities: Mapping[str, Entity],
    alias_tables: Mapping[str, list[exp.Table]],
    exclusions: Iterable[EdgeExclusion] = (),
    hub_exclusions: Iterable[Exclusion] = (),
) -> list[exp.Expr]:
    """Replace the declared edges of domain ``domain_id``'s edge table ``edge_table`` with those
    its declarations state, read from its edge observations ``obs_table`` and the link tables
    ``link_tables`` (by entity, with each one's ``row_keys``) of the store, a name matched through the aliases of ``entities`` and
    of the column alias tables ``alias_tables`` (by entity). Edges of another origin stay; an excluded edge, and
    every edge of an excluded hub row, is never written."""
    out: list[exp.Expr] = [
        create_table(edge_table.copy(), EDGE_COLUMNS),
        declared_edges_delete(edge_table.copy()),
    ]
    mine = [s for s in sources if s.domain_id == domain_id]
    parts = [
        _typing_edges(s, typing, obs_table, link_tables, row_keys, entities, alias_tables)
        for s in mine
        for typing in s.typings
        if link_tables.get(s.row_entity) and link_tables.get(s.end_entity)
    ]
    if not parts:
        return out
    withheld = _withheld(domain_id, exclusions, hub_exclusions)
    kept = select(
        names(DECLARED_COLUMNS),
        derived(union_all(parts), "x"),
        where=None if withheld is None else exp.Not(this=exp.Paren(this=withheld)),
    )
    out.append(insert(edge_table.copy(), DECLARED_COLUMNS, kept))
    return out


def _hub_rows(hub_tables: Mapping[str, exp.Table]) -> exp.Query:
    """Each entity of ``hub_tables`` and each key of its hub."""
    return union_all(
        [
            select([aliased(lit(name), "entity"), col("hub_key")], hub_tables[name].copy())
            for name in sorted(hub_tables)
        ]
    )


def _mention_edges(
    source: MentionSource,
    obs_table: exp.Table,
    mentions_table: exp.Table,
    link_tables: Iterable[exp.Table],
    row_keys: exp.Table,
    hub_rows: exp.Query,
) -> exp.Select:
    """The MENTIONS edges of ``source``: each document row's hub row (through its entity's links of
    the row) to the hub row each mention in its text names, with the mention's score, span and
    spelling. A row naming its own hub row states no edge, nor does a mention under a key none of
    ``hub_rows`` (each entity mentioned and a key of its hub) has."""
    observations, mentions = obs_table.copy(), mentions_table.copy()
    observations.set("alias", exp.TableAlias(this=exp.to_identifier("e")))
    mentions.set("alias", exp.TableAlias(this=exp.to_identifier("m")))
    return select(
        [
            aliased(col("hub_key", "f"), "from_key"),
            aliased(lit(MENTIONS), "type"),
            aliased(col("hub_key", "m"), "to_key"),
            col("score", "m"),
            aliased(lit("found"), "origin"),
            aliased(lit(source.domain_id), "source_domain"),
            *(
                col(c, "e")
                for c in ("source_table", "source_ref", "source_row", "valid_from", "valid_to")
            ),
            col("span", "m"),
            col("spelling", "m"),
        ],
        observations,
        joins=[
            (
                derived(_links(source.row_entity, link_tables, row_keys), "f"),
                eq(col("row_key", "f"), col("row_key", "e")),
            ),
            (
                mentions,
                and_all(
                    [
                        eq(col("source_ref", "m"), lit(source.mention_ref)),
                        eq(col("text_key", "m"), col("end_value", "e")),
                    ]
                ),
            ),
            (
                derived(hub_rows, "h"),
                and_all(
                    [
                        eq(col("entity", "h"), col("entity", "m")),
                        eq(col("hub_key", "h"), col("hub_key", "m")),
                    ]
                ),
            ),
        ],
        where=and_all(
            [
                eq(col("source_ref", "e"), lit(source.source_ref)),
                exp.NEQ(this=col("hub_key", "f"), expression=col("hub_key", "m")),
            ]
        ),
        distinct=True,
    )


def mention_statements(
    sources: Iterable[MentionSource],
    domain_id: str,
    *,
    edge_table: exp.Table,
    obs_table: exp.Table,
    mentions_table: exp.Table | None,
    link_tables: Mapping[str, list[exp.Table]],
    row_keys: Mapping[str, exp.Table],
    hub_tables: Mapping[str, exp.Table],
    exclusions: Iterable[EdgeExclusion] = (),
    hub_exclusions: Iterable[Exclusion] = (),
) -> list[exp.Expr]:
    """REQ-2281 rule 13: replace the MENTIONS edges of domain ``domain_id``'s edge table with those
    its document texts' mentions give (``mentions_table``: the domain's scanned mentions; None
    before its first scan; ``hub_tables``: the hub of each entity they mention that has one: a
    mention no hub row stands for states no edge). Exclusions withhold them as they do a declared edge."""
    out: list[exp.Expr] = [delete(edge_table.copy(), eq(col("type"), lit(MENTIONS)))]
    parts = [
        _mention_edges(
            s,
            obs_table,
            mentions_table,
            link_tables[s.row_entity],
            row_keys[s.row_entity],
            _hub_rows(hub_tables),
        )
        for s in sources
        if s.domain_id == domain_id
        and mentions_table is not None
        and hub_tables
        and link_tables.get(s.row_entity)
    ]
    if not parts:
        return out
    withheld = _withheld(domain_id, exclusions, hub_exclusions)
    kept = select(
        names(EDGE_COLUMNS),
        derived(union_all(parts), "x"),
        where=None if withheld is None else exp.Not(this=exp.Paren(this=withheld)),
    )
    out.append(insert(edge_table.copy(), EDGE_COLUMNS, kept))
    return out


def edge_pairs_select(tables: Iterable[exp.Table], type_name: str) -> exp.Query:
    """Every (from, to) key pair of type ``type_name`` across the edge tables ``tables``."""
    return union(
        [
            select(
                [col("from_key"), col("to_key")],
                table.copy(),
                where=eq(col("type"), lit(type_name)),
            )
            for table in tables
        ]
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
