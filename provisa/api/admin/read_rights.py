# Copyright (c) 2026 Kenneth Stott
# Canary: 6e8edd5f-720d-4b2d-82ee-948eb9b1c6e7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What of the model an admin-API caller may be told (REQ-2152).

A capability opens a feature; what the feature names stays within the caller's grants. The
catalog itself is narrowed by :mod:`provisa.api.admin.catalog_scope`; this module answers the
same question for the things a feature NAMES while doing something else -- the dependents a
column rename would break (REQ-1484), the objects a refused delete is still referred to by
(REQ-1918):

- a table, view or materialized view: the acting role is served a column of it;
- a column, a relationship end, a tag on a column: the acting role is served that column; a tag
  on a row rule or a metric: the caller may read that rule or metric (REQ-2208);
- a metric or a command: it is granted to the acting role;
- a glossary term: the caller's domains read it;
- a tag on a term or on a library document or section: the caller reads the term, or the
  document's domains, as a term's;
- a declared property graph: the caller reaches its domain (REQ-2515).

Anything else a refusal names (a domain, a source, a role, a region...) is not a field, table,
column or check, and is named as before.
"""

# Requirements: REQ-2152, REQ-1484, REQ-1918

from __future__ import annotations

import types
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from provisa.core.view_builds import built_view

if TYPE_CHECKING:
    from provisa.core.database import Connection
    from provisa.core.repositories.integrity import Dependent


@dataclass(frozen=True)
class DependentsReader:  # REQ-2152
    """What the caller may read: a dependent it cannot read is left out of the answer, whatever
    right opened the feature.

    ``column(table_id, column)``: the caller is served that column (``None``: any column of the
    table); ``metric(row)``: the metric (its stored row) is granted to it; ``term(domains)``: a term
    scoped to ``domains`` is readable to it; ``command(name)``: the command is assigned to it;
    ``agent(row)``: the caller is entitled to the agent (its stored row), or is its to define (REQ-2465)."""

    column: Callable[[int, str | None], bool]
    metric: Callable[[dict], bool]
    term: Callable[[set[str]], bool]
    command: Callable[[str], bool]
    agent: Callable[[dict], bool]


#: Provisa's own identity (REQ-2152's second exception: builds, fakes, checkers), which reads
#: everything and shows nothing to a person.
SERVICE_READER = DependentsReader(
    column=lambda table_id, column: True,
    metric=lambda row: True,
    term=lambda domains: True,
    command=lambda name: True,
    agent=lambda row: True,
)


def reader_for(info: Any) -> DependentsReader:
    """The reader of the caller behind a GraphQL ``info``: the columns its acting role is served,
    the metrics and commands granted to it, the terms its domains read."""
    from provisa.api.admin.capabilities import allowed_domains_request
    from provisa.api.admin.catalog_scope import catalog_scope
    from provisa.api.admin.schema_query import _sees_agent, _sees_metric
    from provisa.api.app import state
    from provisa.core.glossary import readable_term
    from provisa.security.meta_role import acting_roles
    from provisa.security.mutation_authz import command_reachable

    scope = catalog_scope(info)
    context = info.context
    request = context.get("request") if isinstance(context, dict) else context.request
    allowed = None if scope.whole else allowed_domains_request(request)

    def _command(name: str) -> bool:
        if scope.whole:
            return True
        # A name is one command, whichever registry holds it (REQ-1385).
        command = (getattr(state, "tracked_functions", None) or {}).get(name) or (
            getattr(state, "tracked_webhooks", None) or {}
        ).get(name)
        if command is None or scope.role is None:
            return False
        return any(
            command_reachable(command, {"id": r, **state.roles[r]})
            for r in acting_roles(state, scope.role)
            if r in state.roles
        )

    return DependentsReader(
        column=scope.lists_column,
        metric=lambda row: _sees_metric(info, row),
        term=lambda domains: scope.whole or readable_term(allowed, domains),
        command=_command,
        agent=lambda row: _sees_agent(info, row),
    )


def reader_for_request(request: Any) -> DependentsReader:
    """:func:`reader_for` for a REST handler's ``request``."""
    return reader_for(types.SimpleNamespace(context={"request": request}))


async def _tables_named(conn: "Connection", names: list[str]) -> list[int]:
    from provisa.core.schema_org import registered_tables

    if not names:
        return []
    res = await conn.execute_core(
        select(registered_tables.c.id).where(registered_tables.c.table_name.in_(names))
    )
    return [r.id for r in res.fetchall()]


async def _readable(conn: "Connection", reader: DependentsReader, dependent: "Dependent") -> bool:
    from provisa.core.repositories.glossary import term_domains
    from provisa.core.schema_org import (
        agents,
        materialized_views,
        metrics,
        property_graphs,
        registered_tables,
        rls_rules,
        table_columns,
        tag_assignments,
    )

    kind, key = dependent.ref.kind, dependent.ref.id
    if kind == "table":
        return reader.column(int(key), None)
    if kind == "column":
        row = (
            await conn.execute_core(
                select(table_columns.c.table_id, table_columns.c.column_name).where(
                    table_columns.c.id == key
                )
            )
        ).fetchone()
        return row is not None and reader.column(row.table_id, row.column_name)
    if kind == "relationship":
        return await relationship_readable(conn, reader, str(key))
    if kind == "metric":
        row = (await conn.execute_core(select(metrics).where(metrics.c.name == key))).fetchone()
        return row is not None and reader.metric(dict(row._mapping))
    if kind == "agent":  # REQ-2465
        row = (await conn.execute_core(select(agents).where(agents.c.name == key))).fetchone()
        return row is not None and reader.agent(dict(row._mapping))
    if kind == "property_graph":  # REQ-2515
        row = (
            await conn.execute_core(
                select(property_graphs.c.domain_id).where(property_graphs.c.name == key)
            )
        ).fetchone()
        return row is not None and reader.term({row.domain_id})
    if kind == "command":
        return reader.command(str(key))
    if kind == "glossary_term":
        return reader.term((await term_domains(conn)).get(int(key), set()))
    if kind == "row_filter":
        row = (
            await conn.execute_core(select(rls_rules.c.table_id).where(rls_rules.c.id == key))
        ).fetchone()
        return row is not None and (row.table_id is None or reader.column(row.table_id, None))
    if kind == "tag_assignment":
        row = (
            await conn.execute_core(select(tag_assignments).where(tag_assignments.c.id == key))
        ).fetchone()
        return row is not None and await _tag_assignment_readable(conn, reader, dict(row._mapping))
    if kind == "materialized_view":
        # A view's storage row is kept under its build's id (core.view_builds); any other materialized view is named by the tables it reads.
        view = built_view(str(key))
        if view is not None:
            res = await conn.execute_core(
                select(registered_tables.c.id).where(
                    registered_tables.c.schema_name + "." + registered_tables.c.table_name == view
                )
            )
            tables = [r.id for r in res.fetchall()]
        else:
            row = (
                await conn.execute_core(
                    select(materialized_views.c.source_tables).where(materialized_views.c.id == key)
                )
            ).fetchone()
            names = list(row.source_tables or []) if row is not None else []
            tables = await _tables_named(conn, names)
        return bool(tables) and all(reader.column(t, None) for t in tables)
    return True


async def _tag_assignment_readable(
    conn: "Connection", reader: DependentsReader, row: dict
) -> bool:  # REQ-2152
    """A tag assignment is read as the object it is on: a table's or column's as that column is
    served, a row rule's or metric's as that rule or metric is (REQ-2208), a term's as the term is
    read (REQ-2145), a domain's where the caller reaches it (REQ-1375), and a library document's or section's as the document is: by its domains,
    the rule a term is read by (REQ-2185, REQ-2208)."""
    from provisa.core.repositories.glossary import term_domains

    kind = row["object_type"]
    if kind == "term":
        return reader.term((await term_domains(conn)).get(row["term_id"], set()))
    if kind == "domain":  # REQ-1375
        return reader.term({row["domain_id"]})
    if kind == "command_column":  # REQ-1159: read as the command whose output it is
        return reader.command(row["command_name"])
    if kind in ("document", "section"):
        from provisa.reference_library import store

        document = await store.document(conn, row["document_id"])
        return document is not None and reader.term(set(document.domains))
    # REQ-2208: a tag on a row rule or a metric is read by whoever may read that rule or metric.
    if row["rls_rule_id"] is not None:
        return await _readable(conn, reader, _ref_dependent("row_filter", row["rls_rule_id"]))
    if row["metric_name"] is not None:
        return await _readable(conn, reader, _ref_dependent("metric", row["metric_name"]))
    if row["agent_name"] is not None:  # REQ-2465
        return await _readable(conn, reader, _ref_dependent("agent", row["agent_name"]))
    return row["table_id"] is None or reader.column(row["table_id"], row["column_name"])


async def tag_assignment_readable(
    conn: "Connection", reader: DependentsReader, row: dict
) -> bool:  # REQ-2152, REQ-2208
    """Whether ``reader`` may be told of the tag assignment ``row`` (a row as
    ``repositories.tag.list_assignments`` or ``list_library_assignments`` answers it)."""
    return await _tag_assignment_readable(conn, reader, row)


def _ref_dependent(kind: str, key: Any) -> "Dependent":
    """A bare dependent naming ``kind`` ``key``, to ask :func:`_readable` about an object another
    one is on."""
    from provisa.core.repositories.integrity import Dependent, ObjectRef

    return Dependent(ObjectRef(kind, key), via=())


async def relationship_readable(conn: "Connection", reader: DependentsReader, rel_id: str) -> bool:
    """Whether ``reader`` is served every column relationship ``rel_id`` joins on, and the table
    it goes through; a relationship that does not exist is not readable."""
    from provisa.core.schema_org import relationships

    row = (
        await conn.execute_core(select(relationships).where(relationships.c.id == rel_id))
    ).fetchone()
    if row is None:
        return False
    ends = [
        (row.source_table_id, row.source_column),
        (row.target_table_id, row.target_column),
        (row.via_table_id, None),
    ]
    parameters = await _parameters_of(conn, {t for t, _ in ends if t is not None})
    return all(
        # REQ-1986: a parameter is the table's input, not a column served to a role: a reader of
        # the table reads it.
        reader.column(table_id, None if (table_id, c) in parameters else c)
        for table_id, column in ends
        if table_id is not None
        # A composite key lists its columns comma-separated (REQ-1586).
        for c in ([part.strip() for part in column.split(",")] if column else [None])
    )


async def _parameters_of(conn: "Connection", table_ids: set[int]) -> set[tuple[int, str]]:
    """Each (table id, column) of ``table_ids`` that is a parameter of its table (REQ-1986)."""
    from provisa.core.schema_org import table_columns

    rows = (
        await conn.execute_core(
            select(table_columns.c.table_id, table_columns.c.column_name).where(
                table_columns.c.table_id.in_(table_ids),
                table_columns.c.native_filter_type.is_not(None),
            )
        )
    ).fetchall()
    return {(r.table_id, r.column_name) for r in rows}


async def readable_dependents(
    conn: "Connection", reader: DependentsReader, dependents: "list[Dependent]"
) -> "list[Dependent]":
    """The ``dependents`` ``reader`` may be told of (REQ-2152)."""
    return [d for d in dependents if await _readable(conn, reader, d)]


def referred_text(lead: str, readable: "list[Dependent]") -> str:
    """A refusal's message (REQ-1918, REQ-2152): ``lead`` and the dependents its caller may read,
    or, when it may read none of them, that what still refers to the object is outside its grants
    -- the refusal stands either way, naming and counting nothing else."""
    if not readable:
        return f"{lead} objects outside your grants"
    return f"{lead}: " + ", ".join(f"{d.ref.kind} {d.name or d.ref.id}" for d in readable)


async def refusal(
    conn: "Connection", reader: DependentsReader, refused: Any
) -> tuple[str, list[dict]]:
    """A delete refusal (REQ-1918) as ``reader`` is answered it (REQ-2152): its message and the
    dependents it lists, only those ``reader`` may read and never how many there are. A refusal
    with no dependents (a system object) is answered as raised. ``conn`` is the connection the
    refused delete ran on."""
    if not refused.dependents:
        return str(refused), []
    readable = await readable_dependents(conn, reader, refused.dependents)
    return referred_text(refused.lead, readable), [d.as_dict() for d in readable]


async def readable_columns_report(
    conn: "Connection", reader: DependentsReader, columns: "dict[str, list[Dependent]]"
) -> dict[str, list[dict]]:
    """A refused column drop's report (REQ-1918) as ``reader`` is answered it (REQ-2152): each
    column with only the dependents ``reader`` may read."""
    return {
        column: [d.as_dict() for d in await readable_dependents(conn, reader, dependents)]
        for column, dependents in columns.items()
    }


def column_drop_text(table_name: str, report: dict[str, list[dict]]) -> str:
    """A refused column drop's message, naming per column only the readable dependents in
    ``report`` (:func:`readable_columns_report`), or that they are outside the caller's grants."""
    named = "; ".join(
        f"{column} (referred to by"
        + (
            ": " + ", ".join(f"{d['kind']} {d['name'] or d['id']}" for d in dependents)
            if dependents
            else " objects outside your grants"
        )
        + ")"
        for column, dependents in report.items()
    )
    return f"Table {table_name!r} cannot drop column(s) that are still referred to: {named}"


async def served_columns_of(conn: "Connection", scope: Any, table_id: int) -> set[str] | None:
    """The physical columns of table ``table_id`` the caller behind ``scope`` (its
    :class:`~provisa.api.admin.catalog_scope.CatalogScope`) is served; None when nothing narrows
    it. A table no schema build compiled yet is judged by the rule over its stored grants
    (``CatalogScope.answered_columns``), read here (REQ-2152)."""
    from provisa.core.schema_org import registered_tables, table_columns

    if scope.whole:
        return None
    if table_id in scope.compiled or table_id in scope.served:
        return scope.served.get(table_id, set())
    domain = (
        await conn.execute_core(
            select(
                registered_tables.c.domain_id,
                registered_tables.c.table_name,
                registered_tables.c.computed_columns,
            ).where(registered_tables.c.id == table_id)
        )
    ).fetchone()
    if domain is None:
        return set()
    columns = await conn.execute_core(
        select(
            table_columns.c.column_name, table_columns.c.visible_to, table_columns.c.scope
        ).where(table_columns.c.table_id == table_id)
    )
    return scope.stored_columns(
        {
            "id": table_id,
            "domain_id": domain.domain_id,
            "table_name": domain.table_name,
            "computed_columns": domain.computed_columns,
            "columns": [dict(r._mapping) for r in columns.fetchall()],
        }
    )


async def served_columns_request(
    conn: "Connection", request: Any, table_id: int
) -> set[str] | None:
    """:func:`served_columns_of` for a REST handler's ``request``."""
    from provisa.api.admin.catalog_scope import catalog_scope

    return await served_columns_of(
        conn, catalog_scope(types.SimpleNamespace(context={"request": request})), table_id
    )


async def serves_every_column(conn: "Connection", scope: Any, table_id: int) -> bool:
    """Whether the caller behind ``scope`` is served every stored column of ``table_id``."""
    from provisa.core.schema_org import table_columns

    served = await served_columns_of(conn, scope, table_id)
    if served is None:
        return True
    stored = await conn.execute_core(
        select(table_columns.c.column_name).where(table_columns.c.table_id == table_id)
    )
    return all(r.column_name in served for r in stored.fetchall())


def role_within(state: Any, scope: Any, role: str) -> bool:
    """Whether every column ``role`` is served is served to the caller behind ``scope`` too: the
    roles a caller may hand its reads to (REQ-2152, ruling Q8 -- what you cannot read, you cannot
    give). A caller nothing narrows holds every role's reads."""
    from provisa.api.flight.catalog import role_visibility

    if scope.whole:
        return True
    return all(
        columns <= scope.served.get(table_id, set())
        for table_id, columns in role_visibility(state, role).items()
    )


async def readable_addresses(
    conn: "Connection", reader: DependentsReader, addresses: list[str]
) -> list[str]:
    """The table (``source.schema.table``) and column (``source.schema.table.column``)
    addresses of ``addresses`` that ``reader`` may be told of (REQ-2152)."""
    from provisa.core.schema_org import registered_tables as rt

    rows = (
        await conn.execute_core(select(rt.c.id, rt.c.source_id, rt.c.schema_name, rt.c.table_name))
    ).fetchall()
    ids = {(r.source_id, r.schema_name, r.table_name): r.id for r in rows}
    told = []
    for address in addresses:
        parts = address.split(".")
        table_id = ids.get((parts[0], parts[1], parts[2]))
        column = parts[3] if len(parts) > 3 else None
        if table_id is not None and reader.column(table_id, column):
            told.append(address)
    return told


async def told_glossary_refusal(
    conn: "Connection", reader: DependentsReader, refused: Any
) -> tuple[str, str]:
    """A glossary refusal naming tables (``TermIsClass.tables``) or columns
    (``TermIsProperty.columns``) as ``reader`` is answered it (REQ-2152): its message and the
    names it lists, only those ``reader`` may read; when it may read none, that they are outside
    its grants. The refusal stands either way."""
    field = "tables" if hasattr(refused, "tables") else "columns"
    readable = await readable_addresses(conn, reader, getattr(refused, field))
    names = readable or ["outside your grants"]
    return str(type(refused)(refused.term, names)), ", ".join(names)
