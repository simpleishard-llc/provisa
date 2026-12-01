# Copyright (c) 2026 Kenneth Stott
# Canary: 53ea5410-e41b-400b-bbd8-846e45b6f20e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281: what a build of each entity reads from the model store -- the entity with its rules
and aliases, the columns tagged with it (each with the formatting rules it adds and the reference
that reads its table on the serving engine), and its active exclusions."""

# Requirements: REQ-2281

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from provisa.entities import store
from provisa.entities.build import Exclusion, SourceColumn
from provisa.entities.model import Entity
from provisa.entities.text.found import approved_values

if TYPE_CHECKING:
    from provisa.core.database import Connection


@dataclass(frozen=True)
class TaggedColumn:
    """A column tagged with an entity: its registered table (id, source and schema, what its
    change signal and its generated relationship name) and the column as a build reads it."""

    table_id: int
    source_id: str
    schema_name: str
    column: SourceColumn

    @property
    def domain_id(self) -> str:
        return self.column.domain_id

    @property
    def table_name(self) -> str:
        return self.column.table_name

    @property
    def column_name(self) -> str:
        return self.column.column_name


@dataclass(frozen=True)
class EntityPlan:
    term_id: int
    entity: Entity
    tagged: list[TaggedColumn]
    exclusions: list[Exclusion]
    #: REQ-2282: the approved values the statistical model found, (normalized, display).
    found: tuple[tuple[str, str], ...] = ()

    @property
    def sources(self) -> list[SourceColumn]:
        return [t.column for t in self.tagged]

    @property
    def domains(self) -> set[str]:
        return {t.column.domain_id for t in self.tagged}


async def load_plans(
    conn: "Connection", table_ref: Callable[[dict], Awaitable[str]]
) -> list[EntityPlan]:
    """Every entity in service, as a build reads it. ``table_ref(column_row)`` is the SQL
    reference that reads the row's table on the serving engine (its source, schema and table)."""
    rules = await store.column_rules(conn)
    columns = await store.declared_columns(conn)
    plans: list[EntityPlan] = []
    for row in await store.list_entities(conn):
        name = row["name"]
        tagged = [
            TaggedColumn(
                table_id=c["table_id"],
                source_id=c["source_id"],
                schema_name=c["schema_name"],
                column=SourceColumn(
                    domain_id=c["domain_id"],
                    table_name=c["table_name"],
                    table_ref=await table_ref(c),
                    column_name=c["column_name"],
                    column_rules=tuple(rules.get((c["table_name"], c["column_name"]), [])),
                    dating_column=c["watermark_column"],
                ),
            )
            for c in columns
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
        plans.append(
            EntityPlan(
                row["term_id"],
                await store.entity_for_build(conn, name),
                tagged,
                exclusions,
                tuple(await approved_values(conn, name)),
            )
        )
    return plans
