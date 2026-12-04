# Copyright (c) 2026 Kenneth Stott
# Canary: 4f7c1d90-8b2e-4a63-95d1-6e0837bca42f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An environment's replicas live in a schema the environment owns (REQ-1622, REQ-1912).

A replica is addressed by store DSN, schema, and a table named for its source, schema and table.
The source's identity is the same in every environment, so the table name cannot tell two
environments apart: the SCHEMA does. Every org environment has its own replicas schema,
``org_<org>[_env_<env>]_replicas`` (``replica_address.replica_schema``), so two environments of
one org never write the same replica, and two orgs never share a schema.

What is left here is the other half of that ownership: when an environment is retired, the
replicas schema it wrote in the store goes with it. The store is a different DSN from the tenant
pool the environment's own schemas are dropped from, so nothing else reaches it (REQ-1620: nothing
an expiring environment writes may outlive it).
"""

# Requirements: REQ-1622, REQ-1620, REQ-1487, REQ-1912

from __future__ import annotations

import logging
from collections.abc import Callable

import sqlglot.expressions as exp

from provisa.core.environments import PROD, org_schema
from provisa.federation.replica_address import SYNTHETIC_INFIX

log = logging.getLogger(__name__)


def _named(*parts: str | None) -> exp.Table:
    """The quoted schema (``parts`` its catalog and name) or table (catalog, schema, name); a
    ``None`` catalog is omitted."""
    *rest, name = parts
    named = [exp.to_identifier(p, quoted=p != "mat_store") for p in rest if p is not None]
    db = named[-1] if named else None
    catalog = named[0] if len(named) == 2 else None
    return exp.Table(this=exp.to_identifier(name, quoted=True), db=db, catalog=catalog)


def _drop_schema(schema: str, catalog: str | None = None) -> exp.Drop:
    """``DROP SCHEMA IF EXISTS [catalog.]"schema" CASCADE``."""
    return exp.Drop(tables=[_named(catalog, schema)], kind="SCHEMA", exists=True, cascade=True)


def _drop_table(schema: str, table: str, catalog: str | None = None) -> exp.Drop:
    """``DROP TABLE IF EXISTS [catalog.]"schema"."table"``."""
    return exp.Drop(tables=[_named(catalog, schema, table)], kind="TABLE", exists=True)


def _store_dialect(dsn: str) -> str:
    """The SQLGlot dialect of the store at ``dsn`` (``source_registry.engine_dialect``)."""
    from sqlalchemy.engine import make_url

    from provisa.core.source_registry import engine_dialect

    backend = make_url(dsn).get_backend_name()
    dialect = engine_dialect(backend)
    if dialect is None:
        raise ValueError(f"the materialization store {backend!r} has no SQLGlot dialect")
    return dialect


async def drop_env_store(dsn: str, org_id: str, env: str) -> str | None:
    """Remove the replicas ``env`` of ``org_id`` wrote in the store at ``dsn``, and the export
    views published over them. Returns the replicas schema dropped, or None.

    Called from the one retire door. ``prod`` is never retired, so its replicas schema is never
    dropped from here: the only schemas this deletes are ones that exist because a non-prod
    environment existed.
    """
    if env == PROD:
        return None
    from sqlalchemy import text

    from provisa.federation.replica_address import EXPORT_SUFFIX, REPLICAS_SUFFIX
    from provisa.federation.store_writer import store_connection

    from provisa.core import process_region

    # REQ-1922: this node's region's stores, named for it.
    region = process_region.region()
    schema = org_schema(org_id, env, REPLICAS_SUFFIX, region=region)
    # The export views first: each selects from a replica the next statement drops.
    export = org_schema(org_id, env, EXPORT_SUFFIX, region=region)
    # REQ-1939: and every synthetic dataset's schema the environment held.
    synthetic_prefix = org_schema(org_id, env) + SYNTHETIC_INFIX
    from provisa.federation.replica_address import TEMP_INFIX

    # REQ-615: and the schema of any session's temporary tables a stopped process left behind.
    temp_prefix = org_schema(org_id, env) + TEMP_INFIX
    dialect = _store_dialect(dsn)
    async with store_connection(dsn) as conn:
        await conn.execute_core(text(_drop_schema(export).sql(dialect)))
        await conn.execute_core(text(_drop_schema(schema).sql(dialect)))
        names = (
            await conn.execute_core(text("SELECT schema_name FROM information_schema.schemata"))
        ).fetchall()
        for (name,) in names:
            if name.startswith((synthetic_prefix, temp_prefix)):
                await conn.execute_core(text(_drop_schema(name).sql(dialect)))
    log.info("Environment %r dropped its replicas schema %s", env, schema)
    return schema


async def drop_synthetic_schema(dsn: str, schema: str) -> None:
    """Remove a synthetic dataset's schema from the store at ``dsn`` (REQ-1939)."""
    from sqlalchemy import text

    from provisa.federation.replica_address import is_replicas_schema
    from provisa.federation.store_writer import store_connection

    if SYNTHETIC_INFIX not in schema or not is_replicas_schema(schema):
        raise ValueError(f"{schema!r} is not a synthetic dataset's schema")
    async with store_connection(dsn) as conn:
        await conn.execute_core(text(_drop_schema(schema).sql(_store_dialect(dsn))))
    log.info("Dropped synthetic dataset schema %s", schema)


async def drop_synthetic_table(dsn: str, schema: str, table: str) -> None:
    """Remove one table from a synthetic dataset's schema in the store at ``dsn``: a real sample
    landed for generation only (REQ-1939, NOT TOO CLOSE TO A REAL ROW; maintainer ruling W1)."""
    from sqlalchemy import text

    from provisa.federation.replica_address import is_replicas_schema
    from provisa.federation.store_writer import store_connection

    if SYNTHETIC_INFIX not in schema or not is_replicas_schema(schema):
        raise ValueError(f"{schema!r} is not a synthetic dataset's schema")
    async with store_connection(dsn) as conn:
        await conn.execute_core(text(_drop_table(schema, table).sql(_store_dialect(dsn))))
    log.info("Dropped %s from synthetic dataset schema %s", table, schema)


def _embedded_duckdb_file(dsn: str) -> str | None:
    """The file of an embedded DuckDB store, which only its broker opens (REQ-989: one writer per
    file, under the store's lock); None for a server store, written on a connection of its own."""
    from sqlalchemy.engine import make_url

    url = make_url(dsn)
    return url.database if url.get_backend_name() == "duckdb" else None


async def _drop_in_store(dsn: str, statement: Callable[[str | None], exp.Expr]) -> None:
    """Run ``statement(catalog)`` -- the statement, its names in ``catalog`` when one is given --
    in the store at ``dsn``: an embedded DuckDB file through its broker, as every other writer of
    it -- opened beside the broker, the file was held while another session's statement attached
    it -- any other store on a connection of its own."""
    import asyncio

    from sqlalchemy import text

    path = _embedded_duckdb_file(dsn)
    if path is not None:
        from provisa.federation.materialize_broker import get_broker

        written = statement("mat_store").sql("duckdb")
        await asyncio.to_thread(get_broker(path).execute, written)
        return
    from provisa.federation.store_writer import store_connection

    async with store_connection(dsn) as conn:
        await conn.execute_core(text(statement(None).sql(_store_dialect(dsn))))


def _temp_schema_checked(schema: str) -> None:
    from provisa.federation.replica_address import TEMP_INFIX, is_replicas_schema

    if TEMP_INFIX not in schema or not is_replicas_schema(schema):
        raise ValueError(f"{schema!r} is not the schema of a session's temporary tables")


async def drop_temp_schema(dsn: str, schema: str) -> None:
    """Remove the schema of one session's temporary tables from the store at ``dsn`` (REQ-615)."""
    _temp_schema_checked(schema)
    await _drop_in_store(dsn, lambda catalog: _drop_schema(schema, catalog))


async def drop_temp_table(dsn: str, schema: str, table: str) -> None:
    """Remove one temporary table from its session's schema in the store at ``dsn`` (REQ-615)."""
    _temp_schema_checked(schema)
    await _drop_in_store(dsn, lambda catalog: _drop_table(schema, table, catalog))
