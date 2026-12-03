# Copyright (c) 2026 Kenneth Stott
# Canary: 4b7e1d2a-93c5-4f08-a6e1-58d0c2b9f317
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 HUB AND LINKS (amended 2026-12-01): each entity's hub and values table and each
domain's link and entity edge table is a registered materialized view.

* :func:`sync` -- the registrations, a set declared from the model: a hub and a values view for
  each entity in service (and each built-in text entity holding a name), a link view for each
  domain grounding an entity or holding a scanned text column, an edge view for each domain
  stating an entity relationship. A view the model no longer declares is removed, as a startup
  seed removes the built-in tables it no longer declares (``table.remove_registrations``); a
  changed definition registers the view again. Each is a registered table of the derived source
  (:data:`served.VIEW_SCHEMA`) in its domain, listed and governed as any table is. Every schema
  build runs it, so every change to an entity, a grounding, a scanned column or an edge
  declaration (each followed by a build) is registered by the build that serves it.
* Each view's definition is its build's inputs: a link view's is its domain's observation SELECT
  over its grounded tables (and its scanned text columns); a hub's reads its entity's link views,
  a values view its hub, an edge view its domain's edge observation SELECT. The materialized view
  machinery reads its inputs (signals, the event graph's edges, the readable-input check) from it
  and never runs it: its build is :func:`build` (``mv.refresh.refresh_mv`` and the event loop's
  generate handler both hand a view whose build names an entity view to it).
* :func:`build` -- one view's build: a link view rebuilds its domain's observations of each entity
  it grounds, where its inputs moved; a hub view resolves its entity from every feeding domain's
  observations into its links, the hub and its values, and maps it to its broader entities; a
  values view is written by its hub's build; an edge view rebuilds its domain's edges.
* :func:`first_builds` -- each registered view whose stored table does not stand yet is built once,
  after the schema build that registered it.
* :func:`refresh` -- a steward's refresh, a grounding change's and a text scan's: the named
  entities' views, then the edge views, each refreshed by the materialized view machinery.
"""

# Requirements: REQ-2281

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from provisa.core.models import DERIVED_SOURCE_ID
from provisa.entities.served import (
    EDGES,
    HUB,
    LINKS,
    VALUES,
    VIEW_SCHEMA,
    ServedTable,
    edge_table,
    entity_view,
    hub_table,
    link_table,
    registered_type,
    values_table,
)

if TYPE_CHECKING:
    from provisa.core.database import Connection
    from provisa.entities.plans import EdgePlan, EntityPlan
    from provisa.entities.runner import EntityStore
    from provisa.entities.text.scope import ScanTarget
    from provisa.mv.models import MVDefinition

log = logging.getLogger(__name__)

#: The order the views of a refresh are built in: a hub reads its link views' observations, a
#: values view is its hub's, an edge reads the link tables.
BUILD_ORDER = (LINKS, HUB, VALUES, EDGES)


def _quote(*parts: str) -> str:
    return ".".join('"' + p.replace('"', '""') + '"' for p in parts)


def _lit(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


async def semantic_ref(row: dict) -> str:
    """The reference a definition reads a registered table by: its source's model catalog, its
    schema and its name, the one spelling of it no other table shares (``view_inputs``)."""
    from provisa.compiler.naming import source_to_catalog

    return _quote(source_to_catalog(row["source_id"]), row["schema_name"], row["table_name"])


def _view_ref(view: ServedTable) -> str:
    # REQ-2281: reference the physical storage table (target_table = mv_{table_name}) so the
    # reference resolves in ModelIndex, which indexes MV target_table names.  Using table_name
    # (no prefix) left the reference unresolvable, causing require_readable_inputs to raise
    # ViewInputNotReadable and refresh_mv to return without calling entity_build.
    return _quote(VIEW_SCHEMA, view.target_table)


def _none(columns: Iterable[tuple[str, str]]) -> str:
    """A SELECT of ``columns`` with no rows and no input."""
    listed = ", ".join(f"CAST(NULL AS {kind}) AS {name}" for name, kind in columns)
    return f"SELECT {listed} WHERE 1 = 0"


def _text_input(target: "ScanTarget", ref: str) -> str:
    """A scanned text column as an input of its domain's link view, in the observation columns:
    its mentions are written by the scanner (``_entity_text``)."""
    from provisa.entities.build import OBS_COLUMNS

    cols = []
    for name, kind in OBS_COLUMNS:
        if name == "raw_value":
            cols.append(f"CAST({_quote(target.column_name)} AS TEXT) AS raw_value")
        elif name == "source_ref":
            cols.append(f"{_lit(target.source_ref)} AS source_ref")
        else:
            cols.append(f"CAST(NULL AS {kind}) AS {name}")
    return f"SELECT {', '.join(cols)} FROM {ref}"


def link_definition(
    domain_id: str, plans: Iterable["EntityPlan"], text: Iterable[tuple["ScanTarget", str]]
) -> str:
    """Domain ``domain_id``'s link view: its observations of each entity it grounds, read from its
    grounded tables, and its scanned text columns."""
    from provisa.entities.build import OBS_COLUMNS, observation_select

    parts = [
        sql
        for plan in plans
        if (sql := observation_select(plan.entity, plan.groundings, domain_id)) is not None
    ]
    parts += [_text_input(t, ref) for t, ref in text if t.domain_id == domain_id]
    return " UNION ALL ".join(parts) if parts else _none(OBS_COLUMNS)


def hub_definition(plan: "EntityPlan") -> str:
    """Entity ``plan``'s hub view: a view over its link views."""
    reads = [
        f"SELECT DISTINCT hub_key FROM {_view_ref(link_table(d))} "
        f"WHERE entity = {_lit(plan.entity.name)}"
        for d in sorted(plan.domains)
    ]
    return " UNION ".join(reads) if reads else _none([("hub_key", "TEXT")])


def values_definition(entity_name: str) -> str:
    """Entity ``entity_name``'s values view: its hub's rows' values."""
    return f"SELECT hub_key FROM {_view_ref(hub_table(entity_name))}"


def edge_definition(domain_id: str, plan: "EdgePlan") -> str:
    """Domain ``domain_id``'s edge view: its edge observations, read from its declared tables."""
    from provisa.entities.graph import EDGE_OBS_COLUMNS, edge_observation_select

    found = edge_observation_select(plan.sources, plan.entities, domain_id)
    return found if found is not None else _none(EDGE_OBS_COLUMNS)


@dataclass(frozen=True)
class Declared:
    """A view the model declares, with its definition."""

    view: ServedTable
    sql: str


async def declared(conn: "Connection") -> list[Declared]:
    """Every entity view the model declares now (see :func:`sync`)."""
    from provisa.entities.plans import load_edge_plan, load_plans
    from provisa.entities.text.scope import load_targets

    plans = await load_plans(conn, semantic_ref)
    targets = await load_targets(conn)
    text = [(t, await semantic_ref(asdict(t))) for t in targets]
    edge_plan = await load_edge_plan(conn, semantic_ref)
    out: list[Declared] = []
    for plan in plans:
        name = plan.entity.name
        out.append(Declared(hub_table(name), hub_definition(plan)))
        out.append(Declared(values_table(name), values_definition(name)))
    domains = {d for p in plans for d in p.domains} | {t.domain_id for t in targets}
    for domain_id in sorted(domains):
        mine = [p for p in plans if domain_id in p.domains]
        out.append(Declared(link_table(domain_id), link_definition(domain_id, mine, text)))
    for domain_id in sorted(edge_plan.domains):
        out.append(Declared(edge_table(domain_id), edge_definition(domain_id, edge_plan)))
    return out


async def _role_ids(conn: "Connection") -> list[str]:
    """Every role of the org: each column of a view is granted to all of them, so who reads it is
    who reaches its domain, as for any domain-scoped column; a steward narrows it as on any
    table."""
    from provisa.core.schema_org import roles

    return sorted(r.id for r in (await conn.execute_core(select(roles.c.id))).fetchall())


def _registration(view: ServedTable, sql: str, role_ids: list[str]) -> Any:
    from provisa.core.models import Column, Table

    return Table(
        source_id=DERIVED_SOURCE_ID,
        domain_id=view.domain_id,
        schema_name=VIEW_SCHEMA,
        table_name=view.table_name,
        alias=view.alias,
        description=view.description,
        columns=[
            Column(
                name=name,
                data_type=registered_type(kind),
                visible_to=list(role_ids),
                is_primary_key=name == view.primary,
            )
            for name, kind in view.columns
        ],
        view_sql=sql,
        materialize=True,
    )


async def registered(conn: "Connection") -> dict[str, dict]:
    """The entity views registered now, by stored name: each row's id, alias, domain, definition
    and whether it is retired."""
    from provisa.core.schema_org import registered_tables as rt

    rows = (
        await conn.execute_core(
            select(
                rt.c.id,
                rt.c.source_id,
                rt.c.schema_name,
                rt.c.table_name,
                rt.c.alias,
                rt.c.domain_id,
                rt.c.view_sql,
                rt.c.retired,
            ).where(rt.c.source_id == DERIVED_SOURCE_ID, rt.c.schema_name == VIEW_SCHEMA)
        )
    ).fetchall()
    return {r.table_name: dict(r._mapping) for r in rows}


async def sync(conn: "Connection") -> bool:
    """Register each entity view the model declares, and remove each it no longer declares. A
    view registered with the same definition, alias and domain is left as it is. True when a
    registration changed."""
    from provisa.core.repositories import table as table_repo

    wanted = {d.view.table_name: d for d in await declared(conn)}
    held = await registered(conn)
    role_ids: list[str] | None = None
    changed = False
    for name in sorted(wanted):
        d = wanted[name]
        row = held.get(name)
        if row is not None and row["retired"]:
            await table_repo.restore(conn, row["id"])
            changed = True
        if (
            row is not None
            and (row["view_sql"] or "") == d.sql
            and row["alias"] == d.view.alias
            and row["domain_id"] == d.view.domain_id
        ):
            continue
        if role_ids is None:
            role_ids = await _role_ids(conn)
        await table_repo.upsert(conn, _registration(d.view, d.sql, role_ids))
        changed = True
    for name in sorted(set(held) - set(wanted)):
        await table_repo.discard(conn, held[name]["id"])
        changed = True
    return changed


# -- the builds --------------------------------------------------------------------------------


def view_target(state: Any) -> Any:
    """Where the bound org environment's materialized views are stored."""
    from provisa.entities.runner import ViewTarget

    runtime = state.federation_engine
    catalog, schema = runtime.materialize_store_target(state.active_org_id)
    return ViewTarget(catalog, schema, runtime.engine.catalog_qualified)


def entity_store(state: Any, reason: str) -> "EntityStore":
    """Where the bound org environment's entity views and store tables are written: through the
    store broker for an embedded DuckDB-file store, else as the engine's SQL into its store."""
    from provisa.entities.runner import BrokerStore, EngineStore

    runtime = state.federation_engine
    views = view_target(state)
    broker = runtime.mv_store_broker()
    if broker is not None:
        return BrokerStore(runtime, views, broker, reason=reason)
    backend = runtime.engine.backend
    return EngineStore(runtime, views, catalog=backend.replica_read_catalog(state), reason=reason)


async def _ensure(store: "EntityStore", view: ServedTable) -> None:
    """The view's stored table, created empty when it does not stand yet."""
    from provisa.entities.build import _create

    await store.prepare()
    await store.run(_create(store.ref(view), view.columns))


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


async def _signal(state: Any, domain_id: str, tagged: list) -> str | None:
    """The domain's change signal: its grounded (or declared) tables' input token
    (``mv.input_signals``), None when one of them offers none."""
    from provisa.mv.input_signals import gather_input_signals, input_token
    from provisa.mv.models import TableIdentity

    del domain_id
    inputs = list({TableIdentity(t.source_id, t.schema_name, t.table_name): None for t in tagged})
    return input_token(await gather_input_signals(state.federation_engine, inputs), inputs)


def _physical_ref(state: Any) -> Callable[[dict], Awaitable[str]]:
    from provisa.mv.models import TableIdentity

    runtime = state.federation_engine

    async def table_ref(column: dict) -> str:
        return await runtime.read_ref(
            TableIdentity(column["source_id"], column["schema_name"], column["table_name"])
        )

    return table_ref


async def build(state: Any, kind: str, key: str) -> None:
    """The build of the ``kind`` entity view of ``key`` on the bound org environment's engine:
    what the materialized view machinery runs as its refresh."""
    from provisa.api._entity_tables import ENTITY_LOCKS, bound, held, scan_book
    from provisa.entities.plans import load_plans
    from provisa.entities.runner import map_broader, refresh_observations, refresh_plan

    view = entity_view(kind, key)
    store = entity_store(state, f"{kind} {key}")
    assert state.model_db is not None, "an org's entities are its model"
    book = scan_book()
    signals = lambda d, tagged: _signal(state, d, tagged)  # noqa: E731
    if kind == EDGES:
        await _build_edges(state, key, store)
        return
    async with state.model_db.acquire() as conn:
        plans = await load_plans(conn, _physical_ref(state))
    if kind == LINKS:
        await _ensure(store, view)
        for plan in plans:
            if key not in plan.domains:
                continue
            async with held(ENTITY_LOCKS, (*bound(), plan.entity.name)):
                await refresh_observations(plan, store, key, book=book, signals=signals)
        return
    if kind == VALUES:
        # Written by its hub's build, which resolves the hub and its values together.
        await _ensure(store, view)
        return
    by_name = {p.entity.name: p for p in plans}
    plan = by_name.get(key)
    await _ensure(store, view)
    await _ensure(store, values_table(key))
    if plan is None:
        return
    async with held(ENTITY_LOCKS, (*bound(), key)):
        await refresh_plan(plan, store, book=book, now=_now(), signals=signals)
    # REQ-2281 (amended 2026-12-01): its hub rows mapped to its broader entities'.
    async with held(ENTITY_LOCKS, (*bound(), "")):
        await map_broader(plans, store, only=key)


async def _build_edges(state: Any, domain_id: str, store: "EntityStore") -> None:
    """Domain ``domain_id``'s edge view's build: each association waiting in the entity
    relationship review with no guess is guessed and scored (applied at or above the org's auto
    threshold), then the domain's edges are rebuilt from its declarations and the link tables."""
    from provisa.api._entity_tables import ENTITY_LOCKS, bound, held, scan_book
    from provisa.entities.edge_derivation import engine_measurer, model_guesser, score_pending
    from provisa.entities.graph import EdgeCycle
    from provisa.entities.plans import load_edge_plan
    from provisa.entities.runner import refresh_edges

    await _ensure(store, edge_table(domain_id))
    guesser = await model_guesser(state.model_db)
    async with state.model_db.acquire() as conn:
        measurer = await engine_measurer(
            conn, entity_store(state, "entity edge scores"), _physical_ref(state)
        )
        await score_pending(conn, guesser, measure=measurer)
    async with state.model_db.acquire() as conn:
        plan = await load_edge_plan(conn, _physical_ref(state))
    book = scan_book()
    async with held(ENTITY_LOCKS, (*bound(), "")):
        try:
            await refresh_edges(
                plan,
                store,
                book=book,
                now=_now(),
                signals=lambda d, declared: _signal(state, d, declared),
                only=domain_id,
            )
        except EdgeCycle as cycle:
            book.cycle = cycle
            raise


def view_of_build(mv: "MVDefinition") -> ServedTable | None:
    """The entity view ``mv`` is the build of, None for any other view."""
    if mv.entity_view is None:
        return None
    kind, key = mv.entity_view
    return entity_view(kind, key)


async def landed_rows(state: Any, view: ServedTable) -> int:
    """The rows ``view``'s stored table holds."""
    store = entity_store(state, f"rows of {view.alias}")
    [(n,)] = await store.read(f"SELECT COUNT(*) FROM {store.ref(view)}")
    return int(n)


def generate(state: Any, mv: "MVDefinition") -> Any:
    """The event loop's generate handler of ``mv`` when it is an entity view's build; None
    otherwise. Each fire runs :func:`build` and reports the rows its stored table holds."""
    view = view_of_build(mv)
    if view is None:
        return None

    async def _generate(
        pending: list[dict],
        *,
        prior_hash: str | None = None,
        ctx: Any = None,
        preprocess: Any = None,
        forced: bool = False,
    ) -> tuple[str, dict, str | None] | None:
        del pending, prior_hash, ctx, preprocess, forced
        await build(state, view.kind, view.key)
        return "replace", {"rows": await landed_rows(state, view)}, None

    return _generate


def columns(mv: "MVDefinition") -> list[tuple[str, str]] | None:
    """The output columns of ``mv`` when it is an entity view's build (its stored table's, as its
    build writes them), None otherwise."""
    view = view_of_build(mv)
    if view is None:
        return None
    return [(name, registered_type(kind)) for name, kind in view.columns]


def _registered_builds(state: Any) -> list[tuple[ServedTable, "MVDefinition"]]:
    """The registered entity view builds, in :data:`BUILD_ORDER`."""
    out = [(view, mv) for mv in state.mv_registry.all() if (view := view_of_build(mv)) is not None]
    return sorted(out, key=lambda vm: (BUILD_ORDER.index(vm[0].kind), vm[0].table_name))


async def _refresh(state: Any, mv: "MVDefinition") -> None:
    from provisa.mv.refresh import refresh_mv

    await refresh_mv(
        state.federation_engine,
        mv,
        state.mv_registry,
        store=state.model_db,
        ledger=state.tenant_db,
    )


async def first_builds(state: Any) -> list[str]:
    """Each registered entity view whose stored table does not stand yet, built once through the
    materialized view machinery, links first. Returns the ids of the builds run."""
    store = entity_store(state, "first builds")
    ran: list[str] = []
    for view, mv in _registered_builds(state):
        if await store.exists(view):
            continue
        await _refresh(state, mv)
        ran.append(mv.id)
    return ran


async def refresh(state: Any, names: set[str] | None, *, edges: bool) -> None:
    """Refresh entities ``names`` (None: every one) through the materialized view machinery: the
    link views of their domains, their hubs and values, then (``edges``) every edge view. An edge
    view's build refused for a hierarchical cycle raises it (:class:`EdgeCycle`), as a steward's
    refresh answers it by name; every other failure is its view's error."""
    from provisa.api._entity_tables import scan_book
    from provisa.entities.plans import load_plans
    from provisa.mv.refresh import refresh_failure

    async with state.model_db.acquire() as conn:
        plans = await load_plans(conn, semantic_ref)
    chosen = [p for p in plans if names is None or p.entity.name in names]
    entities = {p.entity.name for p in chosen}
    domains = {d for p in chosen for d in p.domains}
    book = scan_book()
    book.cycle = None
    for view, mv in _registered_builds(state):
        wanted = (
            (view.kind == LINKS and view.key in domains)
            or (view.kind in (HUB, VALUES) and view.key in entities)
            or (view.kind == EDGES and edges)
        )
        if not wanted:
            continue
        await _refresh(state, mv)
        if view.kind == EDGES and book.cycle is not None:
            raise book.cycle
        failure = refresh_failure(mv)
        if failure is not None:
            log.warning("entity view %s: %s", view.alias, failure)
