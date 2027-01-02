# Copyright (c) 2026 Kenneth Stott
# Canary: 5e3b0d74-91c2-4a6f-bd18-0c6a7f235be1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Carrying a governed model whole into an environment's schema (REQ-1489, REQ-1491).

REPLACE IS WHAT A CREATION DOES. The carried classes of the target become the source's, wholesale
-- an object the incoming model does not have is gone from the target -- and the rows travel with
the keys they have, because a new environment starts as the one it came from. The copy reports what
it did or would do, and applies whole or not at all: one transaction, and a report computed from
the same read the apply uses, so what is shown is what happens.

A MERGE IS NOT A COPY and is not here. It decides what the target's model becomes by IDENTITY and
lands it through the one apply every load goes through (:mod:`provisa.core.env_merge`, REQ-1548).

WHAT A COPY DOES NOT MOVE. The binding columns of REQ-1491 never travel unless the caller asks for
them, and an IDENTITY_ONLY row is never deleted: dropping a source the incoming model does not name
would destroy a binding the operator established deliberately, so those rows stay and are simply
unreferenced. Rows this copy creates land as the caller says (REQ-1491, REQ-1942): an empty host is
not an absent one, and the connection builder would read it as localhost.

``SEEDED_AT_CREATION`` -- the roles and the assignments naming them -- travels only when the caller
says this copy IS the creation (``seed``). Afterwards they are the environment's own answer to who
may do what (REQ-1539).
"""

# Requirements: REQ-1488, REQ-1489, REQ-1491, REQ-1539, REQ-2006, REQ-2052, REQ-2201, REQ-2299

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy import MetaData, Table, case, delete, insert, literal, select
from sqlalchemy import column as sa_column
from sqlalchemy import table as sa_table

from provisa.core.env_classes import (
    BINDING_COLUMN,
    BINDING_COLUMNS,
    RUNTIME_COLUMNS,
    COPIED,
    SYNTHETIC,
    UNBOUND,
    CARRIED,
    IDENTITY_ONLY,
    SEEDED_AT_CREATION,
    binding_columns,
    carries_setting,
    model_type,
)
from provisa.core import config_stamp
from provisa.core.env_conflicts import Conflict
from provisa.core.environments import org_schema
from provisa.core.schema_org import metadata as org_metadata
from provisa.core.schema_org import org_settings
from provisa.core.org_forget import on_forget, schema_of_org
from provisa.core.statement_cache import addressed

if TYPE_CHECKING:
    from provisa.core.database import Connection, Database

#: How many bind parameters one INSERT is allowed to carry. PostgreSQL's protocol caps a statement
#: at 65535 of them, so a wide table copied in one multi-row VALUES would fail on a big model.
_MAX_BIND_PARAMS = 30000

_scoped_metadata: dict[str, MetaData] = {}


@on_forget(size=lambda: len(_scoped_metadata))
def _forget_scoped_metadata(org_id: str) -> None:
    for schema in [s for s in _scoped_metadata if schema_of_org(org_id, s)]:
        _scoped_metadata.pop(schema, None)


def _scoped(table: Table, schema: str) -> Table:
    """``table`` addressed in ``schema``.

    The org tables are declared without a schema and reached through ``search_path``, which is
    exactly what a copy cannot use: both sides are open at once and only one of them can be on the
    path. Every statement here is therefore schema-qualified explicitly.
    """
    md = _scoped_metadata.get(schema)
    if md is None:
        md = _scoped_metadata[schema] = MetaData(schema=schema)
    existing = md.tables.get(f"{schema}.{table.name}")
    if existing is not None:
        return existing
    return addressed(table, schema, md)


def _key(table: Table, row: dict) -> tuple:
    return tuple(row[c.name] for c in table.primary_key.columns)


#: A carried row that names the environment's OWN schema. The org tables hold a self-catalog: the
#: org-registry view of REQ-1301 is registered against the schema it lives in, so a row copied
#: verbatim would tell the target environment that its registry view sits in the SOURCE
#: environment's schema — and the target's own seed, keyed on (source_id, schema_name, table_name),
#: would then add a SECOND registration of the same domain+table and every request to that runtime
#: would fail the uniqueness assertion. Only a value equal to the source schema is rewritten; a real
#: source schema (``public`` and the like) is left exactly as it is.
_SCHEMA_COLUMN = "schema_name"


def _rebase(row: dict, src_schema: str, dst_schema: str) -> dict:
    if row.get(_SCHEMA_COLUMN) != src_schema:
        return row
    return {**row, _SCHEMA_COLUMN: dst_schema}


def _carried_columns(table: Table, strip_identities: bool) -> list[str]:
    """The columns of ``table`` a copy supplies. For an IDENTITY_ONLY table, ``strip_identities``
    decides whether where it points (REQ-1491) and its boundness marker travel too: stripped for an
    ordinary branch, carried verbatim for a caller that asked for the real connection along with it
    (REQ-1602's sandbox visitor environments)."""
    names = [c.name for c in table.columns]
    if table.name in IDENTITY_ONLY and strip_identities:
        excluded = binding_columns(table.name)
        return [n for n in names if n not in excluded]
    # A clone (nothing stripped) keeps its source's table ids and is given its built tables, so
    # what those were built from goes with them.
    if table.name in RUNTIME_COLUMNS and strip_identities:
        return [n for n in names if n not in RUNTIME_COLUMNS[table.name]]
    return names


@dataclass
class TableDelta:
    """What one table's copy does, by key rather than by count alone — a report a person reads to
    decide whether to apply it has to say WHICH objects, not how many."""

    table: str
    added: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    unchanged: int = 0
    removed: list[str] = field(default_factory=list)

    @property
    def touched(self) -> bool:
        return bool(self.added or self.changed or self.removed)

    def as_dict(self) -> dict[str, Any]:
        return {
            "table": self.table,
            "added": self.added,
            "changed": self.changed,
            "unchanged": self.unchanged,
            "removed": self.removed,
        }


@dataclass
class CopyReport:
    source_env: str
    target_env: str
    mode: str
    removals: bool
    tables: list[TableDelta] = field(default_factory=list)
    #: The commit both lines last held, and every object they each moved away from it differently
    #: (REQ-1555). ``base`` is None when the two environments share no ancestor, and the empty list
    #: under it then means NOTHING WAS COMPARED rather than nothing collided.
    base: str | None = None
    conflicts: list["Conflict"] = field(default_factory=list)

    @property
    def compared(self) -> bool:
        return self.base is not None

    @property
    def touches_connectivity(self) -> bool:
        """Whether the copy changed how a source is REACHED (REQ-1544).

        The same question :attr:`provisa.core.env_deploy.DeployDelta.touches_connectivity` answers,
        asked of a copy rather than of a tree, and answered here by TABLE because a copy's delta is
        already grouped by the registry it wrote. Both answers govern the same refresh, so a merge
        and a deploy that change the same registries cost the same.
        """
        from provisa.core.env_deploy import CONNECTIVITY

        return any(t.table in CONNECTIVITY and t.touched for t in self.tables)

    def as_dict(self) -> dict[str, Any]:
        return {
            "source_env": self.source_env,
            "target_env": self.target_env,
            "mode": self.mode,
            "removals": self.removals,
            "added": sum(len(t.added) for t in self.tables),
            "changed": sum(len(t.changed) for t in self.tables),
            "unchanged": sum(t.unchanged for t in self.tables),
            "removed": sum(len(t.removed) for t in self.tables),
            "tables": [t.as_dict() for t in self.tables if t.touched],
            "base": self.base,
            "compared": self.compared,
            "conflicts": [c.as_dict() for c in self.conflicts],
        }


REPLACE = "replace"


async def plan_copy(
    db: "Database",
    org_id: str,
    source_env: str | None,
    target_env: str | None,
    *,
    mode: str = REPLACE,
    seed: bool = False,
    strip_identities: bool = True,
) -> CopyReport:
    """What :func:`copy_model` would do, without doing any of it."""
    async with db.acquire() as conn:
        return await _copy(
            conn,
            org_id,
            source_env,
            target_env,
            mode,
            seed,
            strip_identities,
            None,  # a plan writes no row, so no row lands
            apply=False,
        )


async def copy_model(
    db: "Database",
    org_id: str,
    source_env: str | None,
    target_env: str | None,
    *,
    mode: str = REPLACE,
    seed: bool = False,
    strip_identities: bool = True,
    landing: str,
) -> CopyReport:
    """Carry ``source_env``'s governed model into ``target_env``. One transaction.

    ``seed`` is the creation path's alone: it additionally carries
    :data:`~provisa.core.env_classes.SEEDED_AT_CREATION` so a new environment opens with the roles
    and assignments of the one it came from. Every other copy leaves them where they are.

    ``strip_identities`` is REQ-1491's convenience, on by default: an IDENTITY_ONLY row a copy
    creates carries none of the source's binding columns and lands unbound. A caller that instead
    wants the real connection details copied along with the row -- REQ-1602's sandbox visitor
    environments -- passes ``strip_identities=False``.

    ``landing`` is how a stripped row the copy creates is reached in ``target_env`` (REQ-1942,
    :func:`provisa.core.env_classes.landing_binding` of its data mode).
    """
    async with db.acquire() as conn, conn.transaction():
        report = await _copy(
            conn,
            org_id,
            source_env,
            target_env,
            mode,
            seed,
            strip_identities,
            landing,
            apply=True,
        )
        if seed:
            await _carry_webhook_approvals(
                conn, org_schema(org_id, source_env), org_schema(org_id, target_env)
            )
    return report


async def _copy(
    conn: "Connection",
    org_id: str,
    source_env: str | None,
    target_env: str | None,
    mode: str,
    seed: bool,
    strip_identities: bool,
    landing: str | None,
    *,
    apply: bool,
) -> CopyReport:
    assert (landing is not None) == apply, "a copy that writes says how its new rows land"
    if mode != REPLACE:
        raise ValueError(
            f"unknown copy mode: {mode!r}; a copy replaces, and a merge is provisa.core.env_merge"
        )
    src_schema = org_schema(org_id, source_env)
    dst_schema = org_schema(org_id, target_env)
    if src_schema == dst_schema:
        raise ValueError(f"an environment cannot be copied onto itself ({src_schema})")
    report = CopyReport(source_env or "prod", target_env or "prod", mode, True)
    return await _copy_schemas(
        conn,
        src_schema,
        dst_schema,
        report,
        mode,
        True,
        seed,
        strip_identities,
        landing,
        apply=apply,
    )


async def clone_model(
    db: "Database", src_schema: str, dst_schema: str, *, landing: str
) -> CopyReport:
    """REQ-2006: carry the whole model of one org's schema into a new org's, as an environment's
    creation does (REPLACE, with the seeded roles and assignments, and every source's connection
    carried as it is). A demo sandbox is cloned from its demo's template org this way."""
    if src_schema == dst_schema:
        raise ValueError(f"a schema cannot be cloned onto itself ({src_schema})")
    report = CopyReport(src_schema, dst_schema, REPLACE, True)
    async with db.acquire() as conn, conn.transaction():
        await _copy_schemas(
            conn, src_schema, dst_schema, report, REPLACE, True, True, False, landing, apply=True
        )
        await copy_profile_results(conn, src_schema, dst_schema)
        await copy_term_scans(conn, src_schema, dst_schema)
        await copy_found_texts(conn, src_schema, dst_schema)
        return report


async def copy_found_texts(conn: "Connection", src_schema: str, dst_schema: str) -> None:
    """REQ-2281 (amended 2026-12-14): the names found for ``src_schema``'s text entities and the
    texts they were read from, carried into ``dst_schema``: a clone is given the hubs built from
    them and keeps the table ids that name the texts. Each name keeps whether its text is known
    (``text_recorded``), so the clone withholds what the original does; every name is carried, as
    the clone's next build of a hub holds only the names it finds here. REQ-2394: and the keys
    of its hub rows and linked rows, so the clone's builds and scans know each by the key it has.
    Replaced whole."""
    for name in ("text_entity_sources", "text_entity_names", "entity_hub_keys", "entity_row_keys"):
        table = org_metadata.tables[name]
        src, dst = _scoped(table, src_schema), _scoped(table, dst_schema)
        columns = [c.name for c in table.columns]
        await conn.execute_core(delete(dst))
        await conn.execute_core(
            insert(dst).from_select(columns, select(*(src.c[c] for c in columns)))
        )


async def copy_profile_results(conn: "Connection", src_schema: str, dst_schema: str) -> list[str]:
    """REQ-2052: the profile runs of ``src_schema``'s member tables, carried into ``dst_schema``.

    A run's results are relations of the org's schema of their own (``<table>_<id>_profile_<kind>``,
    provisa.profiler.schema), not model tables, so the model copy does not move them; a sandbox
    is cloned with its template's table ids, so each keeps its name. Each is replaced whole.
    A relation no table of ``src_schema``'s model names (profiler.schema.superseded_results) is
    not copied. Returns the relations copied."""
    from sqlalchemy import text

    from provisa.profiler.schema import is_result_table_name, superseded_results

    superseded = set(await superseded_results(conn, src_schema))

    names = [
        name
        for name in await base_table_names(conn, src_schema)
        if is_result_table_name(name) and name not in superseded
    ]
    for name in names:
        src, dst = f'"{src_schema}"."{name}"', f'"{dst_schema}"."{name}"'
        await conn.execute_core(text(f"DROP TABLE IF EXISTS {dst}"))
        await conn.execute_core(text(f"CREATE TABLE {dst} (LIKE {src} INCLUDING ALL)"))
        await conn.execute_core(text(f"INSERT INTO {dst} SELECT * FROM {src}"))
    return names


_PG_NAMESPACE = sa_table(
    "pg_namespace", sa_column("oid"), sa_column("nspname"), schema="pg_catalog"
)
_PG_CLASS = sa_table(
    "pg_class",
    sa_column("relname"),
    sa_column("relnamespace"),
    sa_column("relkind"),
    schema="pg_catalog",
)
#: The relkinds information_schema.tables reports as table_type 'BASE TABLE': ordinary and
#: partitioned tables.
_BASE_TABLE_RELKINDS = ("r", "p")


async def base_table_names(conn: "Connection", schema: str) -> list[str]:
    """The base tables of ``schema``, by name, in name order -- the set information_schema.tables
    reports as 'BASE TABLE' for it, read from pg_class and pg_namespace so the cost follows the
    schema, not the whole catalog: information_schema.tables is a view over every relation of
    every schema, and on a control plane holding every sandbox's and template's org schema each
    sandbox open read slower than the last (REQ-2006, 2026-12-05)."""
    stmt = (
        select(_PG_CLASS.c.relname)
        .select_from(_PG_CLASS.join(_PG_NAMESPACE, _PG_CLASS.c.relnamespace == _PG_NAMESPACE.c.oid))
        .where(
            _PG_NAMESPACE.c.nspname == schema,
            _PG_CLASS.c.relkind.in_(_BASE_TABLE_RELKINDS),
        )
        .order_by(_PG_CLASS.c.relname)
    )
    return [r[0] for r in (await conn.execute_core(stmt)).fetchall()]


async def schemas_holding(conn: "Connection", table: str, schemas: list[str]) -> set[str]:
    """Those of ``schemas`` that exist and hold the base table ``table`` (REQ-2299), read as
    :func:`base_table_names` reads."""
    stmt = (
        select(_PG_NAMESPACE.c.nspname)
        .select_from(_PG_CLASS.join(_PG_NAMESPACE, _PG_CLASS.c.relnamespace == _PG_NAMESPACE.c.oid))
        .where(
            _PG_NAMESPACE.c.nspname.in_(schemas),
            _PG_CLASS.c.relname == table,
            _PG_CLASS.c.relkind.in_(_BASE_TABLE_RELKINDS),
        )
    )
    return {r[0] for r in (await conn.execute_core(stmt)).fetchall()}


#: REQ-2201: a library document, its domains, passages and tags (REQ-2208), and the scans of it with their drafts,
#: in the order their foreign keys need.
_SCAN_TABLES = (
    "reference_collections",  # REQ-2389: the folders and repositories its documents are files of
    "reference_documents",
    "reference_document_domains",
    "reference_passages",
    "reference_document_tags",  # REQ-2208: the tags on its documents and their sections
    "reference_citations",  # REQ-2208: the citations of its documents and their sections
    "glossary_term_scans",
    "glossary_term_drafts",
)


async def copy_term_scans(conn: "Connection", src_schema: str, dst_schema: str) -> list[str]:
    """REQ-2201: the reference library and the scans of it of ``src_schema``, carried into
    ``dst_schema``: a demo's template holds the scans its bundle carries (provisa.term_finding.carry),
    and a sandbox opens on them. They are the environment's own (env_classes.NEVER_RUNTIME), so the
    model copy does not move them; a sandbox is cloned with its template's glossary term ids, so
    each row keeps its ids. Each table is replaced whole. Returns the tables copied."""
    tables = [org_metadata.tables[name] for name in _SCAN_TABLES]
    for table in reversed(tables):
        await conn.execute_core(delete(_scoped(table, dst_schema)))
    for table in tables:
        src, dst = _scoped(table, src_schema), _scoped(table, dst_schema)
        columns = [c.name for c in table.columns]
        await conn.execute_core(
            insert(dst).from_select(columns, select(*(src.c[c] for c in columns)))
        )
    await _resync_sequences(conn, tables, dst_schema)
    # REQ-2185: the schema's glossary term embeddings under their dimension's vector index.
    from provisa.reference_library import store

    await store.index_vectors(conn, dst_schema)
    return list(_SCAN_TABLES)


async def _copy_schemas(
    conn: "Connection",
    src_schema: str,
    dst_schema: str,
    report: CopyReport,
    mode: str,
    removals: bool,
    seed: bool,
    strip_identities: bool,
    landing: str | None,
    *,
    apply: bool,
) -> CopyReport:
    # REQ-1539: the seeded classes travel on a creation and never again. Who may do what is the
    # target environment's own answer once it has one, so a merge cannot carry prod's `developer`
    # row away and replace it with the branch's.
    if seed and apply:
        # A creation: its schema is new, and no process reads it yet (REQ-1914, REQ-2006).
        async with config_stamp.filling_new_plane(conn, dst_schema) as written:
            await _copy_tables(
                conn,
                src_schema,
                dst_schema,
                report,
                mode,
                removals,
                CARRIED,
                strip_identities,
                landing,
                apply=True,
            )
            written.rows = sum(len(delta.added) for delta in report.tables)
        return report
    return await _copy_tables(
        conn,
        src_schema,
        dst_schema,
        report,
        mode,
        removals,
        CARRIED if seed else CARRIED - SEEDED_AT_CREATION,
        strip_identities,
        landing,
        apply=apply,
    )


async def _copy_tables(
    conn: "Connection",
    src_schema: str,
    dst_schema: str,
    report: CopyReport,
    mode: str,
    removals: bool,
    carried: frozenset[str],
    strip_identities: bool,
    landing: str | None,
    *,
    apply: bool,
) -> CopyReport:
    ordered = [
        t for t in org_metadata.sorted_tables if t.name in carried or t.name in IDENTITY_ONLY
    ]
    for table in ordered:
        # An IDENTITY_ONLY row is never removed by a copy: its binding is the environment's own,
        # deliberately established fact (REQ-1491), and nothing arriving from another environment
        # is evidence that it should go.
        table_removals = (removals or mode == REPLACE) and table.name in carried
        report.tables.append(
            await _copy_table(
                conn,
                table,
                src_schema,
                dst_schema,
                table_removals,
                strip_identities,
                landing,
                apply,
            )
        )
    settings_removals = removals or mode == REPLACE
    report.tables.append(
        await _copy_settings(conn, src_schema, dst_schema, settings_removals, apply)
    )
    if apply:
        await _resync_sequences(conn, ordered, dst_schema)
    return report


async def _carry_webhook_approvals(
    conn: "Connection", src_schema: str, dst_schema: str
) -> None:  # REQ-209
    """A new environment holds each webhook that tells a table's freshness, and is approved where
    the environment is copied from, as approved (REQ-858): a webhook is served only once it is, and
    the requests that say so are each environment's own, so without this its tables ask a command
    it does not serve. One still waiting there waits here, and so does every other webhook: what it
    does at its address is done whichever environment calls it."""
    from provisa.core.repositories import creation_request

    async with conn.in_schema(src_schema):
        approved = await creation_request.approved_freshness_webhooks(conn)
    async with conn.in_schema(dst_schema):
        for name, approved_by in approved.items():
            await creation_request.ensure_executed(conn, "webhook", name, approved_by)


async def _rows(conn: "Connection", table: Table) -> dict[tuple, dict]:
    result = await conn.execute_core(select(table))
    return {_key(table, dict(r._mapping)): dict(r._mapping) for r in result.fetchall()}


async def _copy_table(
    conn: "Connection",
    table: Table,
    src_schema: str,
    dst_schema: str,
    removals: bool,
    strip_identities: bool,
    landing: str | None,
    apply: bool,
) -> TableDelta:
    src = _scoped(table, src_schema)
    dst = _scoped(table, dst_schema)
    columns = _carried_columns(table, strip_identities)
    delta = TableDelta(table.name)
    if apply and not (table.name in IDENTITY_ONLY and strip_identities):
        if not await _holds_rows(conn, dst):
            return await _copy_into_empty(conn, src, dst, columns, src_schema, dst_schema, delta)

    source_rows = {
        k: _rebase(r, src_schema, dst_schema) for k, r in (await _rows(conn, src)).items()
    }
    target_rows = await _rows(conn, dst)

    inserts: list[dict] = []
    updates: list[tuple[tuple, dict]] = []
    typed = table.name == "sources" and strip_identities
    for key, row in source_rows.items():
        carried = {c: row[c] for c in columns}
        current = target_rows.get(key)
        if typed:
            # REQ-1942: what travels is the type the MODEL gives the source. A row bound to a
            # synthetic store holds the store's type in its place, as part of its binding.
            carried["type"] = model_type(row)
            if current is not None and current[BINDING_COLUMN] == SYNTHETIC:
                current = {**current, "type": model_type(current)}
        if current is None:
            delta.added.append(_render(key))
            if table.name in IDENTITY_ONLY and strip_identities:
                # REQ-1942: a row this copy creates carries its connection as the target's data
                # mode says -- copied as the environment it comes from wrote it (a reference to a
                # secret or a variable stays that reference), or none until the environment gives
                # it one. Only a new row: an existing row's connection is its environment's own.
                if landing == COPIED and row[BINDING_COLUMN] == SYNTHETIC:
                    # Bound to a synthetic store: the copy reads the same generated data, its
                    # type the store's as the row's it is copied from is.
                    carried.update({c: row[c] for c in BINDING_COLUMNS[table.name]})
                    carried["type"] = row["type"]
                    carried[BINDING_COLUMN] = SYNTHETIC
                elif landing == COPIED and row[BINDING_COLUMN] != UNBOUND:
                    carried.update({c: row[c] for c in BINDING_COLUMNS[table.name]})
                    carried[BINDING_COLUMN] = COPIED
                else:
                    carried[BINDING_COLUMN] = UNBOUND
            inserts.append(carried)
        elif any(current[c] != carried[c] for c in columns):
            delta.changed.append(_render(key))
            changed = {c: carried[c] for c in columns if current[c] != carried[c]}
            if typed and "type" in changed and target_rows[key][BINDING_COLUMN] == SYNTHETIC:
                # The model's type of a row bound to a synthetic store is kept in its binding.
                held = {**target_rows[key]["synthetic"], "model_type": changed.pop("type")}
                changed["synthetic"] = held
            updates.append((key, changed))
        else:
            delta.unchanged += 1

    gone = [k for k in target_rows if k not in source_rows]
    if removals:
        delta.removed = [_render(k) for k in gone]

    if not apply:
        return delta
    if delta.removed:
        for key in gone:
            await conn.execute_core(delete(dst).where(_where(dst, key)))
    for key, values in updates:
        await conn.execute_core(dst.update().where(_where(dst, key)).values(**values))
    await _insert_rows(conn, dst, inserts)
    return delta


async def _holds_rows(conn: "Connection", table: Table) -> bool:
    return (
        await conn.execute_core(select(literal(1)).select_from(table).limit(1))
    ).first() is not None


async def _copy_into_empty(
    conn: "Connection",
    src: Table,
    dst: Table,
    columns: list[str],
    src_schema: str,
    dst_schema: str,
    delta: TableDelta,
) -> TableDelta:
    """A table the target holds no row of, copied in one statement on the server: every source row
    arrives as the row-by-row path would insert it, a value naming the source's own schema rebased
    onto the target's (``_rebase``). The rows are never carried here and back: a sandbox's open
    copied its template's model three times over (prod and two environments), each time 2,722
    rows of table_columns, nearly all the built-in tables', through one statement of a value a
    parameter (REQ-2006). A row whose binding a copy decides (IDENTITY_ONLY, stripped) never
    comes here."""
    picked = {
        c: case((src.c[c] == src_schema, literal(dst_schema)), else_=src.c[c]).label(c)
        if c == _SCHEMA_COLUMN
        else src.c[c]
        for c in columns
    }
    keys = await conn.execute_core(select(*(picked[c.name] for c in src.primary_key.columns)))
    delta.added = [_render(tuple(key)) for key in keys.fetchall()]
    if delta.added:
        await conn.execute_core(insert(dst).from_select(columns, select(*picked.values())))
    return delta


async def _copy_settings(
    conn: "Connection", src_schema: str, dst_schema: str, removals: bool, apply: bool
) -> TableDelta:
    """org_settings is classified PER KEY (REQ-1489): the governance keys travel and the keys naming
    an external target or a per-environment runtime stay with the environment that set them."""
    src = _scoped(org_settings, src_schema)
    dst = _scoped(org_settings, dst_schema)
    delta = TableDelta(org_settings.name)

    source_rows = {k: r for k, r in (await _rows(conn, src)).items() if carries_setting(k[0])}
    target_rows = await _rows(conn, dst)

    inserts: list[dict] = []
    updates: list[tuple[tuple, dict]] = []
    for key, row in source_rows.items():
        values = {"key": row["key"], "value": row["value"], "updated_by": row["updated_by"]}
        current = target_rows.get(key)
        if current is None:
            delta.added.append(_render(key))
            inserts.append(values)
        elif current["value"] != row["value"]:
            delta.changed.append(_render(key))
            updates.append((key, {"value": row["value"], "updated_by": row["updated_by"]}))
        else:
            delta.unchanged += 1

    gone = [k for k in target_rows if carries_setting(k[0]) and k not in source_rows]
    if removals:
        delta.removed = [_render(k) for k in gone]

    if not apply:
        return delta
    if delta.removed:
        for key in gone:
            await conn.execute_core(delete(dst).where(_where(dst, key)))
    for key, values in updates:
        await conn.execute_core(dst.update().where(_where(dst, key)).values(**values))
    await _insert_rows(conn, dst, inserts)
    return delta


def _where(table: Table, key: tuple) -> Any:
    from sqlalchemy import and_

    return and_(*(c == v for c, v in zip(table.primary_key.columns, key, strict=True)))


def _render(key: tuple) -> str:
    return "/".join(str(part) for part in key)


async def _insert_rows(conn: "Connection", table: Table, rows: list[dict]) -> None:
    """Insert in chunks small enough for one statement. A column absent from ``rows`` takes the
    table's server default, which is how an unbound source ends up with the empty host REQ-1491
    marks rather than a NULL the column would refuse."""
    if not rows:
        return
    width = max(len(r) for r in rows)
    chunk = max(1, _MAX_BIND_PARAMS // width)
    for start in range(0, len(rows), chunk):
        await conn.execute_core(table.insert().values(rows[start : start + chunk]))


async def _resync_sequences(conn: "Connection", tables: list[Table], schema: str) -> None:
    """Advance each copied table's identity sequence past the ids the copy carried.

    A copy carries primary keys verbatim — it has to, because the model references them — so a
    target whose sequence still sits at 1 would hand the next insert an id the copy already used.
    """
    for table in tables:
        pk = list(table.primary_key.columns)
        if len(pk) != 1 or pk[0].type.python_type is not int:
            continue
        column, qualified = pk[0].name, f"{schema}.{table.name}"
        await conn.execute(
            f"SELECT setval(pg_get_serial_sequence('{qualified}', '{column}'), "
            f"COALESCE((SELECT MAX({column}) FROM {qualified}), 0) + 1, false) "
            f"WHERE pg_get_serial_sequence('{qualified}', '{column}') IS NOT NULL"
        )
