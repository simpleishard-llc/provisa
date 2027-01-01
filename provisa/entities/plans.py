# Copyright (c) 2026 Kenneth Stott
# Canary: 53ea5410-e41b-400b-bbd8-846e45b6f20e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281: what a build of each entity reads from the model store -- the entity with its rules,
aliases and canonical sources, the groundings that feed it with their roles (each with the
formatting rules its column adds and the reference that reads its table on the serving engine),
its active exclusions, and the entities whose terms are broader than its own."""

# Requirements: REQ-2281

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from provisa.entities import store
from provisa.entities.attribute_checks import AttributeCheck, identity_pairs
from provisa.entities.build import AliasList, Exclusion, Grounding, Lookup
from provisa.entities.crosswalk import Crosswalk
from provisa.entities.crosswalk_store import (
    CrosswalkTable,
    crosswalks_of,
    mapped_tables,
    marked_tables,
)
from provisa.entities.graph import EdgeExclusion, EdgeSource, EdgeType, MentionSource
from provisa.entities.model import ATTRIBUTE_ROLE, Entity, EntityRefused
from provisa.entities.text.found import names_given

if TYPE_CHECKING:
    from sqlglot import exp

    from provisa.core.database import Connection


@dataclass(frozen=True)
class GroundedColumn:
    """A grounding feeding an entity: its registered table (id, source and schema, what its change
    signal and its generated relationship name) and the grounding as a build reads it."""

    table_id: int
    source_id: str
    schema_name: str
    grounding: Grounding

    @property
    def domain_id(self) -> str:
        return self.grounding.domain_id

    @property
    def table_name(self) -> str:
        return self.grounding.table_name

    @property
    def column_name(self) -> str:
        return self.grounding.column_name

    @property
    def role(self) -> str:
        return self.grounding.role


@dataclass(frozen=True)
class ListedTable:
    """REQ-2281 (amended 2026-12-08, ALIAS LISTS FROM A PAIR OF COLUMNS): an alias list feeding an
    entity: its registered table (id, source and schema, what its change signal names: a change to
    a list's table refreshes the entity like a change to its sources) and the list as a build
    reads it."""

    table_id: int
    source_id: str
    schema_name: str
    alias_list: AliasList

    @property
    def domain_id(self) -> str:
        return self.alias_list.domain_id

    @property
    def table_name(self) -> str:
        return self.alias_list.table_name


@dataclass(frozen=True)
class LookedUpTable:
    """REQ-2281 (amended 2026-12-03, LOOKUP IS A KIND): a table whose columns a lookup feeds an
    entity's attributes with, in the domain of the table referencing it (``domain_id``): that
    domain's observations hold its values, so a change to it rebuilds them."""

    table_id: int
    source_id: str
    schema_name: str
    table_name: str
    domain_id: str


@dataclass(frozen=True)
class EntityPlan:
    term_id: int
    entity: Entity
    grounded: list[GroundedColumn]
    exclusions: list[Exclusion]
    #: REQ-2281 (amended 2026-12-01): the entities whose terms this entity's term is a kind of.
    broader: tuple[str, ...] = field(default=())
    #: REQ-2282: the names found in text that are its rows (``found.names_given``): (normalized,
    #: display), each resolved as one name observation (``build.found_observations``).
    found: tuple[tuple[str, str], ...] = ()
    #: REQ-2281 (amended 2026-12-08): the entity's alias lists.
    listed: tuple[ListedTable, ...] = ()
    #: REQ-2281 (amended 2026-12-03): the tables its attributes are looked up in, and the data
    #: checks of the relationships feeding its attributes (:mod:`provisa.entities.attribute_checks`).
    looked_up: tuple[LookedUpTable, ...] = ()
    checks: tuple[AttributeCheck, ...] = ()
    #: REQ-2281 (amended 2026-12-24, ONE CANONICAL MDM TABLE): the tables marked as MDM mappings,
    #: and the tables their observations in each domain are read from.
    crosswalks: tuple[Crosswalk, ...] = ()
    crosswalked: tuple[CrosswalkTable, ...] = ()
    #: REQ-2375: the held hub rows a steward released, by hub key.
    released: tuple[str, ...] = ()

    @property
    def groundings(self) -> list[Grounding]:
        return [g.grounding for g in self.grounded]

    @property
    def alias_lists(self) -> list[AliasList]:
        return [a.alias_list for a in self.listed]

    @property
    def signalled(self) -> "list[GroundedColumn | ListedTable | LookedUpTable | CrosswalkTable]":
        """Every table whose change refreshes the entity: its sources', its alias lists', those
        its attributes are looked up in and the MDM crosswalk tables (amended 2026-12-24)."""
        return [*self.grounded, *self.listed, *self.looked_up, *self.crosswalked]

    @property
    def domains(self) -> set[str]:
        """The domains feeding the entity: its sources' and its alias lists'."""
        return {g.domain_id for g in self.signalled}


def _grounding(
    row: dict,
    table_ref: "exp.Table",
    rules: dict[tuple[str, str], list[str]],
    lookup_ref: "exp.Table | None",
    table_alias: str | None,
) -> Grounding:
    looked_up = row["lookup"]
    return Grounding(
        domain_id=row["domain_id"],
        table_name=row["table_name"],
        table_ref=table_ref,
        column_name=row["column_name"],
        role=row["role"],
        key_space=row["key_space"],
        column_rules=tuple(rules.get((row["table_name"], row["column_name"]), [])),
        dating_column=row["watermark_column"],
        survivorship=row["survivorship"],
        separator=row["separator"],
        array=row["text_array"],
        key_columns=tuple(row["key_columns"]),
        locators=tuple(row["locators"]),
        suggested=tuple(row["suggested"]),
        lookup=None
        if lookup_ref is None
        else Lookup(
            relationship=looked_up["relationship"],
            table_name=looked_up["table_name"],
            table_ref=lookup_ref,
            key_column=looked_up["key_column"],
            column_name=looked_up["column_name"],
        ),
        formula=row["formula"],
        table_alias=table_alias,
    )


def _looked_up_tables(rows: list[dict]) -> tuple[LookedUpTable, ...]:
    """The tables the attributes among ``rows`` (one entity's sources) are looked up in, once per
    domain referencing them."""
    return tuple(
        {
            LookedUpTable(
                table_id=r["lookup"]["table_id"],
                source_id=r["lookup"]["source_id"],
                schema_name=r["lookup"]["schema_name"],
                table_name=r["lookup"]["table_name"],
                domain_id=r["domain_id"],
            ): None
            for r in rows
            if r["lookup"] is not None
        }
    )


async def _attribute_checks(
    conn: "Connection", rows: list[dict], table_node: Callable[[dict], Awaitable["exp.Table"]]
) -> tuple[AttributeCheck, ...]:
    """The data checks of the relationships feeding attributes among ``rows`` (one entity's
    sources): each end of a confirmed one-to-one identity between two of their tables, and each
    lookup's two."""
    from provisa.core.models import RelationKind
    from provisa.entities.groundings import _column_relationships

    at = {r["table_id"]: r for r in rows}
    out: list[AttributeCheck] = []
    fed = {r["table_id"] for r in rows if r["role"] == ATTRIBUTE_ROLE}
    rels = await _column_relationships(conn, RelationKind.identity) if len(at) > 1 else []
    for rel_id, *ends in identity_pairs(rels, set(at)):
        for t, column in ends:
            if t not in fed:
                continue
            out.append(
                AttributeCheck(
                    relationship=rel_id,
                    table_name=at[t]["table_name"],
                    table=await table_node(at[t]),
                    column=column,
                    dating_column=at[t]["watermark_column"],
                    withholds=at[t]["table_name"],
                )
            )
    marks = await store.watermark_columns(
        conn, {r["lookup"]["table_id"] for r in rows if r["lookup"] is not None}
    )
    seen: set[str] = set()
    for r in rows:
        held = r["lookup"]
        if held is None or held["relationship"] in seen:
            continue
        seen.add(held["relationship"])
        there = await table_node(held)
        out.append(
            AttributeCheck(
                relationship=held["relationship"],
                table_name=held["table_name"],
                table=there,
                column=held["key_column"],
                dating_column=marks[held["table_id"]],
                withholds=held["table_name"],
                lookup=held["relationship"],
            )
        )
        out.append(
            AttributeCheck(
                relationship=held["relationship"],
                table_name=r["table_name"],
                table=await table_node(r),
                column=r["column_name"],
                dating_column=r["watermark_column"],
                withholds=held["table_name"],
                lookup=held["relationship"],
                held_in=(there, held["key_column"]),
            )
        )
    return tuple(out)


async def _listed_tables(
    conn: "Connection",
    entity: dict,
    table_node: Callable[[dict], Awaitable["exp.Table"]],
    rules: dict[tuple[str, str], list[str]],
) -> tuple[ListedTable, ...]:
    """Entity ``entity``'s alias lists as a build reads them. A list whose table is no longer
    registered, is withdrawn or is parameterized is refused by name: a build
    never reads it, and never builds without it unsaid."""
    from provisa.entities.groundings import parameterized_tables

    lists = entity["alias_lists"]
    places = await store.alias_list_places(conn, lists)
    needing = await parameterized_tables(conn, sorted(places))
    out: list[ListedTable] = []
    for a in lists:
        place = places.get(int(a["table_id"]))
        if place is None or place.withdrawn or place.id in needing:
            raise EntityRefused(
                f"Entity {entity['name']!r} has an alias list of table {a['table_id']} that a "
                "build cannot read (no longer registered, withdrawn or parameterized); "
                "remove the list",
                "entity.alias_list_unreadable",
                entity=entity["name"],
                tableId=int(a["table_id"]),
            )
        ref = await table_node(
            {
                "source_id": place.source_id,
                "schema_name": place.schema_name,
                "table_name": place.table_name,
            }
        )
        out.append(
            ListedTable(
                table_id=place.id,
                source_id=place.source_id,
                schema_name=place.schema_name,
                alias_list=AliasList(
                    domain_id=place.domain_id,
                    table_name=place.table_name,
                    table_ref=ref,
                    canonical_column=a["canonical_column"],
                    alias_column=a["alias_column"],
                    score_column=a["score_column"],
                    cutoff=a["cutoff"],
                    canonical_rules=tuple(rules.get((place.table_name, a["canonical_column"]), [])),
                    alias_rules=tuple(rules.get((place.table_name, a["alias_column"]), [])),
                ),
            )
        )
    return tuple(out)


async def _given_names(conn: "Connection", entity: Entity) -> tuple[tuple[str, str], ...]:
    """The names found in text ``entity`` was given (``found.names_given``), folded by its own name
    rules; one its rules leave nothing of is no name."""
    folded = [
        (await store.normalize_value(conn, entity.name_rules, display), display)
        for display in await names_given(conn, entity.name)
    ]
    return tuple((norm, display) for norm, display in folded if norm is not None)


async def load_plans(
    conn: "Connection", table_node: Callable[[dict], Awaitable["exp.Table"]]
) -> list[EntityPlan]:
    """Every entity in service as a build reads it. ``table_node(row)`` is the table node the
    serving engine reads the row's table by (its source, schema and table; REQ-913)."""
    from provisa.entities.groundings import entity_sources, kind_of_closure, table_aliases

    rules = await store.column_rules(conn)
    sources = await entity_sources(conn)
    aliases = await table_aliases(conn, (c["table_id"] for c in sources))
    listed = await store.list_entities(conn)
    marked = await marked_tables(conn)
    mapped = await mapped_tables(conn, sources, table_node)
    closures = {row["name"]: await kind_of_closure(conn, row["term_id"]) for row in listed}
    # REQ-2281: a crosswalk row naming no entity in service is the first one's build's to list, so
    # it is listed once (crosswalk.Crosswalk.entities); list_entities gives them by name.
    everyone = tuple(row["name"] for row in listed)
    plans: list[EntityPlan] = []
    for row in listed:
        name = row["name"]
        mine = [c for c in sources if c["entity"] == name]
        grounded = [
            GroundedColumn(
                table_id=c["table_id"],
                source_id=c["source_id"],
                schema_name=c["schema_name"],
                grounding=_grounding(
                    c,
                    await table_node(c),
                    rules,
                    None if c["lookup"] is None else await table_node(c["lookup"]),
                    aliases[c["table_id"]],
                ),
            )
            for c in mine
        ]
        exclusions = [
            Exclusion(
                hub_key=e["hub_key"],
                domain_id=e["domain_id"],
                table_name=e["table_name"],
                column_name=e["column_name"],
                raw_value=e["raw_value"],
            )
            for e in await store.active_exclusions(conn, name)
        ]
        broader = tuple(
            sorted(
                other["name"]
                for other in listed
                if other["name"] != name and row["term_id"] in closures[other["name"]]
            )
        )
        crosswalks, crosswalked = await crosswalks_of(
            marked, mine, mapped, table_node, everyone if name == everyone[0] else None
        )
        entity = await store.entity_for_build(conn, name)
        plans.append(
            EntityPlan(
                row["term_id"],
                entity,
                grounded,
                exclusions,
                broader,
                await _given_names(conn, entity),
                listed=await _listed_tables(conn, row, table_node, rules),
                looked_up=_looked_up_tables(mine),
                checks=await _attribute_checks(conn, mine, table_node),
                crosswalks=crosswalks,
                crosswalked=crosswalked,
                released=await store.released(conn, name),
            )
        )
    return plans


@dataclass(frozen=True)
class DeclaredEdges:
    """A declaration as an edge build reads it, with its source table (id, source and schema: what
    its change signal names)."""

    table_id: int
    source_id: str
    schema_name: str
    source: EdgeSource

    @property
    def domain_id(self) -> str:
        return self.source.domain_id

    @property
    def table_name(self) -> str:
        return self.source.table_name


@dataclass(frozen=True)
class DocumentTexts:
    """REQ-2281 rule 13: a scanned text column of an entity's documents as an edge build reads it,
    with its table (id, source and schema: what its change signal names)."""

    table_id: int
    source_id: str
    schema_name: str
    source: MentionSource

    @property
    def domain_id(self) -> str:
        return self.source.domain_id

    @property
    def table_name(self) -> str:
        return self.source.table_name


@dataclass(frozen=True)
class EdgePlan:
    """What one refresh of the entity graph reads: every declaration, the list of types, the
    entities their ends are (by name) with the domains that feed each, the active edge and
    whole-hub exclusions, and the document texts whose mentions are edges (rule 13)."""

    declared: list[DeclaredEdges]
    types: list[EdgeType]
    entities: dict[str, Entity]
    feeding: dict[str, set[str]]
    exclusions: list[EdgeExclusion]
    hub_exclusions: list[Exclusion]
    documents: list[DocumentTexts] = field(default_factory=list)

    @property
    def sources(self) -> list[EdgeSource]:
        return [d.source for d in self.declared]

    @property
    def mentions(self) -> list[MentionSource]:
        return [d.source for d in self.documents]

    @property
    def signalled(self) -> list[DeclaredEdges | DocumentTexts]:
        """Every table whose change refreshes the edges: the declared ones and the documents'."""
        return [*self.declared, *self.documents]

    @property
    def domains(self) -> set[str]:
        return {d.domain_id for d in self.signalled}


async def load_edge_plan(
    conn: "Connection", table_node: Callable[[dict], Awaitable["exp.Table"]]
) -> EdgePlan:
    """The entity graph as a refresh reads it: every relationship stating edges between its ends'
    entities (REQ-2281 rule 3, :mod:`provisa.entities.edge_derivation`), each of one type, and every
    scanned text of an entity's documents (rule 13, :mod:`provisa.entities.mention_edges`).
    ``table_node(row)`` is the table
    node the serving engine reads a relationship's source table by (REQ-913)."""
    from provisa.entities import graph_store
    from provisa.entities.edge_derivation import (
        derived_relationships,
        referenced_end,
        row_key_columns,
        stated_by,
        types_in_force,
    )
    from provisa.entities.graph import JunctionEnd, Typing
    from provisa.entities.groundings import entity_sources
    from provisa.entities.mention_edges import document_texts

    derived = await derived_relationships(conn)
    types = types_in_force(derived)
    rules = await store.column_rules(conn)
    sources = await entity_sources(conn)
    named = {row["name"] for row in await store.list_entities(conn)}
    entities = {n: await store.entity_for_build(conn, n) for n in sorted(named)}
    feeding: dict[str, set[str]] = {n: set() for n in named}
    for s in sources:
        feeding[s["entity"]].add(s["domain_id"])
    declared: list[DeclaredEdges] = []
    for d in derived:
        rel = d.relationship
        end = referenced_end(
            sources, d.end_entity, rel["target_table_id"], rel["target_column"], rules
        )
        assert end is not None  # a stating relationship's end resolves (edge_derivation._ends)
        stated = stated_by(rel, d.edge_type.name)
        junction = None
        if stated["near_column"] is not None:
            near = referenced_end(
                sources, d.row_entity, stated["near_table_id"], stated["near_end_column"], rules
            )
            assert near is not None  # as its other end's does
            junction = JunctionEnd(stated["near_column"], near, tuple(rel["via_key_columns"]))
        declared.append(
            DeclaredEdges(
                table_id=stated["table_id"],
                source_id=stated["source_id"],
                schema_name=stated["schema_name"],
                source=EdgeSource(
                    id=d.id,
                    domain_id=stated["domain_id"],
                    table_name=stated["table_name"],
                    table_ref=await table_node(stated),
                    fk_column=stated["source_column"],
                    end=end,
                    typings=(
                        Typing(
                            d.edge_type,
                            d.inverted,
                            None if stated["kind_map"] is None else tuple(stated["kind_map"]),
                        ),
                    ),
                    # A junction's rows are no entity's: both its ends are referenced values.
                    row_columns=(
                        row_key_columns(sources, d.row_entity, rel["table_id"])
                        if junction is None
                        else ()
                    ),
                    kind_column=stated["kind_column"],
                    junction=junction,
                ),
            )
        )
    hub_exclusions = [
        Exclusion(hub_key=e["hub_key"])
        for n in sorted(named)
        for e in await store.active_exclusions(conn, n)
        if e["domain_id"] is None
    ]
    documents = [
        DocumentTexts(
            table_id=d["table_id"],
            source_id=d["source_id"],
            schema_name=d["schema_name"],
            source=MentionSource(
                domain_id=d["domain_id"],
                table_name=d["table_name"],
                table_ref=await table_node(d),
                text_column=d["column_name"],
                row_entity=d["row_entity"],
                row_table=d["row_table"],
                row_columns=d["row_columns"],
            ),
        )
        for d in await document_texts(conn, sources)
    ]
    return EdgePlan(
        declared=declared,
        types=types,
        entities=entities,
        feeding=feeding,
        exclusions=await graph_store.active_edge_exclusions(conn),
        hub_exclusions=hub_exclusions,
        documents=documents,
    )
