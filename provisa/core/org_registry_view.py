# Copyright (c) 2026 Kenneth Stott
# Canary: b43fee1c-7046-4111-8bdb-b4c19f05d00a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The deployment's own tenancy, as a queryable dataset in the root org (REQ-1301).

A platform_admin asked "who runs org acme, and when did it appear" had to drop to SQL against the
admin schema, because the org registry is control-plane state reachable only through admin
endpoints. This builds a read-only SQL view in the root org's schema — one row per org per
org_admin — so the same question is answerable through the query, graph and API surfaces every
other dataset is.

Two facts have to be joined and they live in different places: the org row is admin-plane
(``orgs`` + ``user_profiles``), while who holds org_admin is tenant-plane, one
``org_<id>.user_role_assignments`` table per org. The view therefore names each org's schema
explicitly and is regenerated whenever the set of orgs changes (create, delete). Between
regenerations it still reads live rows — it is a view, not a snapshot.

The sandbox tier's orgs (demo templates and visitor sandboxes, REQ-2006) are left out (REQ-1301,
amended 2026-12-08): they come and go by the minute, and naming each one's schema made every open
and every reap rebuild the view under the lock every org's schema drop takes. The view filters them
by id, so a sandbox opened since the last rebuild is not listed either, and neither path rebuilds it.
"""

from __future__ import annotations
from provisa.compiler.sql_literals import sql_literal
from provisa.core.org_ids import SANDBOX_PREFIX, is_sandbox_tier_org

import logging
from typing import TYPE_CHECKING, Awaitable, Callable

if TYPE_CHECKING:
    from provisa.core.database import Connection, Database

log = logging.getLogger(__name__)

VIEW_NAME = "org_registry"

# The columns the view exposes, in order. Named here so the seeding path and the tests agree on one
# list rather than each restating the SELECT.
VIEW_COLUMNS = (
    "org_id",
    "org_name",
    "provisioning_state",
    "created_at",
    "org_admin_user_id",
    "org_admin_email",
    "org_admin_display_name",
)


# The view names every org's schema, so its rebuild and the drop of an org's schema must not overlap:
# a drop between the rebuild's check that a schema exists and its CREATE VIEW fails the rebuild with
# UndefinedTable, and with it whatever asked for it -- a demo sandbox opening while another one is
# reaped. Both hold this advisory lock on the tenant control plane. Every request runs on a thread
# and event loop of its own, so only a lock on the server serializes them (as the sandbox opening
# lock does), across processes too.
ORG_SCHEMAS_LOCK_KEY = 0x50524F5649534137


class RegistryViewUnavailable(RuntimeError):
    """The org registry cannot be exposed as a view on this deployment.

    Raised, never swallowed into a no-op: the view is REQ-1301's whole deliverable, so a caller that
    asked for it has to learn it did not happen and why. The seeding path catches this to log the
    reason and continue, because a deployment whose planes live in separate databases is a supported
    topology and must still boot.
    """


def root_schema_name(tenant_db: "Database") -> str:
    """The schema the view is built in: the one the root org's own connection is scoped to.

    Read from the handle rather than composed as ``org_<id>`` so the view always lands where that
    org's tables actually are — the schema name is the tenant plane's fact, and this module is not
    the place that decides it.
    """
    if not tenant_db.search_path:
        raise RegistryViewUnavailable(
            "the root org's connection carries no search_path, so the schema to build the registry "
            "view in is unknown"
        )
    return tenant_db.search_path


async def _admin_schema_name(admin_db: "Database") -> str:
    """The schema the admin-plane tables sit in, as the tenant connection would have to name them.

    The platform plane is deliberately unscoped (``bring_up_platform`` passes no ``search_path``),
    so its tables land in whatever schema that connection resolves first — ``public`` on a stock
    deployment, a test schema under a harness. Ask the connection rather than assuming.
    """
    if admin_db.search_path:
        return admin_db.search_path
    async with admin_db.acquire() as conn:
        schema = await conn.fetchval("SELECT current_schema()")
    if not schema:
        raise RegistryViewUnavailable(
            "the platform plane's connection resolves no current schema, so its tables cannot be "
            "named from the tenant plane"
        )
    return str(schema)


def build_view_sql(*, root_schema: str, admin_schema: str, org_schemas: dict[str, str]) -> str:
    """The CREATE OR REPLACE VIEW statement.

    ``org_schemas`` maps org id to the schema holding that org's ``user_role_assignments``. An org
    whose schema is missing (still provisioning, or provisioning failed) is simply absent from the
    admin-holder union — it keeps its registry row, with no org_admin, which is the true state.
    A sandbox-tier org has no row at all (REQ-1301): the filter is on the org's id, so one opened
    after the view was made is not listed either.
    """
    if org_schemas:
        holders = " UNION ALL ".join(
            f"SELECT {_quote_literal(org_id)} AS org_id, user_id FROM {schema}.user_role_assignments"
            f" WHERE role_id = 'org_admin' AND (expires_at IS NULL OR expires_at > now())"
            for org_id, schema in sorted(org_schemas.items())
        )
    else:
        # No org has a provisioned schema yet. The typed empty relation keeps the view's column
        # types identical to the populated form, so the registered column metadata never shifts.
        holders = "SELECT NULL::text AS org_id, NULL::text AS user_id WHERE false"
    return (
        f"CREATE OR REPLACE VIEW {root_schema}.{VIEW_NAME} AS\n"
        f"SELECT o.id AS org_id,\n"
        f"       o.name AS org_name,\n"
        f"       o.provisioning_state AS provisioning_state,\n"
        f"       o.created_at AS created_at,\n"
        f"       a.user_id AS org_admin_user_id,\n"
        f"       p.email AS org_admin_email,\n"
        f"       p.display_name AS org_admin_display_name\n"
        f"FROM {admin_schema}.orgs o\n"
        f"LEFT JOIN ({holders}) a ON a.org_id = o.id\n"
        f"LEFT JOIN {admin_schema}.user_profiles p ON p.user_id = a.user_id\n"
        f"WHERE o.id NOT LIKE {_quote_literal(SANDBOX_PREFIX + '%')}"
    )


def _quote_literal(value: str) -> str:
    return sql_literal(value, "postgres")


async def reconcile_grant_columns(conn: "Connection", schemas: list[str]) -> None:
    """REQ-2077: give each org schema's ``user_role_assignments`` the columns the view reads."""
    from provisa.core import schema_org
    from provisa.core.db import add_missing_columns

    def reconcile(sa_conn) -> None:
        for schema in schemas:
            add_missing_columns(sa_conn, [schema_org.user_role_assignments], schema)

    # On the connection the rebuild already holds, in a transaction of its own (REQ-1900): a
    # second checkout here waited on the pool this holder is part of.
    async with conn.transaction():
        await conn.run_sync(reconcile)


async def refresh_org_registry_view(
    *,
    model_db: "Database",
    admin_db: "Database",
    with_view: Callable[["Connection"], Awaitable[None]] | None = None,
    dropping: str | None = None,
) -> str:
    """(Re)create the registry view in the root org's schema and return the SQL that made it.

    The view is replaced in one transaction, so no other session ever finds it missing: every
    process of a deployment rebuilds it at its boot, and each reads it back (its columns, its keys:
    startup_seed._resolve_pk_from_sources) on a connection of its own. Replaced by a DROP and a
    CREATE that each committed on their own, a peer's read between the two found no relation, and
    that process's boot failed.

    ``dropping``: an org whose schema goes in that same transaction, before the view is made
    without it. Dropped on its own (DROP SCHEMA ... CASCADE), the schema takes the view with it,
    and the view stays missing until a rebuild after; a read in between fails the same way.

    ``with_view`` runs on the view's connection once the view is made, under the same hold of the
    lock: the view reads every org's schema, so an org's schema dropped the moment the lock is let
    go takes the view with it (DROP SCHEMA ... CASCADE). Whatever reads or grants the view goes
    there, not after this returns.

    Raises :class:`RegistryViewUnavailable` when the topology cannot support it: planes in
    separate databases (the tenant connection cannot see the admin tables, and
    PostgreSQL has no cross-database view).
    """
    if dropping is not None:
        from provisa.core.db import _validate_org_id

        _validate_org_id(dropping)
    admin_schema = await _admin_schema_name(admin_db)
    root_schema = root_schema_name(model_db)

    async with model_db.acquire() as conn, conn.advisory_lock(ORG_SCHEMAS_LOCK_KEY):
        # The orgs are read under the lock: an org deleted before it is taken is not named, and one
        # deleted after keeps its schema until this rebuild is done.
        async with admin_db.acquire() as admin_conn:
            rows = await admin_conn.fetch("SELECT id FROM orgs")
        # REQ-1301: a sandbox-tier org is not in the view, so its schema is never named in it.
        org_ids = [r[0] for r in rows if r[0] != dropping and not is_sandbox_tier_org(r[0])]
        visible = await conn.fetchval(f"SELECT to_regclass('{admin_schema}.orgs')")
        if visible is None:
            raise RegistryViewUnavailable(
                f"the tenant plane cannot see {admin_schema}.orgs — the two control planes are in "
                f"separate databases, which PostgreSQL cannot join in a view"
            )
        org_schemas: dict[str, str] = {}
        for org_id in org_ids:
            schema = f"org_{org_id}"
            present = await conn.fetchval(f"SELECT to_regclass('{schema}.user_role_assignments')")
            if present is not None:
                org_schemas[org_id] = schema
        # REQ-2077: the view reads each org's grant expiry. An org schema made before those columns
        # existed gets them when its own runtime is built, which may come after this boot builds the
        # view (only the root org is built first), so the table the view reads is reconciled here.
        await reconcile_grant_columns(conn, list(org_schemas.values()))
        sql = build_view_sql(
            root_schema=root_schema, admin_schema=admin_schema, org_schemas=org_schemas
        )
        # The view's column list changes shape between the empty and populated forms only in the
        # subquery, but PostgreSQL still refuses CREATE OR REPLACE across a column-type change, so
        # drop first -- in the transaction that makes it again, with what grants and registers it.
        async with conn.transaction():
            if dropping is not None:
                await conn.execute(f"DROP SCHEMA IF EXISTS org_{dropping} CASCADE")
            await conn.execute(f"DROP VIEW IF EXISTS {root_schema}.{VIEW_NAME}")
            await conn.execute(sql)
            if with_view is not None:
                await with_view(conn)
    log.info("org registry view %s.%s rebuilt over %d org(s)", root_schema, VIEW_NAME, len(org_ids))
    return sql
