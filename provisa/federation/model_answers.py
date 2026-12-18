# Copyright (c) 2026 Kenneth Stott
# Canary: 5ab43a3f-ef40-4501-875a-1aedb2cc2007
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What the model answers for every request, answered when the model changes (REQ-2403).

A request pays only for what its model uses. Whether an engine can have gone idle, which tables a
read must ask residency about, whether a join may need rows fetched by key and whether any source
is read by Provisa itself are properties of the registry, the replica routes and the bound engine,
not of a request. They are answered once for each version of those and read by every request: a
model with no replica, region, row-level table or scale-to-zero engine is asked none of them.

A schema build prepares the answers once it has published (``registry_view.read_registry``); a
registry write made outside one is answered by the first read that asks residency. A request that
finds no answers in force asks each question itself, as it would for a model that uses them all.
"""

# Requirements: REQ-2403, REQ-1448, REQ-1661, REQ-1865

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

_ATTR = "model_answers"


@dataclass(frozen=True, eq=False)
class ModelAnswers:
    """The answers of one version of one org environment's model on its engine."""

    #: The engine may be stopped or restarted apart from this process (REQ-1448, REQ-2073), so a
    #: read makes sure it serves first and recovers a dial that reached nothing.
    wakes: bool
    #: The registered tables a read of which may wait on a replica, read another region or read a
    #: view's copy (``query_residency.ensure_resident``). A read of none of them waits on nothing.
    judged: frozenset[int]
    #: Some table's rows are fetched by key (REQ-1865), which a join may have to supply.
    row_level: bool
    #: Some source's rows are fetched by Provisa itself for a statement (an API, a code source, a
    #: native search), so a statement may have to be filled before the engine reads it.
    fills: bool
    generation: tuple[Any, ...]
    #: The objects answered from, compared by identity: the routes, the engine and the published
    #: tables, then the registry's own sources and tables.
    published: tuple[Any, ...]
    registry: tuple[Any, ...]

    def asks_residency(self, plan: Any) -> bool:
        """Whether running ``plan`` may have to wait for, fetch or attach rows first. Judged by
        every table the governed statement reads (``plan.read_table_ids``), a row rule's included
        (REQ-1366): a replica only a rule reads is waited for as one the statement names."""
        assert plan.read_table_ids is not None, "a plan built without the tables it reads"
        return (
            self.row_level
            or bool(plan.pk_bounds)
            or not self.judged.isdisjoint(plan.read_table_ids)
        )


def _holder(state: Any) -> Any:
    """Where the bound org's answers are held: its runtime, resolved once, or a state that routes
    nothing (one made for one org, a steward's preview) itself."""
    return state._active_runtime() if hasattr(type(state), "_active_runtime") else state


def _published(state: Any, holder: Any) -> tuple[Any, ...]:
    return (
        getattr(holder, "replica_routes", None),
        # The state's: an org without an engine of its own runs on the deployment's (REQ-1244).
        getattr(state, "federation_engine", None),
        getattr(holder, "tables", None),
    )


def _same(held: tuple[Any, ...], now: tuple[Any, ...]) -> bool:
    return all(a is b for a, b in zip(held, now, strict=True))


def answers_in_force(state: Any) -> ModelAnswers | None:
    """The answers made for the model ``state`` serves now; None when none are, and a request asks
    each question itself. Reads no store."""
    from provisa.federation.registry_view import registry_generation

    holder = _holder(state)
    held = getattr(holder, _ATTR, None)
    if not isinstance(held, ModelAnswers):
        return None
    if held.generation != registry_generation(state):
        return None
    return held if _same(held.published, _published(state, holder)) else None


def wakes_engine(state: Any) -> bool:  # REQ-1448
    """Whether a request makes sure its engine serves before it dispatches."""
    answers = answers_in_force(state)
    return answers is None or answers.wakes


async def model_answers(state: Any) -> ModelAnswers:
    """The answers in force for ``state``, which has an engine and a model store: those held, or
    made now from the registry at its current generation and held for the next request."""
    from provisa.federation.registry_view import (
        registered_sources,
        registry_generation,
        tables_a_read_judges,
    )

    # Taken before the registry is read: a change meanwhile leaves the answers behind.
    generation = registry_generation(state)
    sources, tables = await registered_sources(state), await tables_a_read_judges(state)
    held = answers_in_force(state)
    if held is not None and _same(held.registry, (sources, tables)):
        return held
    holder = _holder(state)
    published = _published(state, holder)
    answers = await _answered(state, sources, tables, generation, published)
    setattr(holder, _ATTR, answers)
    return answers


async def prepare(state: Any) -> None:
    """Answer the model just published, so the first request after a change finds it answered. A
    runtime with no engine or no store yet reads nothing through them: it has no answers."""
    engine = getattr(state, "federation_engine", None)
    if engine is not None and getattr(state, "model_db", None) is not None:
        await model_answers(state)


async def _answered(
    state: Any,
    sources: list[Any],
    tables: list[Any],
    generation: tuple[Any, ...],
    published: tuple[Any, ...],
) -> ModelAnswers:
    from provisa.federation import k8s_provisioner
    from provisa.federation.backend import EngineBackend
    from provisa.federation.query_residency import active_row_materialize_tables
    from provisa.federation.strategy import engine_attaches
    from provisa.jdbc_source.attach import reach_type

    routes, engine, _tables = published
    backend = engine.engine.backend
    by_id = {s.id: s for s in sources}
    attached = {s.id: engine_attaches(engine, reach_type(s, engine)) for s in sources}
    regions = getattr(state, "foreign_regions", None) or {}
    return ModelAnswers(
        # A backend that does not say is taken to be one that may stop.
        wakes=k8s_provisioner.provisioning_available()
        or not isinstance(backend, EngineBackend)
        or backend.starts_apart,
        judged=frozenset(
            t.id for t in tables if _judged(t, by_id, attached, routes, engine, regions)
        ),
        row_level=bool(await active_row_materialize_tables(state)),
        fills=any(_filled(source) for source in sources),
        generation=generation,
        published=published,
        registry=(sources, tables),
    )


def served_from_replica(table: Any, source: Any, routes: Any, *, attached: bool) -> bool:
    """Whether a read of ``table`` is served from a whole-table replica (REQ-826, judged per
    table): the operator's settings put it there, or the engine cannot read its source in place
    (``attached``). A type that owns no replica (ingest, a profiler's results, REQ-1771/REQ-1934)
    is read where it is written, and a table of a generated synthetic dataset (REQ-1939) from its
    copy: neither is ever landed."""
    from provisa.federation.replica_routing import owns_replica

    if table.id in routes.synthetic or not owns_replica(source):
        return False
    return table.id in routes.floored or not attached


def _judged(
    table: Any,
    sources: Mapping[str, Any],
    attached: Mapping[str, bool],
    routes: Any,
    engine: Any,
    regions: Mapping[str, Any],
) -> bool:
    """Whether a read of ``table`` is one ``ensure_resident`` does anything for."""
    from provisa.core.models import DERIVED_SOURCE_ID
    from provisa.federation.replica_converge import builds_here, home_region, whole_copy
    from provisa.federation.replica_routing import home_keeps_by_key, home_keeps_replica

    if table.source_id == DERIVED_SOURCE_ID:
        return True  # where a view's copy is read is the view registry's, which moves by itself
    source = sources.get(table.source_id)
    if source is None:
        return False  # a built-in source's table is never landed
    lands = served_from_replica(table, source, routes, attached=attached[source.id])
    home = home_region(table)
    if home is None or builds_here(home):
        return lands and whole_copy(source, table, engine)
    region = regions[home] if home in regions else None
    return (
        region is None
        or lands
        or home_keeps_by_key(source, table, region)
        or home_keeps_replica(source, table, region)
    )


def _filled(source: Any) -> bool:
    """Whether Provisa may fetch rows of ``source`` itself for a statement: any source but one
    whose own driver runs SQL."""
    from provisa.core.source_type_descriptor import descriptor
    from provisa.executor.drivers.registry import has_driver
    from provisa.federation.connector_contract import contract_for

    stype = getattr(source.type, "value", source.type)
    facts = descriptor(stype)
    return (
        facts.api_caller
        or facts.live_only
        or facts.read_once_per_statement is not None
        or contract_for(stype) is not None
        or not has_driver(stype)
    )


def holds_no_rows_aside(state: Any, table_ids: Iterable[int]) -> bool:
    """Whether nothing this process holds beside the model can answer a read of ``table_ids``: no
    view is registered (REQ-849) and none of the tables' rows are held hot (REQ-230). Both change
    without the model, so this is asked now."""
    if not state.mv_registry.empty:
        return False
    hot = getattr(state, "hot_manager", None)
    return hot is None or not hot.entries_for(table_ids)
