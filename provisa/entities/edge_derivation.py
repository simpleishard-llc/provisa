# Copyright (c) 2026 Kenneth Stott
# Canary: 3c8e1f72-5a94-4d06-b2e7-9f41a6d0c853
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 rules 2 and 3 (amended 2026-12-03): entity edges are exactly the confirmed PART_OF and
RELATED_TO term edges between two entities' terms, stated by the table relationships their kinds
and groundings meet.

WHICH RELATIONSHIPS. A hierarchical or related relationship (REQ-2371, confirmed or suggested) from
a column to a column whose source table holds a name or identifier grounding of an entity, or is a
keyed entity's authoritative source (each of its rows resolves to a hub row; amendment cddda6318b),
and whose referenced column is a name or identifier grounding of
an entity, or the key of a table holding one (the value it holds resolves to a hub row: amended
2026-12-02, a row is located by its table's key and there is no surrogate role). An identity
relationship feeds resolution and a lookup feeds attributes; neither yields an edge.

JUNCTIONS (rule 4, amended 2026-12-03: JUNCTION ENDS COME FROM THE RELATIONSHIP, EDGE SHAPE PER
SOURCE, A STAR SCHEMA AS ENTITIES). A junction-backed relationship (``via_table``, REQ-1586) states
one edge per row of its junction table -- order lines between orders and products, a fact between
its two dimensions -- whose ends are the two ends the relationship declares: the source table's
column its via source column refers to and the target table's column its via target column refers
to, each resolved as a foreign key's referenced column is. The junction's table states the edge, so
its domain keeps and governs it, and its other columns, other keys included, are the edge's
attributes, read with the edge (:mod:`provisa.api._entity_edges`) and never stored.

WHICH TYPE. The relationship's kind gives the term edge type (hierarchical PART_OF, related
RELATED_TO, :data:`provisa.core.term_edge_proposals.KIND_TERM_EDGE`). The relationship states edges
under each confirmed term edge of that type that covers it: one whose from term is the term (or a
broader term, by KIND_OF) of one end's grounding and whose to term is the other end's. PART_OF
reads from the child to the parent, the parent being the one side by cardinality; RELATED_TO reads
either way; a junction-backed hierarchy's parent is its via target column's end. Its edges are served under the term edge's alias, else its type
(:class:`TermEdge.served`). Meaning comes from the type alone: PART_OF is hierarchical, so its
edges are acyclic (``graph.find_cycle``).

ROLLUP. A row of a table grounding a narrower term resolves to a hub row of each entity whose term
is it or broader (``groundings.entity_sources``), so a narrower term's edge also joins the broader
entity's hub rows those rows resolve to, merged with any edge stated there directly. A term edge
whose ends are no entity's term nor narrower than one yields no edge.

MENTIONS (rule 13) is the one entity edge type that comes from no term edge
(:mod:`provisa.entities.mention_edges`). Everything here is derived when read, so confirming a term edge,
changing a relationship's kind or a grounding re-derives its edges.
"""

# Requirements: REQ-2281, REQ-2371

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from provisa.core.models import EDGE_KINDS, Cardinality, RelationKind, hierarchy_parent_end
from provisa.core.schema_org import registered_tables, relationships
from provisa.core.term_edge_proposals import KIND_TERM_EDGE
from provisa.entities.graph import KEY_END, EdgeEnd, EdgeType
from provisa.entities.model import KEY_ROLE, MATCHED_ROLES

if TYPE_CHECKING:
    from provisa.core.database import Connection

#: REQ-2281 rule 3: the term edge type whose entity edges are hierarchical.
HIERARCHICAL_TYPE = "PART_OF"
#: A relationship's state on its form: its edges follow under a confirmed term edge, or its ends
#: resolve to entities but no confirmed term edge of its kind's type covers it yet.
CONFIRMED, UNCONFIRMED = "confirmed", "unconfirmed"


@dataclass(frozen=True)
class TermEdge:
    """A confirmed PART_OF or RELATED_TO term edge as the derivation reads it."""

    from_term_id: int
    to_term_id: int
    rel_type: str
    alias: str | None = None

    @property
    def served(self) -> str:
        """The name its entity edges are served under: its alias, else its type (rule 3)."""
        return self.alias if self.alias is not None else self.rel_type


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
    """A relationship stating edges under one confirmed term edge between two entities: its row's
    entity and its referenced end's, the term edge, and whether the term edge reads from the
    referenced end to the row's (``inverted``)."""

    relationship: Mapping[str, Any]
    row_entity: str
    end_entity: str
    term_edge: TermEdge
    inverted: bool = False

    @property
    def relationship_id(self) -> str:
        return str(self.relationship["id"])

    @property
    def id(self) -> str:
        """The declaration's id: one relationship states edges per term edge and entity pair."""
        return f"{self.relationship_id}:{self.term_edge.served}:{self.row_entity}:{self.end_entity}"

    @property
    def edge_type(self) -> EdgeType:
        """The type its edges are built and served under, from the term edge's from end."""
        ends = (
            (self.end_entity, self.row_entity)
            if self.inverted
            else (self.row_entity, self.end_entity)
        )
        return EdgeType(
            self.term_edge.served,
            *ends,
            hierarchical=self.term_edge.rel_type == HIERARCHICAL_TYPE,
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
    the referenced value's (the referenced column's own grounding, or the key of a table grounding
    the entity)."""
    listed = list(sources)

    def referenced(table_id: int, column: str) -> dict[str, set[int]]:
        out: dict[str, set[int]] = {}
        for s in listed:
            if s["table_id"] == table_id and (
                referenced_end(listed, s["entity"], table_id, column, {}) is not None
            ):
                out.setdefault(s["entity"], set()).add(s["term_id"])
        return out

    ends = referenced(rel["target_table_id"], rel["target_column"])
    if is_junction(rel):
        return referenced(rel["table_id"], rel["source_column"]), ends
    rows: dict[str, set[int]] = {}
    for s in listed:
        if s["table_id"] == rel["table_id"] and s["role"] in ROW_ROLES:
            rows.setdefault(s["entity"], set()).add(s["term_id"])
    return rows, ends


def _directions(rel: Mapping[str, Any]) -> tuple[bool, bool] | None:
    """Which ways a term edge may read over ``rel``: (row end to referenced end, the other way).
    PART_OF reads from the child to the parent, the one side by cardinality (REQ-2371); RELATED_TO
    reads either way. None for a one-to-one hierarchical relationship (refused, REQ-2371)."""
    if RelationKind(rel["relation_kind"]) is RelationKind.related:
        return True, True
    junction = is_junction(rel)
    if not junction and Cardinality(rel["cardinality"]) is Cardinality.one_to_one:
        return None
    parent = hierarchy_parent_end(rel["cardinality"], junction=junction)
    return parent == "target", parent == "source"


def derive(
    rels: Iterable[Mapping[str, Any]],
    sources: Iterable[Mapping[str, Any]],
    term_edges: Iterable[TermEdge],
    closures: Mapping[int, frozenset[int]],
    entity_terms: Mapping[str, int],
) -> list[Derived]:
    """Each (relationship, entity pair, confirmed term edge) of ``rels`` (:func:`association_relationships`
    rows) that states edges (see the module docstring). ``closures``: each term's KIND_OF closure
    (the term and every term narrower than it; an entity's term also covers the terms of the
    properties it owns, ``groundings.entity_span``); ``entity_terms``: each entity's term."""
    held = list(sources)
    edges = list(term_edges)

    def closure(term_id: int) -> frozenset[int]:
        return closures.get(term_id, frozenset({term_id}))

    def meets(edge_end: int, entity: str, grounded: set[int]) -> bool:
        # The term edge's end is the entity's term or narrower, and covers the grounded term.
        return edge_end in closure(entity_terms[entity]) and bool(grounded & closure(edge_end))

    out: dict[tuple[str, str, str, str, bool], Derived] = {}
    for rel in rels:
        kind = RelationKind(rel["relation_kind"])
        if kind not in EDGE_KINDS:
            continue
        ways = _directions(rel)
        if ways is None:
            continue
        rel_type = KIND_TERM_EDGE[kind]
        rows, ends = _ends(rel, held)
        for a, ta in sorted(rows.items()):
            for b, tb in sorted(ends.items()):
                for e in edges:
                    if e.rel_type != rel_type:
                        continue
                    forward = (
                        ways[0] and meets(e.from_term_id, a, ta) and meets(e.to_term_id, b, tb)
                    )
                    backward = (
                        ways[1] and meets(e.from_term_id, b, tb) and meets(e.to_term_id, a, ta)
                    )
                    if not (forward or backward):
                        continue
                    d = Derived(rel, a, b, e, inverted=not forward)
                    out.setdefault((d.relationship_id, a, b, e.served, d.inverted), d)
    return [out[k] for k in sorted(out)]


def types_in_force(derived: Iterable[Derived]) -> list[EdgeType]:
    """The types edges are built and served under: each derived relationship's, by its name and
    its two entities."""
    out = {
        (d.edge_type.name, d.edge_type.from_entity, d.edge_type.to_entity): d.edge_type
        for d in derived
    }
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
                "relationship_alias": rel["alias"],
                **stated_by(rel, t.name),
                "target_table_id": rel["target_table_id"],
                "target_table_name": rel["target_table_name"],
                "target_column": rel["target_column"],
                "edge_type": t.name,
                "from_entity": t.from_entity,
                "to_entity": t.to_entity,
                "hierarchical": t.hierarchical,
                "inverted": d.inverted,
                "term_edge_type": d.term_edge.rel_type,
                "valid_from_column": None,
                "valid_to_column": None,
                "origin": "term_edge",
                "row_entity": d.row_entity,
                "end_entity": d.end_entity,
            }
        )
    return sorted(out, key=lambda r: (r["domain_id"], r["id"]))


# -- the model store -----------------------------------------------------------------------------


async def association_relationships(conn: "Connection") -> list[dict]:
    """Every association relationship in service from one column to one column, directly or through
    a junction table, with its source table's registered name, source, schema and domain, its
    referenced table's name and its junction table's registration and key (``via_key_columns``:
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
    """Every relationship stating edges under a confirmed term edge (:func:`derive`)."""
    return derive(*await _inputs(conn))


async def stating_relationships(conn: "Connection") -> list[dict]:
    """Every declaration that yields entity edges, as the edge build reads it."""
    return stating_rows(await derived_relationships(conn))


async def in_force(conn: "Connection") -> list[EdgeType]:
    """The types edges are built and served under (:func:`types_in_force`)."""
    return types_in_force(await derived_relationships(conn))


def relationship_state(
    rel: Mapping[str, Any],
    sources: Iterable[Mapping[str, Any]],
    derived: Iterable[Derived],
) -> dict | None:
    """What one hierarchical or related relationship yields, for its form: the entities its ends
    resolve to, the term edge type its kind gives, and the edges it states under confirmed term
    edges (``confirmed``) or none yet (``unconfirmed``: a steward confirms the term edge). None
    when its ends resolve to no entities."""
    rows, ends = _ends(rel, sources)
    if not rows or not ends:
        return None
    mine = [d for d in derived if d.relationship_id == str(rel["id"])]
    return {
        "relationship_id": str(rel["id"]),
        "row_entity": sorted(rows)[0],
        "end_entity": sorted(ends)[0],
        "term_edge_type": KIND_TERM_EDGE[RelationKind(rel["relation_kind"])],
        "state": CONFIRMED if mine else UNCONFIRMED,
        "edges": [
            {
                "edge_type": d.edge_type.name,
                "from_entity": d.edge_type.from_entity,
                "to_entity": d.edge_type.to_entity,
            }
            for d in mine
        ],
    }


async def relationship_edges(conn: "Connection", relationship_id: str) -> dict | None:
    """:func:`relationship_state` of relationship ``relationship_id`` as the model holds it."""
    rels, sources, edges, closures, entity_terms = await _inputs(conn)
    for rel in rels:
        if str(rel["id"]) == relationship_id:
            derived = derive([rel], sources, edges, closures, entity_terms)
            return relationship_state(rel, sources, derived)
    return None
