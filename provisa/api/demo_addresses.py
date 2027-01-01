# Copyright (c) 2026 Kenneth Stott
# Canary: 5e0c1f7a-93b4-4d58-8a26-7c41d9e3b60f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Where a demo template's sources are, written into its model from its own configuration (REQ-2006).

A template prepared while the demo image is built runs on that machine's stores, at the ports docker
picked there and with the demo's files where that machine keeps them. Its model holds those
addresses, and an export copies the model row for row. Carried to a node, they name another
machine's ports: the node's stores are elsewhere, and a sandbox's egress rule, whose destinations
are read from the configuration as it resolves on the node, refuses them.

So an address is never carried. The export writes the configuration's own defaults over them
(:func:`settle` with ``demo_templates.portable_seed``) and :func:`left_behind` finds any it missed;
a node writes its own over those before a sandbox is copied (``demo_templates.settle_template``).

The values, in every environment of the template:

- a source's connection, its files' paths and its mapping (``sources``), the copy kept while a
  generated store stands in for it (``synthetic_source_bindings``), and a query API's own record of
  it (``api_sources``);
- a region store's URL (``stores``);
- the broker a table's live output is sent to (``registered_tables.live``);
- the code written for a built-in source, which names where the source is: removed, whether the
  model records it (written at a save) or not (written from the source's row at each schema build,
  REQ-2491), and written again by the runtime that next serves the source (codesource.attach);
- the definition a replica was recorded built from, which includes where its source is: moved to the
  source's new address, the replica's rows being the same data's; and the store it is recorded in,
  the template's own file, whose path is the machine's.

The template's model repository keeps the build's own history as it was: nothing is served or cloned
from a template's history, and a sandbox's is rendered from its rows."""

# Requirements: REQ-2006

from __future__ import annotations

import re
import shutil
import tarfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from provisa.core.database import Connection, Database
    from provisa.core.models import Source

#: A source's columns that say where it is and who it is read as. ``mapping`` is apart: it holds
#: what the store recorded of a built-in source's code beside what the configuration declares.
_WHERE = (
    "host",
    "port",
    "database",
    "username",
    "password_ref",
    "dialect",
    "path",
    "base_url",
    "federation_hints",
    "cdc",
    "download_from",
    "sentinel_path",
)


#: The engine a template's replicas are built on, the tier's own (demo_replicas: its store is the
#: template's DuckDB file): what their columns' types are resolved for.
_ENGINE = "duckdb"


class AddressNotMoved(Exception):
    """A template's record could not be moved to its stores' addresses; the message names it."""


def _moved(
    source_type: str, held: dict[str, Any], declared: Source, *, connected: bool
) -> dict[str, Any]:
    """What to write over ``held``, a ``sources`` row or the binding kept of one, for the source to
    be where ``declared`` says: the columns that differ. ``connected``: the row holds the source's
    own connection, not a generated store's or none (REQ-1942)."""
    from provisa.codesource.builtin import is_builtin, unwritten
    from provisa.core.env_classes import BINDING_COLUMNS
    from provisa.core.repositories.source import _source_values

    want = _source_values(declared)
    bound = BINDING_COLUMNS["sources"]
    columns = [c for c in _WHERE if c in held and (connected or c not in bound)]
    changes = {c: want[c] for c in columns if held[c] != want[c]}
    if connected and "mapping" in held:
        recorded = held["mapping"] or {}
        mapping = {**recorded, **want["mapping"]}
        if (changes or mapping != recorded) and is_builtin(source_type, recorded):
            mapping = unwritten(mapping)  # its code names where the API was
        if mapping != recorded:
            changes["mapping"] = mapping
    return changes


async def _held_sources(
    conn: Connection, schema: str, declared: dict[str, Source]
) -> list[dict[str, Any]]:
    """The rows of the declared sources. One Provisa seeds is the deployment's own, with no
    address of the demo's, and is left out."""
    from sqlalchemy import select

    from provisa.core.env_data import _table

    sources = _table("sources", schema)
    rows = (
        await conn.execute_core(select(sources).where(sources.c.id.in_(sorted(declared))))
    ).fetchall()
    return [dict(row._mapping) for row in rows]


async def _move_sources(
    conn: Connection, schema: str, declared: dict[str, Source], rows: list[dict[str, Any]]
) -> dict[str, tuple[dict[str, Any], dict[str, Any]]]:
    """Every declared source's row (``rows``, :func:`_held_sources`) moved; each that changed, as
    it was and as it is."""
    from sqlalchemy import update

    from provisa.core.env_classes import BINDING_COLUMN, COPIED, OWN
    from provisa.core.env_data import _table

    sources = _table("sources", schema)
    moved = {}
    for held in rows:
        connected = held[BINDING_COLUMN] in (OWN, COPIED)
        changes = _moved(held["type"], held, declared[held["id"]], connected=connected)
        if changes:
            await conn.execute_core(
                update(sources).where(sources.c.id == held["id"]).values(**changes)
            )
            moved[held["id"]] = (held, {**held, **changes})
    return moved


async def _move_kept_bindings(conn: Connection, schema: str, declared: dict[str, Source]) -> bool:
    """The binding kept of each source a generated store stands in for (REQ-1942), which the
    source is given back when its generated model is dropped."""
    from sqlalchemy import select, update

    from provisa.core.env_classes import BINDING_COLUMN, COPIED, OWN
    from provisa.core.env_data import _table

    kept = _table("synthetic_source_bindings", schema)
    changed = False
    for source_id, previous in (
        await conn.execute_core(select(kept.c.source_id, kept.c.previous))
    ).fetchall():
        connected = previous[BINDING_COLUMN] in (OWN, COPIED)
        changes = _moved(previous["type"], previous, declared[source_id], connected=connected)
        if changes:
            await conn.execute_core(
                update(kept)
                .where(kept.c.source_id == source_id)
                .values(previous={**previous, **changes})
            )
            changed = True
    return changed


async def _move_api_sources(conn: Connection, schema: str, declared: dict[str, Source]) -> bool:
    """A query API's own record of its endpoint (a neo4j source's is its host and port)."""
    from sqlalchemy import select, update

    from provisa.core.env_data import _table
    from provisa.neo4j.persist import neo4j_config_from_source

    api = _table("api_sources", schema)
    changed = False
    for source_id, kind, base_url in (
        await conn.execute_core(select(api.c.id, api.c.type, api.c.base_url))
    ).fetchall():
        source = declared.get(source_id)
        if source is None:
            continue
        want = source.base_url
        if kind == "neo4j":
            want = neo4j_config_from_source(
                source_id=source.id,
                host=source.host,
                port=source.port,
                database=source.database,
                base_url=source.base_url,
                hints=source.federation_hints,
                username=source.username,
                password=source.password,
            )[1].base_url
        if want is not None and want != base_url:
            await conn.execute_core(update(api).where(api.c.id == source_id).values(base_url=want))
            changed = True
    return changed


async def _move_stores_and_outputs(conn: Connection, schema: str, seed: Any) -> bool:
    """The URL of each region store the configuration declares, and each table's live outputs."""
    from sqlalchemy import select, update

    from provisa.core.env_data import _table

    changed = False
    stores = _table("stores", schema)
    for store in seed.stores:
        done = await conn.execute_core(
            update(stores)
            .where(stores.c.id == store.id, stores.c.url != store.url)
            .values(url=store.url)
        )
        changed = changed or bool(done.rowcount)
    live = {
        (t.source_id, t.schema_name, t.table_name): t.live.model_dump()
        for t in seed.tables
        if t.live is not None
    }
    tables = _table("registered_tables", schema)
    for row in (
        await conn.execute_core(
            select(
                tables.c.id,
                tables.c.source_id,
                tables.c.schema_name,
                tables.c.table_name,
                tables.c.live,
            ).where(tables.c.live.is_not(None))
        )
    ).fetchall():
        want = live.get((row.source_id, row.schema_name, row.table_name))
        if want is not None and want != row.live:
            await conn.execute_core(update(tables).where(tables.c.id == row.id).values(live=want))
            changed = True
    return changed


async def _move_replicas(
    records: Connection,
    model: Database,
    org_id: str,
    env: str,
    was: list[Source],
    now: list[Source],
) -> None:
    """The recorded definition of each built replica whose source has moved, from its source as it
    ``was`` to as it is ``now`` (each ``registry_view.placed_sources``). Its rows are the demo's,
    the same at either address: only where they were read from has moved. The definition is the one
    a build records (``replica_converge.replica_definition``), over the registered table as a build
    lands it. A replica the template's own convergence would build again for its model
    (``replica_converge.needs_build``) is refused by name: no sandbox could be given it
    (demo_replicas). ``records`` is the settling transaction, guarded as the
    org's state store (REQ-1922); ``model`` the environment's model store."""
    from sqlalchemy import select, update

    from provisa.api.admin.db_queries import fetch_tables
    from provisa.core.env_data import _table
    from provisa.core.environments import org_schema
    from provisa.federation.registry_view import _build_registered_tables
    from provisa.federation.replica_address import (
        REPLICAS_SUFFIX,
        ReplicaAddress,
        replica_table_name,
    )
    from provisa.federation.replica_converge import (
        built_at_place,
        carried_definition,
        needs_build,
        replica_definition,
        same_place,
    )
    from provisa.federation.residency import resolve_landing_args

    after = {source.id: source for source in now}
    moved = {s.id: (s, after[s.id]) for s in was if not same_place(s, after[s.id])}
    if not moved:
        return
    state = _table("replica_state", org_schema(org_id, env))
    rows = (
        await records.execute_core(
            select(
                state.c.source_id,
                state.c.schema_name,
                state.c.table_name,
                state.c.definition_hash,
                state.c.built_columns,
            ).where(state.c.source_id.in_(sorted(moved)), state.c.completed_at.is_not(None))
        )
    ).fetchall()
    if not rows:
        return
    async with model.acquire() as conn:
        registered = {
            (t.source_id, t.schema_name, t.table_name): t
            for t in _build_registered_tables(await fetch_tables(conn, catalog=False))
        }
    for row in rows:
        table = registered.get((row.source_id, row.schema_name, row.table_name))
        if table is None:
            continue  # the record of a table no longer registered: no sandbox reads it
        before, at = moved[row.source_id]
        args = resolve_landing_args(before, table, platform=_ENGINE)
        address = ReplicaAddress(
            org_schema(org_id, env, REPLICAS_SUFFIX),
            replica_table_name(row.source_id, row.schema_name, row.table_name),
        )
        built = replica_definition(before, address, args)
        if needs_build(row.definition_hash, row.built_columns, built, args.columns):
            differs = (
                "its table's columns or landing filter have changed"
                if built_at_place(built) == built_at_place(row.definition_hash)
                else "it was read from another address"
            )
            raise AddressNotMoved(
                f"the {org_id} replica of {row.source_id}.{row.schema_name}.{row.table_name} was "
                f"not built from the template's model ({differs}): its record cannot be moved to "
                "its source's address"
            )
        await records.execute_core(
            update(state)
            .where(
                state.c.source_id == row.source_id,
                state.c.schema_name == row.schema_name,
                state.c.table_name == row.table_name,
            )
            .values(
                definition_hash=carried_definition(
                    row.definition_hash, built, replica_definition(at, address, args)
                )
            )
        )


async def _move_store(records: Connection, schema: str, store: str) -> bool:
    """The store every built replica is recorded in: the template's own file, where it is now."""
    from sqlalchemy import update

    from provisa.core.env_data import _table

    state = _table("replica_state", schema)
    done = await records.execute_core(
        update(state).where(state.c.built_store != store).values(built_store=store)
    )
    return bool(done.rowcount)


async def settle(
    platform: Database,
    tenant: Database,
    org_id: str,
    folder: Path,
    seed: Any,
    *,
    store: str | None = None,
) -> bool:
    """Write every address template ``org_id`` holds (module docstring) as its configuration
    ``seed`` gives it, in each of its environments, in one transaction; whether any differed.
    ``folder`` is its folder, which holds its built-in sources' code. ``store`` is what identifies
    the file its replicas are in on this node (demo_replicas.store_identity); None at an export,
    which is on none yet. Its model is otherwise as it
    was built: nothing is landed, profiled or registered again."""
    from provisa.codesource.languages import BUILTIN_KIND
    from provisa.core import model_change
    from provisa.core.database import Database
    from provisa.core.env_store import list_envs
    from provisa.core.environments import org_schema
    from provisa.federation.registry_view import placed_sources

    declared = {source.id: source for source in seed.written.sources}
    envs = [env["name"] for env in await list_envs(platform, org_id)]
    changed = False
    recoded: set[str] = set()
    # Where a source is reached is the environment's own and no part of the model a change commits
    # (REQ-1524); a sandbox opened from the template commits its own first rendering.
    async with (
        model_change.committed_by_caller(),
        tenant.acquire() as conn,
        conn.transaction(),
    ):
        # The image's tier is no region's, so its org's state is kept with the model (REQ-1922):
        # one transaction moves a source and what is recorded of its replicas.
        records = conn.as_handle(Database(tenant.engine, name="org-state", holds="state"))
        for env in envs:
            schema = org_schema(org_id, env)
            held = await _held_sources(conn, schema, declared)
            was = await placed_sources(held, conn, schema=schema)
            moved = await _move_sources(conn, schema, declared, held)
            changed = bool(moved) or changed
            changed = await _move_kept_bindings(conn, schema, declared) or changed
            called = await _move_api_sources(conn, schema, declared)
            changed = called or changed
            changed = await _move_stores_and_outputs(conn, schema, seed) or changed
            if moved or called:
                held = await _held_sources(conn, schema, declared)
                now = await placed_sources(held, conn, schema=schema)
                model = Database(tenant.engine, name="org-model", search_path=schema, holds="model")
                await _move_replicas(records, model, org_id, env, was, now)
            if store is not None:
                changed = await _move_store(records, schema, store) or changed
            # Its row says so whichever built-in it is: one whose code a save wrote has lost its
            # record with its move (_moved), one whose code a schema build writes never had any.
            recoded |= {
                source_id
                for source_id, (_was, now) in moved.items()
                if "code" not in (now["mapping"] or {})
            }
    # After the commit: a row naming no code is served whether or not the old code is still here.
    for source_id in recoded:
        code = folder / "code" / BUILTIN_KIND / source_id
        if code.is_dir():
            shutil.rmtree(code)
    return changed


def left_behind(
    export: Path, where: dict[str, str], directory: Path
) -> tuple[list[str], list[str]]:
    """The files of template export ``export`` that still hold one of its build's addresses, as
    ``<table or file>: <address>``; then those that name the demo's directory there, which its
    rows may do as data. ``where`` is the build's stores.env and ``directory`` the demo's there.
    An address is a store's host with its port close after it, as a row or a URL holds the two."""
    from provisa.core.template_export import DATA, FOLDER

    pairs = sorted(
        (host, where[name.removesuffix("HOST") + suffix])
        for name, host in where.items()
        if name.endswith("_HOST")
        for suffix in ("PORT", "HTTP_PORT")
        if name.removesuffix("HOST") + suffix in where
    )
    needles = [
        (
            f"{host}:{port}",
            re.compile(
                rb"(?<![\w.])" + re.escape(host.encode()) + rb"[^\w].{0,24}?(?<!\d)"
                rb"" + port.encode() + rb"(?!\d)",
                re.DOTALL,
            ),
        )
        for host, port in pairs
    ]
    addressed: list[str] = []
    located: list[str] = []

    def look(what: str, data: bytes) -> None:
        addressed.extend(f"{what}: {said}" for said, needle in needles if needle.search(data))
        if str(directory).encode() in data:
            located.append(f"{what}: {directory}")

    for path in sorted((export / DATA).rglob("*.copy")):
        look(str(path.relative_to(export / DATA)).removesuffix(".copy"), path.read_bytes())
    with tarfile.open(export / FOLDER) as tar:
        for member in tar.getmembers():
            if member.isfile():
                held = tar.extractfile(member)
                assert held is not None  # a regular file's content
                look(f"folder/{member.name.removeprefix('./')}", held.read())
    return addressed, located
