# Copyright (c) 2026 Kenneth Stott
# Canary: 688bb2e1-133f-4919-84f8-4b03fffd1368
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281: the entity views in the runtime -- each entity's hub and values view and each
domain's link and edge view, registered materialized views (:mod:`provisa.entities.views`).

* :func:`register_entity_tables` -- the schema build's step: the relationships the entities'
  groundings and edge declarations generate between the build's tables and the registered views,
  and the governance inputs each link and edge view's rules are derived from.
* :func:`refresh_entities` -- a refresh of the entities in service (or the ones named) through
  the materialized view machinery, the registrations brought up to date first.
"""

# Requirements: REQ-2281

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import logging
import threading
from collections.abc import Awaitable, Callable, Collection, Sequence
from typing import TYPE_CHECKING, Any

from provisa.core import request_deadline
from provisa.entities.runner import EntityStore, ScanBook

if TYPE_CHECKING:
    from provisa.core.database import Connection
    from provisa.entities.alias_review import Evidence
    from provisa.entities.crosswalk_store import CrosswalkTable
    from provisa.entities.model import Entity
    from provisa.entities.plans import (
        DeclaredEdges,
        DocumentTexts,
        GroundedColumn,
        ListedTable,
        LookedUpTable,
    )
    from provisa.entities.references import Link
    from provisa.entities.served import GoldenView
    from provisa.entities.weights import NameWeight

    #: A table whose change signal an entity's or edge view's refresh reads.
    Tagged = (
        GroundedColumn
        | ListedTable
        | LookedUpTable
        | CrosswalkTable
        | DeclaredEdges
        | DocumentTexts
    )

log = logging.getLogger(__name__)

#: Each org environment's refresh record, by (org, env).
_BOOKS: dict[tuple[str, str], ScanBook] = {}
#: One build of an entity at a time in this process, by (org, env, entity): two would interleave
#: their link and hub statements (a link view's build and its hub's, say). A thread lock, not
#: an asyncio one: the two run on different event loops (a request's, a background worker's).
ENTITY_LOCKS: dict[tuple[str, str, str], threading.Lock] = {}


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


def bound() -> tuple[str, str]:
    from provisa.core.request_context import active_env, require_current_org

    return require_current_org(), active_env()


def scan_book() -> ScanBook:
    """The bound org environment's refresh record."""
    return _BOOKS.setdefault(bound(), ScanBook())


def entity_store(state: Any, reason: str) -> EntityStore:
    """Where the bound org environment's entity views and store tables are written."""
    from provisa.entities.views import entity_store as _store

    return _store(state, reason)


async def _adopted(conn: "Connection", tables: list[dict]) -> "list[GoldenView]":
    """REQ-2281 (amended 2026-12-25, ADOPTING RELATES THE VIEW): the materialized views among the
    build's ``tables`` that hold an entity's golden records. One whose definition was edited to
    give no ``hub_key`` has nothing to be related on."""
    from sqlalchemy import select

    from provisa.core.schema_org import registered_tables
    from provisa.entities.served import GoldenView

    by_id = {t["id"]: t for t in tables}
    rows = (
        await conn.execute_core(
            select(registered_tables.c.id, registered_tables.c.golden_record)
            .where(registered_tables.c.golden_record.is_not(None))
            .order_by(registered_tables.c.id)
        )
    ).fetchall()
    return [
        GoldenView(
            entity=r.golden_record["entity"],
            table_id=r.id,
            domain_id=t["domain_id"],
            table_name=t["table_name"],
            name=t["alias"] or t["table_name"],
        )
        for r in rows
        if (t := by_id.get(r.id)) is not None
        and any(c["column_name"] == "hub_key" for c in t["columns"])
    ]


async def entity_relationships(
    conn: "Connection",
    relationships: list[dict],
    naming_rules: list[dict],
    tables: list[dict],
) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    """The relationships the entities' groundings and edge declarations generate between the
    build's ``tables`` and the registered entity views among them (``served.served_ids``), as
    ``conn`` reads the model; with the entities, groundings and declarations they came from. Publishes
    nothing: the schema build's step (:func:`register_entity_tables`) and its dry run
    (``apply_dry_run.check_model_build``) read the same rows."""
    from provisa.entities import served, store
    from provisa.entities.mention_edges import stating, text_mentions
    from provisa.entities.groundings import entity_sources
    from provisa.entities.reading import one_reading

    ids = served.served_ids(tables)
    with one_reading(conn):
        entities = await store.list_entities(conn)
        declared = await entity_sources(conn)
        # REQ-2281 (amended 2026-11-30): what states each edge view's edges, and the
        # relationships between hubs (below).
        declarations = await stating(conn)
        # Rule 13 (amended 2026-12-26): what each scanned text names, its row an entity's or not.
        mentions = await text_mentions(conn)
    adopted = await _adopted(conn, tables)
    rels = served.relationships(
        entities,
        declared,
        registered=relationships,
        naming_rules=naming_rules,
        ids=ids,
        tables={t["id"]: t for t in tables},
        adopted=adopted,
    )
    # REQ-2281 (amended 2026-11-30): the relationships between hubs each edge view's stating
    # relationships yield (amended 2026-12-01: edges follow from the kind), and (rule 13) from
    # each document entity's hub to the hubs its texts mention.
    rels += served.edge_relationships(entities, declarations, naming_rules=naming_rules, ids=ids)
    rels += served.mention_relationships(
        mentions,
        declared,
        naming_rules=naming_rules,
        ids=ids,
        tables={t["id"]: t for t in tables},
        adopted=adopted,
    )
    return rels, entities, declared, declarations


async def register_entity_tables(
    conn: "Connection",
    tables: list[dict],
    relationships: list[dict],
    naming_rules: list[dict],
) -> None:
    """Add each relationship the entities generate between the build's ``tables`` and its
    registered entity views to ``relationships``, and publish the governance inputs of each link
    and edge view."""
    from provisa.api.app import state
    from provisa.entities import served
    from provisa.entities.governance import (
        edge_inputs,
        held_inputs,
        link_inputs,
        value_inputs,
        views_behind,
    )
    from provisa.entities.mention_edges import text_mentions
    from provisa.entities.reading import one_reading
    from provisa.entities.served import EDGES, LINKS, served_ids
    from provisa.entities.text.scope import link_input_rows, load_targets

    ids = served_ids(tables)
    # What feeds the entities, which this build reads once.
    with one_reading(conn):
        rels, entities, declared, declarations = await entity_relationships(
            conn, relationships, naming_rules, tables
        )
        targets = await load_targets(conn)
        mentions = await text_mentions(conn)
    relationships.extend(rels)
    org_id, env = bound()
    served.publish(org_id, env, declarations, mentions)
    # REQ-2281 GOVERNANCE: the inputs each link and edge view draws on, which its row rules and
    # masks are derived from once the build's own are resolved. REQ-2282: each scanned text
    # column is an input of its domain's link view, so its mentions are governed by the text.
    behind = views_behind(tables, state.source_catalogs)
    state.entity_link_inputs = [
        *link_inputs(
            [*declared, *link_input_rows(targets)],
            {key: i for (kind, key), i in ids.items() if kind == LINKS},
            behind,
        ),
        *edge_inputs(
            declarations, {key: i for (kind, key), i in ids.items() if kind == EDGES}, behind
        ),
    ]
    # REQ-203: what the approval hook is asked for with each of them, and with each hub and
    # values view.
    state.entity_value_inputs = value_inputs(entities, declared, ids)
    # REQ-2281 (amended 2026-12-14): the columns each hub and values view's rows came from.
    state.entity_held_inputs = held_inputs(
        entities,
        declared,
        ids,
        tables,
        behind,
    )


async def _signal(
    state: Any,
    domain_id: str,
    tagged: "Sequence[Tagged]",
) -> str | None:
    """The domain's change signal: its grounded (or declared) tables' input token
    (``mv.input_signals``), None when one of them offers none."""
    from provisa.mv.input_signals import gather_input_signals, input_token
    from provisa.mv.models import TableIdentity

    del domain_id
    inputs = list({TableIdentity(t.source_id, t.schema_name, t.table_name): None for t in tagged})
    return input_token(await gather_input_signals(state.federation_engine, inputs), inputs)


async def signals_read(
    state: Any,
    tagged: "Sequence[Tagged]",
) -> "Callable[[str, Any], Awaitable[str | None]]":
    """Every domain's change signal among ``tagged`` (grouped by domain), read before anything is
    built: a watermark that cannot be read (``WatermarkReadError``) fails the refresh here, with no
    domain's observations written. The refresh is handed the signals as read."""
    domains = sorted({t.domain_id for t in tagged})
    read = {d: await _signal(state, d, [t for t in tagged if t.domain_id == d]) for d in domains}

    async def signal(domain_id: str, _tagged: Any) -> str | None:
        return read[domain_id]

    return signal


async def refresh_entities(names: "set[str] | None" = None, *, edges: bool | None = None) -> bool:
    """Refresh every entity in service (or those ``names``) and, when ``edges`` (None: when every
    entity is refreshed), every edge view, through the materialized view machinery. The views'
    registrations are brought up to date first; when they changed the schema is rebuilt, so it
    serves them: True then. Each materialized view adopting the records of an entity refreshed is
    built then, where the refresh first built (or registered) the entity's hub or the view was
    never built (:func:`build_golden_records`).

    A build that fails records each entity it was building as failed with the error (its scan
    status), and raises :class:`EntityRefreshFailed` naming the entity; a store refusal
    (``EntityRefused``, answered by its own code) and a hierarchical cycle (``EdgeCycle``) are
    raised as they are (``views.refresh``)."""
    from provisa.api.app import _rebuild_schemas, state
    from provisa.entities import views

    assert state.model_db is not None, "an org's entities are its model"
    async with state.model_db.acquire() as conn:
        async with conn.transaction():
            changed = await views.sync(conn)
    if changed:
        await _rebuild_schemas()
    # Each view's build record seeded before any is built, then this worker brought to the model
    # as stored: a build replaces another definition's rows only on a worker holding it
    # (``mv.refresh``: model_current), and the seeds, a registration another refresh made, or
    # another worker's change may each have moved it past the model this worker built.
    await views.seed_builds(state)
    await _rebuild_schemas(announce=False, if_stale=True)
    with_edges = names is None if edges is None else edges
    golden = await views.refresh(state, names, edges=with_edges)
    if names is None:
        from provisa.entities import store

        async with state.model_db.acquire() as conn:
            names = {e["name"] for e in await store.list_entities(conn)}
    if changed:
        golden |= names
    if names:
        await build_golden_records(golden, refreshed=names)
    return changed


async def build_golden_records(names: set[str], *, refreshed: Collection[str] = ()) -> None:
    """REQ-2281: build each materialized view adopting the records of an entity of ``names``, and
    schedule its refresh, once the entity's hub is served: a view a configuration declares is
    loaded before the first refresh builds the hub it reads. One adopting an entity of
    ``refreshed`` is built where it never was: the event loop may have built the hub before the
    refresh did, and a read of the view reads its stored rows alone (REQ-1922)."""
    from sqlalchemy import select

    from provisa.api.admin.schema_common import activate_view_mv
    from provisa.api.app import state
    from provisa.core.schema_org import registered_tables
    from provisa.core.view_builds import view_build_id
    from provisa.mv.view_rebuild import built_here_never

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
        entity = row.golden_record["entity"]
        if entity in names or (
            entity in refreshed
            and await built_here_never(state, view_build_id(row.schema_name, row.table_name))
        ):
            await activate_view_mv(row.schema_name, row.table_name)


async def relationship_kind_changed() -> None:
    """REQ-2281 (amended 2026-12-01): a relationship's kind changed (or a relationship was made)
    in an org that lists a relationship type, so the entity edges that follow from the kinds are
    derived again and the edge tables refreshed."""
    await refresh_entities(set(), edges=True)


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


async def held_hub_rows(name: str, domains: list[str]) -> list[dict]:
    """REQ-2375: entity ``name``'s held hub rows in the held tables of ``domains``, read as the
    system."""
    from provisa.api.app import state
    from provisa.entities.runner import read_held

    return await read_held(entity_store(state, f"held hub rows of {name}"), name, domains)


async def crosswalk_refusals(name: str, domains: list[str]) -> list[dict]:
    """REQ-2281 (amended 2026-12-24): the rows of the MDM crosswalk tables naming entity ``name``
    that are not applied, in the observation tables of ``domains``, read as the system."""
    from provisa.api.app import state
    from provisa.entities.runner import read_crosswalk_refusals

    return await read_crosswalk_refusals(
        entity_store(state, f"crosswalk refusals of {name}"), name, domains
    )


async def column_aliases(name: str, domains: list[str]) -> list[dict]:
    """REQ-2281 (amended 2026-12-03): entity ``name``'s column aliases in the column alias tables
    of ``domains``, each with the name it maps to and whether it maps to two, read as the system."""
    from provisa.api.app import state
    from provisa.entities.runner import read_column_aliases

    return await read_column_aliases(
        entity_store(state, f"column aliases of {name}"), name, domains
    )


async def alias_evidence(
    entity: "Entity", domains: list[str], found: list[dict]
) -> "list[Evidence]":
    """REQ-2281 rule 12: what suggests aliases of ``entity`` (``alias_review``): the build's scored
    candidates and its conflicting column aliases in ``domains``, and the approved names ``found``
    in text near one of its hub rows' names, read as the system."""
    from provisa.api.app import state
    from provisa.entities import alias_review

    store = entity_store(state, f"alias suggestions of {entity.name}")
    return [
        *await alias_review.scored_links(store, entity, domains),
        *await alias_review.near_mentions(store, entity, found),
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
