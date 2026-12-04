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
the same type, so its edges aggregate. One name stating two different pairs of entities is a
conflict: those associations yield no edges until an alias is renamed.

REQ-2281 rule 11 (amended 2026-12-03): the separate list of entity relationship types and the
review of proposed unifications (its scores, model guesses and thresholds) are retired; nothing is
unified by a model's guess. Everything here is derived when read, so changing a relationship's
kind or a grounding re-derives its edges.
"""

# Requirements: REQ-2281, REQ-2371

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from provisa.core.models import EDGE_KINDS, RelationKind
from provisa.core.schema_org import registered_tables, relationships
from provisa.entities.graph import KEY_END, EdgeEnd, EdgeType
from provisa.entities.model import MATCHED_ROLES

if TYPE_CHECKING:
    from provisa.core.database import Connection

#: A derived relationship's state (REQ-2371, amended 2026-12-02): its edges follow under its own
#: name (``own``), or its own name states another pair of entities too (``conflict``, no edges).
OWN, CONFLICT = "own", "conflict"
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


@dataclass(frozen=True)
class Derived:
    """An association relationship whose ends resolve to entities, with what follows: the type its
    edges carry (``edge_type``, its own name; None on a name conflict), its own type (``own``,
    None on a conflict) and its state (own or conflict)."""

    relationship: Mapping[str, Any]
    row_entity: str
    end_entity: str
    state: str
    edge_type: str | None = None
    own: EdgeType | None = None

    @property
    def id(self) -> str:
        return str(self.relationship["id"])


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


def derive(
    rels: Iterable[Mapping[str, Any]], sources: Iterable[Mapping[str, Any]]
) -> list[Derived]:
    """Each association relationship of ``rels`` whose ends resolve to entities, with what
    follows (see the module docstring). ``rels`` are :func:`association_relationships` rows."""
    held = list(sources)
    found: list[tuple[Mapping[str, Any], str, str, EdgeType]] = []
    for rel in rels:
        if RelationKind(rel["relation_kind"]) not in EDGE_KINDS:
            continue
        rows, ends = _ends(rel, held)
        pairs = [(a, b) for a in rows for b in ends]
        if not pairs:
            continue
        row_entity, end_entity = pairs[0]
        found.append((rel, row_entity, end_entity, own_type(rel, row_entity, end_entity)))
    # One own name states one type: associations naming it between other entities conflict.
    ends_of: dict[str, set[tuple[str, str]]] = {}
    for _, a, b, own in found:
        ends_of.setdefault(own.name, set()).add((a, b))
    out: list[Derived] = []
    for rel, row_entity, end_entity, own in found:
        if len(ends_of[own.name]) > 1:
            out.append(Derived(rel, row_entity, end_entity, CONFLICT))
            continue
        out.append(Derived(rel, row_entity, end_entity, OWN, own.name, own))
    return out


def types_in_force(derived: Iterable[Derived]) -> list[EdgeType]:
    """REQ-2371 (amended 2026-12-02): the types edges are built and served under: each
    association's own type, by name."""
    out = {d.own.name: d.own for d in derived if d.own is not None}
    return [out[n] for n in sorted(out)]


def stating_rows(derived: Iterable[Derived]) -> list[dict]:
    """Each relationship that yields edges, in the shape the edge build reads (its id is the
    relationship's): one type, no kind column, no validity columns."""
    out: list[dict] = []
    for d in derived:
        if d.state != OWN:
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


async def derived_relationships(conn: "Connection") -> list[Derived]:
    """Every association relationship whose ends resolve to entities, with what follows."""
    from provisa.entities.groundings import entity_sources

    return derive(await association_relationships(conn), await entity_sources(conn))


async def stating_relationships(conn: "Connection") -> list[dict]:
    """Every relationship that yields entity edges, as the edge build reads it."""
    return stating_rows(await derived_relationships(conn))


async def in_force(conn: "Connection") -> list[EdgeType]:
    """The types edges are built and served under (:func:`types_in_force`)."""
    return types_in_force(await derived_relationships(conn))


def _item(d: Derived) -> dict:
    rel = d.relationship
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
        "own_type": None if d.own is None else d.own.name,
        "own_inverse": None if d.own is None else d.own.inverse_name,
        "own_name": own_name(rel),
        "state": d.state,
        "edge_type": d.edge_type,
    }


def relationship_state(derived: Iterable[Derived], relationship_id: str) -> dict | None:
    """What one relationship yields: its derived row, None when it is no association whose ends
    resolve to entities."""
    for d in derived:
        if d.id == relationship_id:
            return _item(d)
    return None
