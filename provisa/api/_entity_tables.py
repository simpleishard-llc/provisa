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
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any

from provisa.entities.runner import EntityStore, ScanBook

if TYPE_CHECKING:
    from provisa.core.database import Connection
    from provisa.entities.references import Link
    from provisa.entities.weights import NameWeight

log = logging.getLogger(__name__)

#: Each org environment's refresh record, by (org, env).
_BOOKS: dict[tuple[str, str], ScanBook] = {}
#: One build of an entity at a time in this process, by (org, env, entity): two would interleave
#: their link and hub statements (a link view's build and its hub's, say). A thread lock, not
#: an asyncio one: the two run on different event loops (a request's, a background worker's).
ENTITY_LOCKS: dict[tuple[str, str, str], threading.Lock] = {}


@contextlib.asynccontextmanager
async def held(locks: dict[Any, threading.Lock], key: Any) -> AsyncIterator[None]:
    """Hold ``locks``' lock ``key``, waiting without blocking the loop; released on any exit, a
    cancellation included. A thread lock, so holders on different event loops (a request's, a
    background worker's, the scheduler's) exclude one another."""
    lock = locks.setdefault(key, threading.Lock())
    while not lock.acquire(blocking=False):
        await asyncio.sleep(0.05)
    try:
        yield
    finally:
        lock.release()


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


async def entity_relationships(
    conn: "Connection",
    relationships: list[dict],
    naming_rules: list[dict],
    ids: dict[tuple[str, str], int],
) -> tuple[list[dict], list[dict], list[dict]]:
    """The relationships the entities' groundings and edge declarations generate between the
    build's tables and the registered entity views ``ids`` (``served.served_ids``), as ``conn``
    reads the model; with the groundings and declarations they came from. Publishes nothing: the
    schema build's step (:func:`register_entity_tables`) and its dry run
    (``apply_dry_run.check_model_build``) read the same rows."""
    from provisa.entities import served, store
    from provisa.entities.edge_derivation import in_force, stating_relationships
    from provisa.entities.groundings import entity_sources
    from provisa.entities.text.builtin import served_rows

    entities = await store.list_entities(conn)
    declared = await entity_sources(conn)
    rels = served.relationships(
        [*entities, *served_rows()],
        declared,
        registered=relationships,
        naming_rules=naming_rules,
        ids=ids,
    )
    declarations = await stating_relationships(conn)
    rels += served.edge_relationships(
        await in_force(conn), declarations, naming_rules=naming_rules, ids=ids
    )
    return rels, declared, declarations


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
    from provisa.entities.governance import edge_inputs, link_inputs
    from provisa.entities.served import EDGES, LINKS, served_ids
    from provisa.entities.text.scope import link_input_rows, load_targets

    ids = served_ids(tables)
    rels, declared, declarations = await entity_relationships(
        conn, relationships, naming_rules, ids
    )
    relationships.extend(rels)
    # REQ-2281 GOVERNANCE: the inputs each link and edge view draws on, which its row rules and
    # masks are derived from once the build's own are resolved. REQ-2282: each scanned text
    # column is an input of its domain's link view, so its mentions are governed by the text.
    state.entity_link_inputs = [
        *link_inputs(
            [*declared, *link_input_rows(await load_targets(conn))],
            {key: i for (kind, key), i in ids.items() if kind == LINKS},
        ),
        *edge_inputs(declarations, {key: i for (kind, key), i in ids.items() if kind == EDGES}),
    ]


async def refresh_entities(names: "set[str] | None" = None, *, edges: bool | None = None) -> bool:
    """Refresh every entity in service (or those ``names``) and, when ``edges`` (None: when every
    entity is refreshed), every edge view, through the materialized view machinery. The views'
    registrations are brought up to date first; when they changed the schema is rebuilt, so it
    serves them: True then."""
    from provisa.api.app import _rebuild_schemas, state
    from provisa.entities import views

    assert state.model_db is not None, "an org's entities are its model"
    async with state.model_db.acquire() as conn:
        async with conn.transaction():
            changed = await views.sync(conn)
    if changed:
        await _rebuild_schemas(cause="entity views registered")
    await views.refresh(state, names, edges=names is None if edges is None else edges)
    return changed


async def relationship_kind_changed() -> None:
    """REQ-2281 (amended 2026-12-01): a relationship's kind changed (or a relationship was made)
    in an org that lists a relationship type, so the entity edges that follow from the kinds are
    derived again and the edge views refreshed."""
    await refresh_entities(set(), edges=True)


async def entity_links(name: str, domains: list[str]) -> "list[Link]":
    """Every built link of entity ``name`` in the link tables of ``domains``, read as the system."""
    from provisa.api.app import state
    from provisa.entities.runner import read_links

    return await read_links(entity_store(state, f"references of {name}"), name, domains)


async def unmatched(name: str, domains: list[str]) -> list[dict]:
    """A closed entity's unmatched rows in the link tables of ``domains``, read as the system."""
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


async def governed_links(name: str, domains: list[str], role_id: str) -> "list[Link]":
    """REQ-2281 GOVERNANCE: entity ``name``'s links in the link tables of ``domains``, each read
    through the governed pipeline as ``role_id``: the rules, masks and column visibility derived
    from each table's inputs apply, as to any query of the role's."""
    from provisa.entities.references import link_of, link_read_sql
    from provisa.pgwire._pipeline import _execute_plan, _govern_and_route

    out: "list[Link]" = []
    for domain_id in domains:
        result = await _execute_plan(
            await _govern_and_route(link_read_sql(name, domain_id), role_id)
        )
        out.extend(link_of(domain_id, row) for row in result.rows)
    return out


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
