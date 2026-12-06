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
from provisa.entities.build import Exclusion, Grounding
from provisa.entities.graph import EdgeExclusion, EdgeSource, EdgeType
from provisa.entities.model import Entity
from provisa.entities.text.found import approved_values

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
class EntityPlan:
    term_id: int
    entity: Entity
    grounded: list[GroundedColumn]
    exclusions: list[Exclusion]
    #: REQ-2281 (amended 2026-12-01): the entities whose terms this entity's term is a kind of.
    broader: tuple[str, ...] = field(default=())
    #: REQ-2282: a built-in text entity's approved names, (normalized, display), each resolved
    #: as one name observation (``build.found_observations``).
    found: tuple[tuple[str, str], ...] = ()

    @property
    def groundings(self) -> list[Grounding]:
        return [g.grounding for g in self.grounded]

    @property
    def domains(self) -> set[str]:
        return {g.domain_id for g in self.grounded}


def _grounding(
    row: dict, table_ref: "exp.Table", rules: dict[tuple[str, str], list[str]]
) -> Grounding:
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
    )


async def load_plans(
    conn: "Connection", table_node: Callable[[dict], Awaitable["exp.Table"]]
) -> list[EntityPlan]:
    """Every entity in service, and each built-in text entity holding a name
    (:func:`builtin_plans`), as a build reads it. ``table_node(row)`` is the table node the
    serving engine reads the row's table by (its source, schema and table; REQ-913)."""
    from provisa.entities.groundings import entity_sources, kind_of_closure

    rules = await store.column_rules(conn)
    sources = await entity_sources(conn)
    listed = await store.list_entities(conn)
    closures = {row["name"]: await kind_of_closure(conn, row["term_id"]) for row in listed}
    plans: list[EntityPlan] = []
    for row in listed:
        name = row["name"]
        grounded = [
            GroundedColumn(
                table_id=c["table_id"],
                source_id=c["source_id"],
                schema_name=c["schema_name"],
                grounding=_grounding(c, await table_node(c), rules),
            )
            for c in sources
            if c["entity"] == name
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
        plans.append(
            EntityPlan(
                row["term_id"],
                await store.entity_for_build(conn, name),
                grounded,
                exclusions,
                broader,
            )
        )
    plans.extend(await builtin_plans(conn))
    return plans


async def builtin_plans(conn: "Connection") -> list[EntityPlan]:
    """REQ-2282 (amended 2026-12-02): each built-in text entity holding an approved name, as a
    build reads it: no groundings, its approved names its only observations, merged by the
    normal build into one hub row per normalized name."""
    from provisa.entities.text.builtin import TYPES

    plans: list[EntityPlan] = []
    for t in TYPES:
        names = tuple(await approved_values(conn, t.entity))
        if names:
            plans.append(EntityPlan(t.term_id, t.as_entity(), [], [], (), names))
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
class EdgePlan:
    """What one refresh of the entity graph reads: every declaration, the list of types, the
    entities their ends are (by name) with the domains that feed each, and the active edge and
    whole-hub exclusions."""

    declared: list[DeclaredEdges]
    types: list[EdgeType]
    entities: dict[str, Entity]
    feeding: dict[str, set[str]]
    exclusions: list[EdgeExclusion]
    hub_exclusions: list[Exclusion]

    @property
    def sources(self) -> list[EdgeSource]:
        return [d.source for d in self.declared]

    @property
    def domains(self) -> set[str]:
        return {d.domain_id for d in self.declared}


async def load_edge_plan(
    conn: "Connection", table_node: Callable[[dict], Awaitable["exp.Table"]]
) -> EdgePlan:
    """The entity graph as a refresh reads it: every relationship stating edges under a confirmed
    PART_OF or RELATED_TO term edge between its ends' entities (REQ-2281 rule 3,
    :mod:`provisa.entities.edge_derivation`), each of one type. ``table_node(row)`` is the table
    node the serving engine reads a relationship's source table by (REQ-913)."""
    from provisa.entities import graph_store
    from provisa.entities.edge_derivation import (
        derived_relationships,
        referenced_end,
        row_key_columns,
        types_in_force,
    )
    from provisa.entities.graph import Typing
    from provisa.entities.groundings import entity_sources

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
        typed = (Typing(d.edge_type, d.inverted),)
        end = referenced_end(
            sources, d.end_entity, rel["target_table_id"], rel["target_column"], rules
        )
        assert end is not None  # a stating relationship's end resolves (edge_derivation._ends)
        declared.append(
            DeclaredEdges(
                table_id=rel["table_id"],
                source_id=rel["source_id"],
                schema_name=rel["schema_name"],
                source=EdgeSource(
                    id=d.id,
                    domain_id=rel["domain_id"],
                    table_name=rel["table_name"],
                    table_ref=await table_node(dict(rel)),
                    fk_column=rel["source_column"],
                    end=end,
                    typings=typed,
                    row_columns=row_key_columns(sources, d.row_entity, rel["table_id"]),
                ),
            )
        )
    hub_exclusions = [
        Exclusion(hub_key=e["hub_key"])
        for n in sorted(named)
        for e in await store.active_exclusions(conn, n)
        if e["domain_id"] is None
    ]
    return EdgePlan(
        declared=declared,
        types=types,
        entities=entities,
        feeding=feeding,
        exclusions=await graph_store.active_edge_exclusions(conn),
        hub_exclusions=hub_exclusions,
    )
