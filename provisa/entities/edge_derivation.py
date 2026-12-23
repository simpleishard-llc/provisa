# Copyright (c) 2026 Kenneth Stott
# Canary: 3c8e1f72-5a94-4d06-b2e7-9f41a6d0c853
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-23, TABLE RELATIONSHIPS ARE THE ENTITY EDGES): entity edges are the
related and hierarchical table relationships whose two ends resolve to entities.

WHICH RELATIONSHIPS. A hierarchical or related relationship (REQ-2371, confirmed or suggested) from
a column to a column whose source table holds a name or identifier grounding of an entity, or is a
keyed entity's authoritative source (each of its rows resolves to a hub row; amendment cddda6318b),
and whose referenced column is a name or identifier grounding of an entity, or the key of a table
whose rows resolve to one (amended 2026-12-02, a row is located by its table's key and there is no
surrogate role). Declared from the one side to the many (a pet to its orders' ``pet_id``), the many
side's rows hold the reference, so they state the edges (:func:`_from_the_key`). No term edge is
needed. An identity relationship feeds resolution and a lookup feeds attributes; neither yields an
edge, and no edge is inferred through a third table no relationship declares.

JUNCTIONS (rule 4, amended 2026-12-03: JUNCTION ENDS COME FROM THE RELATIONSHIP, EDGE SHAPE PER
SOURCE, A STAR SCHEMA AS ENTITIES). A junction-backed relationship (``via_table``, REQ-1586) states
one edge per row of its junction table -- order lines between orders and products, a fact between
its two dimensions -- whose ends are the two ends the relationship declares: the source table's
column its via source column refers to and the target table's column its via target column refers
to, each resolved as a foreign key's referenced column is. The junction's table states the edge, so
its domain keeps and governs it, and its other columns, other keys included, are the edge's
attributes, read with the edge (:mod:`provisa.api._entity_edges`) and never stored.

WHICH TYPE. An edge is served under the relationship's own name, the Cypher type the relationship
is served under between its tables (``relationship_names.effective_cypher_type``), and reads from
the relationship's source end to its target end. Two relationships between one pair of entities are
two types by name.

WHAT A TERM EDGE ADDS. A confirmed PART_OF or RELATED_TO term edge between the two ends' terms
(each the entity's term or a narrower one, by KIND_OF, covering the end's grounding) is optional and
adds meaning only: PART_OF makes the edge hierarchical, as the relationship's own hierarchical kind
does. Hierarchical edges are acyclic (``graph.find_cycle``). A term edge no table relationship
stands behind draws no edge between records.

ROLLUP. A row of a table grounding a narrower term resolves to a hub row of each entity whose term
is it or broader (``groundings.entity_sources``), so a relationship also joins the broader entity's
hub rows.

MENTIONS (rule 13) is the one entity edge type no table relationship states
(:mod:`provisa.entities.mention_edges`). Everything here is derived when read, so changing a
relationship, its kind or a grounding re-derives its edges.
"""

# Requirements: REQ-2281, REQ-2371

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from provisa.core.models import EDGE_KINDS, Cardinality, RelationKind
from provisa.core.relationship_names import effective_cypher_type
from provisa.core.schema_org import registered_tables, relationships
from provisa.entities.graph import KEY_END, EdgeEnd, EdgeType
from provisa.entities.model import ATTRIBUTE_ROLE, KEY_ROLE, MATCHED_ROLES

if TYPE_CHECKING:
    from provisa.core.database import Connection

#: REQ-2281 rule 3: the term edge type that makes an edge hierarchical.
HIERARCHICAL_TYPE = "PART_OF"


@dataclass(frozen=True)
class TermEdge:
    """A confirmed PART_OF or RELATED_TO term edge as the derivation reads it."""

    from_term_id: int
    to_term_id: int
    rel_type: str
    alias: str | None = None


def referenced_end(
    sources: Iterable[Mapping[str, Any]],
    entity: str,
    table_id: int,
    column: str,
    rules: Mapping[tuple[str, str], list[str]],
) -> EdgeEnd | None:
    """The end a foreign key referencing ``column`` of table ``table_id`` resolves through, as a
    source of ``entity`` (``groundings.entity_sources`` rows): the column's own name or identifier
    grounding, matched as one; else, where the table's rows are linked to ``entity`` and
    ``column`` is its single-column key, the row the key locates (:data:`KEY_END`, REQ-2281
    amended 2026-12-02). A table that only gives ``entity`` attributes links none of its rows
    (amended 2026-12-07). None when the column resolves to no hub row of ``entity``."""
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
    linked = [s for s in mine if s["role"] != ATTRIBUTE_ROLE]
    if linked and tuple(linked[0]["key_columns"]) == (column,):
        return EdgeEnd(table_name=linked[0]["table_name"], column_name=column, role=KEY_END)
    return None


#: REQ-2281: the roles whose grounding resolves each row of its table to a hub row: a name or an
#: identifier, matched; or a keyed entity's authoritative key (amended 2026-12-03, cddda6318b),
#: one hub row per authoritative row.
ROW_ROLES: frozenset[str] = MATCHED_ROLES | {KEY_ROLE}


def row_key_columns(sources: Iterable[Mapping[str, Any]], entity: str, table_id: int) -> tuple:
    """The key columns locating ``entity``'s rows of table ``table_id`` (its source rows)."""
    keys = {
        tuple(s["key_columns"])
        for s in sources
        if s["entity"] == entity and s["table_id"] == table_id
    }
    [key] = keys  # one table has one key (groundings.table_keys)
    return key


@dataclass(frozen=True)
class Derived:
    """A relationship stating edges between two entities: the relationship as its rows state it
    (:func:`_from_the_key`), its row's entity and its referenced end's, whether it is declared from
    the referenced end to the row's (``inverted``), and the confirmed term edges between the two
    ends' terms, which add meaning only."""

    relationship: Mapping[str, Any]
    row_entity: str
    end_entity: str
    inverted: bool = False
    term_edges: tuple[TermEdge, ...] = ()

    @property
    def relationship_id(self) -> str:
        return str(self.relationship["id"])

    @property
    def id(self) -> str:
        """The declaration's id: one relationship states edges per entity pair."""
        return f"{self.relationship_id}:{self.name}:{self.row_entity}:{self.end_entity}"

    @property
    def name(self) -> str:
        """The name the relationship is served under."""
        rel = self.relationship
        name = effective_cypher_type(
            alias=rel["alias"],
            source_column=rel["target_column"] if self.inverted else rel["source_column"],
            cardinality=rel["cardinality"],
            via_label_source=rel["via_label_source"],
            via_type_value=rel["via_type_value"],
            via_table_name=rel["via_table_name"],
        )
        assert name is not None  # the registry refuses a junction whose nominated label is empty
        return name

    @property
    def edge_type(self) -> EdgeType:
        """The type its edges are built and served under, from the relationship's source end."""
        ends = (
            (self.end_entity, self.row_entity)
            if self.inverted
            else (self.row_entity, self.end_entity)
        )
        return EdgeType(
            self.name,
            *ends,
            hierarchical=(
                RelationKind(self.relationship["relation_kind"]) is RelationKind.hierarchical
                or any(e.rel_type == HIERARCHICAL_TYPE for e in self.term_edges)
            ),
        )


def is_junction(rel: Mapping[str, Any]) -> bool:
    """Whether ``rel`` is junction-backed (REQ-1586): each row of its via table is one edge."""
    return rel["via_table_id"] is not None


def _ends(
    rel: Mapping[str, Any], sources: Iterable[Mapping[str, Any]]
) -> tuple[dict[str, set[int]], dict[str, set[int]]]:
    """The entities each end resolves to, each with the terms its groundings there ground: the
    row's (a name or identifier grounding in its source table, or its authoritative key:
    :data:`ROW_ROLES`; a junction row's source end, the value its via source column refers to) and
    the referenced value's (the entities the referenced column itself grounds, else, as its
    table's key, those its rows are linked to)."""
    listed = list(sources)

    def referenced(table_id: int, column: str) -> dict[str, set[int]]:
        out: dict[str, set[int]] = {}
        own: set[str] = set()
        for s in listed:
            if s["table_id"] != table_id:
                continue
            end = referenced_end(listed, s["entity"], table_id, column, {})
            if end is None:
                continue
            out.setdefault(s["entity"], set()).add(s["term_id"])
            if end.role != KEY_END:
                own.add(s["entity"])
        # A column that grounds an entity refers to that one, not to another its table grounds.
        return {e: terms for e, terms in out.items() if not own or e in own}

    ends = referenced(rel["target_table_id"], rel["target_column"])
    if is_junction(rel):
        return referenced(rel["table_id"], rel["source_column"]), ends
    rows: dict[str, set[int]] = {}
    for s in listed:
        if s["table_id"] == rel["table_id"] and s["role"] in ROW_ROLES:
            rows.setdefault(s["entity"], set()).add(s["term_id"])
    return rows, ends


def _from_the_key(rel: Mapping[str, Any]) -> dict[str, Any]:
    """Direct relationship ``rel`` declared from the one side to the many, read from its many side:
    the rows holding the reference are its target table's, and refer to its source column."""
    return {
        **rel,
        "table_id": rel["target_table_id"],
        "table_name": rel["target_table_name"],
        "source_id": rel["target_source_id"],
        "schema_name": rel["target_schema_name"],
        "domain_id": rel["target_domain_id"],
        "source_column": rel["target_column"],
        "target_table_id": rel["table_id"],
        "target_table_name": rel["table_name"],
        "target_column": rel["source_column"],
    }


def _resolved(
    rel: Mapping[str, Any], sources: Iterable[Mapping[str, Any]]
) -> tuple[Mapping[str, Any], bool, dict[str, set[int]], dict[str, set[int]]] | None:
    """``rel`` as its rows state its edges, whether that is against its declared direction, and the
    entities its row's and its referenced end resolve to (:func:`_ends`). None where an end
    resolves to none."""
    listed = list(sources)
    rows, ends = _ends(rel, listed)
    if rows and ends:
        return rel, False, rows, ends
    if is_junction(rel) or Cardinality(rel["cardinality"]) is not Cardinality.one_to_many:
        return None
    turned = _from_the_key(rel)
    rows, ends = _ends(turned, listed)
    return (turned, True, rows, ends) if rows and ends else None


def derive(
    rels: Iterable[Mapping[str, Any]],
    sources: Iterable[Mapping[str, Any]],
    term_edges: Iterable[TermEdge],
    closures: Mapping[int, frozenset[int]],
    entity_terms: Mapping[str, int],
) -> list[Derived]:
    """Each (relationship, entity pair) of ``rels`` (:func:`association_relationships` rows) that
    states edges (see the module docstring), with the confirmed ``term_edges`` between the pair's
    terms. ``closures``: each term's KIND_OF closure (the term and every term narrower than it; an
    entity's term also covers the terms of the properties it owns, ``groundings.entity_span``);
    ``entity_terms``: each entity's term."""
    held = list(sources)
    edges = list(term_edges)

    def closure(term_id: int) -> frozenset[int]:
        return closures.get(term_id, frozenset({term_id}))

    def meets(edge_end: int, entity: str, grounded: set[int]) -> bool:
        # The term edge's end is the entity's term or narrower, and covers the grounded term.
        return edge_end in closure(entity_terms[entity]) and bool(grounded & closure(edge_end))

    out: list[Derived] = []
    for rel in rels:
        if RelationKind(rel["relation_kind"]) not in EDGE_KINDS:
            continue
        found = _resolved(rel, held)
        if found is None:
            continue
        stated, inverted, rows, ends = found
        for a, ta in rows.items():
            for b, tb in ends.items():
                between = tuple(
                    e
                    for e in edges
                    if (meets(e.from_term_id, a, ta) and meets(e.to_term_id, b, tb))
                    or (meets(e.from_term_id, b, tb) and meets(e.to_term_id, a, ta))
                )
                out.append(Derived(stated, a, b, inverted, between))
    return sorted(out, key=lambda d: (d.relationship_id, d.row_entity, d.end_entity))


def types_in_force(derived: Iterable[Derived]) -> list[EdgeType]:
    """The types edges are built and served under: each derived relationship's, by its name and
    its two entities, hierarchical where any relationship of that name between them is."""
    out: dict[tuple[str, str, str], EdgeType] = {}
    for d in derived:
        t = d.edge_type
        key = (t.name, t.from_entity, t.to_entity)
        if key not in out or t.hierarchical:
            out[key] = t
    return [out[k] for k in sorted(out)]


def stated_by(rel: Mapping[str, Any], type_name: str) -> dict[str, Any]:
    """The table whose rows state ``rel``'s edges, the column of it that refers to the edge's
    referenced end, and the columns an edge's ``source_row`` states, in order. A direct
    relationship's is its source table: the foreign key. A junction-backed one's is its junction
    table: its two referring columns, the column naming the relationship where one does
    (``via_type_column``, its value for this relationship giving type ``type_name``), and the key
    that tells its rows apart."""
    if not is_junction(rel):
        return {
            "table_id": rel["table_id"],
            "table_name": rel["table_name"],
            "source_id": rel["source_id"],
            "schema_name": rel["schema_name"],
            "domain_id": rel["domain_id"],
            "source_column": rel["source_column"],
            "stated_columns": (rel["source_column"],),
            "near_column": None,
            "near_table_id": None,
            "near_table_name": None,
            "near_end_column": None,
            "kind_column": None,
            "kind_map": None,
        }
    near, far = rel["via_source_column"], rel["via_target_column"]
    kind = rel["via_type_column"]
    ends = [near, far] if kind is None else [near, far, kind]
    return {
        "table_id": rel["via_table_id"],
        "table_name": rel["via_table_name"],
        "source_id": rel["via_source_id"],
        "schema_name": rel["via_schema_name"],
        "domain_id": rel["via_domain_id"],
        "source_column": far,
        "stated_columns": tuple(dict.fromkeys([*ends, *rel["via_key_columns"]])),
        "near_column": near,
        "near_table_id": rel["table_id"],
        "near_table_name": rel["table_name"],
        "near_end_column": rel["source_column"],
        "kind_column": kind,
        "kind_map": None if kind is None else {rel["via_type_value"]: type_name},
    }


def stating_rows(derived: Iterable[Derived]) -> list[dict]:
    """Each declaration that yields edges, in the shape the edge build reads: one type, no
    validity columns, the table whose rows state the edges (:func:`stated_by`)."""
    out: list[dict] = []
    for d in derived:
        rel = d.relationship
        t = d.edge_type
        out.append(
            {
                "id": d.id,
                "relationship_id": d.relationship_id,
                **stated_by(rel, t.name),
                "target_table_id": rel["target_table_id"],
                "target_table_name": rel["target_table_name"],
                "target_column": rel["target_column"],
                "edge_type": t.name,
                "from_entity": t.from_entity,
                "to_entity": t.to_entity,
                "hierarchical": t.hierarchical,
                "inverted": d.inverted,
                "valid_from_column": None,
                "valid_to_column": None,
                "origin": "relationship",
                "row_entity": d.row_entity,
                "end_entity": d.end_entity,
            }
        )
    return sorted(out, key=lambda r: (r["domain_id"], r["id"]))


# -- the model store -----------------------------------------------------------------------------


async def association_relationships(conn: "Connection") -> list[dict]:
    """Every association relationship in service from one column to one column, directly or through
    a junction table, with its source and target tables' registered name, source, schema and
    domain and its junction table's registration and key (``via_key_columns``:
    declared or inferred, else the pair of its two referring columns)."""
    from provisa.entities.groundings import parameterized_tables, table_keys

    source = registered_tables.alias("source_table")
    target = registered_tables.alias("target_table")
    via = registered_tables.alias("via_table")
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
            target.c.source_id.label("target_source_id"),
            target.c.schema_name.label("target_schema_name"),
            target.c.domain_id.label("target_domain_id"),
            relationships.c.via_label_source,
            relationships.c.via_table_id,
            relationships.c.via_source_column,
            relationships.c.via_target_column,
            relationships.c.via_type_column,
            relationships.c.via_type_value,
            via.c.table_name.label("via_table_name"),
            via.c.source_id.label("via_source_id"),
            via.c.schema_name.label("via_schema_name"),
            via.c.domain_id.label("via_domain_id"),
        )
        .join(source, relationships.c.source_table_id == source.c.id)
        .join(target, relationships.c.target_table_id == target.c.id)
        .outerjoin(via, relationships.c.via_table_id == via.c.id)
        .where(
            relationships.c.relation_kind.in_([k.value for k in EDGE_KINDS]),
            relationships.c.retired.is_(False),
            relationships.c.target_column.is_not(None),
        )
        .order_by(relationships.c.id)
    )
    rows = [dict(r._mapping) for r in (await conn.execute_core(stmt)).fetchall()]
    # A composite key relates rows, not one value to one hub row.
    joining = ("source_column", "target_column", "via_source_column", "via_target_column")
    single = [r for r in rows if not any("," in (r[c] or "") for c in joining)]
    junctions = sorted({r["via_table_id"] for r in single if is_junction(r)})
    # REQ-2281 (amended 2026-12-08): no refresh reads a table that needs a parameter.
    needing = await parameterized_tables(conn, junctions)
    keys = await table_keys(conn, junctions)
    return [
        {
            **r,
            # REQ-2281 (RELATIONSHIP TERMS): a junction's natural key is the pair of its two
            # relationships, so that pair tells the rows of one with no other key apart.
            "via_key_columns": (
                keys[r["via_table_id"]] or (r["via_source_column"], r["via_target_column"])
                if is_junction(r)
                else ()
            ),
        }
        for r in single
        if r["via_table_id"] not in needing
    ]


async def confirmed_term_edges(conn: "Connection") -> list[TermEdge]:
    """Every confirmed PART_OF and RELATED_TO term edge (REQ-2281 rule 3)."""
    from provisa.core.glossary import ALIASED_EDGE_TYPES
    from provisa.core.schema_org import glossary_term_edges as e

    rows = (
        await conn.execute_core(
            select(e.c.from_term_id, e.c.to_term_id, e.c.rel_type, e.c.alias)
            .where(e.c.rel_type.in_(ALIASED_EDGE_TYPES) & (e.c.status == "confirmed"))
            .order_by(e.c.id)
        )
    ).fetchall()
    return [TermEdge(r.from_term_id, r.to_term_id, r.rel_type, r.alias) for r in rows]


async def _inputs(
    conn: "Connection",
) -> tuple[list[dict], list[dict], list[TermEdge], dict[int, frozenset[int]], dict[str, int]]:
    from provisa.entities import store
    from provisa.entities.groundings import entity_sources, entity_span, kind_of_closure

    rels = await association_relationships(conn)
    sources = await entity_sources(conn)
    edges = await confirmed_term_edges(conn)
    entity_terms = {row["name"]: row["term_id"] for row in await store.list_entities(conn)}
    terms = {t for e in edges for t in (e.from_term_id, e.to_term_id)} | set(entity_terms.values())
    # REQ-2281 (amended 2026-12-04, AN ENTITY OWNS ITS PROPERTIES): an entity's term covers the
    # terms of the properties it owns as well as its narrower terms.
    owners = set(entity_terms.values())
    closures = {
        t: frozenset(await (entity_span if t in owners else kind_of_closure)(conn, t))
        for t in sorted(terms)
    }
    return rels, sources, edges, closures, entity_terms


async def derived_relationships(conn: "Connection") -> list[Derived]:
    """Every relationship stating edges (:func:`derive`)."""
    return derive(*await _inputs(conn))


async def stating_relationships(conn: "Connection") -> list[dict]:
    """Every declaration that yields entity edges, as the edge build reads it."""
    return stating_rows(await derived_relationships(conn))


async def in_force(conn: "Connection") -> list[EdgeType]:
    """The types edges are built and served under (:func:`types_in_force`)."""
    return types_in_force(await derived_relationships(conn))


async def relationship_edges(conn: "Connection", relationship_id: str) -> list[dict] | None:
    """The edges hierarchical or related relationship ``relationship_id`` states, for its form.
    None when it states none (an end resolves to no entity, or its kind yields no edge)."""
    mine = [
        d.edge_type
        for d in await derived_relationships(conn)
        if d.relationship_id == relationship_id
    ]
    if not mine:
        return None
    return [
        {"edge_type": t.name, "from_entity": t.from_entity, "to_entity": t.to_entity} for t in mine
    ]
