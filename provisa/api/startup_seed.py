# Copyright (c) 2026 Kenneth Stott
# Canary: 2e199759-cf1e-4674-a74b-5fcfa66a9929
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Startup seed helpers extracted from app.py (cohesive cluster of async seeding functions).

Importing is deferred: app.py must import names from this module ONLY inside function bodies
(lazy imports) to avoid a circular-import at load time.  This module's own top-level imports
from app.py are safe because this module is never loaded at app.py module-initialisation time.
"""

# complexity-gate: allow-ble=1 reason="grandfathered bare-except in _resolve_pk_from_sources relocated from app.py; PK resolution is best-effort and logs exc_info on failure, never crashing startup"

# Requirements: REQ-012, REQ-016, REQ-057, REQ-510, REQ-695, REQ-837

from __future__ import annotations

import logging
import re
import time
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import (
    String,
    bindparam,
    delete as _delete,
    func as _sa_func,
    insert as _insert,
    literal as _sa_literal,
    or_ as _sa_or,
    select,
    update,
)
from sqlalchemy.exc import DBAPIError

from provisa.api._meta_views import (
    _META_TABLE_VIEWS,
    _OPS_LOG_BASE_TABLE,
    _OPS_LOG_TABLE_ALIAS,
    _OPS_LOG_TABLE_VIEWS,
    _OPS_REPORT_VIEWS,
    _ops_table_usage_ddl,
)
from provisa.api._ontology_views import (
    ONTOLOGY_BASE_TABLE,
    ONTOLOGY_TABLE_ALIAS,
    ONTOLOGY_TABLE_VIEWS,
    ONTOLOGY_TABLES,
)
from provisa.core.control_plane import bring_up_platform
from provisa.security.rights import ONTOLOGY_DOMAIN_ID
from provisa.core.database import Connection, create_engine_from_url
from provisa.api._catalog_descriptions import (
    COLUMN_DESCRIPTIONS as _COL_DESC,
    TABLE_DESCRIPTIONS as _TBL_DESC,
)
from provisa.core.db import init_schema
from provisa.security.default_grant import VIEWER_ROLE
from provisa.transpiler.metadata_server_forms import RAISE_FUNCTIONS_SQL
from provisa.transpiler.metadata_settings import CLIENT_ROLE
from provisa.core.environments import org_schema
from provisa.core.repositories import source as _source_repo
from provisa.core.repositories import table as _table_repo
from provisa.core.schema_org import (
    registered_tables as _registered_tables_t,
    relationships as _relationships_t,
    sources as _sources_t,
    table_columns as _table_columns_t,
)
from provisa.observability.ops_schema import OPS_SIGNAL_VIEWS
from provisa.observability.ops_schema import OPS_TABLES as _OPS_TABLES

# Circular-import guard: app.py never imports this module at module level.
# By the time any function here is called, app.py is fully initialised and
# `state`, `_META_TABLE_ALIAS`, `_META_TABLES` are bound in its namespace.
from provisa.api.app import state  # noqa: E402
from provisa.api.app_loaders import (  # noqa: E402
    META_COMPUTED_VIEWS,
    _META_TABLE_ALIAS,
    _META_TABLES,
)
from provisa.core.models import DERIVED_SOURCE_ID, SourceType

# REQ-1900: arbitrary fixed key for the Postgres session advisory lock that serializes
# _seed_built_in_sources' meta/ops-domain schema phase across concurrent `--workers N` processes
# (see the lock's own call site for why). Any distinct bigint works; this one is just
# "PROVISA1" packed as ASCII bytes, chosen so it reads as clearly app-specific in pg_locks output.
_SEED_DOMAIN_ADVISORY_LOCK_KEY = 0x50524F5649534131
# REQ-1900: and the one role every schema's seed shares, the cluster's rather than a schema's.
_SEED_CATALOG_ROLE_ADVISORY_LOCK_KEY = 0x50524F5649534132


class _SeedClock:
    """Each slow step of a seed, at WARNING as a hosted tier logs (REQ-2006)."""

    def __init__(self, org_id: str) -> None:
        self._org_id = org_id
        self._since = time.monotonic()

    def mark(self, step: str) -> None:
        now = time.monotonic()
        if now - self._since >= 2.0:  # noqa: PLR2004 - seconds: a step worth a line
            logging.getLogger(__name__).warning(
                "seed of %s: %s took %.1fs", self._org_id, step, now - self._since
            )
        self._since = now


def _seed_lock_key(org_id: str, env: str | None) -> int:
    """REQ-1900, REQ-2006: the seed's lock for one schema. What it protects is one schema's views
    between one worker's DDL and its reflect, so workers building that schema take it in turn.
    One key for every schema queued every org's build behind every other's, on every process of
    the control plane: both sandbox tiers' opens and template builds, in one line."""
    return _SEED_DOMAIN_ADVISORY_LOCK_KEY ^ zlib.crc32(org_schema(org_id, env).encode())


# The ops views over the signals (ops_schema.OPS_SIGNAL_VIEWS), each engine with the signals
# defining them in otel.signals.
#
# REQ-1910: the `queries` report used to be a view here, over the trace table's provisa.query.*
# spans; it now reads query_audit_log (``_meta_views._OPS_REPORT_VIEWS``), the one home of a
# statement's table, role, transport, status, duration and text, and `traces` holds one row per
# request with what only the span has (stage timings, route, engine, cache result, rows).
# REQ-862: mv_refresh_lineage reads each MV refresh's lineage record out of its span.
_OPS_VIEWS = OPS_SIGNAL_VIEWS


_CREATE_OR_REPLACE_VIEW_RE = re.compile(r"CREATE\s+OR\s+REPLACE\s+VIEW\s+(\w+)\s+AS", re.IGNORECASE)


def _adapt_view_ddl(ddl: str) -> str:
    """Rewrite ``CREATE OR REPLACE VIEW name AS`` to ``DROP VIEW IF EXISTS`` + ``CREATE VIEW``.

    PostgreSQL's ``CREATE OR REPLACE VIEW`` accepts only a superset of the existing column list — dropping or renaming a column raises
    ``cannot drop columns from view``, so a startup that narrows a view (the ops reports losing
    ``tenant_id``) would fail against the previous release's view. Dropping first makes the seed
    idempotent for ANY shape change rather than only widening ones.

    The result is a multi-statement DDL string; ``Connection.execute`` detects multiple
    statements and routes to ``execute_script``, which runs each statement individually.

    PostgreSQL refuses to drop a view another view selects from, so the drop CASCADEs: the seed
    recreates the whole ops graph in dependency order (log views, then the ``ops_table_usage``
    spine, then the report views) immediately afterwards, so a cascaded dependent is rebuilt on
    the same pass.
    """
    m = _CREATE_OR_REPLACE_VIEW_RE.search(ddl)
    if not m:
        return ddl
    view_name = m.group(1)
    select_sql = ddl[m.end() :].strip()
    return f"DROP VIEW IF EXISTS {view_name} CASCADE;\nCREATE VIEW {view_name} AS {select_sql}"


#: SQLSTATE invalid_table_definition: what PostgreSQL's CREATE OR REPLACE VIEW raises when the new
#: definition does not keep the view's existing columns, in the same order, names and types. It
#: may only add columns at the end; dropping, renaming, reordering or retyping one is refused.
_VIEW_RESHAPE_REFUSED = "42P16"


def _reshape_refused(exc: DBAPIError) -> bool:
    return getattr(exc.orig, "sqlstate", None) == _VIEW_RESHAPE_REFUSED


async def _seed_view(conn: "Connection", ddl: str) -> None:
    """Create/refresh one built-in view, without the DROP...CASCADE's blast radius when nothing
    about the view actually changed.

    REQ-1900's session advisory lock (see ``_seed_built_in_sources``) only serializes this seed
    phase against OTHER workers ALSO running it — it says nothing about a peer worker that has
    already finished its own pass and is now serving ordinary read traffic against these same
    views. ``_adapt_view_ddl``'s DROP VIEW ... CASCADE + recreate ran unconditionally on EVERY
    boot, even a warm restart where nothing changed, and CASCADE takes an AccessExclusiveLock
    across the whole dependent-view chain in one go. A concurrent reader holding an
    AccessShareLock on one of those dependents, in the opposite acquisition order, deadlocks
    against it. Confirmed live: `asyncpg.exceptions.DeadlockDetectedError` inside
    `_seed_meta_domain` on an 8-worker cold boot immediately after a clean 1-worker warm-up —
    which had already left every view in its final shape, so the CASCADE recreate a moment later
    was pure overhead, not a real reconciliation.

    Postgres's plain ``CREATE OR REPLACE VIEW`` locks only the one view (no CASCADE, no
    dependent chain) and is a true no-op when the definition is unchanged — the common case on
    every ordinary restart. It fails only when the view's columns genuinely changed in a way it
    cannot keep (a column dropped, renamed, moved or retyped: SQLSTATE 42P16, a real upgrade), which
    is the one case the CASCADE fallback below still exists for.
    """
    try:
        async with conn.transaction():
            await conn.execute(ddl)
        return
    except DBAPIError as exc:
        if not _reshape_refused(exc):
            raise
    await conn.execute(_adapt_view_ddl(ddl))


def _keep_edited_description(column: Any, seeded: str | None) -> dict[str, Any]:
    """Set assignments that fill a blank description with the seeded text and leave an edited one.

    The built-in meta/ops tables have no registering author to write their descriptions, so the
    platform supplies them (:mod:`provisa.api._catalog_descriptions`) — but a steward may improve
    any of them in the UI, and a plain update would overwrite that on the next boot. A column with
    no seeded text is left NULL, which is exactly what the REQ-609 ``stale_metadata`` report exists
    to surface; :mod:`tests.unit.test_catalog_descriptions` is what keeps that set empty.
    """
    if seeded is None:
        return {}
    return {"description": _sa_func.coalesce(_sa_func.nullif(column, ""), _sa_literal(seeded))}


# REQ-1467: the starter entity types for the `entity` tag. Seeded once, then owned by the org —
# the list is maintainer-editable and this seed never runs again against a non-empty list, so a
# type a maintainer deleted stays deleted and one they added is not competing with code.
_ENTITY_TAG_STARTER_VALUES: tuple[tuple[str, str], ...] = (
    ("account", "A held account — the party a balance or contract belongs to"),
    ("counterparty", "The other side of a trade, contract, or settlement"),
    ("customer", "A party that buys"),
    ("employee", "A person employed by the organization"),
    ("location", "A named place — site, facility, region"),
    ("organization", "A company or institution in no more specific role"),
    ("person", "A named individual in no more specific role"),
    ("product", "A sold or manufactured item"),
    ("project", "A named body of work"),
    ("vendor", "A party that supplies"),
)


async def _seed_tag_param_values(conn: "Connection") -> None:  # REQ-1467
    """Seed the starter parameter values for parameterized system tags, first install only.

    Values are data, not definition: `entity` stays code-defined and unstored like every other
    system tag, while which entity types the org recognises lives in tag_param_values and is
    theirs to edit. Skipping a tag that already has any row is what keeps this a seed rather
    than a redefinition — re-upserting on every boot would resurrect deleted types.
    """
    from provisa.core.repositories import tag as tag_repo
    from provisa.core.models import TagParamValue

    if await tag_repo.list_param_values(conn, "entity"):
        return
    for value, description in _ENTITY_TAG_STARTER_VALUES:
        await tag_repo.upsert_param_value(
            conn, TagParamValue(tag_id="entity", value=value, description=description)
        )


async def _drop_sibling_environment_registrations(
    conn: "Connection", domain_id: str, org_id: str, schema_name: str
) -> None:  # REQ-1488
    """Delete this org's ``provisa-admin`` registrations that name a DIFFERENT environment.

    The two seeds below are the only writers of the control plane's self-catalog rows, and each runs
    inside a runtime already scoped to one environment's schema. A row naming another environment of
    the same org is therefore not data to preserve — it is a row an earlier version of this code
    wrote at the wrong address, before the seeds knew environments existed. It is also fatal rather
    than untidy: the branch then holds two registrations of every meta table, and
    ``_assert_domain_table_unique`` refuses the whole runtime on the first request made to it.

    Scoped to THIS org's schemas on purpose. A portable (non-schema) control plane keeps every org's
    rows in one namespace distinguished only by ``schema_name``, so deleting on "not my schema"
    alone would take another org's catalog with it.

    Same reasoning as the stale view-name cleanup already in ``_seed_meta_domain``: the seed owns
    these rows, so the seed retires the ones it should never have written.
    """
    prod_schema = org_schema(org_id)
    await _table_repo.remove_registrations(
        conn,
        _registered_tables_t.c.source_id == "provisa-admin",
        _registered_tables_t.c.domain_id == domain_id,
        _registered_tables_t.c.schema_name != schema_name,
        _sa_or(
            _registered_tables_t.c.schema_name == prod_schema,
            _registered_tables_t.c.schema_name.like(f"{prod_schema}_env_%"),
        ),
    )


def _terminal_relations() -> list[str]:
    """Every relation of this schema registered under ``provisa-admin``, by its physical name: what
    a client's statement on the admin terminal can read."""
    return sorted(
        {
            *(_META_TABLE_ALIAS.get(tbl, tbl) for tbl in _META_TABLES),
            *ONTOLOGY_TABLE_ALIAS.values(),
            *_OPS_LOG_TABLE_ALIAS.values(),
            *_OPS_REPORT_VIEWS,
        }
    )


async def _seed_catalog_client(conn: Any, schema_name: str) -> None:
    """REQ-2190: what every client statement on the admin terminal runs as and may call. The role
    reads that terminal's relations and nothing else of this schema, and holds no predefined role:
    PostgreSQL then refuses it a server file and hides other connections from it. A view reads as
    its owner, so a role needs no grant on what a view reads. provisa_raise is how a form answers
    PostgreSQL's own error. Run once every relation it names is seeded."""
    async with conn.advisory_lock(_SEED_CATALOG_ROLE_ADVISORY_LOCK_KEY):
        await conn.execute(
            f"DO $$ BEGIN CREATE ROLE {CLIENT_ROLE} NOLOGIN NOINHERIT; "
            "EXCEPTION WHEN duplicate_object THEN NULL; END $$"
        )
        await conn.execute(f"GRANT {CLIENT_ROLE} TO CURRENT_USER")
    await conn.execute(f'GRANT USAGE ON SCHEMA "{schema_name}" TO {CLIENT_ROLE}')
    await conn.execute(f"GRANT SELECT ON {', '.join(_terminal_relations())} TO {CLIENT_ROLE}")
    for statement in RAISE_FUNCTIONS_SQL:
        await conn.execute(statement)


@dataclass(frozen=True)
class _SeededColumn:
    """One column of a built-in table the seed registers."""

    name: str
    data_type: str
    is_primary_key: bool
    description: str | None


@dataclass(frozen=True)
class _SeededTable:
    """One built-in table the seed registers (meta, ontology, ops), with its columns."""

    domain_id: str
    table_name: str
    description: str | None
    visible_to: tuple[str, ...]
    columns: tuple[_SeededColumn, ...]


def _seeded_table(
    domain_id: str,
    tbl: str,
    cols: list[dict],
    pk_cols: set[str],
    visible_to: tuple[str, ...],
) -> _SeededTable:
    """``tbl`` as the seed registers it: its reflected ``cols``, keyed by ``pk_cols``, each column
    described by the platform's text (:mod:`provisa.api._catalog_descriptions`)."""
    return _SeededTable(
        domain_id=domain_id,
        table_name=tbl,
        description=_TBL_DESC[tbl],
        visible_to=visible_to,
        columns=tuple(
            _SeededColumn(
                name=col["column_name"],
                data_type=col["data_type"],
                is_primary_key=col["column_name"] in pk_cols,
                description=_COL_DESC[tbl].get(col["column_name"]),
            )
            for col in cols
        ),
    )


def _admin_view_table(
    domain_id: str,
    tbl: str,
    *,
    base_table: str | None,
    view_name: str,
    reflected: dict[str, list[dict]],
) -> _SeededTable:
    """One of the control plane's own views as table ``tbl`` of a system schema (meta, ontology):
    its columns are the view's, its primary key the base table's it restates (a view restating
    none, ontology._axioms, is keyed by its own id). ``reflected`` holds the columns of both
    relations, read with every other view of the schema (:func:`_reflect_admin_views`)."""
    pk_cols = (
        {"id"}
        if base_table is None
        else {c["column_name"] for c in reflected[base_table] if c["is_primary_key"]}
    )
    # REQ-2154: the grant to Viewer the catalog hangs on (inheritance.expand_meta_grants).
    return _seeded_table(domain_id, tbl, reflected[view_name], pk_cols, (VIEWER_ROLE,))


def _filled_description(column: Any, seeded: Any) -> Any:
    """A blank description filled with the seeded text, an edited one left (as
    :func:`_keep_edited_description`), as an expression over a bound ``seeded`` that may be NULL:
    then the description is left as it is."""
    return _sa_func.coalesce(_sa_func.nullif(column, ""), seeded, column)


async def _register_seeded_tables(
    conn: "Connection",
    source_id: str,
    schema_name: str,
    tables: list[_SeededTable],
    *,
    prune_columns: bool,
) -> None:
    """REQ-2006: register ``tables`` under ``source_id``/``schema_name`` as a set, in a fixed number
    of statements whatever their number: each table's row and each column's, inserted when absent;
    a held row keeps what it holds but its domain and a blank description, filled with the seeded
    text (an edited one is kept, :func:`_keep_edited_description`); with ``prune_columns``, a held
    column a table no longer has is removed.

    Written a row at a time, the meta domain's few hundred views and their thousands of columns
    were an UPDATE, a SAVEPOINT and an INSERT each: on cloud, 42 s of a demo template's cold boot,
    every template booting at once after a reset. The seed holds its schema's lock
    (:func:`_seed_lock_key`), so no other writer races these rows."""
    if not tables:
        return
    rt = _registered_tables_t
    tc = _table_columns_t
    names = [t.table_name for t in tables]

    async def _held_tables() -> dict[str, Any]:
        rows = await conn.execute_core(
            select(rt.c.id, rt.c.table_name, rt.c.domain_id, rt.c.description).where(
                rt.c.source_id == source_id,
                rt.c.schema_name == schema_name,
                rt.c.table_name.in_(names),
            )
        )
        return {row.table_name: row for row in rows.all()}

    async with conn.transaction():  # one commit for the whole set
        held = await _held_tables()
        await conn.execute_core_many(
            _insert(rt),
            [
                {
                    "source_id": source_id,
                    "domain_id": t.domain_id,
                    "schema_name": schema_name,
                    "table_name": t.table_name,
                    "description": t.description,
                }
                for t in tables
                if t.table_name not in held
            ],
        )
        await conn.execute_core_many(
            update(rt)
            .where(rt.c.id == bindparam("b_id"))
            .values(
                domain_id=bindparam("b_domain"),
                description=_filled_description(
                    rt.c.description, bindparam("b_desc", type_=String)
                ),
            ),
            [
                {"b_id": row.id, "b_domain": t.domain_id, "b_desc": t.description}
                for t in tables
                if (row := held.get(t.table_name)) is not None
                and (row.domain_id != t.domain_id or _blank_filled(row.description, t.description))
            ],
        )
        ids = {name: row.id for name, row in (await _held_tables()).items()}
        missing = sorted(set(names) - set(ids))
        if missing:
            raise RuntimeError(f"{schema_name}: {', '.join(missing)} not registered by the seed")
        held_columns: dict[tuple[int, str], str | None] = {
            (row.table_id, row.column_name): row.description
            for row in (
                await conn.execute_core(
                    select(tc.c.table_id, tc.c.column_name, tc.c.description).where(
                        tc.c.table_id.in_(list(ids.values()))
                    )
                )
            ).all()
        }
        wanted = {(ids[t.table_name], c.name): (t, c) for t in tables for c in t.columns}
        if prune_columns:
            await conn.execute_core_many(
                _delete(tc).where(
                    tc.c.table_id == bindparam("b_table"), tc.c.column_name == bindparam("b_column")
                ),
                [
                    {"b_table": table_id, "b_column": column}
                    for table_id, column in held_columns
                    if (table_id, column) not in wanted
                ],
            )
        await conn.execute_core_many(
            _insert(tc),
            [
                {
                    "table_id": table_id,
                    "domain_id": t.domain_id,
                    "column_name": c.name,
                    "visible_to": list(t.visible_to),
                    "data_type": c.data_type,
                    "is_primary_key": c.is_primary_key,
                    "description": c.description,
                }
                for (table_id, _), (t, c) in wanted.items()
                if (table_id, c.name) not in held_columns
            ],
        )
        await conn.execute_core_many(
            update(tc)
            .where(tc.c.table_id == bindparam("b_table"), tc.c.column_name == bindparam("b_column"))
            .values(description=bindparam("b_desc")),
            [
                {"b_table": table_id, "b_column": c.name, "b_desc": c.description}
                for (table_id, _), (_t, c) in wanted.items()
                if (table_id, c.name) in held_columns
                and _blank_filled(held_columns[(table_id, c.name)], c.description)
            ],
        )


def _blank_filled(held: str | None, seeded: str | None) -> bool:
    """Whether a held description is blank and the seed has text for it."""
    return seeded is not None and not held


async def _reflect_admin_views(
    conn: "Connection", schema_name: str, relations: dict[str, str | None]
) -> dict[str, list[dict]]:
    """The columns of a system schema's registered views and of the tables they restate
    (``relations``: view name to base table), read in one pass. A reflection per relation repeated
    the catalog-wide lookups every reflection makes, once per relation: with the meta schema's
    pg_catalog-shaped views (REQ-2190) that was hundreds of catalog scans on every boot, and the
    deploy's health check timed out on them."""
    from sqlalchemy.exc import NoSuchTableError

    names = [*relations, *(base for base in relations.values() if base is not None)]
    reflected = await conn.reflect_columns_many(names, schema=schema_name)
    missing = sorted(set(names) - set(reflected))
    if missing:
        raise NoSuchTableError(f"{schema_name}: {', '.join(missing)}")
    return reflected


async def _seed_ontology_domain(
    conn: "Connection", org_id: str = "default", env: str | None = None, *, views_made: bool = False
) -> None:  # REQ-2163
    """Register the glossary's definition views as the ontology system schema's tables
    (idempotent), as :func:`_seed_meta_domain` registers meta's. The Class tables generated from
    the glossary are the schema's too, and are not written here. ``views_made``: the views are
    there already (:func:`_make_built_in_views`)."""
    schema_name = org_schema(org_id, env)
    if not views_made:
        for ddl in ONTOLOGY_TABLE_VIEWS.values():
            await _seed_view(conn, ddl)
    await _drop_sibling_environment_registrations(conn, ONTOLOGY_DOMAIN_ID, org_id, schema_name)
    reflected = await _reflect_admin_views(
        conn,
        schema_name,
        {ONTOLOGY_TABLE_ALIAS[tbl]: ONTOLOGY_BASE_TABLE[tbl] for tbl in ONTOLOGY_TABLES},
    )
    await _register_seeded_tables(
        conn,
        "provisa-admin",
        schema_name,
        [
            _admin_view_table(
                ONTOLOGY_DOMAIN_ID,
                tbl,
                base_table=ONTOLOGY_BASE_TABLE[tbl],
                view_name=ONTOLOGY_TABLE_ALIAS[tbl],
                reflected=reflected,
            )
            for tbl in ONTOLOGY_TABLES
        ],
        prune_columns=True,
    )


async def _seed_meta_domain(
    conn: "Connection", org_id: str = "default", env: str | None = None, *, views_made: bool = False
) -> None:  # REQ-012, REQ-016, REQ-695
    """Register admin tables in the built-in meta domain (idempotent).

    REQ-1488: the schema is the ENVIRONMENT's, not the org's. This seed runs once per runtime, and
    a branch's runtime is scoped to its own schema — naming ``org_<id>`` here registered the
    branch's meta tables at prod's address, next to the branch's own copies of the same rows, and
    every request to that runtime then failed the (domain, table) uniqueness assertion.

    ``views_made``: the views are there already (:func:`_make_built_in_views`).
    """
    schema_name = org_schema(org_id, env)
    if not views_made:
        for ddl in _META_TABLE_VIEWS.values():
            await _seed_view(conn, ddl)

    await _drop_sibling_environment_registrations(conn, "meta", org_id, schema_name)

    # Remove any stale view-named entries left by older code versions.
    for view_name in _META_TABLE_ALIAS.values():
        await _table_repo.remove_registrations(
            conn,
            _registered_tables_t.c.source_id == "provisa-admin",
            _registered_tables_t.c.schema_name == schema_name,
            _registered_tables_t.c.table_name == view_name,
        )

    # REQ-2163: meta's tables are a SET this seed declares, as ops's are (_seed_ops_pg), and a
    # table an older build declared is retired with what refers to it. The glossary's moved to
    # ontology, and its kept meta registrations kept their relationships beside the new ones: two
    # `glossaryRefs` fields on registered_tables, and the schema build refused (J627). The root
    # org's registry view is meta's too, written by seed_org_registry_view, not here.
    from provisa.core.org_registry_view import VIEW_NAME as _ORG_REGISTRY_VIEW

    await _table_repo.remove_registrations(
        conn,
        _registered_tables_t.c.source_id == "provisa-admin",
        _registered_tables_t.c.domain_id == "meta",
        _registered_tables_t.c.schema_name == schema_name,
        _registered_tables_t.c.table_name.not_in([*_META_TABLES, _ORG_REGISTRY_VIEW]),
    )

    # A computed view restates no table of its own name (META_COMPUTED_VIEWS).
    base_of = {tbl: None if tbl in META_COMPUTED_VIEWS else tbl for tbl in _META_TABLES}
    reflected = await _reflect_admin_views(
        conn, schema_name, {_META_TABLE_ALIAS.get(tbl, tbl): base_of[tbl] for tbl in _META_TABLES}
    )
    await _register_seeded_tables(
        conn,
        "provisa-admin",
        schema_name,
        [
            _admin_view_table(
                "meta",
                tbl,
                base_table=base_of[tbl],
                view_name=_META_TABLE_ALIAS.get(tbl, tbl),
                reflected=reflected,
            )
            for tbl in _META_TABLES
        ],
        prune_columns=True,
    )

    # Register registered_tables → table_columns relationship (table_id FK)
    _rt_id = (
        await conn.execute_core(
            select(_registered_tables_t.c.id).where(
                _registered_tables_t.c.source_id == "provisa-admin",
                _registered_tables_t.c.table_name == "registered_tables",
            )
        )
    ).scalar()
    _tc_id = (
        await conn.execute_core(
            select(_registered_tables_t.c.id).where(
                _registered_tables_t.c.source_id == "provisa-admin",
                _registered_tables_t.c.table_name == "table_columns",
            )
        )
    ).scalar()
    if _rt_id is not None and _tc_id is not None:
        from provisa.core.repositories import relationship as _relationship_repo

        await _relationship_repo.seed(
            conn,
            {
                "id": "meta:registered_tables:table_columns",
                "source_table_id": _rt_id,
                "target_table_id": _tc_id,
                "source_column": "id",
                "target_column": "table_id",
                "cardinality": "one-to-many",
                "via_table_id": None,
            },
            [],
        )


async def _seed_ops_domain(
    conn: "Connection", org_id: str = "default", env: str | None = None, *, views_made: bool = False
) -> None:  # REQ-884
    """Expose internal operational logs (query_audit_log, …) as first-class tables in
    the built-in ``ops`` domain, reusing the meta-domain view+seed mechanism.

    Each internal log gets a curated view (safe columns only — the encrypted
    ``query_text_enc`` is excluded per REQ-689) registered under source
    ``provisa-admin`` / domain ``ops``, so it routes through the same role + domain
    access control as any business table. Adding another log is a registry entry in
    ``_OPS_LOG_TABLE_VIEWS`` — not a new subsystem.

    REQ-1386: also creates and registers the management report views
    (``_OPS_REPORT_VIEWS``) on the same path — always seeded on install, not demo
    data. The ops domain is a system domain, exempt from the REQ-609 steward gate
    (REQ-2219, amended 2026-11-23), so no steward is seeded for it.

    ``views_made``: the views are there already (:func:`_make_built_in_views`)."""
    schema_name = org_schema(org_id, env)  # REQ-1488: the environment's schema, not the org's
    await _drop_sibling_environment_registrations(conn, "ops", org_id, schema_name)
    if not views_made:
        for ddl in _OPS_LOG_TABLE_VIEWS.values():
            await _seed_view(conn, ddl)

    # REQ-1386: management report views. The unnest spine first (the report views
    # reference it), then each report view, registered like any ops table.
    if not views_made:
        await _seed_view(conn, _ops_table_usage_ddl())
        for ddl in _OPS_REPORT_VIEWS.values():
            await _seed_view(conn, ddl)
    # PKs from each log's physical table; exposed columns from its curated view. Every relation
    # read in one pass (_reflect_admin_views).
    reflected = await _reflect_admin_views(
        conn,
        schema_name,
        {
            **{
                view: _OPS_LOG_BASE_TABLE.get(tbl, tbl)
                for tbl, view in _OPS_LOG_TABLE_ALIAS.items()
            },
            **dict.fromkeys(_OPS_REPORT_VIEWS),
        },
    )
    # org_admin stewards ops and reads it by this grant (REQ-1386).
    stewards = ("org_admin",)
    await _register_seeded_tables(
        conn,
        "provisa-admin",
        schema_name,
        [
            *(
                _seeded_table(
                    "ops",
                    tbl,
                    reflected[view],
                    {
                        c["column_name"]
                        for c in reflected[_OPS_LOG_BASE_TABLE.get(tbl, tbl)]
                        if c["is_primary_key"]
                    },
                    stewards,
                )
                for tbl, view in _OPS_LOG_TABLE_ALIAS.items()
            ),
            # Every report view exposes ``id`` as its primary key.
            *(
                _seeded_table("ops", view, reflected[view], {"id"}, stewards)
                for view in _OPS_REPORT_VIEWS
            ),
        ],
        prune_columns=True,
    )


async def _ensure_ops_steward_grant(conn: "Connection") -> None:  # REQ-1386, REQ-1608
    """Give the ops stewards (``org_admin``, ``sandbox``) read access to every ops column.

    The two ops seeds insert their columns once (``update_columns=[]``) so a later grant made
    through the admin UI survives a restart. That also means a column first written without the
    steward grant keeps it forever, and a column granted to no role is in no role's schema
    (REQ-2154) -- the report's ``ops.<table>`` reference then reaches the engine unrewritten. This
    adds the stewards to any ops column missing them and touches nothing else, so grants to other
    roles are preserved.

    ``sandbox`` is included so its illustration of admin capabilities (REQ-1608) covers ops the
    same as a real org_admin's would; it is otherwise a read-only, capability-denylisted role
    (REQ-1597) and this grant does not change that.
    """
    rows = (
        await conn.execute_core(
            select(_table_columns_t.c.id, _table_columns_t.c.visible_to)
            .select_from(
                _table_columns_t.join(
                    _registered_tables_t, _table_columns_t.c.table_id == _registered_tables_t.c.id
                )
            )
            .where(_registered_tables_t.c.domain_id == "ops")
        )
    ).all()
    # REQ-2006: one statement for every column, however many lack the grant.
    await conn.execute_core_many(
        update(_table_columns_t)
        .where(_table_columns_t.c.id == bindparam("b_id"))
        .values(visible_to=bindparam("b_visible_to", type_=_table_columns_t.c.visible_to.type)),
        [
            # List membership, not a role-id comparison: this constructs the grant the ops
            # stewards must hold (REQ-1337 forbids a role id in a GATE, not in a grant being
            # written). A list, not a set, keeps the appended order deterministic across runs.
            {"b_id": col_id, "b_visible_to": [*visible_to, *missing]}
            for col_id, visible_to in rows
            if (missing := [s for s in ("org_admin", "sandbox") if s not in visible_to])
        ],
    )


#: Relationship ids only the seed writes: every other id is a modeller's.
_SEEDED_ID_PREFIXES = ("meta", "ontology")


async def _seed_meta_relationships(conn: "Connection") -> None:
    """Seed the meta/ops relationship rows (idempotent, runs after both seeds).

    One loop for both edge shapes: an FK/PK-backed edge and a junction-backed one (REQ-1586) are
    the same ``relationships`` row, differing only in whether the via_* columns are filled, so the
    glossary's edges go in the same way a modeller-declared junction does.
    """
    from provisa.api._meta_seed import (
        RELATIONSHIP_SEED_COLUMNS,
        meta_relationship_seed_rows,
        seed_relationship_id_prefixes,
        undeclared_seed_relationship_ids,
    )
    from provisa.core.repositories import relationship as _relationship_repo
    from provisa.core.repositories.integrity import ObjectRef, remove_parts

    # R510: the seed's relationships are a SET it declares, as meta's tables are
    # (_seed_meta_domain). An edge whose id changed between versions left its old row holding the
    # edge's (source_table_id, alias), and the new id's insert was refused
    # (relationships_source_alias_unique): the boot stopped. The rows are the seed's own, never a
    # person's, so the ones it no longer declares are removed (as the table seed removes its
    # tables), not retired: a retired row keeps its alias and would refuse the insert the same.
    held = (
        await conn.execute_core(
            select(_relationships_t.c.id).where(
                _sa_or(
                    *(
                        _relationships_t.c.id.startswith(p, autoescape=True)
                        for p in seed_relationship_id_prefixes()
                    )
                )
            )
        )
    ).scalars()
    # REQ-2248 (amended 2026-11-15): a startup seed may delete Provisa's own built-in rows
    # that it no longer declares; they are not a person's objects.
    for stale_id in undeclared_seed_relationship_ids(held):
        await remove_parts(conn, ObjectRef("relationship", stale_id))
        await _relationship_repo.remove_where(conn, _relationships_t.c.id == stale_id)

    # Every registered table's id read once, not three reads an edge (REQ-2006). The lowest id
    # of a name, as the read of one row per edge took the first.
    _ids: dict[tuple[str, str], int] = {}
    for _row in (
        await conn.execute_core(
            select(
                _registered_tables_t.c.source_id,
                _registered_tables_t.c.table_name,
                _registered_tables_t.c.id,
            ).order_by(_registered_tables_t.c.id)
        )
    ).all():
        _ids.setdefault((_row.source_id, _row.table_name), _row.id)

    async def _table_id(source_id: str, table_name: str) -> int | None:
        return _ids.get((source_id, table_name))

    _rows = meta_relationship_seed_rows()
    # A seeded edge the code no longer declares is removed: left behind, its field name collides
    # with the edge that replaced it, and the model cannot be served.
    _declared = [_cols["id"] for *_, _cols in _rows]
    await _relationship_repo.remove_where(
        conn,
        _sa_or(*(_relationships_t.c.id.like(f"{_p}:%") for _p in _SEEDED_ID_PREFIXES)),
        _relationships_t.c.id.not_in(_declared),
    )
    for (_src_source, _src_table), (
        _tgt_source,
        _tgt_table,
    ), _via_table, _cols in _rows:
        _src_id = await _table_id(_src_source, _src_table)
        _tgt_id = await _table_id(_tgt_source, _tgt_table)
        # The junction lives in the same control-plane source as the endpoints it joins.
        _via_id = None if _via_table is None else await _table_id(_src_source, _via_table)
        # Empty cross join in the former INSERT...SELECT produced no row; mirror that skip. A
        # declared junction that is not registered yet has no edge to seed either.
        if _src_id is None or _tgt_id is None or (_via_table is not None and _via_id is None):
            continue
        await _relationship_repo.seed(
            conn,
            {
                **_cols,
                "source_table_id": _src_id,
                "target_table_id": _tgt_id,
                "via_table_id": _via_id,
            },
            list(RELATIONSHIP_SEED_COLUMNS),
        )


async def _compute_and_store_clusters(conn: "Connection") -> int:  # REQ-510
    """Run Louvain on the schema graph and write l1/l2/l3_cluster onto registered_tables."""
    from provisa.schema_clusters import compute_clusters

    rows = (await conn.execute_core(select(_registered_tables_t.c.id))).fetchall()
    table_ids = [r[0] for r in rows]

    rel_rows = (
        await conn.execute_core(
            select(
                _relationships_t.c.source_table_id,
                _relationships_t.c.target_table_id,
            ).where(
                _relationships_t.c.source_table_id.is_not(None),
                _relationships_t.c.target_table_id.is_not(None),
            )
        )
    ).fetchall()
    edges = [(r[0], r[1]) for r in rel_rows]

    if not table_ids:
        return 0

    clusters = compute_clusters(table_ids, edges)

    for tid, (l1, l2, l3) in clusters.items():
        await conn.execute_core(
            update(_registered_tables_t)
            .where(_registered_tables_t.c.id == tid)
            .values(
                l1_cluster=l1,
                l2_cluster=l2,
                l3_cluster=l3,
                clusters_computed_at=_sa_func.now(),
            )
        )
    return len(clusters)


async def _seed_ops_pg(conn: "Connection") -> None:  # REQ-016
    """Register ops tables/views in PG registered_tables + table_columns (idempotent).

    The rows point at ``provisa-otel`` / schema ``signals``: the tables the engine reads at
    ``otel.signals.<table>`` (EngineBackend.landed_signals) -- every one on Trino's ``otel``
    Iceberg catalog, the traces a native engine lands itself (REQ-862) -- and the ops views over
    them. A table the engine does not read is not registered: it would advertise an unreachable
    label, and an unlabeled Cypher ``MATCH (n)``, which unions every label, compiled ``FROM
    "otel"."signals".<table>`` and failed the whole query. This seed is the only writer of those
    rows, so it removes every one the engine does not read -- a deployment re-pinned from Trino
    to a native engine carries them forward otherwise."""
    landed = state.federation_engine.landed_signals
    kept = [*landed, *(view_name for view_name, _, _ in _OPS_VIEWS)] if landed else []
    await _table_repo.remove_registrations(
        conn,
        _registered_tables_t.c.source_id == "provisa-otel",
        _registered_tables_t.c.table_name.not_in(kept),
    )
    if not landed:
        return

    # org_admin stewards ops and reads it by this grant, as the ops-domain views are (REQ-1386); a
    # column granted to no role is in no role's context.
    stewards = ("org_admin",)
    await _register_seeded_tables(
        conn,
        "provisa-otel",
        "signals",
        [
            *(
                _seeded_table(
                    "ops",
                    tbl_name,
                    [{"column_name": n, "data_type": t} for n, t, _ in cols],
                    {n for n, _, is_pk in cols if is_pk},
                    stewards,
                )
                for tbl_name, cols in _OPS_TABLES.items()
                if tbl_name in landed
            ),
            *(
                _seeded_table(
                    "ops",
                    view_name,
                    [{"column_name": n, "data_type": t} for n, t, _ in cols],
                    {n for n, _, is_pk in cols if is_pk},
                    stewards,
                )
                for view_name, cols, _ in _OPS_VIEWS
            ),
        ],
        prune_columns=False,
    )


# The URL each control plane's engine was built from, by plane.
_PLANE_URLS: dict[str, str] = {}


def _plane_engine(plane: str, previous: Any, url: str, *, pool_size: int, max_overflow: int) -> Any:
    """The engine for a control plane at ``url``. The bring-up runs again when a config is
    re-applied (the settings and setup routers call ``_load_and_build``): a plane still at the
    same url keeps the engine it has, since every handle the process built over it -- the live
    engine's, the build runner's, the event processors' -- would otherwise be left holding a pool
    nothing closes. A plane at another url gets a new engine and the one it replaces is
    disposed."""
    if previous is not None and _PLANE_URLS.get(plane) == url:
        return previous
    if previous is not None:
        previous.dispose()
    engine = create_engine_from_url(url, pool_size=pool_size, max_overflow=max_overflow)
    _PLANE_URLS[plane] = url
    return engine


async def _init_control_planes(
    config_path: str | None,
    initialise: bool = True,
) -> tuple[str, int, str, str, str]:  # REQ-057, REQ-837
    """Bring up both control planes from config and init tenant schema + audit.

    ``initialise=False`` (REQ-1900) is a worker whose launch has already created the schemas
    (see ``provisa.core.boot_lock``): it builds this process's pools and runs no DDL.

    Returns the tenant DB connection parts (host, port, database, user) for the
    engine self-catalog. All connection details come from the config layer
    (``control_plane``), which is the only place the environment is read — both
    planes are driven purely by SQLAlchemy, each by its own URI."""
    from provisa.core.config_loader import load_control_plane

    cp = load_control_plane(config_path)
    org_id = cp.resolved_org_id()
    state.org_id = org_id

    # Tenant plane: schema-scoped to ``org_<id>`` via search_path (the tenant-scope
    # mechanism). Platform plane (bring_up_platform): global registry + billing,
    # never org-scoped. Two independent engines, each its own SQLAlchemy URI.
    tenant_engine = _plane_engine(
        "tenant",
        state.tenant_engine,
        cp.resolved_tenant_url(),
        pool_size=cp.pool_max,
        max_overflow=cp.max_overflow,
    )
    # REQ-1316: every later org runtime reuses THIS engine (see build_org_runtime) — one tenant
    # pool for the whole process, orgs separated by the per-checkout search_path.
    state.tenant_engine = tenant_engine
    from provisa.core.environments import PROD, org_schema
    from provisa.core.model_change import ModelPlane

    from provisa.core.region_stores import open_org_stores

    state.model_db, state.tenant_db, state.record_db = open_org_stores(
        org_schema(org_id, PROD), ModelPlane(org_id, PROD), model_engine=tenant_engine
    )
    from provisa.api import graph_session_cache

    # REQ-1922: with platform regions the state handle is bound once the model names its store
    # (app._bind_region_stores, which starts the listening there); without, it is bound here.
    if state.tenant_db is not None:
        graph_session_cache.listen(state.tenant_db)
    state.admin_db = await bring_up_platform(
        _plane_engine(
            "platform",
            state.admin_db.engine if state.admin_db is not None else None,
            cp.resolved_platform_url(),
            pool_size=cp.pool_max,
            max_overflow=max(cp.pool_max - cp.pool_min, 0),
        ),
        org_id=org_id,
        initialise=initialise,
    )
    # REQ-1916/1922: the platform state store, in the platform database, behind its own handle.
    from provisa.core.database import Database

    state.platform_state_db = Database(
        state.admin_db.engine, name="platform-state", holds="platform_state"
    )
    # REQ-1900: settings changed through the admin API are rows in this control plane; every
    # reader in this process resolves them from it (provisa/core/deployment_settings.py).
    from provisa.core import deployment_settings

    deployment_settings.bind(state.admin_db)
    # REQ-2087: the deployment's redaction rules, from the plane just bound; and every logging
    # handler configured so far (stdout, uvicorn's) redacts what it writes.
    from provisa.api.redaction_load import load_deployment_rules
    from provisa.observability.redaction_otel import install_on_every_handler

    await load_deployment_rules()
    install_on_every_handler()
    # REQ-1524: every environment's position and drift are rows of the platform plane, so from
    # here a model change is committed to its environment's branch.
    from provisa.core import model_change

    from provisa.core.env_deploy import PROJECTED
    from provisa.core.env_repo import write_through

    model_change.attach(
        state.admin_db,
        commit=write_through,
        projected=PROJECTED,
        # REQ-697: a single-tenant deployment names no org in a URI; the tenancy is read when a
        # change commits, since the config that states it is parsed after this attach.
        uri_org=lambda org_id: org_id if state.multitenancy else None,
    )

    # schema.sql ships in the wheel (pyproject package-data). It is REQUIRED: the PG path runs it
    # verbatim, and on SQLite its presence gates the portable create_all bootstrap. A missing file
    # means a broken package — fail loud here rather than start with an empty control plane (the
    # native runtime once shipped without it and crashed later with "no such table: sources").
    schema_sql_path = Path(__file__).parent.parent / "core" / "schema.sql"
    if not schema_sql_path.exists():
        raise RuntimeError(f"control-plane schema.sql missing from the package: {schema_sql_path}")
    if initialise:
        # The org's schema in the control plane's tenant database, which holds its model. With
        # platform regions its state and record stores are laid out once the model names them
        # (provisa/core/region_stores.py).
        await init_schema(state.model_db, schema_sql_path.read_text(), org_id=org_id)

        from provisa.audit.query_log import init_audit_schema

        await init_audit_schema(state.model_db, org_id=org_id)

    host, port, database, username, _pw = cp.tenant_parts()
    # Every backend identifies a database (a PG database name, a SQLite file path, …).
    # Host/user are backend-specific and validated at connect time, not asserted here.
    assert database, "control_plane.tenant_url must specify a database"
    return host or "", port, database, username or "", _pw or ""


async def record_engine_endpoint() -> None:
    """provisa-otel's host and port, the coordinator's address, written once the boot's background
    wake has given the coordinator one (engine_wake.finish_boot_wake). The boot's seed runs before
    that wake completes and leaves the two columns as the last wake wrote them
    (``engine_addressable=False``); this is the write the seed would have made. Run bound to the
    deployment's own org."""
    from provisa.federation.engine import configured_engine_endpoint

    host, port = configured_engine_endpoint()
    assert state.model_db is not None
    async with state.model_db.acquire() as conn:
        await conn.execute_core(
            update(_sources_t).where(_sources_t.c.id == "provisa-otel").values(host=host, port=port)
        )


async def _seed_built_in_sources(  # REQ-012, REQ-016, REQ-510
    pg_host: str,
    pg_port: int,
    pg_database: str,
    pg_user: str,
    *,
    org_id: str,
    env: str | None = None,
    engine_addressable: bool = True,
    cloned: bool = False,
    provisioned: bool = False,
) -> None:
    """Seed provisa-admin, provisa-otel, and __derived__ source rows; seed meta domain and ops; compute clusters.

    The provisa-admin source is the control-plane self-catalog; its ``type``/``dialect`` follow the
    control plane's actual backend (``postgresql`` for PG, ``sqlite`` for the file-based demo).

    ``org_id`` scopes the seeded meta/ops domain rows to the org being built (REQ-1266): the boot
    passes the deployment org's id, the per-org builder the new org's, so meta/ops belong to the
    org named and never to another.

    ``engine_addressable=False`` (REQ-1619) says the coordinator has no address this boot, because
    the shard could not be allocated. The only thing that reads it is provisa-otel's recorded
    host/port, so those two columns are left as the last boot wrote them rather than the seed
    inventing an address: everything the seed exists for — the source rows, the meta domain, ops —
    is control-plane state and is written either way.

    ``cloned`` (REQ-2006): the org's model was cloned a moment ago from an org this seed ran on in
    this release (a demo sandbox from its template), every row this seed writes with it, rebased
    onto the org's own schema (env_copy._rebase). Only what a schema holds of its own is made: the
    built-in views those rows register, and the catalog client's grants on them.

    ``provisioned``: the org's schema was created a moment ago, in this process, and holds none of
    the built-in views (a demo template's, built anew): they are made as one script
    (:func:`_make_built_in_views`), and the domain seeds register them."""
    assert state.model_db is not None
    if cloned:
        async with state.model_db.acquire() as _conn:
            async with _conn.advisory_lock(_seed_lock_key(org_id, env)):
                await _make_built_in_views(_conn)
                await _seed_catalog_client(_conn, org_schema(org_id, env))  # REQ-2190
        return
    cp_dialect = state.model_db.dialect
    from provisa.federation.engine import configured_engine_endpoint

    engine_endpoint = configured_engine_endpoint() if engine_addressable else None
    # Every column below except `description` is derived from the deployment itself — the control
    # plane's backend and address, the configured engine's name and endpoint — so it is the boot's
    # answer that is authoritative, not whatever a previous boot wrote. Leaving them out of
    # `update_columns` (as this did) pinned the bootstrap org to the deployment it was FIRST
    # started as: re-pinning PROVISA_ENGINE from duckdb to trino left `__derived__.type` and
    # `provisa-otel.dialect` reading duckdb, while an org created after the re-pin read trino — one
    # shared engine described two ways. `description` stays excluded on purpose: it is
    # user-editable, and the set_extra coalesce below restores the seed text only when it is blank.
    _DERIVED_FROM_DEPLOYMENT = ["type", "host", "port", "database", "username", "dialect"]

    async with state.model_db.acquire() as _conn:
        _admin_desc = (
            "Provisa internal administration database — stores source registrations, table "
            "metadata, relationships, roles, and governance configuration"
        )
        await _conn.upsert(
            _sources_t,
            {
                "id": "provisa-admin",
                "type": cp_dialect,
                "host": pg_host or "",
                "port": pg_port,
                "database": pg_database,
                "username": pg_user or "",
                "dialect": cp_dialect,
                "description": _admin_desc,
                "is_system": True,
            },
            index_elements=["id"],
            update_columns=[*_DERIVED_FROM_DEPLOYMENT, "is_system"],
            set_extra={
                "description": _sa_func.coalesce(
                    _sa_func.nullif(_sources_t.c.description, ""), _admin_desc
                )
            },
        )
        _engine_name = state.federation_engine.name
        _otel_desc = (
            "Observability telemetry store — OpenTelemetry spans and traces collected from "
            "Provisa query execution, used for performance monitoring and query analytics"
        )
        _otel_row: dict[str, Any] = {
            "id": "provisa-otel",
            "type": "iceberg",
            "database": "otel",
            "username": "provisa",
            "dialect": _engine_name,
            "description": _otel_desc,
            "is_system": True,
        }
        if engine_endpoint is not None:
            _otel_row["host"], _otel_row["port"] = engine_endpoint
        # REQ-1619: an address the boot does not have is not a column it can update — naming it in
        # update_columns without supplying it is an update of a value this statement never wrote.
        _otel_update = [*(c for c in _DERIVED_FROM_DEPLOYMENT if c in _otel_row), "is_system"]
        await _conn.upsert(
            _sources_t,
            _otel_row,
            index_elements=["id"],
            update_columns=_otel_update,
            set_extra={
                "description": _sa_func.coalesce(
                    _sa_func.nullif(_sources_t.c.description, ""), _otel_desc
                )
            },
        )
        await _conn.upsert(
            _sources_t,
            {
                "id": DERIVED_SOURCE_ID,
                # REQ-2251: typed as a source type with a descriptor, never by the engine's name.
                "type": SourceType.derived.value,
                "description": (
                    "Provisa-managed virtual views — cross-source SQL views defined and "
                    "published by the data team as governed data products"
                ),
                "is_system": True,
            },
            index_elements=["id"],
            # `type` alone: the sentinel has no address of its own, so the rest of
            # _DERIVED_FROM_DEPLOYMENT is not in the inserted row and naming it here would be
            # an update of a value this statement never supplies.
            update_columns=["type", "is_system"],
        )
        # The virtual-views sentinel was renamed __provisa__ -> __derived__ (REQ-1328). The
        # rename only changed what this seed writes, so every schema seeded before it still
        # carries the retired id: it is not in _SYSTEM_SOURCE_IDS, so replace-mode cleanup
        # would drop it, but a patch deploy never runs that cleanup and an org schema cloned
        # from one of those carries it forward. It surfaces on the Sources screen as a source
        # the deployment has no engine for, stamped with whatever federation engine was
        # configured the last time it was written. Nothing registers tables against it — this
        # seed is the only writer either id ever had — so retiring the row here is the rename
        # finishing, not a data migration.
        await _source_repo.remove_where(_conn, _sources_t.c.id == "__provisa__")
        # REQ-1900: `--workers N` runs this whole boot sequence in N processes concurrently
        # against the SAME control-plane Postgres, each with its own connection/session. Every
        # step below (view DDL, then reflect_columns on that same view to register its columns)
        # is autocommit-per-statement (Connection._commit_if_autocommit), so a peer worker's
        # concurrent DDL on the SAME view can commit — or transiently rebuild it — in the tiny
        # window between one worker's own CREATE and its own reflect, since Postgres catalog
        # visibility is a property of the OTHER session's DDL, not this session's ordering.
        # Confirmed live under `--workers 8`: `sqlalchemy.exc.NoSuchTableError` on
        # `org_default.usage_ranking`/`org_default.pii_access` from exactly this reflect step.
        # A session advisory lock, one per schema (_seed_lock_key), serializes the whole phase
        # across every worker regardless of the exact interleaving — only one worker's pass ever runs at a time, so by the time any
        # OTHER worker's turn starts, every view this phase creates is fully committed and stable;
        # every worker's own pass is already idempotent (CREATE OR REPLACE VIEW, upserts), so a
        # later worker's now-serialized pass is just a fast no-op confirmation. Session-scoped
        # (`pg_advisory_lock`, unlocked in `finally`), not `pg_advisory_xact_lock`, because these
        # statements autocommit individually rather than running inside one wrapping transaction.
        # Sqlite (the embedded demo tier) has no multi-worker story and no advisory-lock function.
        # The lock is held on a session of its own on the server (Connection.advisory_lock), so it
        # spans these autocommitting statements even behind a transaction-pooling PgBouncer.
        async with _conn.advisory_lock(_seed_lock_key(org_id, env)):
            clock = _SeedClock(org_id)
            await _seed_tag_param_values(_conn)  # REQ-1467
            if provisioned:
                await _make_built_in_views(_conn)
                clock.mark("built-in views")
            await _seed_meta_domain(_conn, org_id=org_id, env=env, views_made=provisioned)
            clock.mark("meta domain")
            await _seed_ontology_domain(  # REQ-2163
                _conn, org_id=org_id, env=env, views_made=provisioned
            )
            clock.mark("ontology domain")
            await _seed_ops_pg(_conn)
            await _seed_ops_domain(_conn, org_id=org_id, env=env, views_made=provisioned)  # REQ-884
            clock.mark("ops domain")
            await _seed_catalog_client(_conn, org_schema(org_id, env))  # REQ-2190
            clock.mark("catalog client")
            await _ensure_ops_steward_grant(_conn)  # REQ-1386
            await _seed_meta_relationships(_conn)
            clock.mark("relationships")
        needs_clusters = (
            await _conn.execute_core(
                select(_sa_func.count())
                .select_from(_registered_tables_t)
                .where(_registered_tables_t.c.l1_cluster.is_(None))
            )
        ).scalar()
        if needs_clusters:
            await _compute_and_store_clusters(_conn)
    # REQ-1301: the org registry is a dataset of the root org only — it describes the deployment,
    # and no tenant may read another tenant's roster. Runs outside the connection above because it
    # opens both planes.
    if org_id == state.org_id:
        await seed_org_registry_view()


async def _seed_built_in_views(conn: "Connection") -> None:
    """The built-in views of the meta, ontology and ops domains, made in the order their seeds
    make them (_seed_meta_domain, _seed_ontology_domain, _seed_ops_domain), and nothing they
    register."""
    for ddl in _built_in_view_ddl():
        await _seed_view(conn, ddl)


def _built_in_view_ddl() -> list[str]:
    """Each built-in view's DDL, in the order :func:`_seed_built_in_views` makes them."""
    return [
        *_META_TABLE_VIEWS.values(),
        *ONTOLOGY_TABLE_VIEWS.values(),
        *_OPS_LOG_TABLE_VIEWS.values(),
        _ops_table_usage_ddl(),
        *_OPS_REPORT_VIEWS.values(),
    ]


async def _make_built_in_views(conn: "Connection") -> None:
    """The built-in views of a schema provisioned a moment ago, which holds none of them (a demo
    sandbox's, REQ-2006, or a demo template's built anew): sent as one script, in one round trip. Made one by one, each in its own
    transaction, they were about 800 round trips to a control plane on another machine -- 9 s of a
    sandbox's open. A view already there and reshaped is :func:`_seed_built_in_views`' case."""
    await conn.execute(views_script(_built_in_view_ddl()))


def views_script(ddls: list[str]) -> str:
    """The view DDLs as one script. Each statement's terminator goes on a line of its own: a DDL
    that ends in a ``--`` comment would otherwise swallow it, and the next CREATE fails."""
    return "\n".join(f"{ddl.strip().removesuffix(';')}\n;" for ddl in ddls)


async def seed_org_registry_view(*, dropping: str | None = None) -> bool:  # REQ-1301
    """Build the root org's org-registry view and register it in the meta domain. Returns whether
    it landed. ``dropping``: an org whose schema is dropped in the transaction that makes the view
    without it (refresh_org_registry_view), so the view is never missing to another session.

    A deployment whose two control planes live in separate databases (or on a non-PostgreSQL
    backend) cannot carry this view — PostgreSQL has no cross-database join. That topology is
    supported and must still boot, so the reason is logged and startup continues; every other
    failure propagates.
    """
    from provisa.core.org_registry_view import (
        VIEW_NAME,
        RegistryViewUnavailable,
        refresh_org_registry_view,
        root_schema_name,
    )

    assert state.admin_db is not None
    model_db = state.model_db
    assert model_db is not None

    async def _grant_and_register(conn: "Connection") -> None:
        # Under the rebuild's hold of the lock: an org's schema dropped once it is let go takes the
        # view with it (CASCADE), and a GRANT or a read of its columns after that fails.
        # REQ-2190: a read of it on the admin terminal runs as the client role, and a rebuild drops
        # the view and its grant with it.
        await conn.execute(f'GRANT USAGE ON SCHEMA "{schema_name}" TO {CLIENT_ROLE}')
        await conn.execute(f'GRANT SELECT ON "{schema_name}".{VIEW_NAME} TO {CLIENT_ROLE}')
        table_id = await conn.upsert_returning(
            _registered_tables_t,
            {
                "source_id": "provisa-admin",
                "domain_id": "meta",
                "schema_name": schema_name,
                "table_name": VIEW_NAME,
                "description": _TBL_DESC[VIEW_NAME],
            },
            index_elements=["source_id", "schema_name", "table_name"],
            returning="id",
            update_columns=["domain_id"],
            set_extra=_keep_edited_description(
                _registered_tables_t.c.description, _TBL_DESC[VIEW_NAME]
            ),
        )
        cols = await conn.reflect_columns(VIEW_NAME, schema=schema_name)
        async with conn.transaction():  # one commit, not one a column
            for col in cols:
                await conn.upsert(
                    _table_columns_t,
                    {
                        "table_id": table_id,
                        "domain_id": "meta",
                        "column_name": col["column_name"],
                        # REQ-2154: the grant to Viewer the catalog hangs on (inheritance.expand_meta_grants).
                        "visible_to": [VIEWER_ROLE],
                        "data_type": col["data_type"],
                        # A view over the registry has no key of its own — one org appears once per
                        # org_admin — so nothing here is a primary key.
                        "is_primary_key": False,
                        "description": _COL_DESC[VIEW_NAME][col["column_name"]],
                    },
                    index_elements=["table_id", "column_name"],
                    update_columns=["data_type"],
                    set_extra=_keep_edited_description(
                        _table_columns_t.c.description, _COL_DESC[VIEW_NAME][col["column_name"]]
                    ),
                )

    try:
        # The registration must name the schema the view was actually built in, which is the root
        # connection's own scope — not a name recomposed from the org id.
        schema_name = root_schema_name(model_db)
        await refresh_org_registry_view(
            model_db=model_db,
            admin_db=state.admin_db,
            with_view=_grant_and_register,
            dropping=dropping,
        )
    except RegistryViewUnavailable as exc:
        logging.getLogger(__name__).info(
            "org registry view not available on this deployment: %s", exc
        )
        return False

    return True


async def _resolve_pk_from_sources() -> None:
    """Second pass -- record the keys each source declares (REQ-2170): its primary key and its
    unique (alternate) keys, read from its own catalog (``discovery.declared_keys``), for every
    registered table of a source kind that declares them. A table registered while its source had
    no driver here (a configuration applied before the pools were built) gets them now. This pass
    is no registration: it records what the source declares and clears nothing."""
    from provisa.discovery.declared_keys import READERS, declared_keys

    assert state.model_db is not None
    _startup_log = logging.getLogger("uvicorn.error")
    async with state.model_db.acquire() as _pk_conn:
        _pk_rows = [
            dict(_r._mapping)
            for _r in (
                await _pk_conn.execute_core(
                    select(
                        _registered_tables_t.c.id,
                        _registered_tables_t.c.source_id,
                        _registered_tables_t.c.domain_id,
                        _registered_tables_t.c.schema_name,
                        _registered_tables_t.c.table_name,
                        _sources_t.c.type.label("source_type"),
                    )
                    .select_from(
                        _registered_tables_t.join(
                            _sources_t, _sources_t.c.id == _registered_tables_t.c.source_id
                        )
                    )
                    .where(_sources_t.c.type.in_(list(READERS)))
                )
            ).fetchall()
        ]
        from provisa.federation.replica_routing import kept_sources

        _kept = await kept_sources(state)  # REQ-2031: never contacted, its keys never re-read

        def _keyed_at_seed(row: Any) -> bool:
            # An ontology table is a view under another name (REQ-2163), and a computed meta view
            # restates no table of its name (META_COMPUTED_VIEWS, REQ-2219): there is no relation
            # of its name to reflect, and its key was recorded when it was seeded
            # (_register_admin_view).
            return row["source_id"] == "provisa-admin" and (
                row["domain_id"] == ONTOLOGY_DOMAIN_ID
                or (row["domain_id"] == "meta" and row["table_name"] in META_COMPUTED_VIEWS)
            )

        # The control plane's own tables, each schema's read in one pass (reflect_columns_many):
        # one reflection a table repeated the catalog-wide lookups every reflection makes.
        _admin_schemas: dict[str, list[str]] = {}
        for _pk_t in _pk_rows:
            if _pk_t["source_id"] == "provisa-admin" and not _keyed_at_seed(_pk_t):
                _registered_as = str(_pk_t["table_name"])
                _admin_schemas.setdefault(_pk_t["schema_name"], []).append(
                    _OPS_LOG_BASE_TABLE.get(_registered_as, _registered_as)
                )
        _admin_columns = {
            _schema: await _pk_conn.reflect_columns_many(_names, schema=_schema)
            for _schema, _names in _admin_schemas.items()
        }
        for _pk_t in _pk_rows:
            if _pk_t["source_id"] in _kept:
                continue
            if _keyed_at_seed(_pk_t):
                continue
            primary: list[str]
            alternate: frozenset[str] = frozenset()
            if _pk_t["source_id"] == "provisa-admin":
                # Control-plane self-catalog: its tables live in the CP connection, so reflect
                # there portably (the abstraction ignores the schema on schema-less backends). An
                # ops log shown over another table (``requests``) has that table's key. A table
                # registered here with no relation to read is a defect of the seed, not a source
                # that cannot be reached now: it is named, not skipped.
                _registered_as = str(_pk_t["table_name"])
                _relation = _OPS_LOG_BASE_TABLE.get(_registered_as, _registered_as)
                _reflected = _admin_columns[_pk_t["schema_name"]].get(_relation)
                if _reflected is None:
                    raise RuntimeError(
                        f"provisa-admin table {_pk_t['schema_name']}.{_pk_t['table_name']} is "
                        f"registered but has no relation {_relation!r} to read its keys from"
                    )
                primary = [c["column_name"] for c in _reflected if c["is_primary_key"]]
            else:
                try:
                    declared = await declared_keys(
                        state.source_pools,
                        _pk_t["source_type"],
                        _pk_t["source_id"],
                        _pk_t["schema_name"],
                        _pk_t["table_name"],
                    )
                except Exception:
                    # One source that cannot be read now does not stop the others' keys being read
                    # (startup_resilience); it is named, and read again at the next start.
                    _startup_log.warning(
                        "declared keys of %s.%s.%s could not be read",
                        _pk_t["source_id"],
                        _pk_t["schema_name"],
                        _pk_t["table_name"],
                        exc_info=True,
                    )
                    continue
                if declared is None:
                    continue  # no driver for the source here: nothing is read
                primary, alternate = list(declared.primary_key), declared.alternate_columns
            for _mark, _columns in (("is_primary_key", primary), ("is_alternate_key", alternate)):
                if _columns:
                    await _pk_conn.execute_core(
                        update(_table_columns_t)
                        .where(
                            _table_columns_t.c.table_id == _pk_t["id"],
                            _table_columns_t.c.column_name.in_(list(_columns)),
                        )
                        .values({_mark: True})
                    )
