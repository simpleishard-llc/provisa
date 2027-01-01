# Copyright (c) 2026 Kenneth Stott
# Canary: 1c6a74fc-eea3-4124-b1a0-e9ee328c12f3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A demo whose model selects regions, on the regions sandbox tier (REQ-2068).

That tier runs one node, of the demo's visitor region. Each region keeps its replicas, its views
and their record in its own PostgreSQL store; another region's are read there in place, and no
node of that region runs: what it keeps is landed once, by the bundle build.

- The bundle build runs a seeding node per region. Each writes what its region keeps -- its
  replicas, its views and their record -- out of its store, into ``seeded/regions/<region>/``.
- A template is landed from those seeds, each region's into that region's store.
- A sandbox copies its template's, region by region, within each region's store.

A table homed in one region is read from another through a replica that reading region has of its
own, kept in the home region's store and built by the home region's coordinator alone (REQ-1921).
On the tier no such coordinator runs, so a headless region's seeding node builds, beside its own
replicas, the one the visitor's region reads of every table it keeps (:func:`land_for_visitor`),
and a bundle whose seed lacks one is refused when its template is landed (:func:`adopt_seed`).

The region this node serves records its replicas as built for its own store, from its own model
(as a template of the single-region tier does, demo_replicas). Another region's record is carried
as that region wrote it: no node of it runs to build anything again, and a read here asks only
whether it is built (query_residency.require_home_replica).
"""

# Requirements: REQ-2068, REQ-2006, REQ-1922, REQ-1921

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from collections.abc import Awaitable, Callable
from typing import Any

log = logging.getLogger(__name__)

#: Where the bundle carries each region's seed, under the demo's ``seeded`` directory.
REGIONS_DIR = "regions"
_STORE = "store.duckdb"
_RECORD = "record.json"
#: The schemas a region's seed keeps its replicas and its views in.
_REPLICAS = "replicas"
_VIEWS = "views"


def regional() -> bool:
    """Whether this node serves a platform region: the regions sandbox tier's does."""
    from provisa.core import process_region
    from provisa.core.regions import DEFAULT_REGION

    return process_region.region() != DEFAULT_REGION


def here() -> str:
    from provisa.core import process_region

    return process_region.region()


@dataclass(frozen=True)
class RegionStore:
    """What one region of an org keeps, and where: its replicas' and views' store URLs (resolved)
    and the store its state is kept in."""

    region: str
    replicas_url: str
    views_url: str
    state_url: str


async def org_region_stores(org_id: str) -> list[RegionStore]:
    """Each region ``org_id``'s model selects, with its stores, read from its model."""
    from provisa.api.admin.orgs_router import _pool
    from provisa.core.database import Database
    from provisa.core.environments import org_schema
    from provisa.core.repositories.region import list_regions, list_stores
    from provisa.core.secrets import resolve_secrets

    model = Database(
        _pool().engine, name="org-model", search_path=org_schema(org_id), holds="model"
    )
    async with model.acquire() as conn:
        regions = await list_regions(conn)
        stores = {s.id: s.url for s in await list_stores(conn)}
    return [
        RegionStore(
            r.id,
            resolve_secrets(stores[r.replicas]),
            resolve_secrets(stores[r.views]),
            resolve_secrets(stores[r.state]),
        )
        for r in regions
    ]


def _schema(org_id: str, suffix: str, region: str) -> str:
    from provisa.core.environments import org_schema

    return org_schema(org_id, None, suffix, region=region)


def replicas_schema(org_id: str, region: str) -> str:
    from provisa.federation.replica_address import REPLICAS_SUFFIX

    return _schema(org_id, REPLICAS_SUFFIX, region)


def views_schema(org_id: str, region: str) -> str:
    from provisa.federation.replica_address import MVS_SUFFIX

    return _schema(org_id, MVS_SUFFIX, region)


def state_db(org_id: str, store: RegionStore) -> Any:
    """``org_id``'s state in ``store``'s region, under the name that region keeps it by."""
    from provisa.core.database import Database
    from provisa.core.environments import org_schema
    from provisa.core.region_stores import _engine_for

    return Database(
        _engine_for(store.state_url, pool_size=2, max_overflow=0),
        name=f"org-state-{store.region}",
        search_path=org_schema(org_id, None, region=store.region),
        holds="state",
    )


async def lay_out_state(org_id: str, store: RegionStore) -> None:
    """Lay out ``org_id``'s state schema in another region's state store, where no node of that
    region runs to (region_stores.bind_region_stores, for the region a node serves)."""
    from provisa.core.database import Database
    from provisa.core.db import init_schema
    from provisa.core.environments import org_schema
    from provisa.core.region_stores import _engine_for

    schema_sql = (Path(__file__).parent.parent / "core" / "schema.sql").read_text()
    layout = Database(
        _engine_for(store.state_url, pool_size=2, max_overflow=0),
        name="org-layout",
        search_path=org_schema(org_id, None, region=store.region),
    )
    await init_schema(layout, schema_sql, org_id=org_id, region=store.region)


# -- moving tables -----------------------------------------------------------------------------


def _connect() -> Any:
    """A DuckDB connection a store is attached on (:func:`_attach`): opened with the staged
    extension directory and its named repositories' trust anchors, which DuckDB reads only when the
    connection is opened -- the postgres extension loads FROM the 'provisa' repository."""
    from provisa.federation.duckdb_extensions import connect

    return connect()


def _attach(con: Any, alias: str, dsn: str, *, read_only: bool) -> None:
    from sqlalchemy import make_url

    url = make_url(dsn)
    mode = ", READ_ONLY" if read_only else ""
    if url.get_backend_name() == "duckdb":
        con.execute(f"ATTACH '{url.database}' AS {alias} (TYPE duckdb{mode})")
        return
    from provisa.federation.duckdb_extensions import load_extension
    from provisa.federation.native_backend import libpq_dsn

    load_extension(con, "postgres")
    con.execute(f"ATTACH '{libpq_dsn(url)}' AS {alias} (TYPE postgres{mode})")


def copy_tables(
    src: str,
    src_schema: str,
    dst: str,
    dst_schema: str,
    tables: list[str] | None = None,
    *,
    leave_out: frozenset[str] = frozenset(),
    views: bool = False,
) -> list[str]:
    """Copy every table of ``src_schema`` in the store ``src`` but those of ``leave_out`` -- or
    those of ``tables`` it holds -- into ``dst_schema`` of the store ``dst``, rows and all, each
    replacing a table of its name there; the tables copied. Either store is a DuckDB file (a seed)
    or a PostgreSQL store (a region's); one store may be both, a schema copied within it.
    ``views``: the schema is a views schema, whose views' staged tables
    (:func:`staged_view_tables`) are left out too."""
    con = _connect()
    try:
        same = src == dst
        _attach(con, "copy_src", src, read_only=not same)
        target = "copy_src" if same else "copy_dst"
        if not same:
            _attach(con, "copy_dst", dst, read_only=False)
        names = [
            r[0]
            for r in con.execute(
                "SELECT table_name FROM duckdb_tables() WHERE database_name = 'copy_src' "
                "AND schema_name = ? ORDER BY table_name",
                [src_schema],
            ).fetchall()
            if (r[0] not in leave_out if tables is None else r[0] in tables)
        ]
        if views:
            staged = staged_view_tables(names)
            names = [name for name in names if name not in staged]
        con.execute(f'CREATE SCHEMA IF NOT EXISTS {target}."{dst_schema}"')
        for name in names:
            con.execute(f'DROP TABLE IF EXISTS {target}."{dst_schema}"."{name}"')
            con.execute(
                f'CREATE TABLE {target}."{dst_schema}"."{name}" AS '
                f'SELECT * FROM copy_src."{src_schema}"."{name}"'
            )
        return names
    finally:
        con.close()


def staged_view_tables(names: list[str]) -> frozenset[str]:
    """Of the tables ``names`` of a views schema, those a view's DIRECT build stages its rows in
    (mv.governed_build.staged_table): the view's table's name and STAGED_SUFFIX, beside it. The
    build's, not the view's rows: a rebuild replacing one while that schema is copied fails the
    copy as an entity build's stage table did (entity_build_tables). A view's own table whose
    name ends in the suffix (``s.direct``'s, ``mv_s__direct``) has no table of the name before
    it, so it is copied."""
    from provisa.federation.replica_address import STAGED_SUFFIX

    held = set(names)
    return frozenset(
        name
        for name in names
        if name.endswith(STAGED_SUFFIX) and name[: -len(STAGED_SUFFIX)] in held
    )


def entity_build_tables(template_org: str) -> frozenset[str]:
    """The tables a build of each entity of ``template_org``'s demo stages its work in, in its
    replicas schema (entities.build.Resolution, named by entities.runner): the build's, not the
    template's data. A build dropping one while that schema is copied failed the copy with
    "relation ... does not exist" (UI e2e run 50559335304, retail), so a copy leaves them out."""
    from provisa.api.demo_templates import demo_entities, template_seed
    from provisa.compiler.naming import entity_stage_name
    from provisa.core.models import DERIVED_SOURCE_ID
    from provisa.entities.build import Resolution
    from provisa.entities.served import ENTITY_SCHEMA
    from provisa.federation.replica_address import replica_table_name

    parts = (*Resolution.STAGES, Resolution.SUGGESTED_STAGE)
    return frozenset(
        # The stage table's name as entities.runner's stage_table gives it.
        replica_table_name(
            DERIVED_SOURCE_ID, ENTITY_SCHEMA, f"{entity_stage_name(entity, part)}__stage"
        )
        for entity in demo_entities(template_seed(template_org))
        for part in parts
    )


def held_rows(dsn: str, schema: str, tables: list[str]) -> dict[str, int]:
    """The rows each of ``tables`` holds in ``schema`` of the store ``dsn``; one not there is left
    out."""
    con = _connect()
    try:
        _attach(con, "held", dsn, read_only=True)
        present = {
            r[0]
            for r in con.execute(
                "SELECT table_name FROM duckdb_tables() WHERE database_name = 'held' "
                "AND schema_name = ?",
                [schema],
            ).fetchall()
        }
        return {
            name: int(
                con.execute(f'SELECT count(*) FROM held."{schema}"."{name}"').fetchall()[0][0]
            )
            for name in tables
            if name in present
        }
    finally:
        con.close()


# -- records -----------------------------------------------------------------------------------


async def _records(db: Any) -> tuple[list[dict], list[dict]]:
    """A region's record of an org: its replicas' completed builds and its views' builds."""
    from sqlalchemy import select

    from provisa.core.schema_org import mv_build_state
    from provisa.federation import replica_state

    async with db.acquire() as conn:
        replicas = await replica_state.completed_rows(conn)
        views = [
            dict(r._mapping) for r in (await conn.execute_core(select(mv_build_state))).fetchall()
        ]
    return replicas, views


async def _write_records(
    db: Any, replicas: list[dict], views: list[dict], *, replace_replicas: bool
) -> None:
    from sqlalchemy import delete, insert

    from provisa.core.schema_org import mv_build_state
    from provisa.federation import replica_state

    async with db.acquire() as conn:
        if replace_replicas:
            await replica_state.record_adopted(conn, replicas)
        else:
            await replica_state.record_copied(conn, replicas)
        async with conn.transaction():
            for row in views:
                await conn.execute_core(
                    delete(mv_build_state).where(mv_build_state.c.mv_id == row["mv_id"])
                )
            carried = _carried_builds(views)
            if carried:
                await conn.execute_core_many(insert(mv_build_state), carried)


def _carried_builds(views: list[dict]) -> list[dict]:
    """Of a region's view build records, those whose stored rows a finished build wrote, as
    another org's record carries them (demo_replicas._log_builds): one held as built stays fresh;
    one left by a later refresh that wrote nothing is stale, that refresh's error not carried.
    Rows no finished build wrote are nobody's: no record of them is carried. No claim on a build
    travels (its writer and lease), nor its definition's version, which names the catalogs of the
    org it was built in: this org's first model gives each its own (view_rebuild.settle)."""
    return [
        {
            **row,
            **({} if row["status"] == "fresh" else {"status": "stale", "last_error": None}),
            "writer": None,
            "lease_until": None,
            "materialized_definition_version": None,
        }
        for row in views
        if row["status"] == "fresh" or _finished(row)
    ]


def _finished(row: dict) -> bool:
    """Whether a view build record says a finished build wrote its stored rows: it names one
    (coordination.names_finished_build), or it names none and records a completed build -- rows
    carried in with their record (coordination.recorded_builds), as another region's landed in a
    template stay, no node of that region settling them (view_rebuild._settle_elsewhere)."""
    from provisa.mv.coordination import names_finished_build

    version = row["materialized_definition_version"]
    if version is None:
        return row["last_refresh_at"] is not None
    return names_finished_build(version)


def _tables_own(rows: list[dict]) -> list[dict]:
    """Of a region's replica records, each table's own replica: not one another region reads of it
    (REQ-1921), which a table may have beside its own."""
    from provisa.federation.replica_state import _row_key, calling_region

    return [r for r in rows if calling_region(_row_key(r)) is None]


async def _as_built_here(
    template_org: str, org_id: str, rows: list[dict], store: RegionStore, *, bound: bool = False
) -> list[dict]:
    """``rows`` -- records of replicas of this node's region -- as built for ``org_id``'s own
    replicas store there, from the template's model at ``org_id``'s address (demo_replicas).
    ``bound``: within the template's own runtime build, with it bound (adopt_seed), its model is
    read as it is -- asking for that runtime there would wait on the build that is asking. Each
    table's own replica alone: one another region reads of it has no reader, no node of that
    region running here."""
    from provisa.api.demo_replicas import (
        _as_built,
        _bound_definitions,
        _carried,
        _key,
        definitions,
        read_live,
    )

    rows = _tables_own(rows)
    if bound:
        # A seed's replica of a table the template's model reads live is not adopted (REQ-2006).
        live = await read_live(rows)
        rows = [row for row in rows if _key(row) not in live]
    keys = [_key(row) for row in rows]
    if bound:
        defined = await _bound_definitions(template_org, keys, org_id)
    else:
        own = await definitions(template_org, keys, template_org)
        defined = _carried(rows, own, await definitions(template_org, keys, org_id))
    return _as_built(rows, org_id, defined, datetime.now(UTC), store.replicas_url)


def _parsed(rows: list[dict]) -> list[dict]:
    """Records read back from a seed: their times as times again."""
    return [
        {
            k: datetime.fromisoformat(v) if k.endswith("_at") and isinstance(v, str) else v
            for k, v in row.items()
        }
        for row in rows
    ]


# -- the bundle build, the template, the sandbox -----------------------------------------------


def seed_dir(demo_directory: Path, region: str) -> Path:
    from provisa.api.demo_replicas import SEED_DIR

    return demo_directory / SEED_DIR / REGIONS_DIR / region


def visitor_region(demo_directory: Path) -> str:
    """The region a regions demo's visitors are served in (its demo.yaml's ``regions.visitor``):
    the one region a tier node runs for it."""
    import yaml

    return yaml.safe_load((demo_directory / "demo.yaml").read_text())["regions"]["visitor"]


def replicas_read_from(config: Any, home: str, reader: str) -> list[Any]:
    """The replicas region ``reader`` reads of a demo's tables homed in region ``home`` (REQ-1921):
    one, by its key, of each table there whose reads are served from a replica
    (demo_templates.replicated_tables). None for a region reading what it keeps itself."""
    from provisa.api.demo_templates import replicated_tables
    from provisa.federation.replica_state import replica_key

    if home == reader:
        return []
    return [
        replica_key(t.source_id, t.schema_name, t.table_name, for_region=reader)
        for t in replicated_tables(config)
        if t.region == home
    ]


async def land_for_visitor(
    db: Any, org_id: str, demo: str, keys: list[Any], *, poll_s: float
) -> list[str]:
    """Have each replica of ``keys`` (:func:`replicas_read_from`) built in this node's region, the
    tables' home: requested in its state ``db`` as a read from the visitor's region requests it,
    and waited for. The builds that failed, each with its error; empty once every one is built.
    Run with ``org_id`` bound, its own replicas landed."""
    from provisa.federation import replica_builds, replica_state

    async with db.acquire() as conn:
        for key in keys:
            record = await replica_state.read(conn, key)
            if record is None or not record.exists:
                await replica_state.request_build(conn, key, replica_state.REASON_READ)
    replica_builds.kick(org_id)
    said = None
    while True:
        async with db.acquire() as conn:
            records = {key: await replica_state.read(conn, key) for key in keys}
        failed = [
            f"{'.'.join(key)}: {r.last_error}"
            for key, r in records.items()
            if r is not None and r.build_state == replica_state.FAILED
        ]
        if failed:
            return failed
        waiting = "; ".join(
            f"{'.'.join(key)}: {'no build recorded' if r is None else r.build_state}"
            for key, r in records.items()
            if r is None or not r.exists
        )
        if not waiting:
            return []
        if waiting != said:
            said = waiting
            log.warning(
                "demo template %s: waiting on the replicas its visitors' region reads: %s",
                demo,
                waiting,
            )
        await asyncio.sleep(poll_s)


def require_carried(demo: str, region: str, keys: list[Any], rows: list[dict]) -> None:
    """Refuse by name a bundle whose seed of ``region`` lacks a replica this node's region reads
    there (``keys``, :func:`replicas_read_from`): ``rows`` is that seed's record. No node of
    ``region`` runs to build it, so every read of its table would wait for nothing until it timed
    out (cloud.provisa.dev's retail, 2026-12-13: its bundle was built before regions had replicas
    of their own)."""
    from provisa.federation.replica_state import _row_key

    carried = {_row_key(row) for row in rows}
    missing = [".".join(key) for key in keys if key not in carried]
    if missing:
        raise RuntimeError(
            f"the {demo} demo's bundle carries no replica for region {here()} of these tables kept "
            f"in region {region}, and no node of {region} runs here to build one: "
            f"{', '.join(missing)}; the bundle must be built again"
        )


async def export_seed(template_org: str, demo_directory: Path) -> None:
    """Write what this node's region keeps of the template out as that region's seed (the
    bundle build's seeding node of each region)."""
    [store] = [s for s in await org_region_stores(template_org) if s.region == here()]
    out = seed_dir(demo_directory, store.region)
    out.mkdir(parents=True, exist_ok=True)
    seed = out / _STORE
    seed.unlink(missing_ok=True)
    dsn = f"duckdb:///{seed}"
    replicas = await asyncio.to_thread(
        copy_tables,
        store.replicas_url,
        replicas_schema(template_org, store.region),
        dsn,
        _REPLICAS,
        leave_out=entity_build_tables(template_org),
    )
    views = await asyncio.to_thread(
        copy_tables,
        store.views_url,
        views_schema(template_org, store.region),
        dsn,
        _VIEWS,
        views=True,
    )
    replica_rows, view_rows = await _records(state_db(template_org, store))
    (out / _RECORD).write_text(
        json.dumps(
            {"tables": replicas, "views": views, "replicas": replica_rows, "builds": view_rows},
            indent=2,
            default=str,
        )
        + "\n"
    )


def append_logs(dsn: str, schema: str) -> list[str]:
    """The bitemporal views' append logs ``schema`` holds in the store ``dsn``: its tables carrying
    the managed recorded-time column every append log has (mv.bitemporal BitemporalSpec
    .system_column), declared or inherited alike."""
    from provisa.mv.bitemporal import BitemporalSpec

    con = _connect()
    try:
        _attach(con, "logs_src", dsn, read_only=True)
        return [
            r[0]
            for r in con.execute(
                "SELECT DISTINCT table_name FROM duckdb_columns() WHERE database_name = 'logs_src' "
                "AND schema_name = ? AND column_name = ? ORDER BY table_name",
                [schema, BitemporalSpec.__dataclass_fields__["system_column"].default],
            ).fetchall()
        ]
    finally:
        con.close()


def carry_setup_history(
    setup_org: str, demo_directory: Path, region_urls: dict[str, str], traces: dict[str, str]
) -> dict[str, list[str]]:
    """Carry the setup's bitemporal views' history in each region's seed (REQ-1162): the bundle
    build, once each region's seeding node has written its seed. In each region's store
    (``region_urls``) the setup built its views as ``setup_org``; each append log there
    (:func:`append_logs`) replaces the table the seeding node built in that region's seed -- one
    build, where the setup's holds every close it recorded -- and the seed's record names it. A
    plain materialized view's table is the seed's own. The records of the refreshes that built
    that history (REQ-862), landed by the region's setup server under its ``traces`` folder, are
    carried beside it, as a demo in no regions carries them (demo_replicas.export_views). The
    tables carried, by region."""
    from provisa.api.demo_replicas import REFRESHES_STORE, write_refreshes

    carried: dict[str, list[str]] = {}
    for region, url in region_urls.items():
        schema = views_schema(setup_org, region)
        directory = seed_dir(demo_directory, region)
        carried[region] = copy_tables(
            url, schema, f"duckdb:///{directory / _STORE}", _VIEWS, append_logs(url, schema)
        )
        refreshes = write_refreshes(traces[region], carried[region], directory / REFRESHES_STORE)
        if not carried[region]:
            continue
        record_path = directory / _RECORD
        record = json.loads(record_path.read_text())
        record["views"] = sorted({*record["views"], *carried[region]})
        record["refreshes"] = refreshes
        record_path.write_text(json.dumps(record, indent=2, default=str) + "\n")
    return carried


def land_refreshes(demo_directory: Path, org_id: str) -> int:
    """Land the refresh records each region's seed carries (:func:`carry_setup_history`) as
    ``org_id``'s, in this process's telemetry folder: the one node of a regions tier serves the
    org's ops view, whichever region keeps the views (REQ-862). How many."""
    from provisa.api.demo_replicas import REFRESHES_STORE, SEED_DIR, land_refresh_file

    regions = demo_directory / SEED_DIR / REGIONS_DIR
    if not regions.is_dir():
        return 0  # a bundle carrying no region seed carries no refresh of one
    return sum(
        land_refresh_file(directory / REFRESHES_STORE, org_id)
        for directory in sorted(regions.iterdir())
        if directory.is_dir()
    )


def builds_without_completion(builds: list[dict]) -> list[str]:
    """The views a region seed's record (``builds``) holds as built whose record names no time
    their build completed (REQ-1920): written by a bundle build from before the record held it.
    A read of such a view from another region is refused (``query_residency.ViewAgeUnknown``)."""
    return sorted(
        b["mv_id"] for b in builds if b["last_refresh_at"] is not None and b.get("built_at") is None
    )


def require_build_times(demo: str, region: str, builds: list[dict]) -> None:
    """Refuse by name a bundle whose seed of ``region`` records a view's build with no completion
    time (:func:`builds_without_completion`): landed as it is, every read of that view from another
    region is refused (release 519's demo image: retail's bundle 202612171410-43df6de53)."""
    untimed = builds_without_completion(builds)
    if untimed:
        raise RuntimeError(
            f"the {demo} demo's bundle records builds of these views kept in region {region} with "
            f"no completion time: {', '.join(untimed)}; the bundle must be built again"
        )


async def adopt_seed(template_org: str, demo_directory: Path) -> bool:
    """Land the template from its bundle's region seeds, each into its region's stores, and record
    each region's builds: this node's as built for its own store, another's as it wrote them.
    Whether the bundle carries any."""
    from provisa.api.demo_templates import demo_of_template, template_seed

    stores = {s.region: s for s in await org_region_stores(template_org)}
    adopted = False
    for region, store in stores.items():
        directory = seed_dir(demo_directory, region)
        record_path = directory / _RECORD
        if not record_path.exists():
            continue
        adopted = True
        record = json.loads(record_path.read_text())
        require_carried(
            demo_of_template(template_org).name,
            region,
            replicas_read_from(template_seed(template_org), region, here()),
            record["replicas"],
        )
        require_build_times(demo_of_template(template_org).name, region, record["builds"])
        dsn = f"duckdb:///{directory / _STORE}"
        await asyncio.to_thread(
            copy_tables, dsn, _REPLICAS, store.replicas_url, replicas_schema(template_org, region)
        )
        await asyncio.to_thread(
            copy_tables, dsn, _VIEWS, store.views_url, views_schema(template_org, region)
        )
        replicas, builds = _parsed(record["replicas"]), _parsed(record["builds"])
        if region == here():
            # Run within the template's runtime build (demo_templates.land_from_seed): bound.
            replicas = await _as_built_here(template_org, template_org, replicas, store, bound=True)
        else:
            await lay_out_state(template_org, store)
        await _write_records(state_db(template_org, store), replicas, builds, replace_replicas=True)
    if adopted:
        # REQ-862: the refreshes that built its views' history, as demo_replicas.adopt_views lands
        # them for a demo in no regions.
        await asyncio.to_thread(land_refreshes, demo_directory, template_org)
    return adopted


async def landed_elsewhere(template_org: str, demo_directory: Path) -> bool:
    """Whether every other region's seed the bundle carries is landed for the template: that
    region's state for it laid out and recording as many completed replicas as its seed lists.
    A regions tier runs no node of those regions, so this node lands them (adopt_seed) -- and a
    node whose own region keeps nothing of the demo has nothing of its own to judge it by."""
    for store in await org_region_stores(template_org):
        if store.region == here():
            continue
        record_path = seed_dir(demo_directory, store.region) / _RECORD
        if not record_path.exists():
            continue
        expected = len(json.loads(record_path.read_text())["replicas"])
        db = state_db(template_org, store)
        async with db.acquire() as conn:
            laid_out = await conn.fetchval("SELECT to_regclass('replica_state')")
        if laid_out is None:
            return False
        rows, _views = await _records(db)
        if len(rows) < expected:
            return False
    return True


async def landing_here(template_org: str) -> dict[str, str]:
    """Each of the template's recorded replicas' landing in this node's region's store
    (demo_replicas.landing): each table's own, by its name, never one another region reads."""
    from provisa.api.demo_replicas import landing, store_identity
    from provisa.federation.replica_address import replica_table_name

    [store] = [s for s in await org_region_stores(template_org) if s.region == here()]
    recorded, _views = await _records(state_db(template_org, store))
    rows = _tables_own(recorded)
    names = [replica_table_name(r["source_id"], r["schema_name"], r["table_name"]) for r in rows]
    held = await asyncio.to_thread(
        held_rows, store.replicas_url, replicas_schema(template_org, store.region), names
    )
    return landing(rows, store_identity(template_org, store.replicas_url), held)


async def copy_to_sandbox(template_org: str, org_id: str) -> None:
    """The template's replicas and views, region by region, into the sandbox's schemas in each
    region's stores, with their record: this node's region's as built for the sandbox's own
    store, another's as that region wrote it."""
    building = entity_build_tables(template_org)
    for store in await org_region_stores(template_org):
        region = store.region
        await asyncio.to_thread(
            copy_tables,
            store.replicas_url,
            replicas_schema(template_org, region),
            store.replicas_url,
            replicas_schema(org_id, region),
            leave_out=building,
        )
        await asyncio.to_thread(
            copy_tables,
            store.views_url,
            views_schema(template_org, region),
            store.views_url,
            views_schema(org_id, region),
            views=True,
        )
        replicas, builds = await _records(state_db(template_org, store))
        if region == here():
            replicas = await _as_built_here(template_org, org_id, replicas, store)
        # Laid out before the sandbox's runtime is, which lays out this node's region's again.
        await lay_out_state(org_id, store)
        await _write_records(state_db(org_id, store), replicas, builds, replace_replicas=False)


def kept_here(tables: list[Any]) -> list[Any]:
    """Of a demo's ``tables``, those this node keeps: on a node of a region, those that name it or
    none; everything elsewhere. Another region's are landed by its own seeding node."""
    if not regional():
        return tables
    return [t for t in tables if t.region in (None, here())]


def views_kept_here(config: Any) -> int:
    """How many materialized views of a demo this node's region keeps: those that name it."""
    from provisa.core.models import DERIVED_SOURCE_ID

    return sum(
        1
        for t in config.tables
        if t.source_id == DERIVED_SOURCE_ID and t.materialize and t.region == here()
    )


def _built_since(build: dict, since: datetime) -> bool:
    return build["region"] == here() and (
        build["last_refresh_at"] is not None and build["last_refresh_at"] >= since
    )


async def views_built_here(template_org: str, since: datetime) -> int:
    """How many of the template's views this node's region has built since ``since`` (when every
    replica it keeps had landed): a build before then read replicas not yet there, so a seed of
    it would carry what they lacked."""
    [store] = [s for s in await org_region_stores(template_org) if s.region == here()]
    _replicas, builds = await _records(state_db(template_org, store))
    return sum(1 for b in builds if _built_since(b, since))


def views_kept_here_ids(config: Any) -> list[str]:
    """The materialized views this node's region keeps, by MV id: each built once its region's
    replicas have landed, whether a replica build fans out to it or not (a view whose inputs are
    all read in place has none; a periodic one waits for its next boundary)."""
    from provisa.core.models import DERIVED_SOURCE_ID
    from provisa.core.view_builds import view_build_id

    return [
        view_build_id(t.schema_name, t.table_name)
        for t in config.tables
        if t.source_id == DERIVED_SOURCE_ID and t.materialize and t.region == here()
    ]


async def views_waiting_here(template_org: str, since: datetime) -> str:
    """What the template's views not built since ``since`` in this node's region wait on: each
    one's build record here (its status and error), or that it has none."""
    [store] = [s for s in await org_region_stores(template_org) if s.region == here()]
    _replicas, builds = await _records(state_db(template_org, store))
    recorded = [
        f"{b['mv_id']}: {b['status']}" + (f" ({b['last_error']})" if b["last_error"] else "")
        for b in builds
        if b["region"] == here() and not _built_since(b, since)
    ]
    return "; ".join(recorded) or "views with no build recorded"


def seeding_node_addresses(regions: list[str]) -> dict[str, str]:
    """Where a bundle build's seeding node of each of ``regions`` listens
    (``PROVISA_DEMO_<REGION>_ADDRESS``, set by the build for its seeding run). A platform region
    names no address (REQ-1922, amended 2026-11-05), and each seeding node runs on a control
    plane of its own, so the build says where its nodes are."""
    import os

    unset = [
        f"PROVISA_DEMO_{r.upper()}_ADDRESS"
        for r in regions
        if not os.environ.get(f"PROVISA_DEMO_{r.upper()}_ADDRESS")
    ]
    if unset:
        raise RuntimeError(
            f"a seeding run of a regions demo is told where each region's node listens: "
            f"{', '.join(unset)} is not set"
        )
    return {r: os.environ[f"PROVISA_DEMO_{r.upper()}_ADDRESS"] for r in regions}


async def unanswered_regions(
    addresses: dict[str, str], *, probe: Callable[[str], Awaitable[bool]] | None = None
) -> list[tuple[str, str]]:
    """Every other region whose node does not answer at its ``addresses`` entry
    (:func:`seeding_node_addresses`): ``probe`` an address, by default its /health."""
    probe = probe or _answers
    return [
        (region, address)
        for region, address in sorted(addresses.items())
        if region != here() and not await probe(address)
    ]


async def _answers(address: str) -> bool:
    import httpx

    try:
        async with httpx.AsyncClient(timeout=5) as client:
            return (await client.get(f"{address}/health")).status_code == 200
    except httpx.HTTPError:
        return False
