# Copyright (c) 2026 Kenneth Stott
# Canary: 0c7e5a31-9d42-4b86-a1f3-6e2d8b5c7a90
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The config stamp: one stored counter per kind of configuration, per control plane (REQ-1914).

``config_stamp(kind, stamp)`` holds one row per kind. The DATABASE advances a row, by trigger, in
the same transaction as any write to a table of that kind — so no write path can forget it, and
the value is one the control plane assigned, never a clock reading. Every process remembers the
stamp it loaded and reloads when the stored one differs (``provisa/core/config_watch.py``).

The stamp is used strictly for reloading. It is never what an update is checked against: each
object has a version of its own for that (``provisa/core/object_version.py``, REQ-2307), which the
same trigger function keeps.

Every statement writing a ``model`` table takes the plane's ``model`` row before it locks anything
else (:func:`hold_function_ddl`), and a transaction that locks a row of one before writing takes it
itself (:func:`hold_model`): of two writers the second waits holding nothing the first still needs.
Taken after the written row, the stamp had two writers each hold what the other waited for.

A plane made new is given its model before any process reads it or any editor its objects, so the
transaction copying the model in advances each stamp once, by the rows it wrote
(:func:`filling_new_plane`), and its objects are at version 0.

Kinds, and where their row lives:

* ``model`` — the tenant plane (one per org and environment): the governed model and its rules.
  What is keyed by the model a process loaded follows it: the response cache, the hot tables, the
  audit record of the model commit.
* ``build`` — the tenant plane: the part of the model the schema build reads. Every write that
  advances ``model`` advances it too, except an update that changes only columns of
  :data:`NOT_READ_BY_THE_BUILD`, or first records those of :data:`FIRST_RECORDED`. A process whose
  ``build`` stamp is current takes the new ``model`` stamp without building anything
  (``provisa/api/model_reload.py``).
* ``settings`` — the tenant plane (``org_settings``) and the platform plane
  (``deployment_settings``), each with its own row.
* ``replica`` — the tenant plane: which tables are served from a replica because they are busy
  (REQ-826). It has no trigger. ``replica_state`` is state, written on every build and refresh;
  only two of its changes move a table between live and its replica, and the code that makes
  each advances the row itself (:func:`advance`, called by ``federation/replica_state.py``).
* ``indexes`` — the tenant plane: which indexes the replicas and materialized views carry
  (REQ-2015, REQ-2404), what the PostgreSQL engine's nested reads are stated by. No trigger, as
  ``replica``: the code that changes a copy's index record advances it.
* ``access`` — both planes: who may do what (REQ-2404). On the platform plane memberships,
  accounts, access tokens, the administrator slot, and the environments a session is served by
  (REQ-1523: an expiry set or moved earlier, an environment deleted, its owner); on the tenant
  plane role grants, and the
  tables of the model that say what a role or a person may do (:data:`ALSO_ACCESS`). A process
  that keeps what a credential was resolved to reads it on every request
  (``provisa/auth/kept_principals.py``), so a write of :data:`BOOKKEEPING` columns alone, which
  every request makes, does not advance it.
"""

# Requirements: REQ-1914, REQ-826, REQ-1920, REQ-2404, REQ-1523

from __future__ import annotations

import zlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

from sqlalchemy import MetaData, Select, func, select, text, update

from provisa.core import database, object_version

if TYPE_CHECKING:
    from provisa.core.database import Connection, Database

MODEL = "model"
BUILD = "build"
SETTINGS = "settings"
REPLICA = "replica"
INDEXES = "indexes"
ACCESS = "access"

# Tenant-plane kinds no trigger advances: the code that makes the change calls :func:`advance`
# in the same transaction. Seeded beside the trigger-advanced kinds of TENANT_TABLES.
TENANT_ADVANCED: tuple[str, ...] = (REPLICA, INDEXES)

# Tenant-plane tables and the kind a write to each advances. ``model`` is every table the governed
# model is built from (what ``_rebuild_schemas`` reads). Tables a reload itself writes, and runtime
# state (events, freshness, refresh logs, audit), are deliberately absent: stamping them would make
# every worker reload on its own bookkeeping. So is ``provisa_sources``: the grpc_remote router
# creates it on first use (an org that registered none has no such table), and every row it holds
# is written beside the ``sources`` and ``registered_tables`` rows of the same registration.
#
# THE ONE PLACE a table is added: name it here with its kind. A table here holds configuration only
# (a view's build state is mv_build_state, state, REQ-1922), so every write to it advances the
# stamp. The table must exist in the plane's schema definition (schema.sql and schema_org.py, or
# schema_admin.py).
TENANT_TABLES: dict[str, str] = {
    "sources": MODEL,
    "domains": MODEL,
    "data_products": MODEL,
    "data_product_tables": MODEL,  # REQ-1634
    "data_product_commands": MODEL,  # REQ-1634
    # REQ-2180: a synthetic offer's role reads its product's datasets through their fakes.
    "data_product_offers": MODEL,
    "naming_rules": MODEL,
    "registered_tables": MODEL,
    "table_columns": MODEL,
    # REQ-1387: a remote read leaves out a column missing at its source, and the build refuses
    # its reads, so every worker reloads; written only when what is missing changes.
    "source_losses": MODEL,
    "relationships": MODEL,
    "metrics": MODEL,
    "property_graphs": MODEL,  # REQ-2515
    "agents": MODEL,  # REQ-2465
    "roles": MODEL,
    # REQ-1382: read into the runtime build (state.user_attributes), so every worker reloads.
    "user_attributes": MODEL,
    # REQ-2219: read into the runtime build (state.held_entitlements), so every worker reloads.
    "entitlements": MODEL,
    "entitlement_expiries": MODEL,
    "rls_rules": MODEL,
    "table_write_grants": MODEL,  # REQ-2074
    "tags": MODEL,
    "tag_param_values": MODEL,
    "tag_assignments": MODEL,
    "column_rules": MODEL,  # REQ-2278: read into the runtime build (state.ruled_columns)
    "tracked_functions": MODEL,
    "tracked_webhooks": MODEL,
    "scheduled_triggers": MODEL,
    "api_sources": MODEL,
    "api_endpoints": MODEL,
    "kafka_sources": MODEL,
    "kafka_topics": MODEL,
    "connectors": MODEL,  # REQ-2221
    "table_meta_links": MODEL,
    "calendars": MODEL,
    "materialized_views": MODEL,
    "org_settings": SETTINGS,
    # REQ-1939: a dataset's tables decide what this environment's tables read.
    "synthetic_datasets": MODEL,
    "synthetic_dataset_tables": MODEL,
    # REQ-2281: entities and what they declare are read into the runtime build (hub, link tables
    # and generated relationships), so every worker reloads.
    "entities": MODEL,
    "entity_aliases": MODEL,
    "entity_column_rules": MODEL,
    "entity_groundings": MODEL,
    "entity_exclusions": MODEL,
    "entity_held_decisions": MODEL,  # REQ-2375
    # REQ-2282: the build reads which tables and columns found text mentions name (each role's
    # rule on a link table hides the ones it cannot see); a rescan's new counts do not rebuild.
    "entity_text_edges": MODEL,
    "entity_edge_exclusions": MODEL,
    # REQ-2281 (amended 2026-12-14): the build reads each text found names came from into the
    # rules of the text entities' hub and values tables, so every worker reloads.
    "text_entity_sources": MODEL,
    "user_role_assignments": ACCESS,
    "user_idp_roles": ACCESS,
}

PLATFORM_TABLES: dict[str, str] = {
    "deployment_settings": SETTINGS,
    "user_org_memberships": ACCESS,
    "user_profiles": ACCESS,
    # REQ-1263: the lists a personal access token's owner last signed in with.
    "user_sign_ins": ACCESS,
    "local_users": ACCESS,
    "simple_user_ids": ACCESS,
    "superadmin_bootstrap": ACCESS,
    "personal_access_tokens": ACCESS,
    # REQ-1523: a session signed in once is held to the environment it is served by; a write
    # ending or narrowing that environment re-checks every session at once.
    "environments": ACCESS,
}

# REQ-2404: the ``model`` tables whose every write advances ``access`` too: what a role may do,
# and what narrows or describes the one person holding it.
ALSO_ACCESS: tuple[str, ...] = ("roles", "user_attributes", "entitlements", "entitlement_expiries")

# The columns of an ``access`` table that decide nothing about who may do what: an update of these
# alone advances nothing. A column not named here always advances the stamp.
BOOKKEEPING: dict[str, tuple[str, ...]] = {
    "user_role_assignments": ("last_used_at", "expiry_notified_at", "inactive_notified_at"),
    "user_idp_roles": ("seen_at",),
    "user_org_memberships": ("acknowledged_at",),
    "user_profiles": ("last_seen",),
    "personal_access_tokens": ("last_used_at",),
    "user_sign_ins": ("issued_at",),  # which sign-in is the last; what it said is the rest
    # What an environment holds and where it stands in its history: none decides who is served
    # it, until when, or what owning it confers (org_id, name, created_by, expires_at,
    # idle_ttl_seconds).
    "environments": (
        "created_at",
        "protected",
        "drifted",
        "deployed_sha",
        "deployed_stamp",
        "origin_sha",
        "redo_sha",
        "parent",
        "data_mode",
        "mutation_handling",
        "data_status",
        "data_error",
        "synthetic_dataset",
        "stage",
    ),
}

# The ``access`` columns an update may move LATER, or clear, without deciding anything: an
# environment's expiry renewed by its idle TTL (REQ-1600) on every half-TTL of use ends nothing,
# and a session reads the environment's row at each statement anyway. Moved earlier, or set where
# there was none, it advances the stamp.
# So is the end of a person's last sign-in: the next one, saying the same, only moves it on.
LATER_ONLY: dict[str, str] = {"environments": "expires_at", "user_sign_ins": "ends_at"}

# The columns of a ``model`` table that nothing a schema build makes depends on: an update of these
# alone advances ``model`` and not ``build``. A column is named here only once every reader of it
# reads the store when asked, so one not named always rebuilds. A data product's lifecycle: the
# build reads a product's id and domain (the entitlement refs; its owners are entitlement rows,
# REQ-2219); its status is read from the store by the admin surfaces, the catalog exports and the
# meta view.
NOT_READ_BY_THE_BUILD: dict[str, tuple[str, ...]] = {
    # REQ-2282: the build reads a found edge's target alone (its kind and key).
    "entity_text_edges": (
        "score",
        "mentions",
        "curation_state",
        "reason",
        "decided_by",
        "decided_at",
        "updated_at",
        "entity",
    ),
    "data_products": (
        "status",
        "status_reason",
        "retire_on",
        "status_by",
        "status_at",
        "successor_id",
        "questions",  # REQ-2180: read from the store when the product's page asks
    ),
    # REQ-2465: the build reads an agent's name, domain and roles (the entitlement refs, REQ-2219),
    # and its contract, settings and purpose, the signature it is called by as a command (REQ-2478),
    # and its plan, which says whether it is deterministic (REQ-2479);
    # the rest is read from the store when it is listed, opened or called.
    "agents": (
        "other_domains",
        "commands",
        "instructions",
        "skills",
        "opening_message",
        "suggested_questions",
        "chat_page",
        "layout",
        "update_when",
        "views",
        "sites",
    ),
    # REQ-2180: the build reads an offer's product, role and data level (its synthetic masks);
    # the rest of its terms are read from the store when asked.
    "data_product_offers": (
        "name",
        "sample_views",
        "dq_results",
        "profiles",
        "open",
        "duration_days",
        "version",
        "published_by",
        "review",
        "created_at",
        "updated_at",
    ),
}

# The columns of a ``model`` table whose FIRST value the build does nothing with: an update that
# sets them where the first of them held none advances ``model`` and not ``build``; one that
# changes or clears a value held advances both. The type a source gives a column (REQ-2320): the
# build reads it only to mark a column that no longer has it, and one first recorded has not
# changed. Recorded beside a deployment's first requests, it had every worker build its whole model
# again (REQ-2403).
FIRST_RECORDED: dict[str, tuple[str, ...]] = {"table_columns": ("listed_type", "listed_by")}

# Serializes trigger creation across the worker processes of a launch (PostgreSQL). "PROVISA4".
_INSTALL_LOCK_KEY = 0x50524F5649534134

_PG_FUNCTION = "advance_config_stamp"
_PG_HOLD_FUNCTION = "hold_config_stamp"
#: The schema being given its model by :func:`filling_new_plane`, for its transaction alone.
_PG_NEW_PLANE = "provisa.new_plane"


def _install_lock_key(schema: str) -> int:
    """REQ-2006: the lock of one schema's install. What it serializes is two installs of the same
    schema's function and triggers (the worker processes of a launch); one key for every schema
    queued each environment a sandbox's open lays out side by side behind the other's."""
    return ((_INSTALL_LOCK_KEY & 0x7FFFFFFF) << 32) | zlib.crc32(schema.encode())


def _seed(conn: Any, qualified: str, kinds: set[str]) -> None:
    """A row of stamp 0 for each of ``kinds`` that has none: one statement, whatever their number."""
    conn.execute(
        text(
            f"INSERT INTO {qualified} (kind, stamp) "
            "SELECT k, 0 FROM unnest(CAST(:kinds AS text[])) AS k "
            f"WHERE NOT EXISTS (SELECT 1 FROM {qualified} s WHERE s.kind = k)"
        ),
        {"kinds": sorted(kinds)},
    )


def trigger_function_body() -> str:
    """The trigger function's PL/pgSQL. Its rule lives here and not in the triggers' definitions:
    an existing schema keeps its triggers, and laying it out again replaces this function, so the
    rule reaches every org schema (``db.layout_digest`` carries this text).

    The table's own schema names the stamp it advances, so the trigger is right whatever
    search_path the writing connection carries."""

    def ignored(columns_of: dict[str, tuple[str, ...]]) -> str:
        return " ".join(
            f"WHEN '{table}' THEN ARRAY[{', '.join(repr(column) for column in columns)}]"
            for table, columns in sorted(columns_of.items())
        )

    later_only = " ".join(
        f"WHEN '{table}' THEN '{column}'" for table, column in sorted(LATER_ONLY.items())
    )
    return (
        "DECLARE kinds text[] := ARRAY[TG_ARGV[0]]; ignored text[]; first text[]; later text; "
        f"{object_version.TRIGGER_DECLARATIONS}"
        "BEGIN "
        f"IF current_setting('{_PG_NEW_PLANE}', true) = TG_TABLE_SCHEMA THEN RETURN NULL; END IF; "
        f"IF TG_ARGV[0] = '{ACCESS}' AND TG_OP = 'UPDATE' THEN "
        f"ignored := CASE TG_TABLE_NAME {ignored(BOOKKEEPING)} ELSE ARRAY[]::text[] END; "
        "IF (to_jsonb(OLD) - ignored) IS NOT DISTINCT FROM (to_jsonb(NEW) - ignored) THEN "
        "RETURN NULL; "
        "END IF; "
        f"later := CASE TG_TABLE_NAME {later_only} END; "
        "IF later IS NOT NULL "
        "AND (to_jsonb(OLD) - ignored - later) "
        "IS NOT DISTINCT FROM (to_jsonb(NEW) - ignored - later) "
        "AND (to_jsonb(NEW) ->> later IS NULL OR (to_jsonb(OLD) ->> later IS NOT NULL "
        "AND (to_jsonb(NEW) ->> later)::timestamptz "
        "> (to_jsonb(OLD) ->> later)::timestamptz)) THEN "
        "RETURN NULL; "
        "END IF; "
        "END IF; "
        f"IF TG_ARGV[0] = '{MODEL}' THEN "
        f"ignored := CASE TG_TABLE_NAME {ignored(NOT_READ_BY_THE_BUILD)} END; "
        # OLD and NEW are read only for an UPDATE: a statement-level TRUNCATE has neither.
        "IF TG_OP = 'UPDATE' THEN "
        f"first := CASE TG_TABLE_NAME {ignored(FIRST_RECORDED)} END; "
        "IF first IS NOT NULL AND to_jsonb(OLD) ->> first[1] IS NULL THEN "
        "ignored := COALESCE(ignored, ARRAY[]::text[]) || first; "
        "END IF; "
        "END IF; "
        "IF TG_OP <> 'UPDATE' OR ignored IS NULL THEN "
        f"kinds := array_append(kinds, '{BUILD}'); "
        "ELSIF (to_jsonb(OLD) - ignored) IS DISTINCT FROM (to_jsonb(NEW) - ignored) THEN "
        f"kinds := array_append(kinds, '{BUILD}'); "
        "END IF; "
        "END IF; "
        f"IF TG_TABLE_NAME IN ({', '.join(repr(table) for table in ALSO_ACCESS)}) THEN "
        f"kinds := array_append(kinds, '{ACCESS}'); "
        "END IF; "
        # Two transactions each writing a grant and the model, in opposite orders, would each hold
        # the row the other waits for: whoever writes ``access`` holds the plane's ``model`` first.
        f"IF '{ACCESS}' = ANY (kinds) THEN "
        "EXECUTE format('SELECT 1 FROM %I.config_stamp "
        f"WHERE kind = ''{MODEL}'' FOR NO KEY UPDATE', TG_TABLE_SCHEMA); "
        "END IF; "
        "EXECUTE format('UPDATE %I.config_stamp SET stamp = stamp + 1 WHERE kind = ANY($1)', "
        "TG_TABLE_SCHEMA) USING kinds; "
        # REQ-2307: the version of the object the row belongs to, in the same transaction.
        f"{object_version.trigger_statements()}"
        "RETURN NULL; "
        "END"
    )


def function_ddl(schema: str) -> str:
    """The statement creating ``schema``'s trigger function."""
    return (
        f'CREATE OR REPLACE FUNCTION "{schema}".{_PG_FUNCTION}() RETURNS trigger '
        f"LANGUAGE plpgsql AS $fn$ {trigger_function_body()} $fn$"
    )


def hold_function_ddl(schema: str) -> str:
    """The statement creating ``schema``'s function that takes the plane's ``model`` stamp ahead of
    a statement writing a ``model`` table. ``build`` and ``access`` are then only ever taken by a
    transaction that holds ``model``, and so is a row of such a table."""
    return (
        f'CREATE OR REPLACE FUNCTION "{schema}".{_PG_HOLD_FUNCTION}() RETURNS trigger '
        "LANGUAGE plpgsql AS $fn$ BEGIN "
        "EXECUTE format('SELECT 1 FROM %I.config_stamp "
        f"WHERE kind = ''{MODEL}'' FOR NO KEY UPDATE', TG_TABLE_SCHEMA); "
        "RETURN NULL; END $fn$"
    )


def trigger_ddl(
    schema: str, tables: dict[str, str], uncomparable: set[str]
) -> dict[tuple[str, str], str]:
    """The statement creating each trigger of ``tables`` (table name → kind) in ``schema``, by
    (table, trigger name). ``uncomparable``: the tables holding a ``json`` column, whose rows have
    no equality, so their every UPDATE advances the stamp."""
    function = f'"{schema}".{_PG_FUNCTION}'
    statements: dict[tuple[str, str], str] = {}
    for table, kind in tables.items():
        target = f'"{schema}"."{table}"'
        call = f"EXECUTE FUNCTION {function}('{kind}')"
        # A row rewritten with the values it already holds is not a change.
        changed = "" if table in uncomparable else "WHEN (OLD.* IS DISTINCT FROM NEW.*) "
        wanted = {
            "config_stamp_rows": f"AFTER INSERT OR DELETE ON {target} FOR EACH ROW {call}",
            "config_stamp_update": (f"AFTER UPDATE ON {target} FOR EACH ROW {changed}{call}"),
            "config_stamp_truncate": f"AFTER TRUNCATE ON {target} FOR EACH STATEMENT {call}",
        }
        if kind == MODEL:
            wanted["config_stamp_hold"] = (
                f"BEFORE INSERT OR UPDATE OR DELETE OR TRUNCATE ON {target} FOR EACH STATEMENT "
                f'EXECUTE FUNCTION "{schema}".{_PG_HOLD_FUNCTION}()'
            )
        for name, definition in wanted.items():
            statements[(table, name)] = f"CREATE TRIGGER {name} {definition};"
    return statements


def org_schema_ddl() -> list[str]:
    """REQ-2006: what this module creates in an org's schema (schema_org.ddl_fingerprint): the
    trigger function, a trigger of each tenant table, and the stamp rows the triggers advance."""
    schema = "org"
    return [
        function_ddl(schema),
        hold_function_ddl(schema),
        *trigger_ddl(schema, TENANT_TABLES, set()).values(),
        "INSERT INTO config_stamp (kind, stamp) VALUES "
        + ", ".join(
            f"('{kind}', 0)"
            for kind in sorted(set(TENANT_TABLES.values()) | {BUILD} | set(TENANT_ADVANCED))
        ),
    ]


def _install_postgresql(conn: Any, tables: dict[str, str], schema: str | None) -> None:
    if schema is None:
        schema = conn.execute(text("SELECT current_schema()")).scalar_one()
    assert schema is not None
    database.take_pg_transaction_lock(
        conn,
        _install_lock_key(schema),
        database.CONTROL_PLANE_LOCK_WAIT_S,
        database.CONTROL_PLANE_LOCK_HOLD_S,
    )
    stamp = f'"{schema}".config_stamp'
    kinds = set(tables.values())
    _seed(conn, stamp, kinds | {BUILD} if MODEL in kinds else kinds)
    conn.execute(text(function_ddl(schema)))
    if MODEL in kinds:
        conn.execute(text(hold_function_ddl(schema)))
    existing = {
        (row[0], row[1])
        for row in conn.execute(
            text(
                "SELECT c.relname, t.tgname FROM pg_trigger t "
                "JOIN pg_class c ON c.oid = t.tgrelid "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = :schema AND NOT t.tgisinternal"
            ),
            {"schema": schema},
        )
    }
    # A table holding a ``json`` column (one created from the portable metadata rather than
    # schema.sql, which declares jsonb) cannot be compared row to row: json has no equality
    # operator. Its every UPDATE advances the stamp.
    # Read from pg_catalog: information_schema.columns is a view over every schema's columns that
    # PostgreSQL filters by privilege row by row, and a control plane holding many org schemas
    # made it the slowest statement of a layout.
    uncomparable = {
        row[0]
        for row in conn.execute(
            text(
                "SELECT DISTINCT c.relname FROM pg_catalog.pg_attribute a "
                "JOIN pg_catalog.pg_class c ON c.oid = a.attrelid "
                "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = :schema AND c.relkind IN ('r', 'p', 'v', 'm', 'f') "
                "AND a.attnum > 0 AND NOT a.attisdropped "
                "AND a.atttypid = 'pg_catalog.json'::pg_catalog.regtype"
            ),
            {"schema": schema},
        )
    }
    missing = [
        statement
        for (table, name), statement in trigger_ddl(schema, tables, uncomparable).items()
        if (table, name) not in existing
    ]
    if missing:
        # One statement for them all: a new schema has ~100 of them, and each was a round trip.
        conn.execute(text(f"DO $install$ BEGIN {' '.join(missing)} END $install$"))


def install(
    conn: Any, tables: dict[str, str], schema: str | None = None, *, advanced: tuple[str, ...] = ()
) -> None:
    """Seed the stamp rows and create the triggers that advance them, for ``tables`` (table name →
    kind) in ``schema``. Idempotent. ``conn`` is a SQLAlchemy connection inside a transaction, on
    which ``config_stamp`` and every one of ``tables`` already exist. ``advanced``: the kinds of
    this plane that have a row and no trigger (``TENANT_ADVANCED``).

    The control plane is PostgreSQL (REQ-2014)."""
    _install_postgresql(conn, tables, schema)
    if schema is None:
        schema = conn.execute(text("SELECT current_schema()")).scalar_one()
    _seed(conn, f'"{schema}".config_stamp', set(advanced))


async def hold_model(conn: "Connection") -> None:
    """Take the ``model`` stamp of ``conn``'s plane, for a transaction that locks a row of a
    ``model`` table before it writes one: called first in it."""
    from provisa.core.schema_org import config_stamp as stamps

    await conn.execute_core(
        select(stamps.c.stamp).where(stamps.c.kind == MODEL).with_for_update(key_share=True)
    )


class _Written:
    """How many rows a copy into a new plane wrote."""

    rows = 0


@asynccontextmanager
async def filling_new_plane(conn: "Connection", schema: str) -> AsyncIterator[_Written]:
    """``conn``'s transaction copies a whole model into ``schema``, made new for it: its rows
    advance no stamp one by one, and every stamp the triggers advance moves at the end, by the
    ``rows`` the caller counted. Each of a demo sandbox's 3,500 rows updated the same stamp rows
    again, in one transaction that had to keep every version of them: most of the copy's time
    (REQ-2006)."""
    from provisa.core.schema_org import config_stamp as stamps

    await conn.execute_core(select(func.set_config(_PG_NEW_PLANE, schema, True)))
    written = _Written()
    yield written
    await conn.execute_core(select(func.set_config(_PG_NEW_PLANE, "", True)))
    plane = stamps.to_metadata(MetaData(), schema=schema)
    kinds = {*TENANT_TABLES.values(), BUILD}
    await conn.execute_core(
        update(plane).where(plane.c.kind.in_(kinds)).values(stamp=plane.c.stamp + written.rows)
    )


async def advance(conn: "Connection", kind: str) -> None:
    """Advance the stamp of ``kind`` on ``conn``'s plane, for a kind no trigger advances
    (``TENANT_ADVANCED``). Called inside the transaction of the change it announces, so the
    change and its stamp are stored together or not at all."""
    from provisa.core.schema_org import config_stamp as stamps

    result = await conn.execute_core(
        update(stamps).where(stamps.c.kind == kind).values(stamp=stamps.c.stamp + 1)
    )
    if result.rowcount != 1:
        raise RuntimeError(
            f"config stamp {kind!r} has no row on this control plane: the plane was "
            "set up without it, so no process would learn of this change"
        )


async def read(db: "Database") -> dict[str, int]:
    """The stored stamps of ``db``'s plane, by kind. One short statement."""
    async with db.acquire() as conn:
        return await read_on(conn)


async def read_on(conn: "Connection") -> dict[str, int]:
    """:func:`read` on ``conn``, for a caller whose next statements there read the rows the stamps
    are taken before."""
    rows = await conn.fetch("SELECT kind, stamp FROM config_stamp")
    return {row["kind"]: int(row["stamp"]) for row in rows}


def as_one_value(stamps: Any) -> Select[Any]:
    """The read of a plane's stamps as one value, an object by kind, from ``stamps``: its
    ``config_stamp`` table as the statement addresses it."""
    return select(func.jsonb_object_agg(stamps.c.kind, stamps.c.stamp))


def read_sync(db: "Database") -> dict[str, int]:
    """:func:`read` for a caller that cannot await (the settings snapshot)."""
    from provisa.core.database import bounded_connection

    with bounded_connection(db.engine) as conn:  # REQ-1900: through the pool gate
        enter = db.capabilities.enter_org_sql(db.search_path) if db.search_path else None
        if enter:
            conn.execute(text(enter))
        try:
            rows = conn.execute(text("SELECT kind, stamp FROM config_stamp")).fetchall()
        finally:
            if enter:
                # The pooled connection must not carry this org's search_path to its next user
                # (see Database.acquire).
                conn.execute(text("RESET search_path"))
            conn.commit()
    return {row[0]: int(row[1]) for row in rows}
