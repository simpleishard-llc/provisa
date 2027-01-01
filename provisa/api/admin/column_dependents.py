# Copyright (c) 2026 Kenneth Stott
# Canary: 8a2d47c1-93be-4f05-b7e6-51c0d9f3a284
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Registry scan for a column's dependents (REQ-1484), as its caller may read them (REQ-2152).

Advisory, not a gate: the answer is shown to the administrator before a save that renames a SQL alias
or drops a column, and they decide. Because it only ever informs, the scans over free SQL text
(metric expressions, RLS predicates, DQ contracts) match the column name as an identifier token
rather than resolving scope — over-reporting a candidate is the safe direction for a warning, and a
missed one is what the administrator would have got anyway.

Two reference styles, per :mod:`provisa.lineage.dependents`: artifacts authored against the EXPOSED
name (alias, else the snake_case default) break on a rename as well as a removal; artifacts storing
the PHYSICAL ``column_name`` break only on removal.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from sqlalchemy import or_, select

from provisa.compiler.naming import apply_sql_name, domain_to_sql_name
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.schema_org import (
    glossary_term_edges,
    glossary_term_commands,
    glossary_term_experts,
    glossary_term_refs,
    glossary_terms,
    metrics,
    registered_tables,
    relationships,
    rls_rules,
    table_columns,
    tag_assignments,
)
from provisa.api.admin.read_rights import DependentsReader
from provisa.lineage.dependents import Dependent, graph_dependents, relation_candidates

if TYPE_CHECKING:
    from provisa.core.database import Connection


def _mentions(sql_text: str | None, name: str) -> bool:
    """Whether ``name`` appears in ``sql_text`` as a whole identifier token."""
    if not sql_text:
        return False
    return re.search(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", sql_text) is not None


async def _glossary_dependents(
    conn: "Connection", table_id: int, column_name: str, reader: DependentsReader
) -> list[Dependent]:
    """The glossary terms this column is bound to, each stating what removing it would do.

    Removing a column drops its ref and settles the term (REQ-1387), so the outcome is already
    decided at this point and the administrator should read it rather than infer it: a term that
    still has another column is untouched, a term a curator has worked on is kept but taken out
    of service, and a blank term derived from this column alone is deleted with it.
    """
    rows = (
        await conn.execute_core(
            select(glossary_terms.c.id, glossary_terms.c.name, glossary_terms.c.definition)
            .select_from(
                glossary_term_refs.join(
                    glossary_terms, glossary_term_refs.c.term_id == glossary_terms.c.id
                )
            )
            .where(
                glossary_term_refs.c.table_id == table_id,
                glossary_term_refs.c.column_name == column_name,
            )
        )
    ).fetchall()
    from provisa.core.repositories.glossary import term_domains

    scopes = await term_domains(conn)
    rows = [r for r in rows if reader.term(scopes.get(r.id, set()))]
    if not rows:
        return []
    term_ids = [r.id for r in rows]
    other_refs = {
        r.term_id
        for r in (
            await conn.execute_core(
                select(glossary_term_refs.c.term_id).where(
                    glossary_term_refs.c.term_id.in_(term_ids),
                    ~(
                        (glossary_term_refs.c.table_id == table_id)
                        & (glossary_term_refs.c.column_name == column_name)
                    ),
                )
            )
        ).fetchall()
    }
    with_edges = {
        tid
        for r in (
            await conn.execute_core(
                select(glossary_term_edges.c.from_term_id, glossary_term_edges.c.to_term_id).where(
                    (
                        glossary_term_edges.c.from_term_id.in_(term_ids)
                        | glossary_term_edges.c.to_term_id.in_(term_ids)
                    )
                    # REQ-2281 rule 2: a proposed edge depends on nothing a person stated.
                    & (glossary_term_edges.c.status == "confirmed")
                )
            )
        ).fetchall()
        for tid in (r.from_term_id, r.to_term_id)
    }
    with_experts = {
        r.term_id
        for r in (
            await conn.execute_core(
                select(glossary_term_experts.c.term_id).where(
                    glossary_term_experts.c.term_id.in_(term_ids)
                )
            )
        ).fetchall()
    }
    with_commands = {  # REQ-2178
        r.term_id
        for r in (
            await conn.execute_core(
                select(glossary_term_commands.c.term_id).where(
                    glossary_term_commands.c.term_id.in_(term_ids)
                )
            )
        ).fetchall()
    }
    curated = with_edges | with_experts | with_commands
    out = []
    for r in rows:
        if r.id in other_refs:
            detail = "bound term, keeps its other columns"
        elif (r.definition or "").strip() or r.id in curated:
            detail = "bound term, curated — kept but taken out of service"
        else:
            detail = "bound term, derived and blank — deleted with the column"
        out.append(Dependent("glossary", r.name, detail, "remove"))
    return out


async def _table_row(conn: "Connection", table_id: int) -> dict:
    res = await conn.execute_core(
        select(registered_tables).where(registered_tables.c.id == table_id)
    )
    row = res.fetchone()
    if row is None:
        raise ValueError(f"table {table_id} is not registered")
    return dict(row._mapping)


async def _exposed_names(conn: "Connection", table_id: int) -> dict[str, str]:
    """physical ``column_name`` → exposed name (``alias`` or the snake_case default).

    Mirrors ``schema_helpers.computed_sql_alias``, which is the only name the SQL and GraphQL
    surfaces ever show."""
    res = await conn.execute_core(
        select(table_columns.c.column_name, table_columns.c.alias).where(
            table_columns.c.table_id == table_id
        )
    )
    return {r.column_name: (r.alias or apply_sql_name(r.column_name)) for r in res.fetchall()}


async def _federation_graph(conn: "Connection"):
    """The merged column-level federation graph over every registered view definition.

    Same inputs as ``GET /admin/lineage/federation`` (``lineage_router._fetch_view_rows`` /
    ``_registry_views``), read here directly off the connection the caller already holds."""
    from provisa.api.app import state
    from provisa.lineage.merge import build_federation_graph_incremental

    res = await conn.execute_core(
        select(
            registered_tables.c.domain_id,
            registered_tables.c.table_name,
            registered_tables.c.view_sql,
        ).where(
            registered_tables.c.source_id == DERIVED_SOURCE_ID,
            registered_tables.c.view_sql.is_not(None),
        )
    )
    from provisa.api.admin.lineage_router import _registry_views

    views, mats = _registry_views(
        [dict(r._mapping) for r in res.fetchall()], getattr(state, "mv_registry", None)
    )
    commands = getattr(state, "tracked_functions", None) or {}
    merged = build_federation_graph_incremental(
        views, commands=commands, materialized_relations=mats
    )
    from provisa.lineage.commands import with_command_writes

    # REQ-2001: a statement command's write is a dependent of every column it reads or writes.
    return with_command_writes(merged, commands).graph


async def _view_tables(conn: "Connection") -> dict[str, int]:
    """A registered view's relation (as the federation graph names it) → its table id."""
    res = await conn.execute_core(
        select(
            registered_tables.c.id, registered_tables.c.domain_id, registered_tables.c.table_name
        ).where(
            registered_tables.c.source_id == DERIVED_SOURCE_ID,
            registered_tables.c.view_sql.is_not(None),
        )
    )
    return {f"{domain_to_sql_name(r.domain_id)}.{r.table_name}": r.id for r in res.fetchall()}


def _graph_readable(dependent: Dependent, views: dict[str, int], reader: DependentsReader) -> bool:
    if dependent.kind == "command":
        return reader.command(dependent.name)
    table_id = views.get(dependent.name)
    return table_id is not None and reader.column(table_id, None)


async def _exposed_name_dependents(
    conn: "Connection", row: dict, exposed: str, graph, reader: DependentsReader
) -> list[Dependent]:
    """Artifacts authored against the column's exposed name — they break on rename OR removal."""
    table_sql = apply_sql_name(row["alias"] or row["table_name"])
    domain_sql = domain_to_sql_name(row["domain_id"]) if row["domain_id"] else ""
    views = await _view_tables(conn)
    out = [
        d
        for d in graph_dependents(graph, relation_candidates(domain_sql, table_sql), exposed)
        if _graph_readable(d, views, reader)
    ]

    mres = await conn.execute_core(
        select(metrics.c.name, metrics.c.expression, metrics.c.visible_to)
    )
    out += [
        Dependent("metric", r.name, f"expression references {exposed}", "rename")
        for r in mres.fetchall()
        if _mentions(r.expression, exposed) and reader.metric(dict(r._mapping))
    ]

    rres = await conn.execute_core(
        select(rls_rules.c.role_id, rls_rules.c.filter_expr).where(
            or_(
                rls_rules.c.table_id == row["id"],
                rls_rules.c.domain_id == row["domain_id"],
                # REQ-1384: a rule on a tag the table carries is applied to the table too.
                rls_rules.c.tag_id.in_(
                    select(tag_assignments.c.base_tag_id).where(
                        tag_assignments.c.table_id == row["id"],
                        tag_assignments.c.object_type == "table",
                    )
                ),
            )
        )
    )
    from provisa.encryption import encryption_service

    out += [
        Dependent("rls", f"{r.role_id}", f"filter references {exposed}", "rename")
        for r in rres.fetchall()
        if _mentions(encryption_service().decrypt(bytes(r.filter_expr)).decode("utf-8"), exposed)
    ]

    dres = await conn.execute_core(
        select(
            registered_tables.c.id, registered_tables.c.table_name, registered_tables.c.dq_contract
        ).where(registered_tables.c.dq_contract.is_not(None))
    )
    out += [
        Dependent("dq_contract", r.table_name, f"contract references {exposed}", "rename")
        for r in dres.fetchall()
        if _mentions(r.dq_contract, exposed) and reader.column(r.id, None)
    ]

    vres = await conn.execute_core(
        select(
            registered_tables.c.id, registered_tables.c.table_name, registered_tables.c.view_metrics
        ).where(registered_tables.c.view_metrics.is_not(None))
    )
    for r in vres.fetchall():
        if not reader.column(r.id, None):
            continue
        spec = r.view_metrics or {}
        refs = list(spec.get("dimensions") or []) + list(spec.get("filters") or [])
        if any(_mentions(ref, exposed) for ref in refs):
            out.append(
                Dependent("metric_view", r.table_name, f"grain references {exposed}", "rename")
            )

    # The table's own MV row identity names its OUTPUT columns, i.e. exposed names.
    for field, label in (("mv_primary_key", "MV primary key"), ("business_key", "business key")):
        if exposed in (row.get(field) or []):
            out.append(Dependent("mv_key", row["table_name"], label, "rename"))
    return out


async def _physical_name_dependents(
    conn: "Connection", row: dict, column_name: str, reader: DependentsReader
) -> list[Dependent]:
    """Artifacts storing the physical ``column_name`` — they break only on removal."""
    out: list[Dependent] = []
    tid = row["id"]

    rres = await conn.execute_core(
        select(
            relationships.c.id,
            relationships.c.source_table_id,
            relationships.c.target_table_id,
            relationships.c.source_column,
            relationships.c.target_column,
        ).where(
            or_(
                relationships.c.source_table_id == tid,
                relationships.c.target_table_id == tid,
            )
        )
    )
    for r in rres.fetchall():
        if r.source_table_id == tid and r.source_column == column_name:
            other = (r.target_table_id, r.target_column)
        elif r.target_table_id == tid and r.target_column == column_name:
            other = (r.source_table_id, r.source_column)
        else:
            continue
        # A relationship to a function has no target table: nothing at its other end to read.
        if other[0] is None or reader.column(other[0], other[1]):
            out.append(Dependent("relationship", r.id, "join column", "remove"))

    out += await _glossary_dependents(conn, tid, column_name, reader)

    tres = await conn.execute_core(
        select(tag_assignments.c.tag_id).where(
            tag_assignments.c.table_id == tid,
            tag_assignments.c.column_name == column_name,
        )
    )
    out += [Dependent("tag", r.tag_id, "column tag", "remove") for r in tres.fetchall()]

    if row.get("watermark_column") == column_name:
        out.append(Dependent("watermark", row["table_name"], "watermark column", "remove"))
    # REQ-2074: a write grant that names the column, among its columns or its presets.
    from provisa.core.repositories import write_grant as write_grant_repo

    for grant in await write_grant_repo.for_table(conn, tid):
        presets = {p["column"] for p in grant["presets"]}
        if column_name in grant["columns"] or column_name in presets:
            out.append(
                Dependent(
                    "write_grant",
                    f"{grant['role']} {grant['operation']} on {row['table_name']}",
                    "write grant column",
                    "remove",
                )
            )
    return out


async def dependents_for(
    conn: "Connection",
    table_id: int,
    *,
    renamed: list[str],
    removed: list[str],
    reader: DependentsReader,
) -> dict[str, list[Dependent]]:
    """physical column name → the artifacts a pending edit would break (REQ-1484) that ``reader``
    may read (REQ-2152).

    ``renamed`` names columns whose SQL alias is changing (their CURRENT exposed name is what
    dependents were authored against); ``removed`` names columns being dropped, which breaks both
    reference styles. A column ``reader`` is not served is answered as one the table lacks."""
    row = await _table_row(conn, table_id)
    exposed = await _exposed_names(conn, table_id)
    graph = await _federation_graph(conn)

    out: dict[str, list[Dependent]] = {}
    for name in dict.fromkeys([*renamed, *removed]):
        if name not in exposed or not reader.column(table_id, name):
            raise ValueError(f"column {name!r} is not a column of table {table_id}")
        found = await _exposed_name_dependents(conn, row, exposed[name], graph, reader)
        if name in removed:
            found += await _physical_name_dependents(conn, row, name, reader)
        if found:
            out[name] = found
    return out
