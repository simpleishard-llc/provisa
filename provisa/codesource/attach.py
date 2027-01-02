# Copyright (c) 2026 Kenneth Stott
# Canary: 47954cc5-bf3c-4a7c-abe2-604009d3e5d6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Which code tables the federation engine attaches live (REQ-2100, REQ-2267).

A read across sources is the engine's. A code table of a BUILT source (its image on a remote
host, REQ-2098) is read by the engine attaching the host over pgwire as a Postgres catalog, its
parameters reaching the host as ``_nf_`` equalities; a table of a DEV-mode source (its code in the
server's worker) the same way, through the source's pgwire sidecar (REQ-2267 part 3,
provisa/codesource/pgwire_sidecar.py) -- unless it is landed: the source is floored or
replicated, the table is kept for good, or the table declares a landing TTL above 0 for its rows;
the response cache, a request's own opt-in, plays no part. A table on an engine that cannot attach
a code source is landed (it has no attach connector for code sources: a warehouse, or a Postgres
engine sharing no directory with Provisa for the identity it presents,
provisa/codesource/engine_identity.py); so is a built source's table on an engine that attaches
dev-mode sidecars alone, presenting no TLS identity (ClickHouse, ``CodeHost.attaches_built``).
A built-in code source (OpenAPI, remote GraphQL, OData) is always in dev mode: it is attached
through its sidecar and landed by the same rules (``languages.ATTACHED_CODE_TYPES``), but for its
landing TTL: an OpenAPI or remote GraphQL table's TTL holds its attached reads' answers in the
fetch cache (REQ-2267, amended 2026-12-07; codesource/fetch_cache.py) and lands nothing. Only the
registered tables its code serves as tables are attached (REQ-2267, amended 2026-12-04, A QUERY IS
NOT ATTACHED: its type's ``serves_as_table``, :func:`builtin_serves_as_table`); a parameterised
read it generates -- a query, or a table of its own that requires a parameter -- is read through
its endpoint path, as before live attach, its calls bound by the statement (REQ-1986); so is a
table the model registers a column of that its code's row does not hold (a remote GraphQL column
read through a ``gql_selection`` of the model's).
"""

# Requirements: REQ-2100, REQ-2267, REQ-1914
from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from provisa.codesource.languages import ATTACHED_CODE_TYPES

log = logging.getLogger(__name__)


def mapping_of(state: Any, source_id: str) -> dict:
    """A registered source's mapping, from the registry the engine's attach walk reads."""
    runtime = (getattr(state, "runtime_sources", None) or {}).get(source_id)
    if runtime is not None:
        return runtime.get("mapping") or {}
    config = getattr(state, "config", None)
    for source in getattr(config, "sources", None) or []:
        if source.id == source_id:
            return getattr(source, "mapping", None) or {}
    raise KeyError(f"source {source_id!r} is not registered")


def _connector(state: Any, source_type: str) -> Any:
    """The bound engine's attach connector for code sources of ``source_type``, or None."""
    engine = getattr(getattr(state, "federation_engine", None), "engine", None)
    # An opt-in reach (codehost_connectors): a code source asks for it by its mode.
    reaches = getattr(engine, "scan_connectors", {}) if engine is not None else {}
    from provisa.federation.codehost_connectors import CodeHost

    # REQ-2486: a type the engine reads with a native in-place connector of its own has no
    # code host; another opt-in reach of the type (a scan) is no attach of its code.
    found = reaches.get(source_type)
    return found if isinstance(found, CodeHost) else None


def reads_natively(state: Any, source_type: str) -> bool:
    """REQ-2486 (amended 2026-12-26): whether the bound engine reads ``source_type`` in place with
    a connector of its own, which wins over its built-in code source: the source is saved, applied
    and built with no code written (REQ-2491: Druid and Pinot on Trino). Only a type some engine
    has such a connector for (builtin.NATIVE_READ_TYPES) is asked of the engine."""
    from provisa.codesource.builtin import NATIVE_READ_TYPES

    if source_type not in NATIVE_READ_TYPES:
        return False
    return state.federation_engine.engine.reads_natively(source_type)


def engine_attaches(state: Any, source_type: str) -> bool:
    """Whether the bound engine attaches a code source of ``source_type``: it has an attach
    connector for the type (its probe found what the attach needs)."""
    from provisa.federation.connector_base import Mechanism

    connector = _connector(state, source_type)
    return connector is not None and connector.mechanism in (
        Mechanism.ATTACH_R,
        Mechanism.ATTACH_RW,
    )


def attached(state: Any, table: dict) -> bool:
    """Whether the engine reads ``table`` (a ``state.tables`` row) by attaching its host."""
    from provisa.codesource.remote_sources import BUILT, mode_of
    from provisa.codesource.table import export_of

    source_type = (getattr(state, "source_types", None) or {}).get(table["source_id"], "")
    if source_type not in ATTACHED_CODE_TYPES or not engine_attaches(state, source_type):
        return False
    # REQ-2061: a table that fixes arguments lands, as an ordinary table: its fixed arguments go
    # on its function's call (table.call_arguments), and an engine's attach gives the host only
    # the parameters the statement's own ``_nf_`` conditions give. The store holds None for a
    # table that fixes none (repositories.table: ``dict(table.arguments) or None``).
    if table["arguments"]:
        return False
    mapping = mapping_of(state, table["source_id"])
    if mode_of(mapping) != BUILT:
        # REQ-2267: its sidecar serves the code as it is now: every table its code serves as a
        # table (a built-in's query is read through its endpoint path, ``serves_as_table``).
        if not code_serves_as_table(state, source_type, table["source_id"], export_of(table)):
            return False
        return answered_live(state, table)
    if not _connector(state, source_type).attaches_built:
        # An engine that cannot present the host's TLS identity (ClickHouse) lands a built source.
        return False
    from provisa.codesource.manifest import STREAM, TABLE, manifest_from_json
    from provisa.codesource.remote_sources import remote_of
    from provisa.codesource.table import table_export

    # A function its kept manifest does not have is served by no pgwire catalog: it is landed.
    manifest = manifest_from_json(remote_of(mapping)["manifest"])
    if table_export(manifest, table, (TABLE, STREAM)) is None:
        return False
    return answered_live(state, table)


def code_serves_as_table(state: Any, source_type: str, source_id: str, table_name: str) -> bool:
    """Whether a dev-mode code source's code serves its registered table ``table_name`` as a
    table, which the engine attaches through its sidecar: its type's ``serves_as_table`` hook
    (REQ-2267, amended 2026-12-04). A type that declares none serves every registered table of it
    as a table (a code source in a language, REQ-2100)."""
    from provisa.core.source_type_descriptor import descriptor

    hook = descriptor(source_type).serves_as_table
    return hook is None or hook(state, source_id, table_name)


def builtin_serves_as_table(state: Any, source_id: str, table_name: str) -> bool:
    """A built-in source's ``serves_as_table`` hook (REQ-2267, amended 2026-12-04, A QUERY IS NOT
    ATTACHED): whether ``table_name`` is a table export of the code its sidecar serves -- what the
    sidecar's catalog holds (``codesource.names.name_tables``: table and stream exports). A
    parameterised read the code generates as a query is no table of the sidecar's: it is read
    through its endpoint path. The code is the source's as the schema build last prepared and
    named it to the bound engine's attach connector (:func:`_prepare_dev`); a source not named
    yet has nothing attached, the attach walk attaching none of it until it is
    (``CodeHost.dev_ready``)."""
    from provisa.codesource.manifest import STREAM, TABLE

    connector = _connector(state, state.source_types[source_id])
    if not connector.dev_ready(source_id):
        return False
    manifest = connector.dev_source(source_id).prepared.manifest
    export = next(
        (e for e in manifest.exports if e.name == table_name and e.kind in (TABLE, STREAM)), None
    )
    if export is None:
        return False
    # A table export that requires a parameter -- a by-id read whose row type no plain list
    # answers, generated as a table of its own -- is a parameterised read too: its statement's
    # calls are bound by REQ-1986 (one per value of an IN, per key a join keeps, its refusals
    # and its cap), which an attach, handing the sidecar only the engine's pushed equalities,
    # cannot give. It is read through its endpoint path at any TTL.
    if any(p.required for p in export.parameters):
        return False
    return _row_holds_registered_columns(state, source_id, manifest, export)


def _row_holds_registered_columns(state: Any, source_id: str, manifest: Any, export: Any) -> bool:
    """Whether ``export``'s row -- the sidecar's catalog of the table, compared by its sql form
    (``codesource.names.name_tables``) -- holds every value column the model registers for the
    tables reading it. A built-in's code is written from its endpoint's schema alone, so a
    column the model registers read through a ``gql_selection`` of its own
    (``employee_id: employee { id }`` on a type holding only the ``employee`` object) is no field
    of it, and an attached read of that column fails in the engine's binder. Such a table is
    read through its endpoint path, which selects every registered column as registered
    (``graphql_remote.executor.with_registered_columns``). A parameter column is an input of the
    call, never a field of the row (REQ-1986)."""
    from provisa.codesource.table import reads_table
    from provisa.compiler.naming import apply_sql_name
    from provisa.core.parameters import is_parameter

    held = {apply_sql_name(f.name) for f in _row_fields(manifest, export)}
    return all(
        apply_sql_name(c["column_name"]) in held
        for t in state.tables
        if t["source_id"] == source_id and reads_table(export, t)
        for c in t["columns"]
        if not is_parameter(c)
    )


def _row_fields(manifest: Any, export: Any) -> Any:
    """The fields of ``export``'s row type."""
    from provisa.codesource.manifest import Named

    row = export.returns
    return manifest.types[row.name].fields if isinstance(row, Named) else row.fields


def builtin_served_names(state: Any, table: dict) -> dict[str, str]:  # REQ-301, REQ-2267
    """The name an attached built-in source's sidecar serves each column of ``table`` under -- as
    its code declares it (``photoUrls``, provisa/codehost/pgcatalog.py) -- by its SQL name
    (``photo_urls``); a parameter's column among them."""
    from provisa.codesource.table import table_export
    from provisa.codesource.manifest import STREAM, TABLE
    from provisa.compiler.naming import apply_sql_name
    from provisa.core.parameters import NF_PREFIX

    connector = _connector(state, state.source_types[table["source_id"]])
    manifest = connector.dev_source(table["source_id"]).prepared.manifest
    export = table_export(manifest, table, (TABLE, STREAM))
    assert export is not None  # an attached table is one its code serves (attached)
    declared = [f.name for f in _row_fields(manifest, export)]
    declared += [f"{NF_PREFIX}{p.name}" for p in export.parameters]
    return {apply_sql_name(name): name for name in declared}


def answered_live(state: Any, table: dict) -> bool:
    """Whether a code table's reads are answered from its function, not its landed rows: the
    operator puts it on no replica and it declares no landing TTL above 0 -- or it is an OpenAPI
    or remote GraphQL table, whose TTL holds its answers in the fetch cache (REQ-2267)."""
    routes = state.replica_routes
    key = (table["source_id"], table["schema_name"], table["table_name"])
    # The operator's settings put the table on its replica (load_protected, replicate, a source
    # floored as a whole), or it never expires and has landed (REQ-2031).
    if table.get("id") in routes.floored or key in routes.kept_for_good:
        return False
    from provisa.codesource.fetch_cache import FETCH_CACHED_TYPES
    from provisa.core.source_registry import is_live_only

    if is_live_only(state.source_types[table["source_id"]]):
        # REQ-2000, REQ-2491: a live-only table is never landed, whatever its TTL: its reads are
        # always its source's.
        return True
    if state.source_types[table["source_id"]] in FETCH_CACHED_TYPES:
        # REQ-2267 (amended 2026-12-07, ATTACHED READS HONOUR THE TTL): an attached built-in
        # read's TTL holds its pushed request's answer in the fetch cache; it lands nothing.
        return True
    # The declared landing TTL decides, one rule for every code source (REQ-2267, REQ-1907): the
    # table's own, else its source's (``role_ttl.declared_cache_ttl``). The response cache is a
    # request's opt-in (REQ-544), never a reason to land a table.
    declared = table.get("cache_ttl")
    if declared is None:
        declared = state.source_cache[table["source_id"]]["cache_ttl"]
    return declared is None or int(declared) <= 0


def parameters(state: Any, table_ids: Any) -> set[str]:
    """The parameter columns (``_nf_{name}``) of the attached tables a statement reads: their
    conditions stay in the statement the engine runs, which hands them to the host."""
    from provisa.core.parameters import NF_PREFIX, is_parameter

    ids = set(table_ids)
    return {
        c["column_name"]
        for t in getattr(state, "tables", None) or []
        if t.get("id") in ids and attached(state, t)
        for c in t["columns"]
        if is_parameter(c) and c["column_name"].startswith(NF_PREFIX)
    }


def _schemas(tables: list, source_ids: Any) -> dict[str, str]:
    """The schemas each of ``source_ids``' tables are registered under, as a comma list, by
    source: what its host or sidecar serves each function in (``provisa.schemas``)."""
    return {
        sid: ",".join(found)
        for sid in source_ids
        if (found := sorted({t["schema_name"] for t in tables if t["source_id"] == sid}))
    }


def graphql_remote_limits(state: Any) -> Any:  # a GraphQLRemoteConfig
    """The deployment's ``graphql_remote`` settings, which a built-in source's code is written
    with. On a first start with no config file yet (REQ-164: app._load_and_build returns before
    loading one, and the server runs unsecured for its setup) nothing sets any, so they are the
    declared defaults, the ones a config file that leaves the section out gives."""
    config = getattr(state, "config", None)
    if config is None:
        from provisa.core.models import GraphQLRemoteConfig

        return GraphQLRemoteConfig()
    return config.graphql_remote


async def seed_config_declared_builtin(
    source_id: str,
    source_type: str,
    mapping: dict,
    path: str | None,
    ctx: Any,
    graphql_remote_config: Any,
    *,
    base_url: str | None,
    reached: Any = None,
) -> None:
    """REQ-2267: a config-declared built-in source (openapi, graphql_remote, odata, trino) that
    was not saved through the admin path lacks ``code: {kind: builtin}``; write its code and record
    it in ``mapping`` (in place) — the same path an admin save uses, so there is one path for
    both admin saves and startup seeds.  ``ctx`` is a :class:`~provisa.codesource.source.Context`;
    ``graphql_remote_config`` is the deployment's graphql_remote limits; ``base_url`` the
    source's own address (its row's), None where it was given none; ``reached`` where a Trino
    source is reached (builtin.Reached, REQ-2486), None for another type."""
    from provisa.codesource import builtin

    await builtin.write(
        source_id,
        source_type,
        mapping,
        path,
        ctx,
        graphql_remote_config,
        base_url=base_url,
        reached=reached,
    )


async def prepare(state: Any) -> None:
    """Write the organisation's remote-host identity, and each built source's host certificate,
    where the bound engine reads them, and tell its attach connectors where they are and which
    schemas each built source's tables are registered under; and name each dev-mode source to
    them with its prepared code and schemas (REQ-2267) (schema build, once ``state.tables`` is
    published). Built-in code no environment records any more is removed after."""
    from provisa.core.request_context import require_current_org
    from provisa.federation.codehost_connectors import named_code

    org_id = require_current_org()
    before = named_code(org_id)
    await _prepare_dev(state)
    await _prepare_built(state)
    await _remove_unrecorded_code(state, org_id, before)


async def _remove_unrecorded_code(state: Any, org_id: str, before: set[tuple[str, str]]) -> None:
    """REQ-2267: the built-in code directories no environment of the org records go
    (codesource/builtin_folders.py). ``before``: what this process's environments ran until this
    build."""
    from provisa.codesource.builtin_folders import remove_unrecorded, used_until_now
    from provisa.federation.codehost_connectors import named_code

    in_use = named_code(org_id)
    for source_id, content in before - in_use:
        used_until_now(org_id, source_id, content)
    await remove_unrecorded(org_id, lambda: (state.admin_db, state.model_db), in_use)


def _attaching(state: Any, rows: dict, *, built: bool) -> list:
    """The bound engine's attach connectors for the code source types of ``rows``: of built
    sources, only those that attach a built host (``CodeHost.attaches_built``)."""
    from provisa.federation.codehost_connectors import CodeHost

    return [
        c
        for t in sorted({row["type"] for row in rows.values()})
        if isinstance(c := _connector(state, t), CodeHost) and (c.attaches_built or not built)
    ]


async def _prepare_dev(state: Any) -> None:
    """REQ-2267: name each dev-mode source to the bound engine's attach connectors: its code as
    prepared now, whose sidecar the attach starts, and the schemas its tables are registered
    under. A sidecar serving other code than the source's now is stopped first, and the engine's
    catalog of it dropped (pgwire_sidecar.retire_changed); the engine drops its catalog of a
    forgotten source's too (:func:`_drop_on_engine`).
    A config-declared built-in source (openapi, graphql_remote, odata) that was not saved through
    the admin path lacks ``code: {kind: builtin}``; it is written here before it is prepared,
    the same path the admin save uses (:func:`seed_config_declared_builtin`)."""
    from provisa.codesource import pgwire_sidecar
    from provisa.codesource.remote_sources import BUILT, mode_of
    from provisa.codesource.source import context_for
    from provisa.core.org_files import OrgFolderUnavailable
    from provisa.core.request_context import require_current_org
    from provisa.federation.codehost_connectors import DevSource

    from provisa.codesource.languages import LIVE_BY_CHOICE_TYPES, served_by_code

    rows = getattr(state, "runtime_sources", None) or {}
    dev = {
        sid: row
        for sid, row in rows.items()
        if row.get("type") in ATTACHED_CODE_TYPES
        and mode_of(row.get("mapping") or {}) != BUILT
        # REQ-2491 (4): a Neo4j or SPARQL source that does not ask to be read live has no code.
        and (
            row["type"] not in LIVE_BY_CHOICE_TYPES
            or served_by_code(row["type"], row["federation_hints"])
        )
    }
    attaching = _attaching(state, dev, built=False)
    await _restore_unattached(state, dev, attaching)
    if not attaching:
        return
    pgwire_sidecar.on_stop(f"engine-{id(state)}", lambda org, sid: _drop_on_engine(state, sid))
    org_id = require_current_org()
    ctx = await context_for(state)
    tables = getattr(state, "tables", None) or []
    graphql_remote_config = graphql_remote_limits(state)
    for connector in attaching:
        source_type = getattr(connector, "source_type")
        mine = {sid: row for sid, row in dev.items() if row["type"] == source_type}
        schemas = _schemas(tables, mine)
        named: dict[str, DevSource] = {}
        for sid in schemas:  # a source with no registered table has nothing to attach
            try:
                prepared = await _prepared_dev_source(
                    state, org_id, sid, mine[sid], ctx, graphql_remote_config
                )
                pgwire_sidecar.retire_changed(prepared)
            except OrgFolderUnavailable:
                raise  # the organisation's, not one source's: the build is before its folder
            except Exception:  # noqa: BLE001 -- REQ-2267: whatever its cause, it is this source's
                # REQ-2267: one source that cannot be prepared (its endpoint unreachable, its
                # stored tables and its code disagreeing, its code changed or uninstallable) must
                # not stop the server or the build of every other source. It is logged unavailable
                # by name and not named to the engine; the next schema build prepares it again. An
                # admin's registration still refuses by name (registration_manifest, check_table).
                log.exception(
                    "source %r could not be prepared; it is unavailable until the next schema "
                    "build",
                    sid,
                )
                continue
            named[sid] = DevSource(prepared, schemas[sid])
        connector.remember_dev(org_id, named)
        if connector.files_for == "trino":
            # Trino's catalog of each dev-mode source is created now that it is named; the
            # attach starts its sidecar. One that fails is unavailable, as above: not named.
            failed = _register_on_engine(state, list(named))
            if failed:
                connector.remember_dev(
                    org_id, {sid: dev for sid, dev in named.items() if sid not in failed}
                )


async def _restore_builtin(source_id: str, row: dict, ctx: Any, graphql_remote_config: Any) -> None:
    """Bring this server's folder to the recorded code of the built-in source ``source_id`` (its
    ``row`` of ``state.runtime_sources``): servers sharing one control plane each keep their own
    folder, and another of them may have recorded it (builtin.restore; REQ-2267, REQ-1914)."""
    from provisa.codesource import builtin

    await builtin.restore(
        source_id,
        row["type"],
        row["mapping"],
        row["path"],
        ctx,
        graphql_remote_config,
        base_url=row["base_url"],
        reached=builtin.reached_of(row["type"], row),
    )


async def _restore_unattached(state: Any, dev: dict, attaching: list) -> None:
    """Bring this server's folder to the recorded code of each built-in source of ``dev`` that
    nothing attaches: one with no registered table yet, or on an engine that attaches no code
    source. Such a source is still discovered, registered from and called by this server."""
    from provisa.codesource.builtin import TABLE_WRITTEN_TYPES, is_builtin
    from provisa.codesource.source import context_for
    from provisa.core.org_files import OrgFolderUnavailable

    attached_types = {getattr(c, "source_type") for c in attaching}
    with_tables = {t["source_id"] for t in getattr(state, "tables", None) or []}
    # REQ-2491: a Cosmos DB, Qdrant, Neo4j or SPARQL source's code serves only an engine's attach,
    # written from its tables at the build that attaches it: one nothing attaches is read by
    # Provisa's own reader.
    unattached = {
        sid: row
        for sid, row in dev.items()
        if is_builtin(row["type"], row.get("mapping"))
        and row["type"] not in TABLE_WRITTEN_TYPES
        and not (row["type"] in attached_types and sid in with_tables)
        and not reads_natively(state, row["type"])  # REQ-2486: no code serves it here
    }
    if not unattached:
        return
    ctx = await context_for(state)
    for sid, row in unattached.items():
        try:
            await _restore_builtin(sid, row, ctx, graphql_remote_limits(state))
        except OrgFolderUnavailable:
            raise  # the organisation's, not one source's: the build is before its folder
        except Exception:  # noqa: BLE001 -- REQ-2267: whatever its cause, it is this source's
            log.exception("source %r: its built-in code could not be brought to its record", sid)


def _records_registered(state: Any, source_id: str, source_type: str, mapping: dict) -> bool:
    """REQ-2489: whether the Redis source ``source_id`` has a table registered from a key prefix
    that its code does not serve yet; when it has, the tables to serve are recorded in
    ``mapping`` (in place), its code to be written again from it."""
    if source_type != "redis":
        return False
    from provisa.redis.code_source import SERVED_TABLES, served_tables

    registered = [t for t in state.tables if t["source_id"] == source_id]
    wanted = served_tables(mapping, registered)
    if wanted is None:
        return False
    mapping[SERVED_TABLES] = wanted
    return True


@asynccontextmanager
async def _address_vault(row: dict) -> AsyncIterator[None]:
    """The org's vault bound while a source's code is written from its ``row``, where the address
    it is reached at, or its user, names a secret of it: the code is given both resolved."""
    from provisa.core.secrets_store import bound_to_request_org

    if any("${secret:" in (row.get(key) or "") for key in ("host", "base_url", "username")):
        async with bound_to_request_org():
            yield
    else:
        yield


async def _prepared_dev_source(
    state: Any, org_id: str, source_id: str, row: dict, ctx: Any, graphql_remote_config: Any
) -> Any:  # a provisa.codesource.source.Prepared
    """The dev-mode source ``source_id`` (its ``row`` of ``state.runtime_sources``) prepared, its
    code written first where it is a built-in whose code is not (:func:`_prepare_dev`), and
    generated again where this server's is not the recorded one (:func:`_restore_builtin`)."""
    from provisa.codesource.builtin import (
        TABLE_WRITTEN_TYPES,
        is_builtin,
        write_from_tables,
        written,
    )
    from provisa.codesource.languages import BUILTIN_TYPES
    from provisa.codesource.source import prepare as prepare_code

    source_type, mapping = row["type"], row["mapping"]
    if source_type in TABLE_WRITTEN_TYPES:
        # REQ-2491: its code is written from its row and its registered tables at each build
        # where an engine attaches it, so a table registered or changed since is served. Its
        # record is held in the registry's row (``mapping``, which the attach reads), never
        # written to the model: every server writes the same code from the same rows, and a
        # write would be the source's change (REQ-1914), refusing the attach it serves.
        async with _address_vault(row):
            write_from_tables(source_id, source_type, mapping, row, state.tables, ctx)
        return await prepare_code(source_id, source_type, mapping, ctx)
    registered_anew = _records_registered(state, source_id, source_type, mapping)  # REQ-2489
    if source_type in BUILTIN_TYPES and (
        not (mapping.get("code") or {}).get("kind")
        or (is_builtin(source_type, mapping) and not written(org_id, source_id))
        or registered_anew
    ):
        # REQ-2267: config-declared built-in source not yet saved through the admin path,
        # or a built-in whose recorded code is not in its org's folder (REQ-2006: a demo
        # template or sandbox booting on a fresh folder, before any rebuild); write its
        # code the same way an admin save does, then persist to the model store. A source
        # that has code, but not the recorded code, is never recorded again: the recorded
        # code is generated (below) or prepare refuses it.
        from provisa.codesource.builtin import reached_of

        if registered_anew:
            from provisa.codesource.source import forget

            forget(source_id)  # REQ-2489: what was prepared for the code before its new tables
        await seed_config_declared_builtin(
            source_id,
            source_type,
            mapping,
            row.get("path"),
            ctx,
            graphql_remote_config,
            base_url=row["base_url"],
            reached=reached_of(source_type, row),
        )
        await _record_mapping(state, source_id, mapping)
    elif is_builtin(source_type, mapping):
        await _restore_builtin(source_id, row, ctx, graphql_remote_config)
    return await prepare_code(source_id, source_type, mapping, ctx)


async def _record_mapping(state: Any, source_id: str, mapping: dict) -> None:
    """The source's ``mapping`` as its built-in code was written for it, in the model store."""
    model_db = getattr(state, "model_db", None)
    if model_db is not None:
        from sqlalchemy import update as _sa_update

        from provisa.core.schema_org import sources as _sources_t

        async with model_db.acquire() as _conn:
            await _conn.execute_core(
                _sa_update(_sources_t).where(_sources_t.c.id == source_id).values(mapping=mapping)
            )


def _drop_on_engine(state: Any, source_id: str) -> None:
    """REQ-2267: the engine's catalog of a source whose sidecar stopped for good goes, so its
    next attach reads the catalog of the code as it is then. Trino names each dev-mode source's
    catalog in ``state.source_catalogs``; a source not found there was never registered (deleted),
    so there is nothing to drop. Engines without a named catalog directory (ClickHouse, DuckDB)
    never set ``state.source_catalogs``, so every stopped source id is forwarded to drop.

    The environment the sidecar served is bound (``pgwire_sidecar._stopped``). This process may have
    let go of its runtime before it was retired: :func:`_drop_for_unheld` drops the catalog then."""
    from provisa.core.runtime_gone import RuntimeNotBuilt

    try:
        catalogs = getattr(state, "source_catalogs", None)
    except RuntimeNotBuilt:
        _drop_for_unheld(state, source_id)
        return
    if catalogs is not None and source_id not in catalogs:
        # Trino: the source was deleted and its catalog dropped with it; nothing left to drop.
        return
    catalog_name = catalogs.get(source_id) if catalogs is not None else None
    state.federation_engine.drop_source(source_id, catalog_name=catalog_name)


def _drop_for_unheld(state: Any, source_id: str) -> None:
    """:func:`_drop_on_engine` for a bound environment whose runtime this process does not hold. An
    engine of the runtime's own was closed with it (``org_runtime._retire``), so what is left is on
    the shared engine, which the deployment org's runtime holds: the drop is bound to that one.
    Kept, the attach would be taken for the one of an environment made again by this name with the
    same connection, and read with no sidecar started behind it (REQ-1542, REQ-2267)."""
    from provisa.compiler.naming import org_prefixed_catalog, source_to_catalog
    from provisa.core.environments import PROD
    from provisa.core.request_context import active_env, require_current_org, serving

    # Its own name, as ``app_loaders`` gives it: never prod's, which a clone may have read under.
    catalog = org_prefixed_catalog(
        require_current_org(),
        source_to_catalog(source_id),
        default_org=state.org_id,
        env=active_env(),
    )
    with serving(state.org_id, PROD):
        state.federation_engine.drop_source(source_id, catalog_name=catalog)


async def _prepare_built(state: Any) -> None:
    import dataclasses

    from provisa.codesource import engine_identity
    from provisa.codesource.remote_sources import BUILT, identity, mode_of
    from provisa.core.request_context import require_current_org

    rows = getattr(state, "runtime_sources", None) or {}
    built = {
        sid: row
        for sid, row in rows.items()
        if row.get("type") in ATTACHED_CODE_TYPES and mode_of(row.get("mapping") or {}) == BUILT
    }
    # An engine that never attaches a built host (ClickHouse) lands its built sources; one that
    # cannot be given the identity now (a Postgres engine sharing no directory) refuses each by
    # name at its attach (CodeHost.refuse_built), and still attaches dev-mode sources (REQ-2267).
    attaching = [c for c in _attaching(state, built, built=True) if c.identity_given()]
    if not attaching:
        return
    org_id = require_current_org()
    me = await identity(org_id)
    tables = getattr(state, "tables", None) or []
    for connector in attaching:
        source_type = getattr(connector, "source_type")
        mine = {sid: row for sid, row in built.items() if row["type"] == source_type}
        # Each host's certificate, pinned when it was paired (remote_sources.connect): a source
        # connected before it was recorded has none, and is attached once connected again.
        roots = {
            sid: certificate
            for sid, row in mine.items()
            if (certificate := ((row.get("mapping") or {}).get("remote") or {}).get("certificate"))
        }
        schemas = _schemas(tables, mine)
        if connector.files_for == "trino":
            written = await engine_identity.for_trino(state, org_id, me, roots)
        elif connector.files_for == "postgres":
            written = engine_identity.for_postgres(org_id, me, roots)
        else:
            written = engine_identity.for_this_process(org_id, me, roots)
        connector.remember(org_id, dataclasses.replace(written, schemas=schemas))
        if connector.files_for == "trino":
            # Trino's catalog of each built source is created now that its identity is written.
            _register_on_engine(state, list(mine))


def _register_on_engine(state: Any, source_ids: list[str]) -> list[str]:
    """Provision each of ``source_ids`` on the bound engine again (its catalog). Returns the ids
    whose catalog failed, each logged by name: one source's attach (its sidecar that does not
    start, its host that does not answer) stops no other's, as at the boot's own registration
    (REQ-2267; config_loader.register_sources).

    Each is a ``sources`` row of ``state.runtime_sources``, the registry the attach walk reads
    (the callers name only its ids). A seeded source (graphql-demo, SEEDED_SOURCE_IDS) is never
    one of ``state.config.sources`` (store_config._sources), so the config is not read here."""
    from provisa.core.repositories.source import source_from_row

    rows = state.runtime_sources
    # REQ-1914: the stamp the rows were read after.
    made_at = state._active_runtime().runtime_sources_at
    failed: list[str] = []
    for sid in source_ids:
        try:
            state.federation_engine.register_source(
                source_from_row(rows[sid]),
                "",
                catalog_name=state.source_catalogs[sid],
                made_at=made_at,
            )
        except Exception:  # noqa: BLE001 -- reported by name and returned, never swallowed
            log.exception(
                "source %r could not be attached to the engine; it is unavailable until the next "
                "schema build",
                sid,
            )
            failed.append(sid)
    return failed
