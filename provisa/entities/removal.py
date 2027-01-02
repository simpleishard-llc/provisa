# Copyright (c) 2027 Kenneth Stott
# Canary: 5d0c7be2-94a1-4f36-8c5e-b17e2f60ad93
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281, REQ-234: the stored tables of an entity that was removed, dropped.

An entity's tables are in the replicas schema, beside the copies of source tables, which the orphan
sweep leaves alone (``mv.refresh.reclamation_loop``): what stands there is no orphan for being no
materialized view. So these tables are dropped by name. A table set (:class:`Stored`) is an entity's
hub, values, keys and stages, or a domain's links or edges with what they are resolved from. It goes
once the model registers its view no longer and no view reads it, after the wait a retired replica
has (``replica_converge.drop_grace_seconds``), in each org environment by that environment's own
model."""

# Requirements: REQ-2281, REQ-234, REQ-1266

from __future__ import annotations

import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from provisa.compiler.naming import apply_sql_name, domain_to_sql_name, entity_stage_name
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.entities.served import (
    EDGES,
    ENTITY_SCHEMA,
    HUB,
    LINKS,
    VIEW_SCHEMA,
    ServedTable,
    edge_table,
    golden_table,
    hub_table,
    link_table,
    stored_view_of,
    values_table,
)

if TYPE_CHECKING:
    from provisa.core.database import Connection
    from provisa.entities.runner import EntityStore, StoreTable

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Stored:
    """What is stored for entity ``key`` (``kind`` HUB), or for domain ``key``'s LINKS or EDGES."""

    kind: str
    key: str

    @property
    def view(self) -> ServedTable:
        """The view whose build makes the others, the first made and the last dropped: while it
        does not stand, none of them does."""
        return {HUB: hub_table, LINKS: link_table, EDGES: edge_table}[self.kind](self.key)

    @property
    def views(self) -> tuple[ServedTable, ...]:
        """Its views, by whose names a person's view reads it."""
        if self.kind == HUB:
            return values_table(self.key), golden_table(self.key), self.view
        return (self.view,)

    def tables(self) -> "list[ServedTable | StoreTable]":
        """Every table a build of it may have left, :attr:`view` last."""
        from provisa.entities import runner
        from provisa.entities.build import Resolution

        if self.kind == EDGES:
            return [runner.edge_obs_table(self.key), self.view]
        if self.kind == LINKS:
            return [*runner.link_store_tables(self.key), self.view]
        parts = (*Resolution.STAGES, Resolution.SUGGESTED_STAGE, *Resolution.MDM_STAGES)
        return [
            *(
                runner.StoreTable(ENTITY_SCHEMA, f"{entity_stage_name(self.key, part)}__stage")
                for part in parts
            ),
            runner.hub_keys_table(self.key),
            runner.row_keys_table(self.key),
            values_table(self.key),
            self.view,
        ]


async def _every(conn: "Connection") -> set[Stored]:
    """What may be stored: of each entity the org ever had, as a name stays taken, and of each
    domain, a retired one by the id it had."""
    from sqlalchemy import select

    from provisa.core.schema_org import domains, entities

    names = (await conn.execute_core(select(entities.c.name))).scalars().all()
    held = (await conn.execute_core(select(domains.c.id, domains.c.retired_id))).fetchall()
    ids = {d.id if d.retired_id is None else d.retired_id for d in held}
    return {Stored(HUB, n) for n in names} | {Stored(k, d) for k in (LINKS, EDGES) for d in ids}


async def _registered(conn: "Connection") -> set[Stored]:
    from provisa.entities.views import registered

    held = (stored_view_of(row) for row in (await registered(conn)).values())
    return {Stored(v.kind, v.key) for v in held if v is not None and v.kind in (HUB, LINKS, EDGES)}


async def _references(conn: "Connection", state: Any) -> set[tuple[str, ...]]:
    """The tables every view reads, by the parts of the names it reads them by, in lower case:
    each registered view in service, stored or plain, and each materialized view of this process."""
    from sqlalchemy import select

    from provisa.core.schema_org import registered_tables as rt
    from provisa.mv.models import TableIdentity
    from provisa.mv.view_inputs import call_table_refs, table_refs, view_refs

    rows = await conn.execute_core(
        select(rt.c.view_sql).where(rt.c.view_sql.is_not(None), rt.c.retired.is_(False))
    )
    commands = state.tracked_functions
    refs: list[Any] = []
    for sql in rows.scalars().all():
        refs += [*table_refs(sql), *call_table_refs(sql, commands)]
    for mv in state.mv_registry.all():
        if mv.entity_view is None:
            refs += view_refs(mv, commands)
    return {
        tuple(
            part.lower()
            for part in ((r.schema_name, r.table_name) if isinstance(r, TableIdentity) else r)
        )
        for r in refs
    }


def _read(stored: Stored, references: Iterable[tuple[str, ...]]) -> bool:
    """Whether one of ``references`` names a view of ``stored``: by its registered or its stored
    name, which are its own, or by its model name in its domain or in none."""
    from provisa.federation.replica_address import replica_table_name

    for view in stored.views:
        own = {
            view.table_name.lower(),
            replica_table_name(DERIVED_SOURCE_ID, VIEW_SCHEMA, view.table_name),
        }
        model = {view.alias.lower(), apply_sql_name(view.alias).lower()}
        domain = {view.domain_id.lower(), domain_to_sql_name(view.domain_id).lower()}
        for *qualifier, name in references:
            if name in own or (name in model and (not qualifier or qualifier[-1] in domain)):
                return True
    return False


@dataclass(frozen=True)
class Found:
    """What the bound org environment's model says now: what it registers no view of and no view
    reads, those of it that are entities out of service, whose rows other tables may hold, and the
    domains whose links or edges it registers."""

    gone: frozenset[Stored]
    entities: frozenset[str]
    domains: frozenset[str]


async def find(state: Any) -> Found:
    from provisa.entities.store import retired_names

    async with state.model_db.acquire() as conn:
        registered = await _registered(conn)
        unregistered = await _every(conn) - registered
        references = await _references(conn, state)
        names = await retired_names(conn)
    gone = frozenset(stored for stored in unregistered if not _read(stored, references))
    return Found(
        gone,
        # A hub a view still reads keeps its rows in the tables shared with others too.
        frozenset(stored.key for stored in gone if stored.kind == HUB and stored.key in names),
        frozenset(stored.key for stored in registered if stored.kind != HUB),
    )


async def _drop(state: Any, store: "EntityStore", stored: Stored) -> None:
    """Drop what stands of ``stored``, its builds' records first."""
    from sqlalchemy import delete

    from provisa.core.schema_org import mv_build_state
    from provisa.entities.sql_tree import drop

    builds = [view.mv_id for view in stored.views]
    async with state.tenant_db.acquire() as conn:
        # Restored, its view is not read until it is built again.
        await conn.execute_core(delete(mv_build_state).where(mv_build_state.c.mv_id.in_(builds)))
    for table in stored.tables():
        await store.run(drop(store.node(table)))


class RemovedTables:
    """The sweep of every org environment this process serves, called by the orphan sweep's loop."""

    def __init__(self, state: Any) -> None:
        self._state = state
        #: When each was first found removed, by org and environment.
        self._since: dict[tuple[str, str], dict[Stored, float]] = {}
        #: When each org environment's model is asked next.
        self._next: dict[tuple[str, str], float] = {}

    async def sweep(self) -> None:
        from provisa.core.environments import PROD
        from provisa.core.org_ids import runs_jobs_of
        from provisa.core.request_context import (
            reset_current_env,
            reset_current_org,
            set_current_env,
            set_current_org,
        )

        for runtime in self._state.org_registry.runtimes():
            if runtime.model_db is None or not runs_jobs_of(runtime.org_id):
                continue
            org = set_current_org(runtime.org_id)
            env = set_current_env(None if runtime.env == PROD else runtime.env)
            try:
                await self._sweep_bound((runtime.org_id, runtime.env))
            except Exception:
                # One org environment's failure leaves the others' tables to be swept (REQ-1266).
                log.exception(
                    "removed entities' tables of org %s, environment %s, were not dropped",
                    runtime.org_id,
                    runtime.env,
                )
            finally:
                reset_current_env(env)
                reset_current_org(org)

    async def _sweep_bound(self, bound: tuple[str, str]) -> None:
        from provisa.api._entity_tables import ENTITY_LOCKS, held, scan_book
        from provisa.entities.runner import ScanBook, clear_removed
        from provisa.entities.views import entity_store
        from provisa.federation.replica_converge import drop_grace_seconds

        state, now, grace = self._state, time.time(), drop_grace_seconds()
        since = self._since.setdefault(bound, {})
        # Back in service since the model was last asked: its wait starts again when it goes.
        for mv in state.mv_registry.all():
            if mv.entity_view is not None:
                since.pop(Stored(*mv.entity_view), None)
        if now < self._next.get(bound, now):
            return
        found = await find(state)
        for stored in since.keys() - found.gone:
            del since[stored]
        for stored in found.gone:
            since.setdefault(stored, now)
        store = entity_store(state, "removed entities")
        await clear_removed(store, found.entities, found.domains, book=scan_book())
        due = sorted((s for s, at in since.items() if now - at >= grace), key=repr)
        for stored in due:
            # The lock of its view's refresh: a build under way when it was removed has ended, and
            # one of it restored has not begun.
            async with held(ENTITY_LOCKS, (*bound, stored.view.mv_id)):
                if await store.exists(stored.view):
                    now_found = await find(state)
                    if stored not in now_found.gone:
                        continue
                    if stored.kind == HUB:
                        # Again, while its hub still holds the keys its edges name: a build under
                        # way when it was removed may have written its rows after the first time.
                        await clear_removed(store, {stored.key}, now_found.domains, book=ScanBook())
                    await _drop(state, store, stored)
                    log.info(
                        "dropped the %s tables of %r, which was removed", stored.kind, stored.key
                    )
            # Asked again after another wait: another worker's build may have ended since.
            since[stored] = now
        self._next[bound] = now + grace
