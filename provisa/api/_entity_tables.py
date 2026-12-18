# Copyright (c) 2026 Kenneth Stott
# Canary: 688bb2e1-133f-4919-84f8-4b03fffd1368
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281: the entity hubs and link tables in the runtime -- served by every schema build once
built, refreshed on the serving engine, and the schema rebuilt when a refresh first builds a hub.

* :func:`register_entity_tables` -- the schema build's step: each built hub and link table is added
  to the build's tables, and each generated relationship to its relationships, before the schema
  is built from them; the routes that read them from the store are published with the build's.
* :func:`refresh_entities` -- one refresh of every entity in service (or the ones named), on the
  bound org environment's engine (:mod:`provisa.entities.runner`).
"""

# Requirements: REQ-2281

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import logging
import threading
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from provisa.core import request_deadline
from provisa.entities.runner import (
    BrokerStore,
    EngineStore,
    EntityRefreshFailed,
    EntityStore,
    ScanBook,
    ScanStatus,
)

if TYPE_CHECKING:
    from sqlglot import exp

    from provisa.core.database import Connection
    from provisa.entities.alias_review import Evidence
    from provisa.entities.model import Entity
    from provisa.entities.plans import (
        DeclaredEdges,
        DocumentTexts,
        GroundedColumn,
        ListedTable,
        LookedUpTable,
    )
    from provisa.entities.served import ServedTable
    from provisa.entities.references import Link
    from provisa.entities.weights import NameWeight

log = logging.getLogger(__name__)

#: Each org environment's refresh record, by (org, env).
_BOOKS: dict[tuple[str, str], ScanBook] = {}
#: One refresh of an entity at a time in this process, by (org, env, entity): two would interleave
#: their link and hub statements (a tag change's refresh and a steward's, say). A thread lock, not
#: an asyncio one: the two run on different event loops (a request's, a background worker's).
_LOCKS: dict[tuple[str, str, str], threading.Lock] = {}


class _Held:
    """One holding of a lock (:func:`held`). REQ-1905: each try at it and its release are sections the
    request's deadline does not interrupt; the wait between two tries is not one. Ended in the
    door of its block, a holding is dropped with the request, and gives the lock back then."""

    def __init__(self, lock: threading.Lock) -> None:
        self._lock = lock
        self._taken = False

    async def __aenter__(self) -> None:
        shield = request_deadline.shielded()
        while True:
            with shield.lock:
                shield.settle()
                self._taken = self._lock.acquire(blocking=False)
            if self._taken:
                return
            await asyncio.sleep(0.05)

    async def __aexit__(self, *exc_info: object) -> None:
        self._give_back()

    def __del__(self) -> None:
        self._give_back()

    def _give_back(self) -> None:
        shield = request_deadline.shielded()
        with shield.lock:
            shield.settle()
            if self._taken:
                self._taken = False
                self._lock.release()


def held(
    locks: dict[Any, threading.Lock], key: Any
) -> contextlib.AbstractAsyncContextManager[None]:
    """Hold ``locks``' lock ``key``, waiting without blocking the loop; released on any exit, a
    cancellation included. A thread lock, so holders on different event loops (a request's, a
    background worker's, the scheduler's) exclude one another."""
    return _Held(locks.setdefault(key, threading.Lock()))


def _bound() -> tuple[str, str]:
    from provisa.core.request_context import active_env, require_current_org

    return require_current_org(), active_env()


def scan_book() -> ScanBook:
    """The bound org environment's refresh record."""
    return _BOOKS.setdefault(_bound(), ScanBook())


def entity_store(state: Any, reason: str) -> EntityStore:
    """Where the bound org environment's hubs and link tables are written: through the store broker
    for an embedded DuckDB-file store, else as the engine's SQL into its store."""
    runtime = state.federation_engine
    broker = runtime.mv_store_broker()
    if broker is not None:
        return BrokerStore(runtime, broker, reason=reason)
    backend = runtime.engine.backend
    return EngineStore(runtime, catalog=backend.replica_read_catalog(state), reason=reason)


@dataclass(frozen=True)
class EntityRows:
    """What the entities add to a schema build: the table and relationship rows, and the served
    tables and declarations they came from (for the routes and the governance inputs)."""

    entities: list[dict]
    tables: list[dict]
    relationships: list[dict]
    served: "list[ServedTable]"
    declared: list[dict]
    declarations: list[dict]
    links: "list[ServedTable]"
    edges: "list[ServedTable]"


async def entity_rows(
    conn: "Connection",
    relationships: list[dict],
    naming_rules: list[dict],
    role_ids: list[str],
    built: "Callable[[ServedTable], bool]",
) -> EntityRows:
    """Each hub, values, link and edge table ``built`` holds, and each relationship the entities'
    groundings and edge declarations generate, as ``conn`` reads the model. Publishes nothing:
    the schema build's step (:func:`register_entity_tables`) and its dry run
    (``apply_dry_run.check_model_build``) read the same rows."""
    from provisa.entities import served, store
    from provisa.entities.mention_edges import stating
    from provisa.entities.groundings import entity_sources
    from provisa.entities.reading import one_reading
    from provisa.entities.text.builtin import served_rows

    with one_reading(conn):
        entities = await store.list_entities(conn)
        # REQ-2282 (amended 2026-12-02): each built-in text entity's hub and values tables are
        # served in the Entities domain like any entity's, once built; it has no groundings, so no
        # relationship is generated to a source table.
        with_builtin = [*entities, *served_rows()]
        declared = await entity_sources(conn)
        hubs, links = await _candidates(conn, with_builtin, declared)
        # REQ-2281 (amended 2026-11-30): what states each built edge table's edges, and the
        # relationships between hubs (below).
        declarations = await stating(conn)
    rows, rels = served.build_rows(
        with_builtin,
        declared,
        registered=relationships,
        naming_rules=naming_rules,
        role_ids=role_ids,
        built=built,
    )
    # REQ-2282: a domain whose only inputs are scanned text columns has a link table too.
    listed = {r["id"] for r in rows}
    rows.extend(t.row(role_ids) for t in links if built(t) and t.id not in listed)
    # REQ-2281 (amended 2026-11-30): each built edge table, and the relationships between hubs
    # its stating relationships yield (amended 2026-12-01: edges follow from the kind), and (rule
    # 13) from each document entity's hub to the hubs its texts mention, a built-in one included.
    edge_rows, edge_rels = served.edge_build_rows(
        with_builtin,
        declarations,
        naming_rules=naming_rules,
        role_ids=role_ids,
        built=built,
    )
    edges = served.served_edge_candidates(declarations)
    return EntityRows(
        entities=entities,
        tables=[*rows, *edge_rows],
        relationships=[*rels, *edge_rels],
        served=[t for t in [*hubs, *links, *edges] if built(t)],
        declared=declared,
        declarations=declarations,
        links=[t for t in links if built(t)],
        edges=[t for t in edges if built(t)],
    )


async def register_entity_tables(
    conn: "Connection",
    tables: list[dict],
    relationships: list[dict],
    naming_rules: list[dict],
    role_ids: list[str],
) -> None:
    """Add each built hub, values and link table to ``tables``, and each relationship the entities'
    groundings generate to ``relationships``; publish them for the replica routes."""
    from provisa.api.app import state
    from provisa.entities import served
    from provisa.entities.governance import edge_inputs, link_inputs, value_inputs, views_behind
    from provisa.entities.reading import one_reading
    from provisa.entities.text.builtin import served_rows
    from provisa.entities.text.scope import link_input_rows, load_targets

    # What is built and what is served are both derived from what feeds the entities, which this
    # build reads once.
    with one_reading(conn):
        stood = await _built_ids(state, conn)
        found = await entity_rows(
            conn, relationships, naming_rules, role_ids, lambda t: t.id in stood
        )
        targets = await load_targets(conn)
    tables.extend(found.tables)
    relationships.extend(found.relationships)
    org_id, env = _bound()
    served.publish(org_id, env, found.served, found.declarations)
    # REQ-2281 GOVERNANCE: the inputs each served link and edge table draws on, which its row
    # rules and masks are derived from once the build's own are resolved. REQ-2282: each scanned
    # text column is an input of its domain's link table, so its mentions are governed by the text.
    behind = views_behind(tables, state.source_catalogs)
    state.entity_link_inputs = [
        *link_inputs(
            [*found.declared, *link_input_rows(targets)],
            [t.domain_id for t in found.links],
            behind,
        ),
        *edge_inputs(found.declarations, [t.domain_id for t in found.edges], behind),
    ]
    # REQ-203: what the approval hook is asked for with each of them, and with each hub and
    # values table.
    state.entity_value_inputs = value_inputs(
        found.entities, found.declared, served_rows(), [t.table_id for t in targets]
    )


async def _candidates(
    conn: "Connection", entities: list[dict], declared: list[dict]
) -> "tuple[list[ServedTable], list[ServedTable]]":
    """Every hub and values table, and the link table of every domain with a grounding of an
    entity (``groundings.entity_sources`` rows) or (REQ-2282) a scanned text column, built or
    not."""
    from provisa.entities import served
    from provisa.entities.text.scope import load_targets

    hubs, links = served.served_candidates(entities, declared)
    held = {t.domain_id for t in links}
    text_domains = sorted({t.domain_id for t in await load_targets(conn)} - held)
    return hubs, [*links, *(served.link_table(d) for d in text_domains)]


async def _signal(
    state: Any,
    domain_id: str,
    tagged: "Sequence[GroundedColumn | ListedTable | LookedUpTable | DeclaredEdges | DocumentTexts]",
) -> str | None:
    """The domain's change signal: its grounded (or declared) tables' input token
    (``mv.input_signals``), None when one of them offers none."""
    from provisa.mv.input_signals import gather_input_signals, input_token
    from provisa.mv.models import TableIdentity

    del domain_id
    inputs = list({TableIdentity(t.source_id, t.schema_name, t.table_name): None for t in tagged})
    return input_token(await gather_input_signals(state.federation_engine, inputs), inputs)


async def _signals_read(
    state: Any,
    tagged: "Sequence[GroundedColumn | ListedTable | LookedUpTable | DeclaredEdges | DocumentTexts]",
) -> "Callable[[str, Any], Awaitable[str | None]]":
    """Every domain's change signal among ``tagged`` (grouped by domain), read before anything is
    built: a watermark that cannot be read (``WatermarkReadError``) fails the refresh here, with no
    domain's observations written. The refresh is handed the signals as read."""
    domains = sorted({t.domain_id for t in tagged})
    read = {d: await _signal(state, d, [t for t in tagged if t.domain_id == d]) for d in domains}

    async def signal(domain_id: str, _tagged: Any) -> str | None:
        return read[domain_id]

    return signal


async def _built_ids(state: Any, conn: "Connection") -> set[int]:
    """The ids of the hubs, values, link and edge tables standing in the store now, of the
    entities in service: each listed entity and each built-in text entity holding an approved name
    (``plans.builtin_plans``, the ones a refresh builds). With none of them, no link domain and no
    edge declaration there is nothing to look for, and the store is not asked (r516 B3)."""
    from provisa.entities import served, store
    from provisa.entities.mention_edges import stating
    from provisa.entities.groundings import entity_sources
    from provisa.entities.plans import builtin_plans
    from provisa.entities.reading import one_reading

    with one_reading(conn):
        builtins = [
            {"name": p.entity.name, "term_id": p.term_id} for p in await builtin_plans(conn)
        ]
        hubs, links = await _candidates(
            conn, [*await store.list_entities(conn), *builtins], await entity_sources(conn)
        )
        edges = served.served_edge_candidates(await stating(conn))
    candidates = [*hubs, *links, *edges]
    if not candidates:
        return set()
    writer = entity_store(state, "built tables")
    return {t.id for t in candidates if await writer.exists(t)}


def _record_failure(book: ScanBook, names: "Sequence[str]", now: str, exc: BaseException) -> None:
    """Each of entities ``names``' scan status: this refresh, failed with ``exc``; the last
    build's time stands."""
    for name in names:
        book.statuses[name] = ScanStatus("failed", now, (), str(exc), book.status(name).built_at)


async def refresh_entities(names: "set[str] | None" = None, *, edges: bool | None = None) -> bool:
    """Refresh every entity in service (or those ``names``) on the bound org environment's engine,
    and the entity graph's edge tables when ``edges`` (None: when every entity is refreshed).
    Rebuilds the schema when the hubs, link and edge tables standing in the store are no longer
    those it serves (a refresh built a hub, or a domain's first link or edge table), so it serves
    them; True then.

    A refresh that fails records each entity it was refreshing as failed with the error (its scan
    status), and raises :class:`EntityRefreshFailed` naming the entity; a store refusal
    (``EntityRefused``, answered by its own code) is recorded the same way and raised as it is."""
    from provisa.core import settings_registry
    from provisa.entities.attribute_checks import checked
    from provisa.entities.model import EntityRefused
    from provisa.federation.execution_auth import run_as_system
    from provisa.scheduler.relationship_checks import SETTING as CHECK_INTERVAL
    from provisa.api.app import _rebuild_schemas, state
    from provisa.entities.plans import load_edge_plan, load_plans
    from provisa.entities.runner import map_broader, refresh_edges, refresh_plan
    from provisa.mv.input_signals import WatermarkReadError
    from provisa.mv.models import TableIdentity

    runtime = state.federation_engine

    async def table_node(column: dict) -> "exp.Table":
        # REQ-913: the observation and edge statements are built as trees, naming their source
        # table as a node.
        return await runtime.read_table(
            TableIdentity(column["source_id"], column["schema_name"], column["table_name"])
        )

    async def source_rows(statement: "exp.Expr") -> list[tuple]:
        found = await run_as_system(
            runtime, runtime.engine_physical(statement), "entity attribute check"
        )
        return [tuple(r) for r in found.rows]

    assert state.model_db is not None, "an org's entities are its model"
    with_edges = names is None if edges is None else edges
    book = scan_book()
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    async with state.model_db.acquire() as conn:
        try:
            plans = await load_plans(conn, table_node)
        except Exception as exc:
            from provisa.entities import store

            failing = sorted(
                names if names is not None else [e["name"] for e in await store.list_entities(conn)]
            )
            _record_failure(book, failing, now, exc)
            if isinstance(exc, EntityRefused):
                raise
            raise EntityRefreshFailed(", ".join(failing), str(exc)) from exc
    chosen = [p for p in plans if names is None or p.entity.name in names]
    for plan in chosen:
        name = plan.entity.name
        writer = entity_store(state, name)
        async with held(_LOCKS, (*_bound(), name)):
            try:
                signals = await _signals_read(state, plan.signalled)
                # REQ-2281: a table whose data breaks a relationship feeding attributes
                # contributes none to this build.
                plan = await checked(
                    plan,
                    book.checks,
                    source_rows,
                    now=datetime.now(timezone.utc),
                    full_every=int(settings_registry.value(CHECK_INTERVAL)),
                )
                await refresh_plan(plan, writer, book=book, now=now, signals=signals)
            except Exception as exc:
                # refresh_plan recorded its own failure; one before it (a watermark that cannot be
                # read, WatermarkReadError, with no domain's observations written) is recorded
                # here, so the scan status is this refresh's, never an earlier one's.
                _record_failure(book, [name], now, exc)
                raise EntityRefreshFailed(name, str(exc)) from exc
    # REQ-2281 (amended 2026-12-01): a narrower entity's hub rows mapped to its broader
    # entities', once both are refreshed.
    if chosen:
        async with held(_LOCKS, (*_bound(), "")):
            try:
                await map_broader(plans, entity_store(state, "broader entities"))
            except Exception as exc:
                mapped = sorted(p.entity.name for p in chosen if p.broader)
                _record_failure(book, mapped, now, exc)
                raise EntityRefreshFailed(", ".join(mapped), str(exc)) from exc
    if with_edges:
        async with state.model_db.acquire() as conn:
            edge_plan = await load_edge_plan(conn, table_node)
        # REQ-2281 (amended 2026-11-30): an edge's ends are hub rows the links resolve, so the
        # edges are refreshed after the hubs, from their own declarations.
        async with held(_LOCKS, (*_bound(), "")):
            try:
                edge_signals = await _signals_read(state, edge_plan.signalled)
            except WatermarkReadError as unread:
                book.edges = ScanStatus("failed", now, (), str(unread), book.edges.built_at)
                raise
            await refresh_edges(
                edge_plan,
                entity_store(state, "entity graph"),
                book=book,
                now=now,
                signals=edge_signals,
            )
    from provisa.entities import served

    async with state.model_db.acquire() as conn:
        built = await _built_ids(state, conn)
    if built == {t.id for t in served.served(*_bound())}:
        return False
    await _rebuild_schemas()
    await build_golden_records({p.entity.name for p in chosen})
    return True


async def build_golden_records(names: set[str]) -> None:
    """REQ-2281: build each materialized view adopting the records of an entity of ``names``, and
    schedule its refresh, once the entity's hub is served: a view a configuration declares is
    loaded before the first refresh builds the hub it reads."""
    from sqlalchemy import select

    from provisa.api.admin.schema_common import activate_view_mv
    from provisa.api.app import state
    from provisa.core.schema_org import registered_tables

    assert state.model_db is not None, "an org's entities are its model"
    async with state.model_db.acquire() as conn:
        rows = (
            await conn.execute_core(
                select(
                    registered_tables.c.schema_name,
                    registered_tables.c.table_name,
                    registered_tables.c.golden_record,
                ).where(
                    registered_tables.c.golden_record.is_not(None),
                    registered_tables.c.retired.is_(False),
                    registered_tables.c.withdrawn.is_(False),
                )
            )
        ).fetchall()
    for row in rows:
        if row.golden_record["entity"] in names:
            await activate_view_mv(row.schema_name, row.table_name)


async def _declared() -> list[dict]:
    """Every grounding feeding an entity, as the bound org environment's model holds it."""
    from provisa.api.app import state
    from provisa.entities.groundings import entity_sources

    assert state.model_db is not None, "an org's entities are its model"
    async with state.model_db.acquire() as conn:
        return await entity_sources(conn)


async def _declarations() -> list[dict]:
    """Every relationship and document text stating edges, as the bound org environment's model
    holds it."""
    from provisa.api.app import state
    from provisa.entities.mention_edges import stating

    assert state.model_db is not None, "an org's entities are its model"
    async with state.model_db.acquire() as conn:
        return await stating(conn)


async def refresh_fed_by(key: tuple[str, str, str]) -> None:
    """REQ-2281: the table ``key`` (source, schema, table) changed, as its change signal reported:
    refresh each entity one of its grounded columns feeds, and the edges when it states some."""
    from provisa.entities.schedule import entities_fed_by

    names = entities_fed_by(await _declared(), key)
    stated = bool(entities_fed_by(_as_fed(await _declarations()), key))
    if names or stated:
        await refresh_entities(names, edges=stated)


def _as_fed(declarations: list[dict]) -> list[dict]:
    """Declarations in the shape :func:`entities_fed_by` reads (each names an "entity")."""
    return [{**d, "entity": f"#{d['id']}"} for d in declarations]


async def relationship_kind_changed() -> None:
    """REQ-2281 (amended 2026-12-01): a relationship's kind changed (or a relationship was made)
    in an org that lists a relationship type, so the entity edges that follow from the kinds are
    derived again and the edge tables refreshed."""
    await refresh_entities(set(), edges=True)


async def refresh_all() -> None:
    """REQ-2281: every entity in service, on the views' cadence (``entities.schedule``)."""
    await refresh_entities()


async def entity_links(name: str, domains: list[str]) -> "list[Link]":
    """Every built link of entity ``name`` in the link tables of ``domains``, read as the system."""
    from provisa.api.app import state
    from provisa.entities.runner import read_links

    return await read_links(entity_store(state, f"references of {name}"), name, domains)


async def unmatched(name: str, domains: list[str]) -> list[dict]:
    """A closed entity's unmatched rows in the link tables of ``domains``, read as the system: to
    count them; those shown are :func:`governed_unmatched`'s."""
    from provisa.api.app import state
    from provisa.entities.runner import read_unmatched

    return await read_unmatched(entity_store(state, f"unmatched of {name}"), name, domains)


async def name_weights(name: str, domains: list[str], names: list[str]) -> "dict[str, NameWeight]":
    """REQ-2372: the weights of the normalized ``names`` of entity ``name`` in the weights tables
    of ``domains``, read as the system."""
    from provisa.api.app import state
    from provisa.entities.runner import read_weights

    return await read_weights(entity_store(state, f"name weights of {name}"), name, domains, names)


async def vetoes(name: str, domains: list[str]) -> list[dict]:
    """REQ-2373: entity ``name``'s vetoed pairs in the veto tables of ``domains``, read as the
    system."""
    from provisa.api.app import state
    from provisa.entities.runner import read_vetoes

    return await read_vetoes(entity_store(state, f"vetoes of {name}"), name, domains)


async def blocks(name: str, domains: list[str]) -> list[dict]:
    """REQ-2374: entity ``name``'s blocks past its block size limit in the blocks tables of
    ``domains``, read as the system."""
    from provisa.api.app import state
    from provisa.entities.runner import read_blocks

    return await read_blocks(entity_store(state, f"blocks of {name}"), name, domains)


async def column_aliases(name: str, domains: list[str]) -> list[dict]:
    """REQ-2281 (amended 2026-12-03): entity ``name``'s column aliases in the column alias tables
    of ``domains``, each with the name it maps to and whether it maps to two, read as the system."""
    from provisa.api.app import state
    from provisa.entities.runner import read_column_aliases

    return await read_column_aliases(
        entity_store(state, f"column aliases of {name}"), name, domains
    )


async def alias_evidence(
    entity: "Entity", term_id: int, domains: list[str], found: list[dict]
) -> "list[Evidence]":
    """REQ-2281 rule 12: what suggests aliases of ``entity`` (``alias_review``): the build's scored
    candidates and its conflicting column aliases in ``domains``, and the approved names ``found``
    in text near one of its hub rows' names, read as the system."""
    from provisa.api.app import state
    from provisa.entities import alias_review

    store = entity_store(state, f"alias suggestions of {entity.name}")
    return [
        *await alias_review.scored_links(store, entity, term_id, domains),
        *await alias_review.near_mentions(store, entity, term_id, found),
        *alias_review.conflicting(await column_aliases(entity.name, domains)),
    ]


async def governed_links(name: str, domains: list[str], role_id: str) -> "list[Link]":
    """REQ-2281 GOVERNANCE: entity ``name``'s links in the link tables of ``domains``, each read
    through the governed pipeline as ``role_id``: the rules, masks and column visibility derived
    from each table's inputs apply, as to any query of the role's."""
    from provisa.entities.references import link_of, link_read_sql

    return [
        link_of(domain_id, row)
        for domain_id in domains
        for row in await _governed_rows(link_read_sql(name, domain_id), role_id)
    ]


async def governed_unmatched(name: str, domains: list[str], role_id: str) -> list[dict]:
    """REQ-2281 GOVERNANCE: a closed entity's unmatched rows in the link tables of ``domains``,
    read as :func:`governed_links` reads its links."""
    from provisa.entities.references import unmatched_read_sql
    from provisa.entities.runner import unmatched_of

    return [
        unmatched_of(domain_id, row)
        for domain_id in domains
        for row in await _governed_rows(unmatched_read_sql(name, domain_id), role_id)
    ]


async def _governed_rows(sql: str, role_id: str) -> list[tuple]:
    from provisa.pgwire._pipeline import _execute_plan, _govern_and_route

    return (await _execute_plan(await _govern_and_route(sql, role_id))).rows


#: The entity refreshes grounding changes started that have not finished. Each runs on a
#: background worker (``connection_loop.spawn_background``), never as a task of the request's own
#: loop, which is cancelled when the request ends.
_REFRESHES: set["concurrent.futures.Future[None]"] = set()


def running_refreshes() -> list["asyncio.Future[None]"]:
    """The entity refreshes grounding changes started that have not finished, awaitable here."""
    return [asyncio.wrap_future(f) for f in list(_REFRESHES)]


async def _refresh_named(names: set[str]) -> None:
    try:
        await refresh_entities(names)
    except Exception:
        # The change has its answer; the refresh's failure is each entity's scan status
        # (runner.refresh_plan records it), shown on the Entities page, and logged here.
        log.exception("entities %s: refresh after a grounding change failed", sorted(names))


def refresh_in_background(names: set[str]) -> None:
    """Refresh entities ``names`` on a background worker, as a grounding change does: a failure
    is each entity's scan status, shown on the Entities page, and logged."""
    from provisa.core.connection_loop import spawn_background

    future = spawn_background(
        _refresh_named(set(names)), name=f"entities:refresh:{','.join(sorted(names))}"
    )
    _REFRESHES.add(future)
    future.add_done_callback(_REFRESHES.discard)


async def after_grounding_change(names: set[str]) -> bool:
    """REQ-2281 (amended 2026-12-01): after a grounding feeding entities ``names`` was made,
    moved, confirmed or withdrawn: the schema is rebuilt at once, so the generated relationship is
    served or retired, and the entities are refreshed in the background, so their links follow.
    False, doing nothing, when no entity is fed."""
    if not names:
        return False
    from provisa.api.admin import schema_helpers
    from provisa.core.connection_loop import spawn_background

    await schema_helpers._rebuild_schemas()
    future = spawn_background(
        _refresh_named(set(names)), name=f"entities:grounding:{','.join(sorted(names))}"
    )
    _REFRESHES.add(future)
    future.add_done_callback(_REFRESHES.discard)
    return True
