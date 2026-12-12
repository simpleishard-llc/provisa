# Copyright (c) 2026 Kenneth Stott
# Canary: 3f6a1d92-8c47-4e0b-9d15-a2b7e4c80f63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Creating a schema of a PostgreSQL store, one creator at a time.

``CREATE SCHEMA IF NOT EXISTS`` does not protect against a concurrent creator: two sessions that
both find the schema absent both insert it into ``pg_namespace``, and the second fails on the
catalog's unique index (``pg_namespace_nspname_index``). An org's ``_mv_cache`` schema has many
creators on different connections -- the engine's store connection landing a view's staged rows,
the store writer reconciling a view's table at boot, the org's provisioning -- so every creation
of a store schema goes through here: an advisory lock keyed by the schema's name is held around
the create, and whoever comes second finds the schema the first created.

The key space is this module's own (:data:`SCHEMA_CREATE_LOCK_KEY`), not the schema-bootstrap key
of :func:`provisa.core.db.schema_lock_key`: a caller holding an org's bootstrap lock creates
schemas through here, and a shared key would make it wait on itself.

REQ-2006: the lock is waited for and held within the control plane's bounds
(:data:`provisa.core.database.CONTROL_PLANE_LOCK_WAIT_S`, ``CONTROL_PLANE_LOCK_HOLD_S``): a creator
that stops moving gives it up, and one that waits too long is refused, naming the holder.
"""

from __future__ import annotations

import zlib
from typing import Any

from provisa.core import database

#: The high word of every schema-creation lock key; the low word is the schema name's CRC-32.
SCHEMA_CREATE_LOCK_KEY = 7352


def schema_create_lock_key(schema: str) -> int:
    """The advisory-lock key that serializes creating ``schema``."""
    return (SCHEMA_CREATE_LOCK_KEY << 32) | zlib.crc32(schema.encode())


def _store_url(con: Any) -> str:
    """The SQLAlchemy URL of the server ``con`` (a psycopg2 connection) is on, as it was asked for:
    the same login, database and connection parameters."""
    import sqlalchemy as sa
    from psycopg2.extensions import parse_dsn

    asked = parse_dsn(con.dsn)
    asked.pop("password", None)  # psycopg2 masks it in ``dsn``; ``info`` has it
    info = con.info
    # A host that is a socket's directory has no place in a URL's authority: each goes in the query.
    return sa.URL.create(
        "postgresql",
        username=info.user,
        password=info.password or None,
        database=info.dbname,
        query={k: v for k, v in asked.items() if k not in ("user", "dbname")},
    ).render_as_string(hide_password=False)


def create_schema_on_cursor(cur: Any, schema: str) -> None:
    """Create ``schema`` on the server of ``cur``, a DB-API cursor of an AUTOCOMMIT PostgreSQL
    connection (psycopg2). A schema that is there needs no lock and nothing else. One that is not
    is created on a session of its own that holds the schema's session advisory lock and ends with
    it. The create commits as it runs, so the lock is released only after the schema is visible to
    every session."""
    if not cur.connection.autocommit:
        raise ValueError(
            f"create_schema_on_cursor({schema!r}) needs an autocommit connection: the create "
            "must commit before the lock that serializes it is released"
        )
    from sqlalchemy.schema import CreateSchema

    cur.execute("SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = %s", (schema,))
    if cur.fetchone() is not None:
        return
    with (
        database.control_plane_lock_connection(_store_url(cur.connection)) as session,
        database.pg_session_lock(
            session,
            schema_create_lock_key(schema),
            database.CONTROL_PLANE_LOCK_WAIT_S,
            database.CONTROL_PLANE_LOCK_HOLD_S,
            # The create runs on the lock's own session, so a stuck one is cancelled on the server:
            # a session whose client is gone keeps its lock while its statement still waits.
            works_on=database.Connection(session, database.Capabilities.for_dialect("postgresql")),
        ),
    ):
        session.execute(CreateSchema(schema, if_not_exists=True))


async def create_schema(conn: Any, schema: str) -> None:
    """Create ``schema`` through ``conn``, a :class:`provisa.core.database.Connection`, in a
    transaction holding the schema's transaction advisory lock (a savepoint inside a caller's
    transaction, whose commit then releases it). Only PostgreSQL takes the lock: its
    ``IF NOT EXISTS`` is the one that loses to a concurrent creator. A backend without schemas
    (SQLite) creates nothing."""
    from sqlalchemy.schema import CreateSchema

    if not conn.capabilities.schemas:
        return
    async with conn.transaction():
        if conn.capabilities.dialect == "postgresql":
            await conn.advisory_xact_lock(schema_create_lock_key(schema))
        await conn.execute_core(CreateSchema(schema, if_not_exists=True))


def create_schema_sync(sa_conn: Any, schema: str) -> None:
    """Create ``schema`` through ``sa_conn``, a SQLAlchemy ``Connection`` inside a transaction
    (``engine.begin()``), holding the schema's transaction advisory lock on PostgreSQL until that
    transaction commits."""
    from sqlalchemy.schema import CreateSchema

    if sa_conn.dialect.name == "postgresql":
        database.take_pg_transaction_lock(
            sa_conn,
            schema_create_lock_key(schema),
            database.CONTROL_PLANE_LOCK_WAIT_S,
            database.CONTROL_PLANE_LOCK_HOLD_S,
        )
    sa_conn.execute(CreateSchema(schema, if_not_exists=True))
