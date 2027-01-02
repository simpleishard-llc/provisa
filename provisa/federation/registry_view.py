# Copyright (c) 2026 Kenneth Stott
# Canary: a2f607a5-46d3-4bee-a094-3aaaf9ed6483
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The registered sources and tables a landing path drives off (REQ-1674).

The config file is not the registry. After the seed the model store alone owns the model
(REQ-1919): a source or table is what its control-plane row says — whether a configuration seeded
it, the Sources page created it or Register Table registered it — and one the file declares that
the store does not hold does not exist. These two readers give every landing path the same view:
the control plane's rows.
"""

from __future__ import annotations

from types import SimpleNamespace
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from provisa.core.models import BUILT_IN_SOURCE_IDS, Source
from provisa.core.org_settings import graphql_remote_max_rows
from provisa.core.table_log import TableLog

if TYPE_CHECKING:
    from provisa.executor.pool import SourceVersions


def _source_from_row(row: dict) -> Source:
    """A Source model from a control-plane row: the row's columns that are model fields, set.

    REQ-1695: including its password, which the row carries as the ``password_ref`` reference.
    """
    from provisa.core.repositories.source import source_from_row

    return source_from_row(row)


def registry_generation(state: Any) -> tuple[Any, ...]:  # REQ-2403
    """What the process's copy of the registry is kept under: the org and environment bound, the
    published schema's generation, and the registry's own (``core/registry_generation.py``), which
    every write of a registered source, table or column moves."""
    from provisa.core import registry_generation as registry
    from provisa.core.request_context import active_env, current_org

    return (
        current_org.get(None),
        active_env(),
        getattr(state, "schema_boot_id", ""),
        getattr(state, "schema_version", 0),
        registry.current(),
    )


async def read_registry(state: Any) -> None:  # REQ-2403
    """Read the registry into the bound runtime's copy at the generation in force: a schema build
    does once it has published, so the first request after a change finds it read, and what the
    model answers for every request answered (``federation.model_answers``)."""
    from provisa.federation.model_answers import prepare

    await registered_sources(state)
    await registered_tables(state)
    await prepare(state)


async def registered_sources(state: Any, conn: Any | None = None) -> list[Source]:  # REQ-1674
    """Every registered source, as its control-plane row holds it — its settings and its password
    reference (REQ-1695, REQ-1919). Built-in sources (provisa-admin, provisa-otel, the
    derived-view source) are never landed and stay out.

    REQ-1921: a withdrawn source is not one: nothing lands, routes to or attaches it.

    REQ-1892: kept per generation (:func:`registry_generation`) on the pool-acquire path
    (``conn`` unset): a governed call reads it 2-3 times (`ensure_rows_resident`,
    `ensure_resident`, the replica build). A caller supplying its own ``conn`` (already inside an
    explicit transaction) reads the store.

    REQ-1914: a row may be newer than the model the work asking is governed by, and the work dials
    what it says. What is read here is refused to every older model on this worker before it is
    returned or kept, so the work's own refusal, asked again before it answers or runs
    (``org_runtime.refuse_moved``), finds it. Not of a read in the caller's transaction, which may
    hold changes that are then rolled back."""
    from provisa.api.org_runtime import raise_stored_versions
    from provisa.core.repositories import source as source_repo
    from provisa.federation.registered_sources_cache import get_cache_for

    db = getattr(state, "model_db", None)
    if db is None:
        return []
    if conn is not None:
        rows = await source_repo.list_in_production(conn)
        merged = await placed_sources(rows, conn)
        await _attach_file_glob_tables(merged, conn)
        return merged

    generation = registry_generation(state)
    rs_cache = get_cache_for(state)
    cached = rs_cache.get(generation)
    if cached is not None:
        return cached
    async with db.acquire() as _conn:
        rows = await source_repo.list_in_production(_conn)
        out = await placed_sources(rows, _conn)
        await _attach_file_glob_tables(out, _conn)
        await raise_stored_versions(state, _conn)
    rs_cache.put(generation, out)
    return out


async def registered_source(  # REQ-1914
    state: Any, source_id: str, versions: SourceVersions | None
) -> Source | None:
    """The registered source ``source_id``, for one statement or call which dials what its row
    says, compiled under the model ``versions`` are of: the plan's, or those of the model the work
    is governed by (``org_runtime.sources_of``). Refused when the row may be of a connection newer
    than that model. None for a source that is not registered; ``versions`` of None for work under
    no model of a state that keeps no versions."""
    found = next((s for s in await registered_sources(state) if s.id == source_id), None)
    if found is not None and versions is not None:
        versions.refuse_source(source_id)  # after the row is taken: its version is known by then
    return found


async def _attach_file_glob_tables(sources: list[Source], conn: Any) -> None:
    """REQ-788 (option c): attach each files source's file_glob tables to its Source object, so
    build_model_json can emit them as glob-url tables of the Calcite file adapter without the
    pgwire path needing the registry. A no-op unless a files-type source is present (the tables
    fetch is skipped otherwise)."""
    files = [s for s in sources if getattr(s.type, "value", None) in ("files", "csv", "parquet")]
    if not files:
        return
    from provisa.api.admin.db_queries import fetch_tables

    rows = await fetch_tables(conn, catalog=False)  # a SQL catalog's views hold no file glob
    by_source: dict[str, list] = {}
    for row in rows:
        glob = row.get("file_glob")
        if glob:
            by_source.setdefault(row["source_id"], []).append(
                {
                    "name": row["table_name"],
                    "file_glob": glob,
                    "source_file_column": row.get("source_file_column"),
                }
            )
    for src in files:
        src.file_glob_tables = by_source.get(src.id, [])


async def placed_sources(
    rows: list[dict], conn: Any, *, schema: str | None = None
) -> list[Source]:  # REQ-1895
    """The control-plane rows ``rows`` as Sources that say where each is: every part of a
    replica's place (``replica_converge._place``), the ``api_sources`` row's included. What a
    replica is recorded built from and what that record is compared with are both computed from
    these; a Source made from its row alone has another place. ``schema`` is the org schema
    ``conn`` reads ``api_sources`` in, where the connection is not scoped to one."""
    sources = _source_rows(rows)
    await _attach_api_places(sources, conn, schema=schema)
    return sources


async def _attach_api_places(
    sources: list[Source], conn: Any, *, schema: str | None = None
) -> None:
    """REQ-1895: attach to each source with an ``api_sources`` row the digest of what its API
    calls reach and as whom -- the row's type, base URL and stored credential -- as its
    ``api_place``. The credential is digested, never kept. ``schema`` as in
    :func:`placed_sources`."""
    import hashlib
    import json

    from sqlalchemy import select

    from provisa.core import schema_org

    if not sources:
        return
    if schema is None:
        api_sources = schema_org.api_sources
    else:
        from provisa.core.env_data import _table

        api_sources = _table("api_sources", schema)
    rows = (
        await conn.execute_core(
            select(
                api_sources.c.id, api_sources.c.type, api_sources.c.base_url, api_sources.c.auth
            ).where(api_sources.c.id.in_([s.id for s in sources]))
        )
    ).fetchall()
    places = {
        r.id: hashlib.sha256(
            json.dumps(
                [
                    r.type,
                    r.base_url,
                    None if r.auth is None else hashlib.sha256(bytes(r.auth)).hexdigest(),
                ]
            ).encode()
        ).hexdigest()
        for r in rows
    }
    for src in sources:
        src.api_place = places.get(src.id)  # None: a source with no API row


def operator_floor(state: Any, table_ids: Iterable[int]) -> dict[str, str]:  # REQ-030, REQ-826
    """{source_id: operator setting} for the sources a statement may not read live, judged by the
    tables the READ reads (``table_ids``: the registered tables the pipeline resolved for it,
    each table a row rule reads included, REQ-1366) — the floor ``decide_route`` enforces
    (REQ-030, amended 2026-09-30).

    A source is in the map when one of the tables the read reads of it is put on its replica by
    the operator's settings (``replica_routing.table_floor``: load_protected, ``replicate: 0``, a
    promoted table, or a source floored as a whole). A statement that reads no such table keeps
    its direct route even when its source has other replicated tables. Read from the floored
    tables published with the replica routes at schema build, the same registry read the
    replicas are reconciled from, so routing and replication never disagree about a table."""
    from provisa.federation.replica_address import ReplicaRoutes

    # Published by the schema build on every runtime; a stand-in (a bare mock state) is refused
    # by name rather than unpacked into a confusing error deep in routing.
    routes = state.replica_routes
    if not isinstance(routes, ReplicaRoutes):
        raise TypeError(f"replica_routes is a {type(routes).__name__}, not ReplicaRoutes")
    from provisa.synthetic.datasets import refuse_mixed_data, refuse_unavailable

    table_ids = list(table_ids)
    refuse_unavailable(routes, table_ids)  # REQ-1942: a synthetic environment calls no source API
    refuse_mixed_data(routes, table_ids)  # REQ-1487: never a synthetic table beside a real one
    floored = routes.floored
    floor: dict[str, str] = {}
    for table_id in table_ids:
        entry = floored.get(table_id)
        if entry is not None:
            source_id, setting = entry
            floor.setdefault(source_id, setting)
    return floor


def _source_rows(rows: list[dict]) -> list[Source]:
    """The control-plane rows as Sources, built-in sources left out. Factored out so both the
    cached (pool-acquire) and uncached (caller-supplied ``conn``) paths build identically."""
    return [_source_from_row(row) for row in rows if row["id"] not in BUILT_IN_SOURCE_IDS]


async def registered_tables(
    state: Any, conn: Any | None = None, *, catalog: bool = False
) -> list[Any]:  # REQ-1674
    """Every registered table, in the shape the landing paths read: the control plane's semantic
    sql name, resolved column types and landing settings (live block, change signal, watermark,
    cadence, probe) — the row's, never the file's (REQ-1919). A SQL catalog's views hold nothing
    to land and are left out, unless ``catalog`` asks for them (uncached).

    REQ-1882: kept per generation (:func:`registry_generation`) on the pool-acquire path (``conn``
    unset): every governed query's residency/pk-bounds step reads it. A caller supplying its own
    ``conn`` (already inside an explicit transaction) reads the store."""
    from provisa.api.admin.db_queries import fetch_tables
    from provisa.federation.registered_tables_cache import get_cache_for

    db = getattr(state, "model_db", None)
    if db is None:
        return []
    if conn is not None:
        registered = await fetch_tables(conn, catalog=False)
        return _build_registered_tables(registered)
    if catalog:
        async with db.acquire() as _conn:
            return _build_registered_tables(await fetch_tables(_conn))

    generation = registry_generation(state)
    rt_cache = get_cache_for(state)
    cached = rt_cache.get(generation)
    if cached is not None:
        return cached
    async with db.acquire() as _conn:
        registered = await fetch_tables(_conn, catalog=False)
    out = _build_registered_tables(registered)
    rt_cache.put(generation, out)
    return out


async def tables_a_read_judges(state: Any) -> list[Any]:
    """The tables a read through ``state`` may wait on a replica of: those in service. A steward's
    preview of a withdrawn table (admin/table_read.py) waits on none: a withdrawn table keeps no
    replica (REQ-1921)."""
    return await registered_tables(state)


def _delta_of(raw: Any) -> Any:
    """Reconstruct a table's DeltaConfig from its stored dict (REQ-874); None when unset. A string
    is JSON (a backend that stores JSONB as text); a dict is used directly."""
    if not raw:
        return None
    import json

    from provisa.core.models import DeltaConfig

    # A JSON column stores Python None as the JSON string "null" (SQLAlchemy JSON type), and the
    # raw-SQL fetch returns JSON as text — so normalize to a dict or treat as "no delta".
    data = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(data, dict):
        return None
    return DeltaConfig(**data)


def _build_registered_tables(registered: list[dict]) -> list[Any]:
    """The SimpleNamespace-shaping loop `registered_tables` runs over `fetch_tables`' rows,
    factored out so both the cached (pool-acquire) and uncached (caller-supplied ``conn``) paths
    build identically-shaped rows."""
    from provisa.core.models import LiveDeliveryConfig
    from provisa.core.paging import stored_paging

    out: list[Any] = []
    for rt in registered:
        out.append(
            SimpleNamespace(
                id=rt["id"],
                source_id=rt["source_id"],
                schema_name=rt["schema_name"],
                table_name=rt["table_name"],
                columns=[
                    SimpleNamespace(
                        name=c["column_name"],
                        data_type=c["data_type"],
                        is_primary_key=c["is_primary_key"],
                        native_filter_type=c["native_filter_type"],
                        path=c["path"],
                        embedding=c["embedding"],  # REQ-424: lands as an indexed vector
                        # REQ-1965: what a natively nested column is at its source, for the
                        # cast that lands it as JSON.
                        array_depth=c["array_depth"],
                        element_type=c["element_type"],
                        native_type=c["native_type"],
                        native_platform=c["native_platform"],
                        # REQ-2171: the form a subtyped column lands in.
                        subtype=c["subtype"],
                        # REQ-308: how a remote GraphQL column is read, when not by its name.
                        gql_selection=c["gql_selection"],
                        # REQ-1387: found missing at its remote source, so not selected of it.
                        missing_at_source=c["missing_at_source"],
                    )
                    for c in rt["columns"]
                ],
                # REQ-1980: a MongoDB pipeline table's native query, which its loader runs.
                query_template=rt["query_template"],
                # REQ-2062: what of the table its replica holds (None = every row).
                landing_filter=rt["landing_filter"],
                # REQ-2451: the log it holds (logs.settings.log_held_by).
                log=None if rt["log"] is None else TableLog.model_validate(rt["log"]),
                # REQ-2224: what a read does with nothing landed.
                read_wait=rt["read_wait"],
                # REQ-860: its own freshness guarantee, None = its source's.
                freshness_gate=rt["freshness_gate"],
                live=None if not rt["live"] else LiveDeliveryConfig.model_validate(rt["live"]),
                # REQ-929: the table's own change signal is on its row — saved there by the config
                # load and by the admin alike — so a table registered at runtime (no config entry)
                # is judged by its own signal, not its source's. NULL = it sets none.
                change_signal=rt["change_signal"],
                watermark_column=rt["watermark_column"],
                # REQ-1730: the Cache TTL the table's row holds — saved by the seed and by the
                # admin's TableEditForm alike (REQ-1919).
                cache_ttl=rt["cache_ttl"],
                # REQ-1907: the operator's per-role TTLs live on the registry row (config upsert
                # and the admin mutation both write it there).
                role_ttl=dict(rt["role_ttl"]),
                # REQ-318: how the table is read page by page (provisa.core.paging).
                pagination=stored_paging(rt["pagination"]),
                # REQ-826/REQ-1141 per-table settings (None = inherit the source's): a table they
                # put on its replica is read there even on an attach-capable engine.
                replicate=rt["replicate"],
                load_protected=rt["load_protected"],
                # REQ-1141: when a load-protected table's replica may be refreshed.
                off_peak_window=rt["off_peak_window"],
                off_peak_tz=rt["off_peak_tz"],
                region=rt["region"],  # REQ-1921
                probe_type=rt["probe_type"],  # REQ-982
                freshness_command=rt["freshness_command"],  # REQ-858
                # REQ-1443: a checker table's rows are the results of running its contract, so
                # the registered contract rides with the table.
                dq_contract=rt["dq_contract"],
                # REQ-1865: fetch_tables already SELECTs this column; it was simply never carried
                # onto the returned object here, so every getattr(t, "row_materialize", False)
                # check downstream (ensure_resident, the replica build,
                # row_materialized_tables_by_name) silently saw False for every table regardless of
                # its real registration -- the row-level cache could never actually engage through
                # the registry view. Confirmed live: a row_materialize=True neo4j table's residency
                # was still being decided entirely by the whole-source path.
                row_materialize=bool(rt.get("row_materialize", False)),
                file_glob=rt.get("file_glob"),  # REQ-788
                source_file_column=rt.get("source_file_column"),  # REQ-788
                delta=_delta_of(rt.get("delta")),  # REQ-874
                # REQ-1865: row_materialized_tables_by_name keys on this (apply_sql_name(t.alias or
                # t.table_name)) to match the SEMANTIC AST a query compiles to -- also never
                # surfaced here before. Dead code until row_materialize (above) actually started
                # returning True; would have raised AttributeError the moment it did.
                alias=rt.get("alias"),
            )
        )
    return out


async def connection_rows(state: Any, source_id: str, table_name: str) -> int:  # REQ-318
    """The most rows one read of ``source_id``'s connection table ``table_name`` takes: the
    table's own ``pagination.max_rows`` where it set one, else ``graphql_remote.max_rows``, the
    operator's default and ceiling (provisa.core.paging). A table the registry does not hold has
    no setting of its own, so the operator's bound applies."""
    from provisa.core.paging import connection_max_rows

    ceiling = graphql_remote_max_rows(state.config.graphql_remote.max_rows)
    for table in await registered_tables(state):
        if table.source_id == source_id and table.table_name == table_name:
            return connection_max_rows(table.pagination, ceiling)
    return ceiling
