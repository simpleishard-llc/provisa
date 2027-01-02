# Copyright (c) 2026 Kenneth Stott
# Canary: bab62a3e-25cb-4c13-b423-a21a13bf2c52
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Admin routes for gRPC Remote Schema Connector (Phase AR).

Endpoints:
  POST /admin/grpc-remote/register         — compile stubs, add the source; no table is registered
                                             (REQ-322: each query method is a table on offer)
  POST /admin/grpc-remote/refresh/{id}     — re-compile, bring the registered tables up to date
  GET  /admin/grpc-remote/list             — list registered gRPC sources
  GET  /admin/grpc-remote/{id}/proto       — return stored proto text
  PUT  /admin/grpc-remote/{id}/proto       — store new proto text + re-register
"""

# Requirements: REQ-322, REQ-323, REQ-324, REQ-325, REQ-326, REQ-327, REQ-328, REQ-329, REQ-598, REQ-599

from __future__ import annotations

from provisa.security import sandbox_egress  # REQ-2006

import logging
import re

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from provisa.api.errors import ApiError
from provisa.core.schema_org import sources
from provisa.api.admin.capabilities import require_capability_request
from provisa.api.admin.schema_common import remote_source_counts
from provisa.grpc_remote.mapper import query_table_name

log = logging.getLogger(__name__)
router = APIRouter(prefix="/admin/grpc-remote", tags=["admin", "grpc-remote"])


class GrpcRemoteRegisterRequest(BaseModel):
    source_id: str
    proto_path: str  # local path or http/https URL to .proto file
    server_address: str  # host:port
    namespace: str = ""
    domain_id: str = ""
    import_paths: list[str] = []
    tls: bool = False
    auth_config: dict | None = None
    cache_ttl: int = 300
    method_overrides: dict[str, str] = {}  # {"MethodName": "query" | "mutation"}
    relationships: list[dict] = []


async def grpc_remote_entry(  # REQ-322, REQ-327, REQ-1914
    source_id: str,
    proto_path: str,
    server_address: str,
    *,
    namespace: str,
    domain_id: str,
    import_paths: list[str],
    tls: bool,
    auth_config: dict | None,
    cache_ttl: int,
    method_overrides: dict[str, str] | None = None,
    relationships: list[dict] | None = None,
) -> dict:
    """The registration of a gRPC source as a process holds it (``state.grpc_remote_sources``):
    its proto read and its stubs compiled, and the query and mutation methods it offers. Nothing
    is stored and no channel is opened: a channel belongs to the event loop it is opened on, and
    each request that calls the source opens its own on its own loop (executor.channel_for)."""
    from provisa.grpc_remote.loader import load_proto, compile_proto_stubs
    from provisa.grpc_remote.mapper import map_proto
    from provisa.grpc_remote.executor import load_stubs

    proto_dict = await load_proto(proto_path, import_paths=import_paths or None)

    # Re-read raw text for storage
    if proto_path.startswith("http://") or proto_path.startswith("https://"):
        r = sandbox_egress.checked_get(proto_path, timeout=30)
        r.raise_for_status()
        proto_text = r.text
    else:
        from pathlib import Path

        proto_text = Path(proto_path).read_text()

    # REQ-1742 gap: this used to name the compiled stub package after state.catalog_for(source_id)
    # — the engine's PHYSICAL catalog name, which only resolves once the source is fully
    # registered (state.source_catalogs is populated by a schema rebuild, itself triggered by the
    # sources-table upsert below). proto_name is only ever used as a unique Python package name
    # for the generated stubs (compile_proto_stubs defaults it to the literal "remote"), not a
    # real catalog identifier, so calling catalog_for() here was an unnecessary, premature
    # dependency that made every first-time registration fail before the source existed at all.
    # A sanitized source_id is just as unique and needs nothing to exist first.
    proto_pkg_name = re.sub(r"\W|^(?=\d)", "_", source_id)
    pb2_path, pb2_grpc_path = compile_proto_stubs(
        proto_text,
        proto_name=proto_pkg_name,
        import_paths=import_paths or None,
    )
    pb2 = load_stubs(pb2_path)

    queries, mutations = map_proto(proto_dict, namespace, source_id, domain_id, method_overrides)
    return {
        "proto_path": proto_path,
        "proto_text": proto_text,
        "server_address": server_address,
        "namespace": namespace,
        "domain_id": domain_id,
        "import_paths": import_paths,
        "tls": tls,
        "auth_config": auth_config,
        "cache_ttl": cache_ttl,
        "method_overrides": method_overrides or {},
        "relationships": relationships or [],
        "pb2_path": pb2_path,
        "pb2_grpc_path": pb2_grpc_path,
        "pb2": pb2,
        "queries": queries,
        "mutations": mutations,
    }


async def _load_and_register(  # REQ-322, REQ-323, REQ-324, REQ-325, REQ-326, REQ-327, REQ-329
    source_id: str,
    proto_path: str,
    server_address: str,
    namespace: str,
    domain_id: str,
    import_paths: list[str],
    tls: bool,
    auth_config: dict | None,
    cache_ttl: int,
    state,
    method_overrides: dict[str, str] | None = None,
    relationships: list[dict] | None = None,
) -> tuple[str, dict[str, int]]:
    """Load proto, compile stubs, store the source, register tables/functions.

    Returns the proto text and what the source registered and offers (:func:`remote_source_counts`).
    """
    entry = await grpc_remote_entry(
        source_id,
        proto_path,
        server_address,
        namespace=namespace,
        domain_id=domain_id,
        import_paths=import_paths,
        tls=tls,
        auth_config=auth_config,
        cache_ttl=cache_ttl,
        method_overrides=method_overrides,
        relationships=relationships,
    )
    proto_text, queries, mutations = entry["proto_text"], entry["queries"], entry["mutations"]

    if state.model_db is None:
        raise ApiError(503, "grpc_remote.database_not_connected", "Database not connected")

    # REQ-1742: self-register the `sources` row here, the same pattern
    # register_graphql_remote_source (graphql_remote_router.py) already uses — a generic
    # createSource call from the UI would need to send SourceType.grpc_remote, but the Sources
    # form's own internal type string for this connector is "grpc" (constants.ts), which is not a
    # valid SourceType; the backend registering itself sidesteps that mismatch entirely, matching
    # graphql_remote's own working design rather than requiring the frontend to reconcile two
    # different vocabularies.
    from provisa.core.repositories import source as source_repo

    async def _save() -> tuple[str, dict]:
        """Store the source, and have this worker follow it."""
        async with state.model_db.acquire() as conn:
            mapping = await _saved_mapping(conn, source_id, method_overrides)
            await source_repo.save_row(
                conn,
                {
                    "id": source_id,
                    "type": "grpc_remote",
                    "host": server_address,
                    "port": 0,
                    "database": "",
                    "username": "",
                    "dialect": "",
                    # REQ-1730: proto_path/namespace/tls/import_paths persisted here (path +
                    # federation_hints — the same pattern exasol's tls_fingerprint and graphql_remote's
                    # own path/url use) so _load_grpc_remote_sources_from_db (app_loaders.py) can
                    # recompile stubs and reopen the channel on a process that never itself handled this
                    # POST — a fresh worker, a restart, or another engine's backend in the REQ-1730
                    # swap harness. Without this, `state.grpc_remote_sources` — pure in-memory, built
                    # only by THIS handler — stays empty on any other process, and every query against
                    # the table silently finds no registration to read from (verified live: a query
                    # hung waiting on results that never landed, no error surfaced anywhere).
                    "path": proto_path,
                    "federation_hints": {
                        "namespace": namespace,
                        "tls": "true" if tls else "false",
                        "import_paths": ",".join(import_paths or []),
                        "cache_ttl": str(cache_ttl),
                    },
                    "description": "",
                    "mapping": mapping,
                },
                update_columns=["host", "description", "path", "federation_hints", "mapping"],
            )
            if domain_id:
                from provisa.core.repositories import domain as domain_repo

                # REQ-1919: written when created; "" is the column's own default.
                await domain_repo.ensure(conn, domain_id, "")
        from provisa.api.org_runtime import count_source_moves

        # REQ-1914: before its address follows.
        versions = await count_source_moves(state, state.model_db)

        # REQ-322 (amended 2026-10-02): adding or refreshing the source registers no table. The
        # tables already registered are brought up to date with the proto; every other query method
        # is on offer to the Register Table picker.
        async with state.model_db.acquire() as conn:
            n_tables = await _register_schema(
                source_id,
                queries,
                conn,
                namespace,
                domain_id,
                registered=await registered_query_tables(conn, source_id),
            )

        # Hold the registration BEFORE the rebuild/reconcile below (REQ-1730: moved ahead of
        # _rebuild_schemas, was after it). _load_grpc_remote_sources_from_db (app_loaders.py) --
        # wired into _rebuild_schemas so a process that never itself handled this POST can
        # reconstruct the same registration on reload -- keeps one held at the version its source
        # is at now, so the rebuild below does not make it again (REQ-1914).
        state.grpc_remote_sources.hold(source_id, entry, version=versions[source_id])

        # REQ-1742 gap: this used to call _rebuild_schemas() BEFORE _register_schema — but
        # graphql_remote_router.py's own working order (which this now mirrors exactly) rebuilds
        # AFTER its table registration, not before. Rebuilding first left state.tables/
        # registered_tables reflecting a snapshot from before _register_schema's INSERTs, so the
        # reconcile below (which reads state.tables) saw a source with a sources-table row but no
        # tables yet, and never created the landing view — a query against the table still failed
        # "no such table" even though _register_schema itself had already succeeded.
        from provisa.api.app import _rebuild_schemas

        try:
            await _rebuild_schemas()
        except Exception:
            log.warning("Schema rebuild failed after grpc-remote registration", exc_info=True)

        # REQ-1729/REQ-1742: same gap graphql_remote_router.py already fixed for itself — grpc_remote
        # has no live connector (not in the pgwire-replica _OPERAND_BUILDERS set), so its tables are
        # MATERIALIZED-only; this router upserts registered_tables/table_columns rows directly via
        # _register_schema above and never reconciled, so a query against a freshly grpc-remote-
        # registered table failed "no such table: grpc_remote.<table>" — the landing schema/view had
        # never been created in the engine catalog.
        try:
            await state.federation_engine.reconcile_landed_tables()
        except Exception:
            log.exception("landed-table reconcile after grpc-remote registration failed")

        if relationships:
            from provisa.api.admin.graphql_remote_router import (
                _upsert_relationships_to_semantic_layer,
            )

            await _upsert_relationships_to_semantic_layer(relationships, state.model_db, state)

        return proto_text, remote_source_counts(n_tables, len(queries), len(mutations))

    from provisa.api.org_runtime import saved_to_its_end

    return await saved_to_its_end(_save())


async def _saved_mapping(conn, source_id: str, method_overrides: dict[str, str] | None) -> dict:
    """REQ-2491: the source's mapping as this registration saves it: its stored one ({} for a new
    source) with its method overrides, which its built-in code's tables are mapped with, and
    without the record of the code an earlier save wrote (codesource.builtin.unwritten). The code
    is written again from the source as saved now by the schema build that follows
    (codesource.attach._prepared_dev_source), so a .proto refreshed at its path is the one served."""
    from sqlalchemy import select

    from provisa.codesource.builtin import unwritten
    from provisa.grpc_remote.code_source import METHOD_OVERRIDES

    row = (
        await conn.execute_core(select(sources.c.mapping).where(sources.c.id == source_id))
    ).fetchone()
    mapping: dict = {}  # a source this registration adds holds no mapping yet
    if row is not None and row.mapping:
        mapping = unwritten(dict(row.mapping))
    if method_overrides:
        mapping[METHOD_OVERRIDES] = dict(method_overrides)
    else:
        mapping.pop(METHOD_OVERRIDES, None)  # a registration that overrides no method
    return mapping


def query_columns(query) -> tuple[list, list]:
    """A query method's columns as they are stored: its response fields, and one native-filter
    column per request field (REQ-1426: each carries the type the proto resolves it to)."""
    from provisa.core.models import Column, ObjectField

    def _object_fields(defs):
        return [
            ObjectField(name=d.name, type=d.type, fields=_object_fields(d.object_fields))
            for d in defs
        ]

    output_cols = [
        Column(
            name=c.name,
            visible_to=[],
            data_type=c.type,
            object_fields=_object_fields(c.object_fields),
        )
        for c in query.columns
    ]
    nf_cols = [
        Column(
            name=f"_nf_{c.name}",
            visible_to=[],
            data_type=c.type,
            native_filter_type="grpc_input",
            # proto3 has no required fields: every field of a request message may be left
            # unset, so no input is required by what the proto states.
            native_filter_required=False,
        )
        for c in query.input_fields
    ]
    return output_cols, nf_cols


async def record_query_registration(
    conn, source_id: str, query, namespace: str, domain_id: str
) -> None:
    """Note that a query method's table is registered (the remote-registration record the
    model store's integrity rules follow)."""
    col_defs = ", ".join(f"{c.name} {c.type}" for c in query.columns) or "result jsonb"
    await conn.execute(
        """
        INSERT INTO provisa_sources (source_id, source_type, table_name, column_defs,
                                     namespace, domain_id, extra)
        VALUES ($1, 'grpc_remote', $2, $3, $4, $5, $6)
        ON CONFLICT (source_id, table_name) DO UPDATE
          SET column_defs = EXCLUDED.column_defs,
              namespace   = EXCLUDED.namespace,
              domain_id   = EXCLUDED.domain_id,
              extra       = EXCLUDED.extra
        """,
        source_id,
        query_table_name(namespace, query),
        col_defs,
        namespace,
        domain_id,
        f"grpc_query:{query.full_method_path}",
    )
    await remember_key_fetches(conn, source_id, query_table_name(namespace, query), query.by_keys)


async def remember_key_fetches(
    conn, source_id: str, table_name: str, by_keys: dict[str, dict]
) -> None:  # REQ-2100, REQ-1865
    """Keep how ``table_name``'s rows are fetched by a list of keys (grpc_remote.by_keys) with
    its spec on the source's row, where the row-replication check reads it
    (core.config_loader._table_fetches_by_keys) on a process that has not read the proto."""
    from sqlalchemy import select

    from provisa.grpc_remote.by_keys import BY_KEYS, TABLE_SPECS_KEY

    row = (
        await conn.execute_core(select(sources.c.mapping).where(sources.c.id == source_id))
    ).fetchone()
    if row is None:
        raise LookupError(f"grpc_remote source {source_id!r} has no row to keep its tables on")
    mapping = dict(row.mapping or {})
    specs = dict(mapping.get(TABLE_SPECS_KEY) or {})
    specs[table_name] = {**(specs.get(table_name) or {}), BY_KEYS: by_keys}
    mapping[TABLE_SPECS_KEY] = specs
    from provisa.core.repositories import source as source_repo

    await source_repo.update_values(conn, source_id, {"mapping": mapping})


def held_key_fetches(state, source_id: str, table_name: str) -> dict[str, dict]:  # REQ-2100
    """The columns registered ``table_name`` fetches its rows by, a list at a time, as this
    process's registration of the source holds them (read off its proto)."""
    reg = state.grpc_remote_sources[source_id]
    namespace = reg.get("namespace", "")
    for q in reg.get("queries") or []:
        if query_table_name(namespace, q) == table_name:
            return q.by_keys
    raise KeyError(f"source {source_id!r} offers no table {table_name!r}")


async def registered_query_tables(
    conn, source_id: str
) -> dict[str, tuple[str, set[str], set[str], dict[str, list[str]]]]:
    """The source's registered tables: each one's domain, the columns it is registered with, the
    parameters a steward made required (REQ-1986), and who each column is granted to."""
    from sqlalchemy import select

    from provisa.core.schema_org import registered_tables, table_columns

    rows = (
        await conn.execute_core(
            select(
                registered_tables.c.table_name,
                registered_tables.c.domain_id,
                table_columns.c.column_name,
                table_columns.c.required_by_steward,
                table_columns.c.visible_to,
            )
            .select_from(
                registered_tables.join(
                    table_columns, table_columns.c.table_id == registered_tables.c.id
                )
            )
            .where(
                registered_tables.c.source_id == source_id,
                registered_tables.c.schema_name == "grpc_remote",
                # REQ-2248: a refresh puts back nothing taken out of the model.
                registered_tables.c.retired.is_(False),
                table_columns.c.retired.is_(False),
            )
        )
    ).fetchall()
    registered: dict[str, tuple[str, set[str], set[str], dict[str, list[str]]]] = {}
    for row in rows:
        entry = registered.setdefault(row.table_name, (row.domain_id or "", set(), set(), {}))
        entry[1].add(row.column_name)
        if row.required_by_steward:
            entry[2].add(row.column_name)
        entry[3][row.column_name] = list(row.visible_to or [])
    return registered


async def _register_schema(  # REQ-322, REQ-325, REQ-599
    source_id: str,
    queries,
    conn,
    namespace: str,
    domain_id: str,
    registered: dict[str, tuple[str, set[str], set[str], dict[str, list[str]]]] | None = None,
) -> int:
    """Bring the source's registered tables up to date with its proto; return how many.

    ``registered`` is the source's registered tables (:func:`registered_query_tables`): only
    those are written, each in the domain it was registered into and with the columns it was
    registered with -- a query method that is not registered is on offer and stays unregistered
    (REQ-322). None writes a table for every query method, which is what a caller that states
    the whole set (a test of the stored shape) asks for.

    REQ-1387 (amended 2026-11-14, A SOURCE LOSS IS A FINDING): a registered table whose method the
    proto no longer has, and a registered column its message no longer has, are kept with their
    links and recorded as missing at their source, until the proto has them again.
    """
    from provisa.compiler.naming import apply_sql_name
    from provisa.core.models import Table
    from provisa.core.repositories import source_loss
    from provisa.core.repositories import table as table_repo

    written = 0
    # Every registered table is missing until its method is found below.
    losses = {
        (source_id, "grpc_remote", name): frozenset({source_loss.WHOLE_TABLE})
        for name in registered or {}
    }
    for q in queries:
        table_name = query_table_name(namespace, q)
        table_domain, kept, steward, grants = domain_id, None, set(), {}
        if registered is not None:
            if table_name not in registered:
                continue
            table_domain, kept, steward, grants = registered[table_name]
        await record_query_registration(conn, source_id, q, namespace, table_domain)
        output_cols, nf_cols = query_columns(q)
        lost: frozenset[str] = frozenset()
        if kept is not None:
            lost = frozenset(
                name for name in kept - {c.name for c in output_cols} if not name.startswith("_nf_")
            )
            losses[(source_id, "grpc_remote", table_name)] = lost
            output_cols = [c for c in output_cols if c.name in kept]
        # REQ-1986: the proto is not the authority on which parameters a steward made required.
        nf_cols = [c.model_copy(update={"required_by_steward": c.name in steward}) for c in nf_cols]
        # REQ-2154: nor on who a column is granted to -- the columns are replaced wholesale, and a
        # grant left empty is no role. A column the proto adds keeps the empty grant it comes with.
        output_cols = [
            c.model_copy(update={"visible_to": grants[c.name]}) if c.name in grants else c
            for c in output_cols
        ]
        nf_cols = [
            c.model_copy(update={"visible_to": grants[c.name]}) if c.name in grants else c
            for c in nf_cols
        ]
        # REQ-325/REQ-194: SQL addresses a table by its alias, else its table_name. The proto's
        # service and method names stay in table_name (the registered name); the alias is the
        # name the SQL naming convention gives it, as register_table derives one. An alias the
        # model holds is kept (keep_unstated).
        sql_name = apply_sql_name(table_name)
        tbl = Table(
            source_id=source_id,
            domain_id=table_domain or "",
            schema_name="grpc_remote",
            table_name=table_name,
            alias=None if sql_name == table_name else sql_name,
            columns=output_cols + nf_cols,
        )
        kept_tbl = await table_repo.keep_unstated(conn, tbl)
        await table_repo.upsert(conn, await table_repo.with_stored_columns(conn, kept_tbl, lost))
        written += 1

    await source_loss.settle(conn, losses)
    return written


@router.post("/register")
async def register_grpc_remote_source(
    request: Request,
    body: GrpcRemoteRegisterRequest,
):  # REQ-322, REQ-323, REQ-324, REQ-325, REQ-326, REQ-598
    """Compile proto stubs and add the source. Its query methods are tables on offer; none is
    registered here (REQ-322)."""
    require_capability_request(request, "source_registration")
    # REQ-1742: this handler used `request.app.state` (Starlette's per-request state, a bare
    # object with none of provisa's attributes) instead of provisa's own app-state singleton —
    # every real call raised AttributeError ('State' object has no attribute 'catalog_for')
    # before it could compile a single proto. Every OTHER admin router (graphql_remote_router.py,
    # the sibling this one's own docstring points to) imports the singleton directly; this file
    # was the one place that never worked at all.
    from provisa.api.app import state

    try:
        _, counts = await _load_and_register(
            body.source_id,
            body.proto_path,
            body.server_address,
            body.namespace,
            body.domain_id,
            body.import_paths,
            body.tls,
            body.auth_config,
            body.cache_ttl,
            state,
            body.method_overrides or None,
            body.relationships or None,
        )
    except HTTPException:
        raise
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise ApiError(
            422, "grpc_remote.registration_failed", f"Registration failed: {exc}", error=str(exc)
        ) from exc

    log.info("Added gRPC remote source %s (%s)", body.source_id, counts)
    return {"source_id": body.source_id, **counts}


@router.post("/refresh/{source_id}")
async def refresh_grpc_remote_source(request: Request, source_id: str):  # REQ-329
    """Re-compile proto stubs from stored path and re-run registration."""
    require_capability_request(request, "source_registration")
    from provisa.api.app import state  # REQ-1742: see register_grpc_remote_source

    sources = state.grpc_remote_sources
    if source_id not in sources:
        raise ApiError(
            404,
            "grpc_remote.source_not_registered",
            f"gRPC source {source_id!r} not registered",
            source_id=source_id,
        )

    from provisa.api.org_runtime import sources_of

    # REQ-1914: what is stored again is the registration of the source as the model in force has
    # it: refused while it moves, never one of the place it was.
    reg = state.grpc_remote_sources.of(sources_of(state)).get(source_id)
    try:
        _, counts = await _load_and_register(
            source_id,
            reg["proto_path"],
            reg["server_address"],
            reg.get("namespace", ""),
            reg.get("domain_id", ""),
            reg.get("import_paths", []),
            reg.get("tls", False),
            reg.get("auth_config"),
            reg.get("cache_ttl", 300),
            state,
            reg.get("method_overrides") or None,
            reg.get("relationships") or None,
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise ApiError(
            422, "grpc_remote.refresh_failed", f"Refresh failed: {exc}", error=str(exc)
        ) from exc

    log.info("Refreshed gRPC remote source %s (%s)", source_id, counts)
    return {"source_id": source_id, **counts}


@router.get("/list")
async def list_grpc_remote_sources(request: Request):  # REQ-598
    """Return all registered gRPC remote sources (without channel/pb2 objects)."""
    require_capability_request(request, "source_registration")
    from provisa.api.app import state  # REQ-1742: see register_grpc_remote_source

    sources = getattr(state, "grpc_remote_sources", {})
    result = []
    for sid, reg in sources.items():
        result.append(
            {
                "source_id": sid,
                "server_address": reg.get("server_address"),
                "proto_path": reg.get("proto_path"),
                "namespace": reg.get("namespace", ""),
                "domain_id": reg.get("domain_id", ""),
                "tls": reg.get("tls", False),
                "import_paths": reg.get("import_paths", []),
                "cache_ttl": reg.get("cache_ttl", 300),
                "auth_config": reg.get("auth_config"),
                "available_tables": len(reg.get("queries", [])),
                "available_mutations": len(reg.get("mutations", [])),
            }
        )
    return result


@router.get("/{source_id}/proto")
async def get_grpc_proto(request: Request, source_id: str):  # REQ-525
    """Return stored proto text for a registered gRPC source."""
    require_capability_request(request, "source_registration")
    from provisa.api.app import state  # REQ-1742: see register_grpc_remote_source

    sources = getattr(state, "grpc_remote_sources", {})
    if source_id not in sources:
        raise ApiError(
            404,
            "grpc_remote.source_not_registered",
            f"gRPC source {source_id!r} not registered",
            source_id=source_id,
        )
    return {"source_id": source_id, "proto_text": sources[source_id].get("proto_text", "")}


@router.put("/{source_id}/proto")
async def put_grpc_proto(source_id: str, request: Request):  # REQ-329
    """Store new proto text and re-run registration."""
    require_capability_request(request, "source_registration")
    from provisa.api.app import state  # REQ-1742: see register_grpc_remote_source

    sources = getattr(state, "grpc_remote_sources", {})
    if source_id not in sources:
        raise ApiError(
            404,
            "grpc_remote.source_not_registered",
            f"gRPC source {source_id!r} not registered",
            source_id=source_id,
        )

    try:
        body = await request.json()
        proto_text = body["proto_text"]
    except Exception as exc:
        raise ApiError(
            422, "grpc_remote.invalid_request", f"Invalid request: {exc}", error=str(exc)
        ) from exc

    reg = sources[source_id]
    from provisa.grpc_remote.loader import compile_proto_stubs, parse_proto_text
    from provisa.grpc_remote.mapper import map_proto
    from provisa.grpc_remote.executor import load_stubs

    try:
        pb2_path, pb2_grpc_path = compile_proto_stubs(
            proto_text,
            proto_name=state.catalog_for(source_id),
            import_paths=reg.get("import_paths") or None,
        )
        pb2 = load_stubs(pb2_path)
        proto_dict = parse_proto_text(proto_text)
        queries, mutations = map_proto(
            proto_dict,
            reg.get("namespace", ""),
            source_id,
            reg.get("domain_id", ""),
            reg.get("method_overrides") or None,
        )
    except Exception as exc:
        raise ApiError(
            422,
            "grpc_remote.proto_compilation_failed",
            f"Proto compilation failed: {exc}",
            error=str(exc),
        ) from exc

    if state.model_db is None:
        raise ApiError(503, "grpc_remote.database_not_connected", "Database not connected")

    async with state.model_db.acquire() as conn:
        n_tables = await _register_schema(
            source_id,
            queries,
            conn,
            reg.get("namespace", ""),
            reg.get("domain_id", ""),
            # REQ-322: only the tables already registered are brought up to date.
            registered=await registered_query_tables(conn, source_id),
        )

    sources[source_id].update(
        {
            "proto_text": proto_text,
            "pb2_path": pb2_path,
            "pb2_grpc_path": pb2_grpc_path,
            "pb2": pb2,
            "queries": queries,
            "mutations": mutations,
        }
    )

    counts = remote_source_counts(n_tables, len(queries), len(mutations))
    log.info("Updated proto for gRPC source %s (%s)", source_id, counts)
    return {"source_id": source_id, **counts}
