# Copyright (c) 2026 Kenneth Stott
# Canary: 1be55852-c2ea-4b9a-a465-352c6eac807f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The views Provisa generates, after a load that wrote the model's rows whole (REQ-2281, amended
2026-12-29, A GENERATED VIEW'S SQL IS NOT EDITED).

A deploy, an undo and a merge bring each view's stored definition as the tree has it, which may be
older than what generates it here: another metric, another release. No person can correct one, so
the load writes each again from its generator, in its own transaction, and says which it wrote. One
that can no longer be generated refuses the load, unless it could not be before it either.
"""

# Requirements: REQ-2281, REQ-1318, REQ-2282

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import select

from provisa.core.schema_org import entities, glossary_terms, registered_tables

if TYPE_CHECKING:
    from provisa.core.database import Connection


class ViewsNotGenerated(ValueError):
    """The views a load leaves that nothing can generate, each with why."""

    def __init__(self, broken: dict[str, str]) -> None:
        self.broken = broken
        super().__init__("; ".join(f"view {name}: {why}" for name, why in broken.items()))


async def _without_entity(conn: "Connection") -> dict[str, str]:
    """The adopted views in service whose entity the model does not hold in service."""
    from provisa.core.repositories.glossary import table_label

    adopted = (
        await conn.execute_core(
            select(
                registered_tables.c.domain_id,
                registered_tables.c.table_name,
                registered_tables.c.alias,
                registered_tables.c.golden_record,
            ).where(
                registered_tables.c.golden_record.is_not(None),
                registered_tables.c.retired.is_(False),
            )
        )
    ).fetchall()
    if not adopted:
        return {}
    held = set(
        (
            await conn.execute_core(
                select(entities.c.name)
                .join(glossary_terms, glossary_terms.c.id == entities.c.term_id)
                .where(entities.c.retired.is_(False), glossary_terms.c.retired.is_(False))
            )
        ).scalars()
    )
    return {
        table_label(v.domain_id, v.table_name, v.alias): (
            f"it is made from entity {v.golden_record['entity']!r}, which the model does not hold"
        )
        for v in adopted
        if v.golden_record["entity"] not in held
    }


async def uncompiled_views(conn: "Connection", schema: str) -> frozenset[tuple[str, str, str]]:
    """The views composed of metrics that do not compile in the environment of ``schema``, each by
    its source, schema and table name: a load that leaves one so keeps its SQL as it is."""
    from provisa.api.admin._metric_views import compile_metric_views

    async with conn.transaction(), conn.in_schema(schema):
        return frozenset((await compile_metric_views(conn)).uncompiled)


@dataclass(frozen=True)
class GeneratedViews:
    """What the check after a load needs of the model before it: the views nothing could generate
    then, which do not refuse a load that leaves them as they were."""

    broken: frozenset[str]

    @classmethod
    async def begin(cls, conn: "Connection") -> "GeneratedViews":
        from provisa.api.admin._metric_views import compile_metric_views

        compiled = await compile_metric_views(conn)
        return cls(frozenset({*compiled.broken, *await _without_entity(conn)}))

    async def settle(self, conn: "Connection") -> list[str]:
        """Write each generated view's definition again where it differs, and return those views,
        by name. Run inside the load's transaction, after its writes: raising undoes them."""
        from provisa.api.admin._metric_views import compile_metric_views, write_metric_views
        from provisa.reference_library.domain_tables import regenerate

        compiled = await compile_metric_views(conn)
        broken = {**compiled.broken, **await _without_entity(conn)}
        refused = {name: why for name, why in broken.items() if name not in self.broken}
        if refused:
            raise ViewsNotGenerated(refused)
        return sorted([*await write_metric_views(conn, compiled), *await regenerate(conn)])
