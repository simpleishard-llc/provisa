# Copyright (c) 2026 Kenneth Stott
# Canary: b185e49d-924a-49af-8f92-8f117d218f65
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""No save stores a metric the next model build would refuse (REQ-2438).

A metric that does not compile fails every build and the next start, so each save that can leave
one -- of a metric, or of a table or relationship a metric uses -- compiles the metrics as its own
transaction holds them, by the build's function (``metric_expand.uncompiled_metrics``) over what
the build gives it, and is refused, storing nothing.
"""

# Requirements: REQ-2438, REQ-1317, REQ-2152

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from provisa.api.admin._metric_views import stored_metrics
from provisa.compiler.metric_expand import MetricNotCompiled, uncompiled_metrics

if TYPE_CHECKING:
    from provisa.api.admin.read_rights import DependentsReader
    from provisa.api.admin.types import MutationResult
    from provisa.core.database import Connection
    from provisa.core.models import Metric


async def stored_naming_rules(conn: "Connection") -> list[dict]:
    """The model's naming rules in order, as ``conn`` reads them."""
    from provisa.core.schema_org import naming_rules

    rows = await conn.execute_core(
        select(naming_rules.c.pattern, naming_rules.c.replacement).order_by(naming_rules.c.id)
    )
    return [dict(r._mapping) for r in rows.fetchall()]


class _Undo(Exception):
    """Leaves the savepoint the next build's entity views are registered in."""


async def stored_uncompiled(conn: "Connection") -> dict[str, str]:
    """The metrics that do not compile against the model as ``conn``'s transaction holds it, each
    with why: over the tables, relationships and Class tables the build compiles them against
    (``app_rebuild.compile_model_metrics``), the entity views it registers first (REQ-2281) among
    them. Stores nothing: those views are the build's to register."""
    metrics = await stored_metrics(conn)
    if not metrics:
        return {}
    broken: dict[str, str] = {}
    try:
        async with conn.transaction():
            broken = await _uncompiled(conn, metrics)
            raise _Undo
    except _Undo:
        pass
    return broken


async def _uncompiled(conn: "Connection", metrics: "dict[str, Metric]") -> dict[str, str]:
    from provisa.api._entity_tables import entity_relationships
    from provisa.api._ontology_classes import read_class_tables
    from provisa.api.admin.db_queries import fetch_relationships, fetch_tables
    from provisa.entities.views import sync as sync_entity_views

    await sync_entity_views(conn)
    tables = await fetch_tables(conn)
    withdrawn = await fetch_tables(conn, withdrawn=True)
    classes, _refused = await read_class_tables(conn, tables)
    relationships = await fetch_relationships(conn)
    generated, *_ = await entity_relationships(
        conn, relationships, await stored_naming_rules(conn), tables
    )
    return uncompiled_metrics(
        metrics,
        [*tables, *withdrawn, *classes],
        [*relationships, *generated, *await fetch_relationships(conn, withdrawn=True)],
    )


@dataclass(frozen=True)
class MetricCheck:
    """The metrics that did not compile before a save, taken at the start of its transaction. One
    of them does not refuse a save that is not of it, so a store that holds several is corrected
    one save at a time."""

    already: frozenset[str]

    @classmethod
    async def begin(cls, conn: "Connection") -> "MetricCheck":
        return cls(frozenset(await stored_uncompiled(conn)))

    async def require(self, conn: "Connection", saved: Collection[str] = ()) -> None:
        """Refuse (``MetricNotCompiled``) the save ``conn``'s transaction holds when a metric it
        saves (``saved``) does not compile, or one that compiled before it no longer does. Run
        inside the transaction, after its writes: raising undoes them."""
        broken = {
            name: why
            for name, why in (await stored_uncompiled(conn)).items()
            if name in saved or name not in self.already
        }
        if broken:
            raise MetricNotCompiled(broken)


async def told_refusal(
    conn: "Connection",
    reader: "DependentsReader",
    refused: MetricNotCompiled,
    saved: Collection[str] = (),
) -> MetricNotCompiled | None:
    """``refused`` as ``reader`` is answered it (REQ-2152): of the metrics the save would break,
    those it is saving (``saved``) and those ``reader`` may read. None when it may read none."""
    from provisa.core.repositories import metric as metric_repo

    told: dict[str, str] = {}
    for name, why in refused.broken.items():
        row = None if name in saved else await metric_repo.get(conn, name)
        if name in saved or (row is not None and reader.metric(row)):
            told[name] = why
    return MetricNotCompiled(told) if told else None


#: What a caller that may read none of the metrics its save would break is told.
UNREAD = "A metric outside your grants uses what this save changes"


async def metric_refusal(
    info: Any, conn: "Connection", refused: MetricNotCompiled, saved: Collection[str] = ()
) -> "MutationResult":
    """A refused save's answer to the caller behind ``info`` (:func:`told_refusal`)."""
    from provisa.api.admin.read_rights import reader_for
    from provisa.api.admin.types import MutationResult

    told = await told_refusal(conn, reader_for(info), refused, saved)
    if told is None:
        return MutationResult(success=False, message=UNREAD, code="model.metric_unread")
    return MutationResult(
        success=False, message=str(told), code=told.code, params=dict(told.params)
    )
