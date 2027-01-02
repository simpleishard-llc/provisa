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
from provisa.compiler.metric_expand import (
    MetricNotCompiled,
    uncompiled_metrics,
    unresolved_metrics,
)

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


#: What the build compiles the metrics over: the tables and the relationships.
_Model = tuple[list[dict], list[dict]]


async def stored_uncompiled(conn: "Connection") -> dict[str, str]:
    """The metrics that do not compile against the model as ``conn``'s transaction holds it, each
    with why (:class:`_ModelHeld`)."""
    metrics = await stored_metrics(conn)
    return (await _ModelHeld.read(conn, metrics)).uncompiled() if metrics else {}


@dataclass(frozen=True)
class _ModelHeld:
    """The metrics and the model as a transaction held them when this was read, to compile any of
    those metrics over later.

    A metric is compiled over the tables as they are registered (:func:`_registered_model`). The
    rest of what the build compiles it over, the entity views and Classes the build makes, only
    adds tables and relationships. That model (``built``, :func:`_model_read`) is made only when a
    metric reads what the registered one does not hold (``unresolved``), for those metrics."""

    metrics: "dict[str, Metric]"
    registered: _Model
    unresolved: frozenset[str]
    built: _Model | None

    @classmethod
    async def read(
        cls, conn: "Connection", metrics: "dict[str, Metric]", only: Collection[str] | None = None
    ) -> "_ModelHeld":
        """``only``: the metrics that may be compiled over it; None, every one."""
        registered = await _registered_model(conn)
        unresolved = frozenset(unresolved_metrics(metrics, *registered, only=only))
        built = await _model_read(conn) if unresolved else None
        return cls(metrics, registered, unresolved, built)

    def uncompiled(self, only: Collection[str] | None = None) -> dict[str, str]:
        """The metrics (``only``: of these alone) that do not compile, each with why. Compiles
        each once."""
        asked = set(self.metrics) if only is None else set(only)
        broken = uncompiled_metrics(self.metrics, *self.registered, only=asked - self.unresolved)
        if self.built is not None:
            broken |= uncompiled_metrics(self.metrics, *self.built, only=asked & self.unresolved)
        return {name: broken[name] for name in self.metrics if name in broken}


async def _registered_model(conn: "Connection") -> _Model:
    """The registered tables and relationships the next build leaves as they are: less the entity
    views and the views adopted from them, which it brings to the model first (REQ-2281)."""
    from provisa.api.admin.db_queries import fetch_relationships, fetch_tables
    from provisa.core.schema_org import registered_tables as t
    from provisa.entities.served import is_entity_view

    adopted = {
        r.id
        for r in (
            await conn.execute_core(select(t.c.id).where(t.c.golden_record.is_not(None)))
        ).fetchall()
    }
    tables = [*await fetch_tables(conn), *await fetch_tables(conn, withdrawn=True)]
    return (
        [row for row in tables if row["id"] not in adopted and not is_entity_view(row)],
        [*await fetch_relationships(conn), *await fetch_relationships(conn, withdrawn=True)],
    )


async def _model_read(conn: "Connection") -> _Model:
    """The tables, relationships and Class tables the build compiles the metrics against
    (``app_rebuild.compile_model_metrics``), as ``conn``'s transaction holds the model, the entity
    views it registers first (REQ-2281) among them. Stores nothing: those views are the build's to
    register."""
    read: _Model = ([], [])
    try:
        async with conn.transaction():
            read = await _model_of(conn)
            raise _Undo
    except _Undo:
        pass
    return read


async def _model_of(conn: "Connection") -> _Model:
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
    return (
        [*tables, *withdrawn, *classes],
        [*relationships, *generated, *await fetch_relationships(conn, withdrawn=True)],
    )


async def table_save_reads(
    conn: "Connection", source_id: str, schema_name: str, table_name: str, alias: str | None
) -> frozenset[str] | None:
    """Every name a metric may read the table a save writes by: as it is stored before the save
    and as the save names it. None for a table a Class is grounded in (REQ-2163): the Class table
    the build derives from it, whatever its name, is the save's too."""
    from provisa.compiler.metric_dimensions import table_names
    from provisa.core.schema_org import registered_tables as t

    names = table_names({"table_name": table_name, "alias": alias})
    stored = (
        await conn.execute_core(
            select(t.c.alias, t.c.class_term_id).where(
                t.c.source_id == source_id,
                t.c.schema_name == schema_name,
                t.c.table_name == table_name,
            )
        )
    ).fetchone()
    if stored is None:
        return frozenset(names)
    if stored.class_term_id is not None:
        return None
    return frozenset(names | table_names({"table_name": table_name, "alias": stored.alias}))


async def _plain_table_names(conn: "Connection") -> set[str]:
    """The names only registered tables of a source answer to: a name an entity view (REQ-2281)
    or a Class (REQ-2163) answers to, or none, is the build's to derive."""
    from provisa.compiler.metric_dimensions import table_names
    from provisa.core.models import DERIVED_SOURCE_ID
    from provisa.core.schema_org import registered_tables as t

    rows = (
        await conn.execute_core(
            select(t.c.source_id, t.c.table_name, t.c.alias).where(t.c.retired.is_(False))
        )
    ).fetchall()
    plain = {n for r in rows if r.source_id != DERIVED_SOURCE_ID for n in table_names(r._mapping)}
    derived = {n for r in rows if r.source_id == DERIVED_SOURCE_ID for n in table_names(r._mapping)}
    return plain - derived


def _reading(
    metrics: "dict[str, Metric]", reads: Collection[str], plain: Collection[str]
) -> frozenset[str]:
    """The metrics a save of the tables named ``reads`` can change the compiling of: each that reads
    one of them, joins more than one table (its path may run through one), or reads a table the
    build derives (an entity view, a Class) or none; and each whose tables cannot be told."""
    from provisa.compiler.metric_expand import metric_read_tables

    out: set[str] = set()
    for name, metric in metrics.items():
        try:
            read = metric_read_tables(name, metric.expression, metric.from_fact, metrics)
        except ValueError:
            out.add(name)
            continue
        if len(read) > 1 or any(table in reads or table not in plain for table in read):
            out.add(name)
    return frozenset(out)


@dataclass(frozen=True)
class MetricCheck:
    """What a save's check needs of the model before it, taken at the start of its transaction:
    the metrics it checks (``scope``, None for every one) and, where it checks any, the metrics and
    the model as they were (``before``), to tell which of them did not compile before the save. One
    that did not does not refuse a save that is not of it, so a store that holds several is
    corrected one save at a time."""

    scope: frozenset[str] | None
    before: _ModelHeld | None

    @classmethod
    async def begin(cls, conn: "Connection", reads: Collection[str] | None = None) -> "MetricCheck":
        """``reads``: every name of the tables the save writes, as metrics read them
        (:func:`table_save_reads`); None when it may change any part of the model. Only the
        metrics such a save can break are checked, and the model is read only when there are any."""
        metrics = await stored_metrics(conn)
        scope = None if reads is None else _reading(metrics, reads, await _plain_table_names(conn))
        if not metrics or scope == frozenset():
            return cls(scope, None)
        return cls(scope, await _ModelHeld.read(conn, metrics, scope))

    async def require(self, conn: "Connection", saved: Collection[str] = ()) -> None:
        """Refuse (``MetricNotCompiled``) the save ``conn``'s transaction holds when a metric it
        saves (``saved``) does not compile, or one that compiled before it no longer does. Each
        metric is compiled once, as the save leaves it; one that does not compile is compiled as it
        was before only to tell whether it did then. Run inside the transaction, after its writes:
        raising undoes them."""
        if self.scope == frozenset() and not saved:
            return
        metrics = await stored_metrics(conn)
        checked = (
            set(metrics) if self.scope is None else {*self.scope, *saved}.intersection(metrics)
        )
        if not checked:
            return
        broken = (await _ModelHeld.read(conn, metrics, checked)).uncompiled(checked)
        was: Collection[str] = ()
        if self.before is not None:
            was = self.before.uncompiled(broken.keys() - set(saved))
        refused = {name: why for name, why in broken.items() if name not in was}
        if refused:
            raise MetricNotCompiled(refused)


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
