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
import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from provisa.entities.runner import BrokerStore, EngineStore, EntityStore, ScanBook

if TYPE_CHECKING:
    from provisa.core.database import Connection
    from provisa.entities.served import ServedTable
    from provisa.entities.plans import TaggedColumn
    from provisa.entities.references import Link

log = logging.getLogger(__name__)

#: Each org environment's refresh record, by (org, env).
_BOOKS: dict[tuple[str, str], ScanBook] = {}
#: One refresh of an entity at a time in this process, by (org, env, entity): two would interleave
#: their link and hub statements (a tag change's refresh and a steward's, say).
_LOCKS: dict[tuple[str, str, str], asyncio.Lock] = {}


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


async def register_entity_tables(
    conn: "Connection",
    tables: list[dict],
    relationships: list[dict],
    naming_rules: list[dict],
    role_ids: list[str],
) -> None:
    """Add each built hub and link table to ``tables``, and each relationship the entity tags
    generate to ``relationships``; publish them for the replica routes."""
    from provisa.api.app import state
    from provisa.entities import served, store

    entities = await store.list_entities(conn)
    declared = await store.declared_columns(conn)
    hubs, links = await _candidates(conn, entities, declared)
    built = await _built_ids(state, conn)
    rows, rels = served.build_rows(
        entities,
        declared,
        registered=relationships,
        naming_rules=naming_rules,
        role_ids=role_ids,
        built=lambda t: t.id in built,
    )
    # REQ-2282: a domain whose only inputs are scanned text columns has a link table too.
    listed = {r["id"] for r in rows}
    rows.extend(t.row(role_ids) for t in links if t.id in built and t.id not in listed)
    tables.extend(rows)
    relationships.extend(rels)
    org_id, env = _bound()
    served.publish(org_id, env, [t for t in [*hubs, *links] if t.id in built])
    # REQ-2281 GOVERNANCE: the inputs each served link table draws on, which its row rules and
    # masks are derived from once the build's own are resolved. REQ-2282: each scanned text
    # column is an input of its domain's link table, so its mentions are governed by the text.
    from provisa.entities.governance import link_inputs
    from provisa.entities.text.scope import link_input_rows, load_targets

    state.entity_link_inputs = link_inputs(
        [*declared, *link_input_rows(await load_targets(conn))],
        [t.domain_id for t in links if t.id in built],
    )


async def _candidates(
    conn: "Connection", entities: list[dict], declared: list[dict]
) -> "tuple[list[ServedTable], list[ServedTable]]":
    """Every hub, and the link table of every domain with a declared entity column or (REQ-2282)
    a scanned text column, built or not."""
    from provisa.entities import served
    from provisa.entities.text.scope import load_targets

    hubs, links = served.served_candidates(entities, declared)
    held = {t.domain_id for t in links}
    text_domains = sorted({t.domain_id for t in await load_targets(conn)} - held)
    return hubs, [*links, *(served.link_table(d) for d in text_domains)]


async def _signal(state: Any, domain_id: str, tagged: "list[TaggedColumn]") -> str | None:
    """The domain's change signal: its tagged tables' input token (``mv.input_signals``), None
    when one of them offers none."""
    from provisa.mv.input_signals import gather_input_signals, input_token
    from provisa.mv.models import TableIdentity

    del domain_id
    inputs = list({TableIdentity(t.source_id, t.schema_name, t.table_name): None for t in tagged})
    return input_token(await gather_input_signals(state.federation_engine, inputs), inputs)


async def _built_ids(state: Any, conn: "Connection") -> set[int]:
    """The ids of the hubs and link tables standing in the store now."""
    from provisa.entities import store

    hubs, links = await _candidates(
        conn, await store.list_entities(conn), await store.declared_columns(conn)
    )
    writer = entity_store(state, "built tables")
    return {t.id for t in [*hubs, *links] if await writer.exists(t)}


async def refresh_entities(names: "set[str] | None" = None) -> bool:
    """Refresh every entity in service (or those ``names``) on the bound org environment's engine.
    Rebuilds the schema when the hubs and link tables standing in the store are no longer those
    it serves (a refresh built a hub, or a domain's first link table), so it serves them; True
    then."""
    from provisa.api.app import _rebuild_schemas, state
    from provisa.entities.plans import load_plans
    from provisa.entities.runner import refresh_plan
    from provisa.mv.models import TableIdentity

    runtime = state.federation_engine

    async def table_ref(column: dict) -> str:
        return await runtime.read_ref(
            TableIdentity(column["source_id"], column["schema_name"], column["table_name"])
        )

    assert state.model_db is not None, "an org's entities are its model"
    async with state.model_db.acquire() as conn:
        plans = await load_plans(conn, table_ref)
    book = scan_book()
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    for plan in plans:
        if names is not None and plan.entity.name not in names:
            continue
        writer = entity_store(state, plan.entity.name)
        async with _LOCKS.setdefault((*_bound(), plan.entity.name), asyncio.Lock()):
            await refresh_plan(
                plan,
                writer,
                book=book,
                now=now,
                signals=lambda d, tagged: _signal(state, d, tagged),
            )
    from provisa.entities import served

    async with state.model_db.acquire() as conn:
        built = await _built_ids(state, conn)
    if built == {t.id for t in served.served(*_bound())}:
        return False
    await _rebuild_schemas(cause="entity refresh built a table")
    return True


async def _declared() -> list[dict]:
    """Every column tagged with an entity, as the bound org environment's model holds it."""
    from provisa.api.app import state
    from provisa.entities import store

    assert state.model_db is not None, "an org's entities are its model"
    async with state.model_db.acquire() as conn:
        return await store.declared_columns(conn)


async def refresh_fed_by(key: tuple[str, str, str]) -> None:
    """REQ-2281: the table ``key`` (source, schema, table) changed, as its change signal reported:
    refresh each entity one of its columns feeds."""
    from provisa.entities.schedule import entities_fed_by

    names = entities_fed_by(await _declared(), key)
    if names:
        await refresh_entities(names)


async def refresh_all() -> None:
    """REQ-2281: every entity in service, on the views' cadence (``entities.schedule``)."""
    await refresh_entities()


async def entity_links(name: str, domains: list[str]) -> "list[Link]":
    """Every built link of entity ``name`` in the link tables of ``domains``, read as the system."""
    from provisa.api.app import state
    from provisa.entities.runner import read_links

    return await read_links(entity_store(state, f"references of {name}"), name, domains)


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
