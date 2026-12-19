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

A table's column traces when what derives the table carries another table's column as it is:

- a view's logical column (``view_sql``), through its FROM and its joins, and through each common
  table expression and subquery it reads, walked on its parsed tree: view_slowest_pages.path is
  access_log.path; ``SELECT *`` carries every column of the one relation it reads;
- a native definition (``source_definition``, REQ-2230): a table its own source defines by a query
  (a Snowflake Dynamic Table, a copy or replica the source keeps), read as a view over the
  registered tables it reads (:func:`provisa.lineage.source_definitions.definition_views`);
- an entity hub (REQ-2281): a definition reading the hub of an entity reads what the hub is built
  from, that entity's groundings, so its hub_key, display_name and norm_name trace to the entity;
- a statement command's write (REQ-2001): a column its write projects as a column it reads, where
  the model build recorded the one edge from that column (lineage_edges, via_kind command);
- a copy an OpenLineage event reported (REQ-2229): a column its job's latest run wrote from one
  column it read, by an identity transformation, each dataset naming one registered table.

A computed column (an expression, an aggregate) is not the value it reads, so it traces to nothing.
"""

# Requirements: REQ-2141, REQ-2001, REQ-2229

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import sqlglot
import sqlglot.errors
from sqlalchemy import select
from sqlglot import exp

from provisa.compiler.naming import apply_sql_name, domain_to_sql_name
from provisa.core.domain_policy import ENTITIES_DOMAIN_ID
from provisa.core.schema_org import (
    entities,
    lineage_edges,
    openlineage_run_datasets,
    registered_tables,
    sources,
    table_columns,
    tracked_functions,
)
from provisa.lineage.edges import COMMAND

if TYPE_CHECKING:
    from provisa.core.database import Connection
    from provisa.lineage.reported import RegisteredTable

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
    from provisa.entities.served import HUB, view_of

    rows = (
        await conn.execute_core(
            select(
                registered_tables.c.id,
                registered_tables.c.source_id,
                registered_tables.c.schema_name,
                registered_tables.c.domain_id,
                registered_tables.c.table_name,
                registered_tables.c.alias,
            ).where(registered_tables.c.retired.is_(False))
        )
    ).fetchall()
    found = {
        r.id: r
        for r in rows
        if domain_to_sql_name(r.domain_id) == domain
        and name in {r.table_name, apply_sql_name(r.alias or r.table_name)}
    }
    if len(found) == 1:
        [(table_id, row)] = found.items()
        # REQ-2281 (amended 2026-12-01): an entity's hub is a registered view; a column read
        # from it traces to its entity's hub, as one read before the hub was registered did.
        view = view_of(dict(row._mapping))
        if view is not None and view.kind == HUB:
            return _Read(None, view.key)
        return _Read(table_id, None)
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


@dataclass(frozen=True)
class _Origin:
    """Where an output of a definition comes from unchanged: the column ``column`` of the relation
    ``db``.``name`` it reads, or every column of that relation (``column`` None, a star)."""

    db: str
    name: str
    column: str | None


#: Each output a query carries unchanged, by its name (``*`` for a star), with its origin.
_Outputs = list[tuple[str, _Origin]]


def _carried(outputs: _Outputs, column: str) -> _Origin | None:
    """The origin of the output ``column`` of a derived relation: the one output so named, else
    the column of the one relation it reads whole (a star); None when neither is the only one."""
    named = [origin for name, origin in outputs if name == column]
    if named:
        return named[0] if len(named) == 1 else None
    stars = [origin for name, origin in outputs if name == "*"]
    if len(stars) != 1:
        return None
    return _Origin(stars[0].db, stars[0].name, column)


def _ctes(query: exp.Expr, scope: dict[str, exp.Expr]) -> dict[str, exp.Expr]:  # pyright: ignore[reportPrivateImportUsage]
    """``scope`` with the common table expressions ``query`` declares."""
    with_ = query.args.get("with_")
    if with_ is None:
        return scope
    out = dict(scope)
    for cte in with_.expressions:
        out[cte.alias_or_name] = cte.this
    return out


def _sources(
    select: exp.Select,
    scope: dict[str, exp.Expr],  # pyright: ignore[reportPrivateImportUsage]
) -> dict[str, tuple[str, str] | _Outputs | None]:
    """Each relation ``select`` reads in its FROM and joins, by the name its columns qualify it
    with: a named relation (db, name); a common table expression's or a subquery's outputs; None
    for one no column traces through (a set operation, a function, VALUES)."""
    from_ = select.args.get("from_")
    relations = ([from_.this] if from_ is not None else []) + [
        join.this for join in select.args.get("joins") or []
    ]
    out: dict[str, tuple[str, str] | _Outputs | None] = {}
    for relation in relations:
        if isinstance(relation, exp.Table) and relation.name:
            if not relation.db and relation.name in scope:
                inner = {k: v for k, v in scope.items() if k != relation.name}
                out[relation.alias_or_name] = _origins(scope[relation.name], inner)
            else:
                out[relation.alias_or_name] = (relation.db, relation.name)
        elif isinstance(relation, exp.Subquery):
            out[relation.alias_or_name] = _origins(relation.this, scope)
        else:
            out[relation.alias_or_name] = None
    return out


def _origins(query: exp.Expr, scope: dict[str, exp.Expr]) -> _Outputs | None:  # pyright: ignore[reportPrivateImportUsage]
    """Each output ``query`` carries unchanged (:data:`_Outputs`), walking through the common
    table expressions in ``scope`` or its own and the subqueries it reads; None for no plain
    SELECT. An unqualified column is carried only when the query reads one relation."""
    if not isinstance(query, exp.Select):
        return None
    sources = _sources(query, _ctes(query, scope))
    out: _Outputs = []
    for projection in query.selects:
        value = projection.unalias()
        if isinstance(value, exp.Star):
            qualifier, column = None, "*"
        elif isinstance(value, exp.Column):
            qualifier = value.table or None
            column = "*" if isinstance(value.this, exp.Star) else value.name
        else:
            continue  # computed: not the value it reads
        if qualifier is None and len(sources) != 1:
            continue
        source = next(iter(sources.values())) if qualifier is None else sources.get(qualifier)
        if source is None:
            continue
        if isinstance(source, tuple):
            db, name = source
            if column == "*":
                out.append(("*", _Origin(db, name, None)))
            else:
                out.append((projection.alias_or_name, _Origin(db, name, column)))
        elif column == "*":
            out.extend(source)
        else:
            origin = _carried(source, column)
            if origin is not None:
                out.append((projection.alias_or_name, origin))
    return out


def _definition_outputs(sql: str) -> _Outputs:
    """What a definition carries unchanged (:func:`_origins`); empty when it parses to no plain
    SELECT."""
    try:
        tree = sqlglot.parse_one(sql, read=_VIEW_DIALECT)
    except sqlglot.errors.SqlglotError:
        return []
    return _origins(tree, {}) or []


async def _defined_traces(conn: "Connection", table_id: int) -> dict[str, Trace]:
    """The columns ``table_id``'s own definition (a view, a native definition) carries unchanged
    from another table or a hub."""
    defined = await _definition(conn, table_id)
    if defined is None:
        return {}
    sql, own_domain = defined
    outputs = _definition_outputs(sql)
    reads: dict[tuple[str, str], _Read | None] = {}
    for _, origin in outputs:
        key = (origin.db, origin.name)
        if key not in reads:
            reads[key] = await _resolve(conn, own_domain, *key)
    out: dict[str, Trace] = {}
    for output, origin in outputs:
        read = reads[(origin.db, origin.name)]
        if read is None or read.table_id == table_id:
            continue
        if origin.column is None:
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
            if origin.column in HUB_TRACED_COLUMNS:
                out[own] = Trace(hub_of=read.hub_of)
            continue
        assert read.table_id is not None  # a read is a table's or a hub's
        source = await _column(conn, read.table_id, origin.column)
        if source is not None:
            out[own] = Trace(table_id=read.table_id, column=source)
    return out


def _written_unchanged(name: str, binding: dict, arguments: list[dict]) -> set[str]:
    """The columns the statement command ``name`` writes as a column it reads, unchanged: its
    write as the model build's lineage reads it (the contract's write SELECT, REQ-2001)."""
    from provisa.compiler.statement_contract import _write_select
    from provisa.core.statement_declaration import declared

    found = declared(name, binding, [a["name"] for a in arguments])
    # REQ-913: admin-rule -- the statement command an administrator declared, read to see which
    # columns its write carries unchanged.
    write = _write_select(sqlglot.parse_one(found.sql, read=_VIEW_DIALECT))
    if write is None:
        return set()
    return {
        output
        for output, origin in _definition_outputs(write)
        if output != "*" and origin.column is not None
    }


async def _command_traces(conn: "Connection", table_id: int) -> dict[str, Trace]:
    """The columns of ``table_id`` a statement command writes as a column of another registered
    table, unchanged: an edge the model build recorded (lineage_edges, via_kind command) from the
    one column the written column is computed from, where the command's write projects it as it
    is."""
    e, f = lineage_edges, tracked_functions
    rows = (
        await conn.execute_core(
            select(
                e.c.via,
                e.c.target_column,
                e.c.target_column_name,
                e.c.source_table_id,
                e.c.source_column_name,
                f.c.binding,
                f.c.arguments,
            )
            .join(f, (f.c.name == e.c.via) & (f.c.impl_kind == "statement"))
            .where((e.c.via_kind == COMMAND) & (e.c.target_table_id == table_id))
        )
    ).fetchall()
    by_column: dict[tuple[str, str], list] = {}
    for row in rows:
        by_column.setdefault((row.via, row.target_column), []).append(row)
    unchanged: dict[str, set[str]] = {}
    out: dict[str, Trace] = {}
    for (command, written), edges in by_column.items():
        if command not in unchanged:
            unchanged[command] = _written_unchanged(command, edges[0].binding, edges[0].arguments)
        if written not in unchanged[command] or len(edges) != 1:
            continue
        edge = edges[0]
        if edge.source_table_id is None or edge.source_table_id == table_id:
            continue
        out[edge.target_column_name] = Trace(
            table_id=edge.source_table_id, column=edge.source_column_name
        )
    return out


async def _located_tables(conn: "Connection") -> list[tuple[int, "RegisteredTable"]]:
    """Every registered table an OpenLineage dataset can name (REQ-2229), with its id: its source's
    kind, host and port, its schema and name, and its physical columns by lower-cased name."""
    from provisa.lineage.reported import RegisteredTable

    t = registered_tables
    rows = (
        await conn.execute_core(
            select(
                t.c.id,
                t.c.domain_id,
                t.c.schema_name,
                t.c.table_name,
                sources.c.type,
                sources.c.host,
                sources.c.port,
                sources.c.database,
                table_columns.c.column_name,
            )
            .join(sources, sources.c.id == t.c.source_id)
            .join(table_columns, table_columns.c.table_id == t.c.id)
            .where(t.c.retired.is_(False))
        )
    ).fetchall()
    columns: dict[int, dict[str, str]] = {}
    for r in rows:
        columns.setdefault(r.id, {})[r.column_name.lower()] = r.column_name
    seen: dict[int, RegisteredTable] = {}
    for r in rows:
        if r.id not in seen:
            seen[r.id] = RegisteredTable(
                relation=f"{domain_to_sql_name(r.domain_id)}.{r.table_name}",
                source_type=r.type,
                host=r.host,
                port=r.port,
                database=r.database,
                schema=r.schema_name,
                table=r.table_name,
                columns=columns[r.id],
            )
    return list(seen.items())


#: The columnLineage transformation of a column copied as it is (OpenLineage's DIRECT IDENTITY),
#: as provisa.lineage.reported keeps it.
_IDENTITY = "DIRECT:IDENTITY"


async def _reported_copies(conn: "Connection") -> list[tuple[int, str, int, str]]:
    """Each column an OpenLineage job reported writing as one column it read, unchanged (REQ-2229):
    (written table, its column, read table, its column), each dataset naming one registered
    table."""
    rows = (
        await conn.execute_core(
            select(
                openlineage_run_datasets.c.dataset_namespace,
                openlineage_run_datasets.c.dataset_name,
                openlineage_run_datasets.c.column_lineage,
            ).where(openlineage_run_datasets.c.direction == "output")
        )
    ).fetchall()
    if not rows:
        return []
    from provisa.lineage.reported import resolve_dataset

    located = await _located_tables(conn)
    tables = [t for _, t in located]
    ids = {id(t): table_id for table_id, t in located}

    def named(namespace: str, name: str) -> tuple[int, "RegisteredTable"] | None:
        found = resolve_dataset(tables, namespace, name)
        return (ids[id(found[0])], found[0]) if len(found) == 1 else None

    out: list[tuple[int, str, int, str]] = []
    for row in rows:
        written = named(row.dataset_namespace, row.dataset_name)
        if written is None:
            continue
        for column, inputs in row.column_lineage.items():
            own = written[1].columns.get(column.lower())
            if own is None or len(inputs) != 1 or inputs[0]["transform"] != _IDENTITY:
                continue
            read = named(inputs[0]["namespace"], inputs[0]["name"])
            if read is None or read[0] == written[0]:
                continue
            source = read[1].columns.get(inputs[0]["field"].lower())
            if source is not None:
                out.append((written[0], own, read[0], source))
    return out


async def traced_columns(conn: "Connection", table_id: int) -> dict[str, Trace]:
    """Each physical column of ``table_id`` that traces by lineage to a column of another table
    carried unchanged, with what it traces to (module docstring). A column two lineages trace to
    different columns traces to neither. Empty for a table no lineage derives."""
    found: dict[str, set[Trace]] = {}
    for traces in (
        await _defined_traces(conn, table_id),
        await _command_traces(conn, table_id),
    ):
        for own, trace in traces.items():
            found.setdefault(own, set()).add(trace)
    for written, own, read, source in await _reported_copies(conn):
        if written == table_id:
            found.setdefault(own, set()).add(Trace(table_id=read, column=source))
    return {own: next(iter(traces)) for own, traces in found.items() if len(traces) == 1}


async def hubs_read(conn: "Connection", table_id: int) -> set[str]:
    """The entities whose hub a column of ``table_id`` traces to (:func:`traced_columns`)."""
    return {t.hub_of for t in (await traced_columns(conn, table_id)).values() if t.hub_of}


async def reading_tables(conn: "Connection", table_id: int) -> set[int]:
    """The registered tables with a column tracing to a column of ``table_id``
    (:func:`traced_columns`): the views and native definitions that read it, and the tables a
    statement command or a reported job writes from it. A definition names the tables it reads, so
    only one whose text holds ``table_id``'s name (as registered or as SQL names it) is traced; a
    native definition reads only its own source's tables (:func:`_native_view`); a written table
    is traced when an edge the model build recorded (lineage_edges) or a reported column copy
    (:func:`_reported_copies`) reads ``table_id``."""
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
    ids: set[int] = set()
    for c in candidates:
        if c.view_sql:
            text = c.view_sql
        elif c.source_id == row.source_id:
            text = c.source_definition
        else:
            continue
        if any(name in text.lower() for name in names):
            ids.add(c.id)
    written = (
        await conn.execute_core(
            select(lineage_edges.c.target_table_id).where(
                (lineage_edges.c.via_kind == COMMAND)
                & (lineage_edges.c.source_table_id == table_id)
                & lineage_edges.c.target_table_id.is_not(None)
            )
        )
    ).scalars()
    ids.update(written)
    ids.update(w for w, _, read, _ in await _reported_copies(conn) if read == table_id)
    ids.discard(table_id)
    out: set[int] = set()
    for candidate in sorted(ids):
        traces = (await traced_columns(conn, candidate)).values()
        if any(trace.table_id == table_id for trace in traces):
            out.add(candidate)
    return out
