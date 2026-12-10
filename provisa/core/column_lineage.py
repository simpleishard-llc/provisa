# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 8d41c6e2-5b7a-4f93-a0e8-6c2f19d7b354
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2141 (amended 2026-12-08, DERIVED BY LINEAGE): the columns of a table that trace by lineage
to a column of another table, carried unchanged.

A table's column traces when the table's definition projects another table's column as it is:

- a view's logical column (``view_sql``), through its FROM and its joins: view_slowest_pages.path
  is access_log.path; ``SELECT *`` carries every column of the one table it reads;
- a native definition (``source_definition``, REQ-2230): a table its own source defines by a query
  (a Snowflake Dynamic Table, a copy or replica the source keeps), read as a view over the
  registered tables it reads (:func:`provisa.lineage.source_definitions.definition_views`);
- an entity hub (REQ-2281): a definition reading the hub of an entity reads what the hub is built
  from, that entity's groundings, so its hub_key, display_name and norm_name trace to the entity.

A computed column (an expression, an aggregate) is not the value it reads, so it traces to nothing.
A definition with a common table expression or a subquery is not resolved here.
"""

# Requirements: REQ-2141

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import sqlglot
import sqlglot.errors
from sqlalchemy import select
from sqlglot import exp

from provisa.compiler.naming import apply_sql_name, domain_to_sql_name
from provisa.core.domain_policy import ENTITIES_DOMAIN_ID
from provisa.core.schema_org import entities, registered_tables, sources, table_columns

if TYPE_CHECKING:
    from provisa.core.database import Connection

#: The dialect a registered view's definition is written in (as class_identifiers reads it).
_VIEW_DIALECT = "postgres"

#: The hub columns its build fills from the entity's groundings (provisa.entities.build): the hub
#: row's key and the name it is known by.
HUB_TRACED_COLUMNS = frozenset({"hub_key", "display_name", "norm_name"})


@dataclass(frozen=True)
class Trace:
    """What one column traces to: a registered table's column, or the hub of an entity."""

    table_id: int | None = None
    column: str | None = None
    hub_of: str | None = None  # the entity whose hub the column reads


@dataclass(frozen=True)
class _Read:
    """A relation a definition reads: a registered table, or an entity's hub."""

    table_id: int | None
    hub_of: str | None


async def _definition(conn: "Connection", table_id: int) -> tuple[str, str] | None:
    """(the table's definition as a view in registered names, its domain), or None for a table
    defined by no query."""
    row = (
        await conn.execute_core(
            select(
                registered_tables.c.view_sql,
                registered_tables.c.source_definition,
                registered_tables.c.source_id,
                registered_tables.c.domain_id,
                registered_tables.c.table_name,
            ).where(registered_tables.c.id == table_id)
        )
    ).fetchone()
    if row is None:
        raise ValueError(f"table {table_id} is not registered")
    if row.view_sql:
        return row.view_sql, row.domain_id
    if row.source_definition:
        sql = await _native_view(conn, row.source_id, row.domain_id, row.table_name)
        return None if sql is None else (sql, row.domain_id)
    return None


async def _native_view(
    conn: "Connection", source_id: str, domain_id: str, table_name: str
) -> str | None:
    """The native definition of ``table_name`` as a view over the registered tables of its
    source (REQ-2230), or None when it does not parse."""
    from provisa.lineage.source_definitions import definition_views

    t = registered_tables
    rows = (
        await conn.execute_core(
            select(
                t.c.source_id,
                sources.c.database,
                t.c.domain_id,
                t.c.schema_name,
                t.c.table_name,
                t.c.source_definition,
                table_columns.c.column_name,
                table_columns.c.alias,
            )
            .join(sources, sources.c.id == t.c.source_id)
            .join(table_columns, table_columns.c.table_id == t.c.id)
            .where(t.c.source_id == source_id)
        )
    ).fetchall()
    for view in definition_views([dict(r._mapping) for r in rows]):
        if view["domain_id"] == domain_id and view["table_name"] == table_name:
            return view["view_sql"]
    return None


async def _resolve(conn: "Connection", own_domain: str, db: str, name: str) -> _Read | None:
    """The relation a definition names ``db``.``name``: a registered table by its domain's SQL
    name and its name (as registered or as SQL names it), else an entity's hub; a bare name is a
    relation of the definition's own domain. None when nothing, or more than one table, has it."""
    domain = db or domain_to_sql_name(own_domain)
    rows = (
        await conn.execute_core(
            select(
                registered_tables.c.id,
                registered_tables.c.domain_id,
                registered_tables.c.table_name,
                registered_tables.c.alias,
            ).where(registered_tables.c.retired.is_(False))
        )
    ).fetchall()
    found = {
        r.id
        for r in rows
        if domain_to_sql_name(r.domain_id) == domain
        and name in {r.table_name, apply_sql_name(r.alias or r.table_name)}
    }
    if len(found) == 1:
        return _Read(found.pop(), None)
    if found or domain != domain_to_sql_name(ENTITIES_DOMAIN_ID):
        return None
    hub = (
        await conn.execute_core(select(entities.c.name).where(entities.c.name == name))
    ).fetchone()
    return None if hub is None else _Read(None, hub.name)


async def _column(conn: "Connection", table_id: int, name: str) -> str | None:
    """The physical column of ``table_id`` a definition names ``name``: its alias, its SQL name or
    its stored name."""
    rows = (
        await conn.execute_core(
            select(table_columns.c.column_name, table_columns.c.alias).where(
                table_columns.c.table_id == table_id
            )
        )
    ).fetchall()
    found = {
        r.column_name
        for r in rows
        if name in {r.column_name, r.alias or apply_sql_name(r.column_name)}
    }
    return found.pop() if len(found) == 1 else None


def _projections(sql: str) -> tuple[dict[str, tuple[str, str]], list[tuple[str, str | None, str]]]:
    """(each relation the definition reads by the name its columns qualify it with: (db, name);
    each projection as (output, qualifier or None, the column it carries unchanged), ``*`` for a
    star). Empty when the definition is no plain SELECT."""
    try:
        tree = sqlglot.parse_one(sql, read=_VIEW_DIALECT)
    except sqlglot.errors.SqlglotError:
        return {}, []
    if not isinstance(tree, exp.Select) or tree.args.get("with"):
        return {}, []
    if tree.find(exp.Subquery) is not None:
        return {}, []
    relations = {t.alias_or_name: (t.db, t.name) for t in tree.find_all(exp.Table)}
    out: list[tuple[str, str | None, str]] = []
    for projection in tree.selects:
        value = projection.unalias()
        if isinstance(value, exp.Star):
            out.append(("*", None, "*"))
        elif isinstance(value, exp.Column):
            qualifier = value.table or None
            if isinstance(value.this, exp.Star):
                out.append(("*", qualifier, "*"))
            else:
                out.append((projection.alias_or_name, qualifier, value.name))
    return relations, out


async def traced_columns(conn: "Connection", table_id: int) -> dict[str, Trace]:
    """Each physical column of ``table_id`` that traces by lineage to a column of another table
    carried unchanged, with what it traces to (module docstring). Empty for a table defined by no
    query, or whose definition carries no column unchanged."""
    defined = await _definition(conn, table_id)
    if defined is None:
        return {}
    sql, own_domain = defined
    relations, projections = _projections(sql)
    if not projections:
        return {}
    reads: dict[str, _Read] = {}
    for qualifier, (db, name) in relations.items():
        found = await _resolve(conn, own_domain, db, name)
        if found is not None and found.table_id != table_id:
            reads[qualifier] = found
    only = next(iter(reads.values())) if len(relations) == 1 and len(reads) == 1 else None
    out: dict[str, Trace] = {}
    for output, qualifier, column in projections:
        read = reads.get(qualifier) if qualifier is not None else only
        if read is None:
            continue
        if output == "*":
            if read.table_id is None:
                continue  # a hub's columns are not the table's own registered ones
            for own in (
                await conn.execute_core(
                    select(table_columns.c.column_name).where(table_columns.c.table_id == table_id)
                )
            ).scalars():
                source = await _column(conn, read.table_id, own)
                if source is not None:
                    out.setdefault(own, Trace(table_id=read.table_id, column=source))
            continue
        own = await _column(conn, table_id, output)
        if own is None:
            continue
        if read.hub_of is not None:
            if column in HUB_TRACED_COLUMNS:
                out[own] = Trace(hub_of=read.hub_of)
            continue
        assert read.table_id is not None  # a read is a table's or a hub's
        source = await _column(conn, read.table_id, column)
        if source is not None:
            out[own] = Trace(table_id=read.table_id, column=source)
    return out


async def hubs_read(conn: "Connection", table_id: int) -> set[str]:
    """The entities whose hub a column of ``table_id`` traces to (:func:`traced_columns`)."""
    return {t.hub_of for t in (await traced_columns(conn, table_id)).values() if t.hub_of}


async def reading_tables(conn: "Connection", table_id: int) -> set[int]:
    """The registered tables with a column tracing to a column of ``table_id``
    (:func:`traced_columns`): the views and native definitions that read it. A definition names
    the tables it reads, so only one whose text holds ``table_id``'s name (as registered or as SQL
    names it) is traced; a native definition reads only its own source's tables
    (:func:`_native_view`)."""
    t = registered_tables
    row = (
        await conn.execute_core(
            select(t.c.table_name, t.c.alias, t.c.source_id).where(t.c.id == table_id)
        )
    ).fetchone()
    if row is None:
        raise ValueError(f"table {table_id} is not registered")
    names = {row.table_name.lower(), apply_sql_name(row.alias or row.table_name).lower()}
    candidates = (
        await conn.execute_core(
            select(t.c.id, t.c.view_sql, t.c.source_definition, t.c.source_id).where(
                (t.c.id != table_id)
                & t.c.retired.is_(False)
                & (t.c.view_sql.is_not(None) | t.c.source_definition.is_not(None))
            )
        )
    ).fetchall()
    out: set[int] = set()
    for c in candidates:
        if c.view_sql:
            text = c.view_sql
        elif c.source_id == row.source_id:
            text = c.source_definition
        else:
            continue
        if not any(name in text.lower() for name in names):
            continue
        if any(trace.table_id == table_id for trace in (await traced_columns(conn, c.id)).values()):
            out.add(c.id)
    return out
