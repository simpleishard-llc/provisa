# Copyright (c) 2026 Kenneth Stott
# Canary: a5f0c9e2-7d14-4b63-8a02-3e6f1c9d5b70
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Column-level lineage graph endpoint (REQ-1160).

Returns the full node+edge lineage DAG for a SQL statement (or a registered view's definition),
computed STATICALLY from the definition plus each command's declared I/O contract — command boundaries
are first-class, non-opaque nodes. The payload is render-ready graph JSON for the UI DAG viz.
"""

from __future__ import annotations

import dataclasses

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from sqlglot.errors import SqlglotError

from provisa.api.admin.capabilities import has_capability_request, require_capability_request
from provisa.lineage.computed import (
    ComputedTable,
    readable_computed,
    with_computed_columns,
    with_computed_hops,
)
from provisa.lineage.graph import LineageGraph, build_column_graph
from provisa.lineage.merge import MergedGraph
from provisa.lineage.native import NativeTable, natives_payload, sql_column_name, with_native_hop
from provisa.lineage.read_rights import readable_graph
from provisa.lineage.statement import refuse_untraced
from provisa.lineage.reported import (
    RegisteredTable,
    ReportedJob,
    add_reported_lineage,
    reported_jobs,
    reported_seeds,
)
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.repositories import data_product as data_product_repo
from provisa.core.view_builds import view_build_id

router = APIRouter()


class LineageGraphRequest(BaseModel):
    sql: str
    dialect: str = "postgres"


def _referenced_relations(sql: str, dialect: str) -> set[str]:
    """The relation names a statement reads, as ``<schema>.<table>`` (or bare) — used to detect when a
    statement references a registered view so that view's lineage can be spliced in."""
    import sqlglot
    from sqlglot import exp

    try:
        tree = sqlglot.parse_one(sql, read=dialect)
    except SqlglotError:
        return set()
    return {f"{t.db}.{t.name}" if t.db else t.name for t in tree.find_all(exp.Table)}


def lineage_graph_for(
    sql: str,
    commands: dict[str, dict] | None,
    dialect: str = "postgres",
    *,
    views: list[tuple[str, str]] | None = None,
    materialized: set[str] | None = None,
    natives: list[NativeTable] | None = None,
    relations: list[str] | None = None,
    columns: dict[str, list[str]] | None = None,
    computed: list[ComputedTable] | None = None,
) -> dict:
    """The render-ready lineage graph JSON for ``sql``: :func:`statement_graph`'s graph with every
    native box it draws."""
    graph = statement_graph(
        sql,
        commands,
        dialect,
        views=views,
        materialized=materialized,
        natives=natives,
        relations=relations,
        columns=columns,
        computed=computed,
    )
    return _payload(graph, natives_payload(graph, natives or []))


def statement_graph(
    sql: str,
    commands: dict[str, dict] | None,
    dialect: str = "postgres",
    *,
    views: list[tuple[str, str]] | None = None,
    materialized: set[str] | None = None,
    natives: list[NativeTable] | None = None,
    relations: list[str] | None = None,
    columns: dict[str, list[str]] | None = None,
    computed: list[ComputedTable] | None = None,
) -> LineageGraph:
    """Build the lineage graph for ``sql`` (REQ-1160/REQ-1161). Pure core, testable
    without the app: ``commands`` maps command name → its registry dict so inline command nodes splice
    their declared taint-closure. When ``sql`` references a registered view (``views`` = (relation,
    definition) pairs), that view's own definition is expanded and stitched in — so selecting from a
    view or MV shows its FULL lineage down to base sources, not the view as an opaque leaf.
    ``natives`` are the base tables' native hops (REQ-2116), drawn beneath their source columns.
    ``relations`` are the registered base tables, by which a bare table reference is named in full
    (as the federation graph names it) so it is the registry's own node.
    ``computed`` are the registered tables' computed columns (REQ-2378): each one the statement
    reads is a hop of its own, traced to the columns its expression reads.
    ``columns`` are the registered relations' columns by relation, for which a ``*`` in the
    statement's select list stands.
    Raises :class:`~provisa.lineage.statement.UntraceableStatement` (a ValueError, surfaced as 422
    by the endpoint) for a statement it cannot trace (REQ-1161, amended 2026-12-20): one that does
    not parse, names a relation or command the model does not hold, or has no result column
    deriving from a source."""
    from provisa.lineage.graph import requalify_relations
    from provisa.lineage.merge import _bare_to_full, build_federation_graph, merge_graphs
    from provisa.lineage.statement import (
        expand_stars,
        parse_statement,
        refuse_unresolved,
        refuse_untraced,
        unresolved_references,
    )

    view_map = dict(views or [])
    tree = parse_statement(sql, dialect)
    registry = {"relations": relations or [], "view_relations": list(view_map)}
    refuse_unresolved(unresolved_references(tree, commands=commands or {}, **registry))
    if expand_stars(tree, columns=columns or {}, **registry):
        sql = tree.sql(dialect=dialect)
    try:
        stmt = build_column_graph(sql, dialect=dialect, commands=commands or {})
    except SqlglotError as exc:
        raise ValueError(f"could not parse SQL for lineage: {exc}") from exc
    # Transitive closure: a referenced view may itself read other views (pet_store.fun reads
    # pet_store.test). Expand ALL of them, not just the directly-referenced ones, so the statement
    # traces through every intervening view down to the base sources — the FULL lineage.
    closure = _referenced_view_closure(sql, view_map, dialect)
    # The statement graph names a ``schema.table`` reference by its bare table (sqlglot drops the
    # schema), so ``pet_store.test`` becomes ``test`` and would NOT match the view's qualified output
    # node. Requalify those refs to the full relation first, so the stitch lands.
    requalify_relations(stmt, _bare_to_full([rel for rel, _ in closure], relations or []))
    if not closure:
        stmt = with_computed_hops(stmt, computed or [])
        with_native_hop(stmt, natives or [])
        refuse_untraced(stmt)
        return stmt
    # Expand each view to its own lineage (down to base sources), then stitch the statement on top: a
    # view's output node ``<schema>.<table>.<col>`` shares the id the statement (or a downstream view)
    # reads it by, so merge_graphs connects them. A ``SELECT *`` (empty statement graph) simply yields
    # the view's lineage — exactly "the lineage of the columns in this view".
    fed = build_federation_graph(
        closure,
        commands=commands or {},
        materialized_relations=materialized or set(),
        extra_relations=relations or [],
    )
    graph = with_computed_hops(merge_graphs([fed.graph, stmt]).graph, computed or [])
    with_native_hop(graph, natives or [])
    refuse_untraced(graph)
    return graph


def _payload(graph: LineageGraph, natives: dict[str, dict]) -> dict:
    out = graph.to_dict()
    out["natives"] = natives
    return out


def _natives_for(request: Request, graph: LineageGraph, natives: list[NativeTable]) -> dict:
    """The native boxes ``graph`` draws, with their address and how each table is served: source
    configuration, so answered only to a user with source registration (REQ-2116). The native
    nodes themselves follow the read rights of the columns they feed (:func:`caller_lineage`)."""
    if not has_capability_request(request, "source_registration"):
        return {}
    return natives_payload(graph, natives)


def caller_lineage(
    request: Request,
    state,
    graph: LineageGraph,
    column_rows: list[dict],
    computed: list[ComputedTable],
) -> LineageGraph:
    """``graph`` cut to what the caller reads: the registered columns the role the request acts
    as is served (its compiled context, the narrowing every schema surface reads), the native
    fields beneath them, and nothing else (REQ-1161). Every lineage read answers through this."""
    return role_lineage(state, getattr(request.state, "role", None), graph, column_rows, computed)


def role_lineage(
    state,
    role_id: str | None,
    graph: LineageGraph,
    column_rows: list[dict],
    computed: list[ComputedTable],
) -> LineageGraph:
    """:func:`caller_lineage` for a named role, where there is no request (a preflight's build
    role, a scheduled publish's target role)."""
    registered, readable = _role_reads(state, role_id, column_rows, computed)
    cut = readable_graph(graph, registered=registered, readable=readable)
    return _definitions_withheld(state, role_id, cut, registered)


def _definitions_withheld(
    state, role_id: str | None, graph: LineageGraph, registered: set[str]
) -> LineageGraph:
    """REQ-2426: ``graph`` with no text of a view's definition its reader is not shown
    (compiler.view_definition): each edge into one of that view's columns, or into a step of it
    (a node feeding only such columns), keeps its ends and loses its expression, as an edge with a
    hidden input does (lineage.read_rights). ``graph`` is not changed."""
    from provisa.api.view_definitions import withheld_views
    from provisa.lineage.graph import Edge

    hidden = withheld_views(state, role_id)
    withheld = {
        _relation_of(t["domain_id"], t["table_name"]) for t in state.tables if t["id"] in hidden
    }
    if not withheld:
        return graph
    down: dict[str, list[str]] = {}
    for e in graph.edges:
        down.setdefault(e.source, []).append(e.target)

    def of_withheld(nid: str) -> bool:
        seen, stack = {nid}, [nid]
        while stack:
            node = graph.nodes.get(stack.pop())
            if node is None:
                continue
            if node.relation in withheld:
                return True
            if node.relation in registered:
                continue
            for child in down.get(node.id, []):
                if child not in seen:
                    seen.add(child)
                    stack.append(child)
        return False

    out = LineageGraph(nodes=dict(graph.nodes), outputs=list(graph.outputs))
    for e in graph.edges:
        if e.transform and of_withheld(e.target):
            e = Edge(
                e.source,
                e.target,
                "",
                tuple(op for op in e.ops if op.kind == "command"),
                origin=e.origin,
            )
        out.add_edge(e)
    return out


def _caller_reads(
    request: Request, state, column_rows: list[dict], computed: list[ComputedTable]
) -> tuple[set[str], set[str]]:
    """(the registered relations, the node ids of their columns the caller is served)."""
    return _role_reads(state, getattr(request.state, "role", None), column_rows, computed)


def _role_reads(
    state, role_id: str | None, column_rows: list[dict], computed: list[ComputedTable]
) -> tuple[set[str], set[str]]:
    """(the registered relations, the node ids of their columns ``role_id`` is served): each
    physical column it is served, and each computed column (REQ-2378) every input of which it is
    served, as the compiler serves one."""
    from provisa.api.admin.served import served_columns_for

    served = served_columns_for(state, role_id)
    registered: set[str] = set()
    readable: set[str] = set()
    for row in column_rows:
        relation = _relation_of(row["domain_id"], row["table_name"])
        registered.add(relation)
        if row["column_name"] in served.get(row["table_id"], ()):
            readable.add(f"{relation}.{sql_column_name(row)}")
    return registered, readable | readable_computed(computed, readable)


def _referenced_view_closure(
    sql: str, view_map: dict[str, str], dialect: str
) -> list[tuple[str, str]]:
    """(relation, definition) for every view the statement reads, TRANSITIVELY — a referenced view's
    own view references are followed so the whole chain expands to base sources (REQ-1161)."""
    seen: set[str] = set()
    stack = [r for r in _referenced_relations(sql, dialect) if r in view_map]
    closure: list[tuple[str, str]] = []
    while stack:
        rel = stack.pop()
        if rel in seen:
            continue
        seen.add(rel)
        closure.append((rel, view_map[rel]))
        stack.extend(
            r
            for r in _referenced_relations(view_map[rel], dialect)
            if r in view_map and r not in seen
        )
    return closure


@router.post("/admin/lineage/graph")
async def lineage_graph(request: Request, body: LineageGraphRequest) -> dict:
    """Return the column-level lineage DAG (nodes + edges + outputs) for a SQL statement (REQ-1160)."""
    require_capability_request(request, "view_governance")
    from provisa.api.app import state

    # REQ-2131: a column transform is a named step of the projections that apply it.
    commands = {
        **(getattr(state, "tracked_functions", None) or {}),
        **(getattr(state, "column_transforms", None) or {}),
    }
    view_rows = await _fetch_view_rows(state)
    views, mats = _registry_views(view_rows, getattr(state, "mv_registry", None))
    natives = await _native_tables(state)
    column_rows = await _fetch_registry_columns(state)
    computed = await _fetch_computed_tables(state, column_rows)
    columns = registry_columns(column_rows)
    try:
        graph = statement_graph(
            body.sql,
            commands,
            body.dialect,
            views=views,
            materialized=mats,
            natives=natives,
            relations=sorted(columns),
            columns=columns,
            computed=computed,
        )
        graph = caller_lineage(request, state, graph, column_rows, computed)
        # REQ-1161: what the caller reads of it must trace too, or the page would draw a result
        # box with no edges. Refused in the same words as an untraced statement, so a column the
        # caller is not served reads as one the statement does not trace.
        refuse_untraced(graph)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _payload(graph, _natives_for(request, graph, natives))


def registry_columns(column_rows: list[dict]) -> dict[str, list[str]]:
    """Each registered relation's columns, by SQL name, in registry order (REQ-1161): what a ``*``
    of a statement stands for."""
    out: dict[str, list[str]] = {}
    for row in column_rows:
        out.setdefault(_relation_of(row["domain_id"], row["table_name"]), []).append(
            sql_column_name(row)
        )
    return out


async def _fetch_view_rows(state) -> list[dict]:
    """Semantic view definitions from ``registered_tables`` — the AUTHORED SQL and USER-FACING names.

    Deliberately NOT ``state.view_sql_map``: that map is rewritten to a physical plan at startup
    (materialized targets like ``mv_test``, rewritten source refs), which is exactly what must not
    surface in lineage. The registry rows carry the semantic SQL plus the view's domain, so the graph
    speaks the names the user defined (``<domain>.<table>``, e.g. ``pet_store.test``)."""
    if getattr(state, "model_db", None) is None:
        return []
    from provisa.dbt.store import lineage_views

    async with state.model_db.acquire() as conn:
        # REQ-2228: a dbt model's compiled SQL is read as a view's definition is.
        return [*await _view_rows(conn), *await lineage_views(conn)]


async def _view_rows(conn) -> list[dict]:
    """The semantic view definitions (:func:`_fetch_view_rows`), read on ``conn``."""
    from sqlalchemy import select

    from provisa.core.schema_org import registered_tables

    res = await conn.execute_core(
        select(
            registered_tables.c.domain_id,
            registered_tables.c.schema_name,
            registered_tables.c.table_name,
            registered_tables.c.view_sql,
        ).where(
            registered_tables.c.source_id == DERIVED_SOURCE_ID,
            registered_tables.c.view_sql.is_not(None),
        )
    )
    return [dict(r._mapping) for r in res.fetchall()] + await _source_definition_views(conn)


async def _source_definition_views(conn) -> list[dict]:
    """REQ-2230: each table defined in its source (a Snowflake Dynamic Table), as a view over what
    its definition reads. Every table of those sources is read, since each may be one it reads."""
    from sqlalchemy import select

    from provisa.core.schema_org import registered_tables as t
    from provisa.core.schema_org import sources, table_columns
    from provisa.lineage.source_definitions import definition_views

    defined = select(t.c.source_id).where(t.c.source_definition.is_not(None))
    res = await conn.execute_core(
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
        .where(t.c.source_id.in_(defined))
    )
    return definition_views([dict(r._mapping) for r in res.fetchall()])


async def _fetch_registry_columns(state) -> list[dict]:
    """Every registered relation's columns (REQ-1625/REQ-1626).

    One row per (relation, column): ``domain_id``, ``table_name``, ``table_id``, ``column_name``,
    ``alias``. A column's node is named by its SQL name (``sql_column_name``), the name a view
    reads it by, so the registry's column and a view's reference to it are one node.
    This is the registry's whole surface — base tables as well as views — so Complete Lineage can show
    a registered table that nothing derives from, and can seed the role cut from what a role is served."""
    if getattr(state, "model_db", None) is None:
        return []
    async with state.model_db.acquire() as conn:
        return await _registry_columns(conn)


async def _registry_columns(conn) -> list[dict]:
    """The registry's columns (:func:`_fetch_registry_columns`), read on ``conn``, each with its
    table's id."""
    from sqlalchemy import select

    from provisa.core.schema_org import registered_tables, table_columns

    res = await conn.execute_core(
        select(
            registered_tables.c.domain_id,
            registered_tables.c.table_name,
            table_columns.c.column_name,
            table_columns.c.alias,
            table_columns.c.table_id,
        ).select_from(
            registered_tables.join(
                table_columns, table_columns.c.table_id == registered_tables.c.id
            )
        )
    )
    return [dict(r._mapping) for r in res.fetchall()]


async def _fetch_computed_tables(state, column_rows: list[dict]) -> list[ComputedTable]:
    """Every registered table's computed columns (REQ-2378), each input named by the node its
    column is (``column_rows``, :func:`_fetch_registry_columns`)."""
    if getattr(state, "model_db", None) is None:
        return []
    async with state.model_db.acquire() as conn:
        return await _computed_tables(conn, column_rows)


async def _computed_tables(conn, column_rows: list[dict]) -> list[ComputedTable]:
    """:func:`_fetch_computed_tables`, read on ``conn``."""
    from sqlalchemy import select

    from provisa.core.schema_org import registered_tables as rt

    res = await conn.execute_core(
        select(rt.c.id, rt.c.domain_id, rt.c.table_name, rt.c.computed_columns)
    )
    columns: dict[int, dict[str, str]] = {}
    for row in column_rows:
        columns.setdefault(row["table_id"], {})[row["column_name"]] = sql_column_name(row)
    return [
        ComputedTable(
            relation=_relation_of(r.domain_id, r.table_name),
            columns=columns.get(r.id, {}),
            computed=tuple((c["name"], c["expression"]) for c in r.computed_columns),
        )
        for r in res.fetchall()
        if r.computed_columns
    ]


async def _reported_lineage(
    state, column_rows: list[dict]
) -> tuple[list[ReportedJob], list[RegisteredTable]]:
    """What OpenLineage events reported (REQ-2229), and every registered table a dataset can name,
    with the source it is read from."""
    from sqlalchemy import select

    from provisa.core.schema_org import openlineage_run_datasets, registered_tables, sources

    if getattr(state, "model_db", None) is None:
        return [], []
    async with state.model_db.acquire() as conn:
        reported = await conn.execute_core(select(openlineage_run_datasets))
        rows = [dict(r._mapping) for r in reported.fetchall()]
        if not rows:
            return [], []
        located = await conn.execute_core(
            select(
                registered_tables.c.id,
                registered_tables.c.domain_id,
                registered_tables.c.schema_name,
                registered_tables.c.table_name,
                sources.c.type,
                sources.c.host,
                sources.c.port,
                sources.c.database,
            ).select_from(
                registered_tables.join(sources, sources.c.id == registered_tables.c.source_id)
            )
        )
        table_rows = [dict(r._mapping) for r in located.fetchall()]
    columns: dict[int, dict[str, str]] = {}
    for row in column_rows:
        columns.setdefault(row["table_id"], {})[row["column_name"].lower()] = sql_column_name(row)
    tables = [
        RegisteredTable(
            relation=_relation_of(t["domain_id"], t["table_name"]),
            source_type=t["type"],
            host=t["host"],
            port=t["port"],
            database=t["database"],
            schema=t["schema_name"],
            table=t["table_name"],
            columns=columns[t["id"]],
        )
        for t in table_rows
        if t["id"] in columns
    ]
    return reported_jobs(rows), tables


async def store_lineage_edges(conn, rows: list[dict]) -> None:
    """Replace the stored lineage edges with ``rows``."""
    from sqlalchemy import delete, insert

    from provisa.core.repositories.build_output import replacing_build_output
    from provisa.core.schema_org import lineage_edges

    async with replacing_build_output(conn, lineage_edges):
        await conn.execute_core(delete(lineage_edges))
        # executemany, not ``.values(rows)``: one multi-VALUES statement binds every cell and
        # overflows Postgres's 65,535-parameter limit on a large model.
        await conn.execute_core_many(insert(lineage_edges), rows)


async def write_lineage_edges(conn, state) -> None:
    """Replace the lineage edge table with the model's column lineage edges (REQ-2129).

    Run by every model build. The inputs are the federation graph's (GET /admin/lineage/federation):
    every registered view definition, the served commands, the registry's relations. The edges are
    folded from the same per-view sub-DAGs that graph is the union of, so the two never differ. An
    end that is a registered column is stored with its table and its stored name."""
    from provisa.lineage.commands import command_write_graphs
    from provisa.lineage.edges import folded_edges
    from provisa.lineage.merge import federation_subdags

    commands = state.tracked_functions
    column_rows = await _registry_columns(conn)
    views, mats = _registry_views(await _view_rows(conn), getattr(state, "mv_registry", None))
    registry_relations = sorted(
        {_relation_of(r["domain_id"], r["table_name"]) for r in column_rows}
    )
    edges = folded_edges(
        federation_subdags(
            views,
            commands=commands,
            materialized_relations=mats,
            extra_relations=registry_relations,
        ),
        command_write_graphs(commands),
    )
    registered = {
        (_relation_of(r["domain_id"], r["table_name"]), sql_column_name(r)): (
            r["table_id"],
            r["column_name"],
        )
        for r in column_rows
    }
    rows = []
    for e in sorted(edges, key=lambda e: dataclasses.astuple(e)):
        source = registered.get((e.source_relation, e.source_column), (None, None))
        target = registered.get((e.target_relation, e.target_column), (None, None))
        rows.append(
            {
                **dataclasses.asdict(e),
                "source_table_id": source[0],
                "source_column_name": source[1],
                "target_table_id": target[0],
                "target_column_name": target[1],
            }
        )
    await store_lineage_edges(conn, rows)


def _relation_of(domain_id: str, table_name: str) -> str:
    """A relation's SQL-addressable name ``<domain>.<table>`` — the lineage node id prefix."""
    from provisa.compiler.naming import domain_to_sql_name

    return f"{domain_to_sql_name(domain_id)}.{table_name}"


def _role_seeds(
    column_rows: list[dict], lens: dict[int, set[str]] | None, domains: set[str]
) -> tuple[set[str], set[str]]:
    """(seed node ids, seed relations) for the role perspective (REQ-1625).

    Complete Lineage is read FROM a role's vantage point: the seeds are the columns the lens's roles
    are served (``lens``: table id → physical columns, from :func:`_lens`), and the graph is what
    they derive from, cut to what the caller reads (:func:`caller_lineage`). ``lens`` None is the
    "All roles" selection and seeds every registered column. ``domains`` restricts which relations
    may SEED — never which may be an ancestor, or a chain would break mid-way through another
    domain."""
    seeds: set[str] = set()
    relations: set[str] = set()
    for row in column_rows:
        if domains and row["domain_id"] not in domains:
            continue
        if lens is not None and row["column_name"] not in lens.get(row["table_id"], ()):
            continue
        relation = _relation_of(row["domain_id"], row["table_name"])
        relations.add(relation)
        seeds.add(f"{relation}.{sql_column_name(row)}")
    return seeds, relations


def _lens(state, roles: set[str]) -> dict[int, set[str]] | None:
    """The columns any of ``roles`` is served, by the one served-columns rule; None for no
    selection (every role)."""
    from provisa.api.admin.served import served_columns_for

    if not roles:
        return None
    out: dict[int, set[str]] = {}
    for role in roles:
        for table_id, columns in served_columns_for(state, role).items():
            out.setdefault(table_id, set()).update(columns)
    return out


def _view_relation(row: dict) -> str:
    """A view's SQL-addressable relation ``<domain>.<table>`` — exactly how a query references it
    (the domain is exposed as a SQL schema via ``domain_to_sql_name``, e.g. ``pet-store`` →
    ``pet_store``), so a statement's reference to the view stitches to this same node id."""
    from provisa.compiler.naming import domain_to_sql_name

    if "relation" in row:  # REQ-2228: a dbt model already knows the relation it is served as
        return row["relation"]
    return f"{domain_to_sql_name(row['domain_id'])}.{row['table_name']}"


def _registry_views(view_rows: list[dict], mv_registry) -> tuple[list[tuple[str, str]], set[str]]:
    """(views as (relation, sql), materialized relation names) over EVERY registered view (REQ-1161).

    ``view_rows`` are the semantic definitions (schema_name, table_name, view_sql). The relation is
    the SQL-addressable user-facing name ``<schema>.<table>`` — never the physical materialized
    target. The MV registry contributes nothing new to the node set; it only marks which of those
    relations are materialization boundaries, so cycle characterization sees the version cuts. A
    deployment with no MVs still yields a full graph as long as views exist."""
    views: list[tuple[str, str]] = []
    relation_of: dict[str, str] = {}
    for r in view_rows:
        if not r.get("view_sql"):
            continue
        relation = _view_relation(r)
        if "schema_name" in r:  # a registered view (_view_rows): it alone has a build here
            relation_of[view_build_id(r["schema_name"], r["table_name"])] = relation
        views.append((relation, r["view_sql"]))
    mats: set[str] = set()
    for mv in mv_registry.all() if mv_registry is not None else []:
        # The materialization boundary is the user-facing relation of the view the build is of.
        if mv.id in relation_of:
            mats.add(relation_of[mv.id])
    return views, mats


@router.get("/admin/lineage/federation")
async def federation_graph(
    request: Request,
    focus: str | None = None,
    direction: str = "both",
    depth: int | None = None,
    domains: str | None = None,
    roles: str | None = None,
) -> dict:
    """Return the federation-wide merged provenance graph over all MV/view definitions (REQ-1161).

    Cycles are characterized (feedback vs error). At federation scale pass ``focus`` (a node id) with
    ``direction`` (upstream|downstream|both) and optional ``depth`` to scope the returned sub-graph —
    the graph is computed whole but rendered progressively. ``domains`` is a comma-separated list of
    domain ids that restricts the graph to views in those domains (empty = every domain), matching the
    NavBar domain filter the Views/Commands pages honour.

    ``roles`` (comma-separated, REQ-1625) is the perspective the lineage is read from: the graph becomes
    everything the columns THOSE roles can query derive from, so an analyst holding several roles reads
    the same federation from each one's vantage point. The lens narrows only within what the caller
    reads: every field the caller is not served is cut, whatever the lens (:func:`caller_lineage`).
    Empty = the "All roles" selection, every registered column seeds. Registered relations that nothing derives from still appear, as isolated source columns
    (REQ-1626), so the graph is the whole reachable model rather than only what a transform touched.

    ``roles`` names ANY role in the org, not only ones the caller holds — that is the point of the lens.
    Reading the federation from an arbitrary role's vantage point discloses which columns that role can
    query, which is the same disclosure ``visible_to`` is, so the endpoint carries the gate that
    governance metadata carries: ``view_governance`` (REQ-1628)."""
    from provisa.api.app import state
    from provisa.lineage.merge import ancestor_closure, slice_graph

    require_capability_request(request, "view_governance")

    # REQ-2131: a column transform is a named step of the projections that apply it.
    commands = {
        **(getattr(state, "tracked_functions", None) or {}),
        **(getattr(state, "column_transforms", None) or {}),
    }
    view_rows = await _fetch_view_rows(state)
    column_rows = await _fetch_registry_columns(state)
    computed = await _fetch_computed_tables(state, column_rows)
    domain_filter = {d for d in (domains or "").split(",") if d}
    role_filter = {r for r in (roles or "").split(",") if r}
    seeds, seed_relations = _role_seeds(column_rows, _lens(state, role_filter), domain_filter)
    # REQ-2378: a computed column seeds where every column it reads does.
    seeds |= readable_computed([t for t in computed if t.relation in seed_relations], seeds)
    # Views are parsed WHOLE, unfiltered: the domain/role cut selects the seeds, and an upstream view in
    # a domain outside the filter is still a legitimate ancestor of one inside it. Filtering the parse
    # set instead would sever those chains and understate provenance.
    merged = _model_graph(state, commands, view_rows, column_rows, seed_relations, computed)
    registry_relations = {_relation_of(r["domain_id"], r["table_name"]) for r in column_rows}
    # A relation the registry has no column rows for cannot be seeded by visibility, and dropping it
    # would silently shrink the graph below what it shows today. Seed it: the perspective can only be
    # applied where the registry actually describes who sees what.
    described = set(registry_relations)
    seeds |= {
        n.id
        for n in merged.graph.nodes.values()
        if n.relation is None or n.relation not in described
    }
    # The lens narrows within what the caller reads, never past it: a registered seed the caller is
    # not served is no seed.
    registered, readable = _caller_reads(request, state, column_rows, computed)
    seeds = {
        s
        for s in seeds
        if s in readable
        or merged.graph.nodes.get(s) is None
        or merged.graph.nodes[s].relation not in registered
    }
    # REQ-2229: what OpenLineage reported joins after the seeds too, so a lens narrows it as it
    # narrows the model; a job's outside output, downstream of its seeds, is seeded by report.
    jobs, reported_tables = await _reported_lineage(state, column_rows)
    add_reported_lineage(merged.graph, jobs, reported_tables)
    seeds |= reported_seeds(merged.graph, seeds, unscoped=not domain_filter and not role_filter)
    # REQ-2116: the native hop joins after the seeds are taken: it is what a seed derives from.
    natives = await _native_tables(state)
    with_native_hop(merged.graph, natives)
    graph = ancestor_closure(merged.graph, seeds)
    # The caller's read rights cap the lens: the graph is what the lens reaches, of what the caller
    # reads. A cycle survives only if the whole loop is shown — a partially-cut cycle is not a cycle
    # in what is being shown, and reporting it would point at nodes that are not there.
    graph = caller_lineage(request, state, graph, column_rows, computed)
    merged = MergedGraph(
        graph=graph, cycles=[c for c in merged.cycles if all(n in graph.nodes for n in c.nodes)]
    )
    if focus is None:
        out = merged.to_dict()
        out["natives"] = _natives_for(request, merged.graph, natives)
        return out
    try:
        scoped = slice_graph(merged.graph, focus, direction=direction, depth=depth)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    out = scoped.to_dict()
    kept = set(scoped.nodes)
    out["cycles"] = [c.to_dict() for c in merged.cycles if any(n in kept for n in c.nodes)]
    out["natives"] = _natives_for(request, scoped, natives)
    return out


def _model_graph(
    state,
    commands: dict,
    view_rows: list[dict],
    column_rows: list[dict],
    relations: set[str],
    computed: list[ComputedTable],
) -> MergedGraph:
    """The model's merged column lineage (REQ-1161): every registered view, each statement
    command's write (REQ-2001), each computed column's hop (REQ-2378), and every column of
    ``relations`` the views never mention (REQ-1626). Views are parsed WHOLE, unfiltered, so a
    chain through any domain stays whole."""
    from provisa.lineage.commands import with_command_writes
    from provisa.lineage.merge import build_federation_graph_incremental

    views, mats = _registry_views(view_rows, getattr(state, "mv_registry", None))
    registry_relations = sorted(
        {_relation_of(r["domain_id"], r["table_name"]) for r in column_rows}
    )
    # REQ-1161: incremental — only views whose SQL changed since the last request are re-parsed; the
    # rest of the federation graph is unioned from cached per-view sub-DAGs (never a full rebuild).
    merged = build_federation_graph_incremental(
        views, commands=commands, materialized_relations=mats, extra_relations=registry_relations
    )
    merged = with_computed_columns(with_command_writes(merged, commands), computed)
    return _with_registry_columns(merged, column_rows, relations)


@router.get("/data-products/{product_id}/lineage")
async def product_lineage(request: Request, product_id: str) -> dict:
    """A data product's lineage (REQ-2156, REQ-1640) and data quality (REQ-2157), for the role the
    request acts as (:func:`product_lineage_for`). Any reader of the product reads it: it shows
    nothing its caller is not served, so it carries the product's own gate and no governance
    one."""
    from provisa.api.app import state
    from provisa.api.errors import ApiError

    require_capability_request(request, "data_product_read")
    found = await _product_lineage(state, product_id, getattr(request.state, "role", None))
    if found is None:
        raise ApiError(
            404, "data_products.not_found", f"data product {product_id!r} does not exist"
        )
    out, graph, natives = found
    out["natives"] = _natives_for(request, graph, natives)
    return out


async def product_lineage_for(state, product_id: str, role_id: str | None) -> dict | None:
    """A data product's lineage and data quality as ``role_id`` reads them; None for no such
    product. The one answer the endpoint, the dq service and a metadata export all read: its
    members, everything they derive from and what derives from them directly, every member column
    an output, cut to what the role is served (:func:`role_lineage`); the product's nearest
    physical inputs found on the cut graph (REQ-2126); and its expectations, promises, related and
    unattached checks (REQ-2157). The native boxes' source configuration is not in it."""
    found = await _product_lineage(state, product_id, role_id)
    if found is None:
        return None
    out, _graph, _natives = found
    out["natives"] = {}
    return out


async def _product_lineage(
    state, product_id: str, role_id: str | None
) -> tuple[dict, LineageGraph, list[NativeTable]] | None:
    from provisa.api.admin.served import served_columns_for
    from provisa.lineage.product import (
        nearest_consumers,
        nearest_inputs,
        product_dq,
        product_graph,
    )

    if not await _product_exists(state, product_id):
        return None
    tables = await _fetch_tables(state)
    commands = {
        **(getattr(state, "tracked_functions", None) or {}),
        **(getattr(state, "column_transforms", None) or {}),
    }
    column_rows = await _fetch_registry_columns(state)
    computed = await _fetch_computed_tables(state, column_rows)
    members = [t for t in tables if product_id in t["product_ids"] and t["dq_contract"] is None]
    member_ids = {t["id"] for t in members}
    member_relations = {_relation_of(t["domain_id"], t["table_name"]) for t in members}
    merged = _model_graph(
        state, commands, await _fetch_view_rows(state), column_rows, member_relations, computed
    )
    natives = await _native_tables(state)
    with_native_hop(merged.graph, natives)
    graph = product_graph(
        merged.graph,
        {
            f"{_relation_of(r['domain_id'], r['table_name'])}.{sql_column_name(r)}"
            for r in column_rows
            if r["table_id"] in member_ids
        },
        checker_relations={
            _relation_of(t["domain_id"], t["table_name"])
            for t in tables
            if t["dq_contract"] is not None
        },
    )
    graph = role_lineage(state, role_id, graph, column_rows, computed)
    shown = {n.relation for n in graph.nodes.values()}
    by_relation = {_relation_of(t["domain_id"], t["table_name"]): t for t in tables}
    base = {rel for rel, t in by_relation.items() if t["source_id"] != DERIVED_SOURCE_ID}
    types = {n.native_relation: n.source_type for n in natives}
    out = MergedGraph(
        graph=graph, cycles=[c for c in merged.cycles if all(n in graph.nodes for n in c.nodes)]
    ).to_dict()
    out["members"] = sorted(member_relations & shown)
    out["inputs"] = [
        _input(relation, graph, by_relation, types)
        for relation in nearest_inputs(graph, member_relations, base=base)
    ]
    # REQ-2160: who reads the product, one hop downstream, as far as the role may read them.
    out["consumers"] = [
        {**_consumer(by_relation[relation]), "reads": reads}
        for relation, reads in nearest_consumers(graph, member_relations).items()
        if relation in by_relation
    ]
    out["dq"] = product_dq(
        product_id,
        await _fetch_checkers(state),
        members=member_ids,
        inputs={i["table_id"] for i in out["inputs"] if i["kind"] != "source"},
        served=served_columns_for(state, role_id),
        type_checks=await _fetch_type_checks(state, member_ids),
        checked_tables={
            t["id"]: {
                "id": t["id"],
                "domain_id": t["domain_id"],
                "table_name": t["table_name"],
                "alias": t["alias"],
            }
            for t in members
        },
    )
    return out, graph, natives


async def _fetch_type_checks(state, member_ids: set[int]) -> dict[int, dict]:
    """Each of ``member_ids``' latest declared-logical-type check (REQ-2158, contract_type_checks),
    by table id: its outcome, when it ran and its failing columns."""
    assert state.model_db is not None, "the org's model store is bound with its runtime"
    from sqlalchemy import select

    from provisa.core.schema_org import contract_type_checks as latest

    async with state.model_db.acquire() as conn:
        rows = (
            await conn.execute_core(
                select(
                    latest.c.table_id, latest.c.checked_at, latest.c.outcome, latest.c.failing
                ).where(latest.c.table_id.in_(sorted(member_ids)))
            )
        ).fetchall()
    return {
        int(r.table_id): {
            "outcome": r.outcome,
            "checked_at": r.checked_at.isoformat(),
            "failing": list(r.failing),
        }
        for r in rows
    }


def _consumer(table: dict) -> dict:
    """A registered relation reading the product directly: a table, a view or a materialized
    view, and the products it belongs to (REQ-1634: any number), when it is other products'
    member."""
    if table["source_id"] != DERIVED_SOURCE_ID:
        kind = "table"
    else:
        kind = "materialized_view" if table["materialize"] else "view"
    return {
        "relation": _relation_of(table["domain_id"], table["table_name"]),
        "kind": kind,
        "table_id": table["id"],
        "domain_id": table["domain_id"],
        "table_name": table["table_name"],
        "alias": table["alias"],
        "product_ids": table["product_ids"],
    }


async def _fetch_checkers(state) -> list[dict]:
    """Every checker table that is not withdrawn (REQ-2157, REQ-1921): its names, description, owning product,
    the table its contract scans as the runtime's published build resolved it
    (``state.checked_targets``, REQ-2125; the stored checker targets are the meta domain's), the
    columns its checks name (dq_rules), its latest run and the checks of that run that did not
    pass (REQ-2180)."""
    if getattr(state, "model_db", None) is None:
        return []
    from sqlalchemy import select

    from provisa.core.schema_org import checker_latest_runs as runs
    from provisa.dq.scan import failing_checks
    from provisa.core.schema_org import registered_tables as rt

    targets: dict[int, int] = state.checked_targets

    async with state.model_db.acquire() as conn:
        res = await conn.execute_core(
            select(
                rt.c.id,
                rt.c.domain_id,
                rt.c.table_name,
                rt.c.alias,
                rt.c.description,
                rt.c.dq_rules,
                runs.c.outcome,
                runs.c.scan_time,
                runs.c.scan_id,
            )
            .select_from(rt.outerjoin(runs, runs.c.table_id == rt.c.id))
            .where(
                rt.c.id.in_(list(targets)),
                rt.c.dq_contract.is_not(None),
                rt.c.withdrawn.is_(False),  # REQ-1921
                rt.c.retired.is_(False),
            )
        )
        rows = res.fetchall()
        checked = {
            int(c.id): c
            for c in (
                await conn.execute_core(
                    select(rt.c.id, rt.c.domain_id, rt.c.table_name, rt.c.alias).where(
                        rt.c.id.in_(sorted({targets[int(r.id)] for r in rows}))
                    )
                )
            ).fetchall()
        }
        products = await data_product_repo.table_memberships(conn)
        failing = {
            r.id: await failing_checks(conn, r.table_name, r.scan_id)
            for r in rows
            if r.scan_id is not None
        }
    return [
        {
            "id": r.id,
            "domain_id": r.domain_id,
            "table_name": r.table_name,
            "alias": r.alias,
            "description": r.description,
            "product_ids": products.get(r.id, []),
            "checked_table_id": targets[r.id],
            "checked_table": {
                "id": targets[r.id],
                "domain_id": checked[targets[r.id]].domain_id,
                "table_name": checked[targets[r.id]].table_name,
                "alias": checked[targets[r.id]].alias,
            },
            "rule_columns": [rule.get("column_name") or "" for rule in r.dq_rules or []],
            "rules": [
                {
                    "check_type": rule["check_type"],
                    "column_name": rule.get("column_name") or "",
                    "args": _rule_args(rule),
                }
                for rule in r.dq_rules or []
            ],
            "latest_outcome": r.outcome,
            "latest_run_at": r.scan_time.isoformat() if r.scan_time is not None else None,
            "failing_checks": failing[r.id] if r.scan_id is not None else [],
        }
        for r in rows
    ]


def _rule_args(rule: dict) -> dict:
    """A check's arguments as authored (JSON for Great Expectations, YAML for Soda; JSON is YAML),
    parsed so a reader never has to know the dialect."""
    import yaml

    args = yaml.safe_load(rule.get("definition") or "") or {}
    if not isinstance(args, dict):
        raise ValueError(f"check {rule.get('check_type')!r}: its arguments are not a mapping")
    return args


def _input(relation: str, graph: LineageGraph, by_relation: dict, types: dict) -> dict:
    """One nearest physical input: the registered table (a source table or a materialized view),
    or, for a member read straight from a source, that source's object."""
    from provisa.lineage.native import NATIVE_PREFIX

    native = relation.startswith(NATIVE_PREFIX)
    table = by_relation[relation[len(NATIVE_PREFIX) :] if native else relation]
    node = (
        next((n for n in graph.nodes.values() if n.relation == relation), None) if native else None
    )
    return {
        "relation": relation,
        "kind": "source"
        if native
        else ("source_table" if table["source_id"] != DERIVED_SOURCE_ID else "materialized_view"),
        "table_id": table["id"],
        "domain_id": table["domain_id"],
        "table_name": table["table_name"],
        "alias": table["alias"],
        # The products the input belongs to, when it is other products' member: built from them.
        "product_ids": table["product_ids"],
        "source_id": table["source_id"] if native else None,
        "source_type": types.get(relation) if native else None,
        "source_schema": node.source_schema if node else None,
        "source_table": node.source_table if node else None,
    }


async def _fetch_tables(state) -> list[dict]:
    """Every registered table that is not withdrawn (REQ-1921): its id, names, source, products (REQ-1634: any
    number) and contract."""
    if getattr(state, "model_db", None) is None:
        return []
    from sqlalchemy import select

    from provisa.core.schema_org import registered_tables as rt

    async with state.model_db.acquire() as conn:
        res = await conn.execute_core(
            select(
                rt.c.id,
                rt.c.domain_id,
                rt.c.table_name,
                rt.c.alias,
                rt.c.source_id,
                rt.c.dq_contract,
                rt.c.materialize,
            ).where(rt.c.withdrawn.is_(False), rt.c.retired.is_(False))  # REQ-1921, REQ-2248
        )
        products = await data_product_repo.table_memberships(conn)
        return [{**dict(r._mapping), "product_ids": products.get(r.id, [])} for r in res.fetchall()]


async def _product_exists(state, product_id: str) -> bool:
    if getattr(state, "model_db", None) is None:
        return False
    from sqlalchemy import select

    from provisa.core.schema_org import data_products

    async with state.model_db.acquire() as conn:
        res = await conn.execute_core(
            select(data_products.c.id).where(data_products.c.id == product_id)
        )
        return res.first() is not None


def _with_registry_columns(
    merged: "MergedGraph", column_rows: list[dict], seed_relations: set[str]
) -> "MergedGraph":
    """Add every registered column the parsed views never mentioned (REQ-1626).

    A registered table with nothing derived from it contributes no lineage edge, so the merge alone
    leaves it out and the graph reads as though the model were only its transforms. Each missing column
    of a seed relation joins as an isolated ``source`` node — present, addressable, and collapsed by the
    UI until asked for. Relations outside the seed set are skipped: they are neither a seed nor,
    lacking any edge, an ancestor of one."""
    import copy

    from provisa.lineage.graph import Node

    # build_federation_graph_incremental hands back its CACHED merged graph; adding nodes in place would
    # leak this request's registry set into every later request's graph. Copy before touching it.
    graph = copy.deepcopy(merged.graph)
    merged = MergedGraph(graph=graph, cycles=merged.cycles)
    for row in column_rows:
        relation = _relation_of(row["domain_id"], row["table_name"])
        if relation not in seed_relations:
            continue
        column = sql_column_name(row)
        node_id = f"{relation}.{column}"
        if node_id in graph.nodes:
            continue
        graph.nodes[node_id] = Node(
            id=node_id,
            column=column,
            relation=relation,
            kind="source",
            materialized=False,
        )
    return merged


async def _native_tables(state) -> list[NativeTable]:
    """Every registered base table's native hop (REQ-2116): where its source reads it, the raw
    field of each column and how the table is served. Which nodes a caller is shown is
    :func:`caller_lineage`'s; the boxes' detail is :func:`_natives_for`'s."""
    from sqlalchemy import select

    from provisa.core.schema_org import api_endpoints, kafka_topics
    from provisa.federation.replica_routing import resolved_cache_ttl, served_tables
    from provisa.federation.replica_state import read_all
    from provisa.lineage.native import native_address, native_table, served

    if getattr(state, "model_db", None) is None:
        return []
    registered, sources, replicas = await served_tables(state)
    async with state.model_db.acquire() as conn:
        endpoints = {
            (r.source_id, r.table_name): dict(r._mapping)
            for r in (
                await conn.execute_core(
                    select(
                        api_endpoints.c.source_id,
                        api_endpoints.c.table_name,
                        api_endpoints.c.method,
                        api_endpoints.c.path,
                        api_endpoints.c.default_params,
                        api_endpoints.c.response_root,
                    )
                )
            ).fetchall()
        }
        topics = {
            (r.source_id, r.table_name): r.topic
            for r in (
                await conn.execute_core(
                    select(
                        kafka_topics.c.source_id, kafka_topics.c.table_name, kafka_topics.c.topic
                    )
                )
            ).fetchall()
        }
    records = {}
    if replicas:
        async with state.tenant_db.acquire() as conn:
            records = {r.key: r for r in await read_all(conn)}
    graphql = getattr(state, "graphql_remote_sources", {}) or {}
    out: list[NativeTable] = []
    for reg in registered:
        source = sources.get(reg["source_id"])
        if source is None:  # a view, or a built-in source: nothing native beneath it
            continue
        key = (reg["source_id"], reg["schema_name"], reg["table_name"])
        spec = next(
            (
                t
                for t in (graphql.get(source.id) or {}).get("tables", [])
                if t.get("sql_name") == reg["table_name"]
            ),
            None,
        )
        stype = source.type.value if hasattr(source.type, "value") else str(source.type)
        address = native_address(
            stype,
            reg,
            source,
            endpoint=endpoints.get((source.id, reg["table_name"])),
            graphql=spec,
            topic=topics.get((source.id, reg["table_name"])),
        )
        record = records.get(key)
        serving = served(
            key in replicas,
            resolved_cache_ttl(source, reg),
            record.current_at if record is not None else None,
            record.next_refresh_at if record is not None else None,
        )
        relation = _relation_of(reg["domain_id"], reg["table_name"])
        out.append(native_table(relation, source, reg, address, serving))
    return out
