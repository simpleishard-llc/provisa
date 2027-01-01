# Copyright (c) 2026 Kenneth Stott
# Canary: e325769e-5371-4146-9573-0cc70b0e6917
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Orchestrates three parallel generation loops and writes results to job store (Phase AV, REQ-358).

Pipeline:
  1. Fetch role-scoped SDL
  2. Launch three generation_loop coroutines via asyncio.gather
  3. For each valid query: execute via executor
  4. Write branch results to job store as each completes
  5. Mark job complete when all three finish
"""

# Requirements: REQ-355, REQ-357, REQ-358, REQ-359, REQ-2427, REQ-2473

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import time
from typing import TYPE_CHECKING, Any, NamedTuple

from provisa.agents.contract import ANY_JOIN, API, SQL_CYPHER, QueryChoice, allowed_choice
from provisa.api.jsonapi.naming import physical_rel_name
from provisa.api.role_surface import role_surface
from provisa.compiler.naming import model_table_name
from provisa.compiler.object_columns import is_object_column
from provisa.cypher.named_references import named_or_refused
from provisa.grpc.proto_gen import _to_proto_type_name
from provisa.nl.answered import (
    Account,
    CountedLLM,
    ModelInput,
    bind_model_input,
    note_attempts,
    note_context,
    note_described,
    note_run_error,
)
from provisa.nl.approved import refuse_unapproved_joins
from provisa.nl.context_terms import NO_CONTEXT, QuestionContext, read_context
from provisa.nl.declined import CannotAnswer, with_next_choice
from provisa.nl.job import BranchResult, InMemoryJobStore, NlTarget, RedisJobStore
from provisa.nl.junctions import ends_of
from provisa.nl.paths import ConnectingPath, Unconnected, joinable_selection
from provisa.nl.prompt import format_context
from provisa.nl.loop import (
    CompileResult,
    LLMClient,
    check_sql_tree,
    generation_loop,
    make_cypher_compiler,
    make_graphql_compiler,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Collection

    from provisa.executor.redirect import Delivery
    from provisa.api.app import AppState
    from provisa.gql.label_map import CypherLabelMap

JobStore = InMemoryJobStore | RedisJobStore

log = logging.getLogger(__name__)

_TARGETS: list[NlTarget] = ["cypher", "graphql", "sql", "grpc", "jsonapi", "openapi"]

#: The languages rewritten from the GraphQL, or from the SQL where that gives no plan (REQ-1408).
_DERIVED: frozenset[NlTarget] = frozenset({"grpc", "jsonapi", "openapi"})


def _branches_for(
    languages: "Collection[str] | None",
) -> tuple[list[NlTarget], frozenset[NlTarget]]:
    """The branches a job runs for ``languages``, in the order of ``_TARGETS``, and those of them
    it answers: SQL and the languages named."""
    if languages is None:
        return list(_TARGETS), frozenset(_TARGETS)
    unknown = sorted(set(languages) - set(_TARGETS))
    if unknown:
        raise ValueError(f"no query language is called {unknown[0]!r}: {', '.join(_TARGETS)}")
    answered: frozenset[NlTarget] = frozenset(t for t in _TARGETS if t == "sql" or t in languages)
    needed = answered | ({"graphql"} if answered & _DERIVED else set())
    return [t for t in _TARGETS if t in needed], answered


#: A query of SQL / Cypher, any join opts out of the relationship guard (REQ-603), and no other
#: does: the statement's half of the one bypass rule, which takes effect only for a role whose flag
#: allows it (relationship_guard_bypassed). In SQL, and as Cypher writes a comment.
GUARD_OPT_OUT = "-- relationship-guard=false"
CYPHER_GUARD_OPT_OUT = "// relationship-guard=false"

#: A panel's answer when no valid query of its language could be produced: the reason, no query.
NOT_AVAILABLE = "Not available: {reason}"


def nl_may_bypass(role: str, app_state: Any) -> bool:
    """Whether the acting role(s) may relate tables outside the approved relationships when the
    statement opts out (REQ-603): the one bypass rule (``relationship_guard_bypassed``), for the
    role the pipeline resolves (``effective_domain_access_role``)."""
    from provisa.pgwire._pipeline import relationship_guard_bypassed
    from provisa.security.rights import effective_domain_access_role

    return relationship_guard_bypassed(
        effective_domain_access_role(role, app_state.roles), app_state, statement_opts_out=True
    )


def choice_in_force(requested: QueryChoice, role: str, app_state: Any) -> QueryChoice:
    """What an NL job's queries may use: as requested, and never any join for a role that may not
    bypass the relationship guard (``agents.contract.allowed_choice``, REQ-603)."""
    return allowed_choice(requested, nl_may_bypass(role, app_state))


def not_available(reason: str) -> str:
    """A panel's reason in the user's terms: the refusal's message without its code."""
    import re

    return NOT_AVAILABLE.format(reason=re.sub(r"\[[A-Z]+\d*\]\s*", "", reason).strip())


_AGG_EXPR_TYPES: dict[Any, str] = {}


def _agg_expr_types() -> dict[Any, str]:
    """Lazily built map of sqlglot AST node type -> AGG_FUNCS name (REQ-1361), so the funcs a
    Query{Type}Aggregate/GroupBy request restricts to can be derived from whichever functions
    the SQL branch's LLM-generated SQL actually called, instead of always requesting every
    function the schema exposes for the table."""
    if not _AGG_EXPR_TYPES:
        from sqlglot import exp

        _AGG_EXPR_TYPES.update(
            {
                exp.Count: "count",
                exp.Sum: "sum",
                exp.Avg: "avg",
                exp.Max: "max",
                exp.Min: "min",
                exp.Stddev: "stddev",
                exp.Variance: "variance",
            }
        )
    return _AGG_EXPR_TYPES


def _join_fk_column(tree: Any, target_ref: str, dim_ref: str) -> str | None:
    """Physical column on ``target_ref`` that a JOIN equates to ``dim_ref`` (e.g.
    ``inquiries.user_id`` for ``... JOIN users ON users.id = inquiries.user_id``), so a GROUP BY
    on a joined dimension column (e.g. ``users.name``) can be resolved back to the aggregate
    table's own FK column — the shape a single-table gRPC/JSON:API/OpenAPI group-by can actually
    express (REQ-1359)."""
    from sqlglot import exp

    for join in tree.args.get("joins") or []:
        on = join.args.get("on")
        if on is None:
            continue
        for eq in on.find_all(exp.EQ):
            left, right = eq.left, eq.right
            if not (isinstance(left, exp.Column) and isinstance(right, exp.Column)):
                continue
            if left.table == target_ref and right.table == dim_ref:
                return left.name
            if right.table == target_ref and left.table == dim_ref:
                return right.name
    return None


class AggregationPlan(NamedTuple):
    """What the gRPC/JSON:API/OpenAPI branches must express (REQ-1359/REQ-1405/REQ-1408).

    ``node_scalars`` are the base-table scalar columns a ``nodes`` sub-selection projects; it is
    populated only by the GraphQL-driven rewrite (the SQL-driven resolver has no nodes concept)
    and drives REST's ``?includeNodes=`` dot-path projection.

    ``dim_paths`` names related columns physically after a relationship field named as the schema
    exposes it (``pet.breed_name``) — the split gRPC's include= takes. ``dim_paths_api`` names both
    segments physically (``pet.breed_name``, ``breedGroup.breed_name`` → ``breed_group.breed_name``)
    for JSON:API, whose params are physical end to end (REQ-1417).

    The ``row_*`` fields carry a plain row read's selection, relationships nested (REQ-1929,
    amended 2026-11-16), in each surface's own form: ``row_paths`` are REST ``?fields=`` dot-paths
    by GraphQL name (``buildingPermit.permitNumber``); ``row_paths_grpc`` are ``read_mask`` paths,
    a column by its physical (proto) name and a relationship by its relation field (its GraphQL
    relationship field, proto-cased); ``row_fields_api`` is JSON:API's sparse fieldset of the base
    resource (physical) and ``row_include_api`` its ``include`` (physical relationship paths).

    An object column is selected as a column: gRPC and REST name the fields read inside it as
    further segments (``contact.phone``), JSON:API the column alone, an attribute of its resource.
    """

    meta: Any
    group_cols: list[str]
    is_aggregate_only: bool
    funcs: list[str]
    dim_paths: list[str]
    node_scalars: list[str] = []
    dim_paths_api: list[str] = []
    row_paths: list[str] = []
    row_paths_grpc: list[str] = []
    row_fields_api: list[str] = []
    row_include_api: list[str] = []


def _aggregation_plan_from_graphql(ctx: Any, graphql_query: str) -> AggregationPlan | None:
    """Rewrite the API chain's GraphQL query into the protocol plan (REQ-1408).

    Strict mode has already produced a schema-validated GraphQL query, and JSON:API/REST/gRPC
    expose variants of that same governed shape, so the rewrite is mechanical: root field → table,
    the ``by:`` argument → group-by columns, the ``aggregate`` sub-selection → funcs, the ``nodes``
    sub-selection → includeNodes scalars and relationship paths. Re-deriving the plan by parsing
    the compiled SQL (``_resolve_aggregation_plan``) cannot work on this path — the merged
    group-by + nodes SQL has a subquery in its outer FROM, so no table is found and every protocol
    surface degrades to a plain row fetch of an unrelated table.

    Returns None when the query has no root field this role's schema maps to a table.
    """
    from graphql import FieldNode, OperationDefinitionNode, parse

    document = parse(graphql_query)
    for definition in document.definitions:
        if not isinstance(definition, OperationDefinitionNode):
            continue
        for selection in definition.selection_set.selections:
            if not isinstance(selection, FieldNode):
                continue
            meta = ctx.tables.get(selection.name.value)
            if meta is None:
                continue
            return _plan_for_root_field(ctx, meta, selection)
    return None


def _object_paths(node: Any) -> list[str]:
    """The dotted paths selected inside an object column's ``node``, by GraphQL name."""
    from graphql import FieldNode

    paths: list[str] = []
    for sel in node.selection_set.selections:
        if not isinstance(sel, FieldNode) or sel.name.value.startswith("__"):
            continue
        name = sel.name.value
        if sel.selection_set is None:
            paths.append(name)
        else:
            paths.extend(f"{name}.{below}" for below in _object_paths(sel))
    return paths


def _plan_for_root_field(ctx: Any, meta: Any, field_node: Any) -> AggregationPlan:
    """Build the protocol plan for one validated GraphQL root field (REQ-1408)."""
    from graphql import EnumValueNode, FieldNode, ListValueNode, StringValueNode

    from provisa.grpc.query_ir import AGG_FUNCS

    name = field_node.name.value
    is_aggregate_only = name.endswith("_aggregate") or name.endswith("Aggregate")
    is_group_by = name.endswith("_group_by") or name.endswith("GroupBy")

    def _physical(table_id: int, gql_name: str) -> str:
        # Same idiom as the compiler's own resolution (provisa/compiler/aggregates.py): the map
        # holds an entry only when the exposed and physical names differ.
        return ctx.exposed_to_physical.get((table_id, gql_name), gql_name)

    group_cols: list[str] = []
    if is_group_by:
        for arg in field_node.arguments or []:
            if arg.name.value != "by":
                continue
            values = arg.value.values if isinstance(arg.value, ListValueNode) else [arg.value]
            for value in values:
                if isinstance(value, (EnumValueNode, StringValueNode)):
                    group_cols.append(_physical(meta.table_id, value.value))

    funcs: list[str] = []
    node_scalars: list[str] = []
    dim_paths: list[str] = []
    dim_paths_api: list[str] = []
    for sub in field_node.selection_set.selections if field_node.selection_set else []:
        if not isinstance(sub, FieldNode):
            continue
        if sub.name.value == "aggregate" and sub.selection_set:
            requested = {
                s.name.value for s in sub.selection_set.selections if isinstance(s, FieldNode)
            }
            funcs = [fn for fn in AGG_FUNCS if fn in requested]
        elif sub.name.value == "nodes" and sub.selection_set:

            def _walk_relation(
                node_sel: Any,
                cur_type_name: str,
                cur_table_id: int,
                schema_path: list[str],
                api_path: list[str],
            ) -> None:
                # A sub-selection under nodes is an object column or a relationship field; the
                # query is schema-validated, so ctx.joins carries the relationship's JoinMeta. Recurse
                # through nested relation fields (e.g. assignment.employee.firstName)
                # instead of only handling one hop (REQ-1405/REQ-1408, mirroring
                # _insert_include_path in provisa/grpc/query_ir.py).
                for rel_sel in node_sel.selection_set.selections:
                    if not isinstance(rel_sel, FieldNode):
                        continue
                    if rel_sel.selection_set is None:
                        phys_col = _physical(cur_table_id, rel_sel.name.value)
                        dim_paths.append(".".join([*schema_path, phys_col]))
                        dim_paths_api.append(".".join([*api_path, phys_col]))
                        continue
                    nested_rel = rel_sel.name.value
                    if is_object_column(ctx, cur_type_name, cur_table_id, nested_rel):
                        phys_col = _physical(cur_table_id, nested_rel)
                        dim_paths.extend(
                            ".".join([*schema_path, phys_col, below])
                            for below in _object_paths(rel_sel)
                        )
                        dim_paths_api.append(".".join([*api_path, phys_col]))
                        continue
                    nested_target = ctx.joins[(cur_type_name, nested_rel)].target
                    _walk_relation(
                        rel_sel,
                        nested_target.type_name,
                        nested_target.table_id,
                        [*schema_path, nested_rel],
                        [*api_path, physical_rel_name(nested_rel)],
                    )

            for node_sel in sub.selection_set.selections:
                if not isinstance(node_sel, FieldNode):
                    continue
                if node_sel.selection_set is None:
                    node_scalars.append(_physical(meta.table_id, node_sel.name.value))
                    continue
                rel = node_sel.name.value
                if is_object_column(ctx, meta.type_name, meta.table_id, rel):
                    phys_col = _physical(meta.table_id, rel)
                    node_scalars.extend(f"{phys_col}.{below}" for below in _object_paths(node_sel))
                    continue
                target = ctx.joins[(meta.type_name, rel)].target
                _walk_relation(
                    node_sel, target.type_name, target.table_id, [rel], [physical_rel_name(rel)]
                )

    row = _RowSelection()
    if not is_aggregate_only and not is_group_by and field_node.selection_set is not None:
        row.walk(ctx, field_node, meta, [], [], [])

    return AggregationPlan(
        meta,
        group_cols,
        is_aggregate_only,
        funcs,
        dim_paths,
        node_scalars,
        dim_paths_api,
        row.paths,
        row.paths_grpc,
        row.fields_api,
        list(dict.fromkeys(row.include_api)),
    )


class _RowSelection:
    """A plain row read's GraphQL selection, rewritten into each derived surface's form
    (REQ-1929): see :class:`AggregationPlan`'s ``row_*`` fields."""

    def __init__(self) -> None:
        self.paths: list[str] = []
        self.paths_grpc: list[str] = []
        self.fields_api: list[str] = []
        self.include_api: list[str] = []

    def walk(
        self,
        ctx: Any,
        node: Any,
        meta: Any,
        gql_path: list[str],
        grpc_path: list[str],
        api_path: list[str],
    ) -> None:
        from graphql import FieldNode

        from provisa.grpc.proto_gen import proto_relation_field_name

        for sel in node.selection_set.selections:
            if not isinstance(sel, FieldNode) or sel.name.value.startswith("__"):
                continue
            name = sel.name.value
            if sel.selection_set is None:
                physical = ctx.exposed_to_physical.get((meta.table_id, name), name)
                self.paths.append(".".join([*gql_path, name]))
                self.paths_grpc.append(".".join([*grpc_path, physical]))
                if not api_path:
                    self.fields_api.append(physical)
                continue
            if is_object_column(ctx, meta.type_name, meta.table_id, name):
                physical = ctx.exposed_to_physical.get((meta.table_id, name), name)
                for below in _object_paths(sel):
                    self.paths.append(".".join([*gql_path, name, below]))
                    self.paths_grpc.append(".".join([*grpc_path, physical, below]))
                if not api_path:
                    self.fields_api.append(physical)
                continue
            # The query is schema-validated, so any other field with a selection is a relationship
            # the compiler registered a join for.
            # REQ-1929: the {Type} message's relation field is the relationship's own name.
            join = ctx.joins[(meta.type_name, name)]
            proto = proto_relation_field_name(name)
            rel_api = [*api_path, physical_rel_name(name)]
            self.include_api.append(".".join(rel_api))
            self.walk(ctx, sel, join.target, [*gql_path, name], [*grpc_path, proto], rel_api)


def _resolve_aggregation_plan(
    ctx: Any, app_state: Any, semantic_sql: str
) -> AggregationPlan | None:
    """Parse the SQL branch's compiled semantic SQL to find the table and any GROUP BY the
    model settled on (REQ-1359), so gRPC/JSON:API/OpenAPI target the identical table and
    aggregation SQL/GraphQL/Cypher already resolved instead of independently guessing from the
    raw table-selection set, which can include unrelated star-schema tables (e.g. a `dim_pet`
    dimension view sorting alphabetically ahead of the `pets` table the question was about).

    Returns (TableMeta, group_by_columns, is_aggregate_only, funcs, dim_paths), or None when the
    SQL can't be parsed, its table isn't found, the GROUP BY isn't plain columns, or the table
    doesn't have the corresponding enable_aggregates/enable_group_by flag on. ``funcs``
    (REQ-1361) is the AGG_FUNCS-ordered subset of aggregate functions the SQL actually calls, so
    gRPC/JSON:API/OpenAPI can restrict their synthesized requests the same way the SQL branch
    already restricted itself — empty when no known aggregate function was found (e.g. a plain
    GROUP BY with no aggregate column), meaning "every function". ``dim_paths`` (REQ-1405) is the
    ``includeNodes`` dot-paths (e.g. ``["user.name", "user.email"]``) for any joined dimension
    table's SELECT-projected columns the SQL branch pulled in (e.g. "by user with user
    details") — empty when the SQL projects no joined-dimension columns.
    """
    import sqlglot
    from sqlglot import exp

    from provisa.compiler.naming import domain_to_sql_name, rel_field_name, unprefixed_field_name
    from provisa.grpc.query_ir import AGG_FUNCS

    try:
        tree = sqlglot.parse_one(semantic_sql, dialect="postgres")
    except Exception:
        return None

    # The aggregate's OWN table (the one COUNT/SUM/etc. actually reads from) — not necessarily
    # the FROM table. "count of inquiries by user" naturally joins users in for a readable name
    # (`SELECT users.name, COUNT(inquiries.id) ... FROM users JOIN inquiries ...`), but the
    # single-table group-by gRPC/JSON:API/OpenAPI (and GraphQL/Cypher) expose lives on inquiries.
    from_expr = tree.find(exp.From)
    from_table = from_expr.this if from_expr is not None else None
    joined_tables = [
        j.this for j in (tree.args.get("joins") or []) if isinstance(j.this, exp.Table)
    ]
    all_tables = ([from_table] if isinstance(from_table, exp.Table) else []) + joined_tables
    if not all_tables:
        return None

    agg_node = next(
        tree.find_all(exp.Count, exp.Sum, exp.Avg, exp.Max, exp.Min, exp.Stddev, exp.Variance), None
    )
    agg_col = agg_node.find(exp.Column) if agg_node is not None else None
    tables_by_ref = {t.alias_or_name: t for t in all_tables}
    table_expr = (
        tables_by_ref.get(agg_col.table) if agg_col is not None and agg_col.table else None
    ) or (from_table if isinstance(from_table, exp.Table) else all_tables[0])
    table_name = table_expr.name
    table_ref = table_expr.alias_or_name
    schema_name = table_expr.db or ""

    meta = next(
        (
            m
            for m in ctx.tables.values()
            if m.table_name == table_name
            and (not schema_name or domain_to_sql_name(m.domain_id) == schema_name)
        ),
        None,
    )
    if meta is None:
        return None

    raw = next(
        (
            t
            for t in getattr(app_state, "tables", [])
            if t.get("table_name") == meta.table_name and t.get("domain_id") == meta.domain_id
        ),
        None,
    )
    if raw is None:
        return None

    group_exprs = tree.args.get("group")
    group_cols: list[str] = []
    dim_refs: set[str] = set()
    if group_exprs is not None:
        for e in group_exprs.expressions:
            col = e if isinstance(e, exp.Column) else e.find(exp.Column)
            if col is None:
                return None  # non-column GROUP BY (expression/ordinal) — fall back to plain fetch
            if not col.table or col.table in (table_name, table_ref):
                name = col.name
            else:
                # GROUP BY column belongs to a joined dimension table (e.g. users.name while
                # aggregating inquiries) — resolve it to the aggregate table's own FK column via
                # the JOIN condition instead of bailing to a plain fetch.
                fk_col = _join_fk_column(tree, table_ref, col.table)
                if fk_col is None:
                    return None
                name = fk_col
                dim_refs.add(col.table)
            if name not in group_cols:
                group_cols.append(name)

    # REQ-1405: SELECT-projected columns from a joined dimension table (e.g. "by user with user
    # details" pulling in users.name/users.email alongside COUNT(inquiries.id)) become
    # includeNodes dot-paths for gRPC/JSON:API/OpenAPI, the same relationship detail
    # SQL/GraphQL already resolved — a single-table group-by has no other way to express them.
    dim_paths: list[str] = []
    dim_paths_api: list[str] = []
    select_exprs = tree.args.get("expressions") or []
    dim_cols_by_ref: dict[str, list[str]] = {}
    for e in select_exprs:
        # A detail item may be a bare joined column (`users.name`) or, per the array_agg/json_agg
        # convention taught in prompt.py's SQL instructions, an aggregate wrapping several joined
        # columns (`json_agg(json_build_object('id', pets.id, 'name', pets.name, ...))`) — walk
        # the whole subtree so every joined column surfaces, not just the first one found.
        cols = [e] if isinstance(e, exp.Column) else list(e.find_all(exp.Column))
        for col in cols:
            if not col.table or col.table in (table_name, table_ref):
                continue
            if col.name not in dim_cols_by_ref.setdefault(col.table, []):
                dim_cols_by_ref[col.table].append(col.name)
            dim_refs.add(col.table)
    if dim_refs:
        joined_by_ref = {t.alias_or_name: t for t in all_tables if t.alias_or_name != table_ref}
        for dim_ref in dim_refs:
            dim_table = joined_by_ref.get(dim_ref)
            dim_cols = dim_cols_by_ref.get(dim_ref)
            if dim_table is None or not dim_cols:
                continue
            dim_meta = next(
                (m for m in ctx.tables.values() if m.table_name == dim_table.name),
                None,
            )
            if dim_meta is None:
                continue
            rel_field = rel_field_name(
                unprefixed_field_name(dim_meta.field_name, dim_meta.domain_id), "many-to-one"
            )
            for dim_col in dim_cols:
                dim_paths.append(f"{rel_field}.{dim_col}")
                dim_paths_api.append(f"{physical_rel_name(rel_field)}.{dim_col}")

    is_aggregate_only = not group_cols and (
        tree.find(exp.Count, exp.Sum, exp.Avg, exp.Max, exp.Min, exp.Stddev, exp.Variance)
        is not None
    )

    if not group_cols and not is_aggregate_only:
        return None  # plain SELECT — no aggregation intent, use existing raw-row behavior
    if group_cols and not raw.get("enable_group_by"):
        return None
    if is_aggregate_only and not raw.get("enable_aggregates"):
        return None

    found = {
        _agg_expr_types()[type(n)]
        for n in tree.find_all(*_agg_expr_types())
        if type(n) in _agg_expr_types()
    }
    funcs = [fn for fn in AGG_FUNCS if fn in found]

    return AggregationPlan(meta, group_cols, is_aggregate_only, funcs, dim_paths, [], dim_paths_api)


def _generate_grpc_query(
    plan: AggregationPlan | None,
    selected_type_names: set[str],
    user_nodes: dict,
) -> tuple[str | None, str | None]:
    if plan is not None:
        # REQ-1359/REQ-1361: {Type}AggregateRequest.funcs and {Type}GroupByRequest.funcs
        # (provisa/grpc/proto_gen.py) restrict to a caller-chosen subset of aggregate functions,
        # mirroring jsonapi/openapi's aggregate=... param.
        proto_type = _to_proto_type_name(plan.meta.type_name)
        funcs_arg = f"funcs=[{', '.join(plan.funcs)}]" if plan.funcs else ""
        if plan.is_aggregate_only:
            if funcs_arg:
                return f"Query{proto_type}Aggregate({funcs_arg})", None
            return f"Query{proto_type}Aggregate", None
        if not plan.group_cols:
            if plan.row_paths_grpc:
                # REQ-1929: read_mask names the GraphQL selection, a relationship by its relation
                # field, so the row's relationships come back nested.
                return f"Query{proto_type}(read_mask=[{', '.join(plan.row_paths_grpc)}])", None
            return f"Query{proto_type}", None
        args = [f"by=[{', '.join(plan.group_cols)}]"]
        if funcs_arg:
            args.append(funcs_arg)
        if plan.dim_paths or plan.node_scalars:
            args.append("include_nodes=true")
        # REQ-1408: GroupByRequest.include takes the nodes projection as base scalars and
        # "rel.col" dot-paths (query_ir._include_node_fields), the same list REST carries in
        # ?includeNodes= — so the gRPC call mirrors the GraphQL nodes sub-selection column for
        # column instead of naming relations only.
        include_paths = [*plan.node_scalars, *plan.dim_paths]
        if include_paths:
            args.append(f"include=[{', '.join(include_paths)}]")
        return f"Query{proto_type}GroupBy({', '.join(args)})", None
    if not selected_type_names:
        return None, "NOT_APPLICABLE"
    type_name = next(iter(sorted(selected_type_names)))
    nm = user_nodes.get(type_name)
    if nm is None:
        return None, "NOT_APPLICABLE"
    return f"Query{_to_proto_type_name(nm.type_name)}", None


# REQ-1197: JSON:API counts a list's total only for a request that asks (``page[total]=true``). A
# row request written on a visitor's behalf always asks, so the answer says how many rows match.
_JSONAPI_ROW_PAGE = "page[size]=20&page[total]=true"


def _generate_jsonapi_query(
    plan: AggregationPlan | None,
    selected_type_names: set[str],
    user_nodes: dict,
) -> tuple[str | None, str | None]:
    if plan is not None:
        base = f"/data/jsonapi/{plan.meta.domain_id}/{plan.meta.path_name}"
        aggregate_param = ",".join(plan.funcs) if plan.funcs else "true"
        if plan.is_aggregate_only:
            return f"{base}?aggregate={aggregate_param}", None
        if not plan.group_cols:
            # REQ-1929: the base resource's sparse fieldset and the relationships as include, both
            # physical (REQ-1417); an included resource carries its own fields.
            params = []
            if plan.row_fields_api:
                params.append(f"fields[{plan.meta.path_name}]={','.join(plan.row_fields_api)}")
            if plan.row_include_api:
                params.append(f"include={','.join(plan.row_include_api)}")
            return f"{base}?{'&'.join([*params, _JSONAPI_ROW_PAGE])}", None
        # REQ-1408: JSON:API's group-by handler honours includeNodes only as true/1 and takes the
        # relationship projection through its own ?include= list, whose entries are relationship
        # names or "rel.col" dot-paths (generator.py::_build_group_by_node_selection). Naming the
        # relationship alone pulls every column of the related table, so the dot-paths carry the
        # GraphQL nodes sub-selection column for column. Base scalars are implicit there.
        # Both segments are physical, matching ?groupBy= — REQ-1417 made the whole JSON:API
        # surface physical, params and emitted keys alike.
        query = f"{base}?groupBy={','.join(plan.group_cols)}&aggregate={aggregate_param}&includeNodes=true"
        if plan.dim_paths_api:
            query += f"&include={','.join(plan.dim_paths_api)}"
        return query, None
    if not selected_type_names:
        return None, "NOT_APPLICABLE"
    type_name = next(iter(sorted(selected_type_names)))
    nm = user_nodes.get(type_name)
    if nm is None or nm.domain_id is None:
        return None, "NOT_APPLICABLE"
    name = model_table_name(nm.table_name, nm.alias)
    return f"/data/jsonapi/{nm.domain_id}/{name}?{_JSONAPI_ROW_PAGE}", None


def _generate_openapi_query(
    plan: AggregationPlan | None,
    selected_type_names: set[str],
    user_nodes: dict,
) -> tuple[str | None, str | None]:
    if plan is not None:
        base = f"GET /data/rest/{plan.meta.domain_id}/{plan.meta.path_name}"
        aggregate_param = ",".join(plan.funcs) if plan.funcs else "true"
        if plan.is_aggregate_only:
            return f"{base}?aggregate={aggregate_param}", None
        if not plan.group_cols:
            # REQ-1929: ?fields= takes the GraphQL selection as dot-paths through relationships,
            # and the related row comes back nested. Capped as the plain browse below is.
            fields = f"fields={','.join(plan.row_paths)}&" if plan.row_paths else ""
            return f"{base}?{fields}limit=20", None
        # REQ-1408: REST has no ?include= — its group-by handler (provisa/api/rest/generator.py)
        # reads the whole nodes projection off ?includeNodes= as a dot-path list, so scalars and
        # relation columns go into the one param.
        paths = [*plan.node_scalars, *plan.dim_paths]
        include_nodes = ",".join(paths) if paths else "true"
        return (
            f"{base}?groupBy={','.join(plan.group_cols)}&aggregate={aggregate_param}"
            f"&includeNodes={include_nodes}",
            None,
        )
    if not selected_type_names:
        return None, "NOT_APPLICABLE"
    type_name = next(iter(sorted(selected_type_names)))
    nm = user_nodes.get(type_name)
    if nm is None or nm.domain_id is None:
        return None, "NOT_APPLICABLE"
    # REQ-1853: a plain browse with no plan is otherwise an unbounded `?limit=` (generator.py's
    # own default), unlike _generate_jsonapi_query's equivalent branch just above, which caps the
    # same case at ?page[size]=20 — reported live as OpenAPI silently fetching every row with no
    # visible query param, inconsistent with the JSON:API deep link for the identical question.
    return (
        f"GET /data/rest/{nm.domain_id}/{model_table_name(nm.table_name, nm.alias)}?limit=20",
        None,
    )


async def _resolve_llm_org_ctx(app_state: AppState) -> tuple[dict | None, dict[str, str]]:
    """Org-resolved LLM config + per-vendor API keys for the org bound to this request.

    REQ-1349 (config override) + REQ-1395/REQ-1398 (org's own vendor keys). ``app_state`` with
    no bound tenant (startup/discovery paths) resolves to (None, {}) — callers fall back to the
    deployment config / no keys, same as before this existed.
    """
    model_db = getattr(app_state, "model_db", None)
    if model_db is None:
        return None, {}
    from provisa.core.org_secrets import read_org_api_keys
    from provisa.core.org_settings import resolve_org_config

    config = await resolve_org_config(model_db)
    api_keys = await read_org_api_keys(model_db)
    return config, api_keys


async def _generate_sql_from_nl(
    nl_query: str,
    role: str,
    app_state: AppState,
    pre_selected_types: "set[str] | None" = None,
    check: "Callable[[str], Awaitable[str | None]] | None" = None,
    *,
    scope: "frozenset[str] | None" = None,
    paths: str = "",
    context: QuestionContext = NO_CONTEXT,
    any_join: bool,
) -> tuple[str | None, str | None]:
    """Generate semantic SQL via the proven endpoint_dev pipeline -- the SQL of both SQL / Cypher
    choices. ``any_join`` (REQ-603): it may join tables outside the approved relationships.

    ``paths`` (REQ-603, paths first): the JOINs walking the registered path that connects the
    tables the question names, given with the schema from the first attempt.

    ``context`` (REQ-2473): the terms and cited passages the question is read with, given with
    the schema.

    ``scope`` (REQ-2253): the domain filter's selection within the role's authority; only its
    tables are sent to the model or read. ``None`` is no selection.

    The statement is the semantic SQL (:func:`written_sql`). ``check`` runs it through the governed path; each attempt is refined against that
    run, so a statement with an error is never answered. Returns (sql, None) on success or
    (None, error_message) on failure.
    """
    from provisa.api.data.endpoint_dev import (
        _collect_nl_user_tables,
        _run_table_selection,
        _build_multihop_lines,
        _build_relevant_type_names,
        _build_schema_block,
        _nl_junctions,
        _run_sql_generation_loop,
    )
    from provisa.compiler.naming import domain_to_sql_name
    from provisa.pgwire.governed_plan import role_governance

    surface = role_surface(app_state, role)  # one snapshot: context and row filters of one build
    if surface is None:
        return None, f"No schema context for role: {role}"
    ctx = surface.context
    from provisa.security.rights import require_role

    role_obj = require_role(app_state.roles, role)
    gov_ctx = role_governance(app_state, surface, role)
    raw_tables = getattr(app_state, "tables", [])

    all_tables, user_nodes, table_name_to_type, lm = _collect_nl_user_tables(
        ctx, role_obj["domain_access"], scope
    )
    llm_config, llm_api_keys = await _resolve_llm_org_ctx(app_state)

    def _sql_domain(domain_id: str | None) -> str:
        return domain_to_sql_name(domain_id) if domain_id else "default"

    if pre_selected_types is not None:
        selected_types = pre_selected_types
    else:
        selected_types = await _run_table_selection(
            user_nodes,
            nl_query,
            _sql_domain,
            table_name_to_type,
            junctions=_nl_junctions(all_tables, ctx, lm, user_nodes),
            config=llm_config,
            api_keys=llm_api_keys,
        )
    multihop_lines = _build_multihop_lines(selected_types & lm.nodes.keys(), lm, _sql_domain)
    relevant_type_names = _build_relevant_type_names(selected_types, lm, user_nodes)
    schema_block, table_columns = _build_schema_block(
        all_tables, relevant_type_names, ctx, _sql_domain, multihop_lines, scope
    )
    note_described(sum(t.type_name in relevant_type_names for t in all_tables))
    if paths:
        schema_block += f"\n\nCONNECTING PATH (registered relationships):\n{paths}"
    # With the schema and never in the question, whose words the loop reads for the aggregate
    # they imply (REQ-1362): a definition's are not the asker's.
    if read_with := format_context(context, "sql", relevant_type_names):
        schema_block += f"\n\n{read_with}"
    note_context(context)

    async def _check_shown(sql: str) -> str | None:
        assert check is not None
        return await check(written_sql(sql, ctx, any_join=any_join))

    last_sql, attempts, last_error = await _run_sql_generation_loop(
        nl_query,
        schema_block,
        ctx,
        gov_ctx,
        role_obj,
        raw_tables,
        table_columns,
        config=llm_config,
        api_keys=llm_api_keys,
        check=None if check is None else _check_shown,
        any_join=any_join,
        scoped=scope is not None,
    )
    note_attempts(attempts)

    if last_error:
        return None, last_error
    return written_sql(last_sql, ctx, any_join=any_join), None


def _relationship_hints(
    refused: Any, role: str, app_state: AppState, scope: "frozenset[str] | None" = None
) -> list[str]:
    """The registered path between each pair of tables ``refused`` (a GovernanceRefused) names
    as joined outside a relationship, in the role's graph and named as its SQL writes them.
    ``scope`` (REQ-2253): only paths through the selected domains are offered."""
    from provisa.compiler.naming import domain_to_sql_name
    from provisa.nl.paths import relationship_hints
    from provisa.nl.scope import label_map_within

    if not any(v.tables is not None for v in refused.violations):
        return []
    surface = role_surface(app_state, role)
    if surface is None:
        return []  # no schema for the role: the refusal alone (run_nl refuses it first)
    label_map = label_map_within(_build_cypher_label_map(surface.context, role, app_state), scope)
    return relationship_hints(
        label_map,
        refused.violations,
        lambda domain_id: domain_to_sql_name(domain_id) if domain_id else "default",
    )


def written_sql(sql: str, ctx: Any, *, any_join: bool) -> str:
    """The statement for the model's ``sql``: its semantic SQL. With ``any_join`` it opts out of
    the relationship guard (REQ-603) -- the bypass takes effect only for a role whose flag allows
    it."""
    import sqlglot

    from provisa.compiler.sql_rewrite import lowered_to_physical, make_semantic_sql

    # Queries are always expressed in semantic SQL with {schema}.{table} using the
    # logical domain schema (e.g. pet_store.users), never the physical schema (default).
    # The model may emit bare or physical-schema refs; normalize to physical first to
    # qualify every table, then lift to the semantic domain form for display/execution.
    # _execute_sql re-runs make_semantic_sql, so semantic input round-trips correctly.
    # REQ-913: client-statement -- the model's SQL, read once where it enters the pipeline.
    physical = lowered_to_physical(sqlglot.parse_one(sql, read="postgres"), ctx)
    semantic = make_semantic_sql(physical, ctx).sql(dialect="postgres")
    return f"{GUARD_OPT_OUT}\n{semantic}" if any_join else semantic


def opted_out_cypher(query: str) -> str:
    """The Cypher of SQL / Cypher, any join as it is run and shown (REQ-603)."""
    return f"{CYPHER_GUARD_OPT_OUT}\n{query}"


def _nl_cypher_compiler(
    surface: Any, role: str, app_state: AppState, scope: "frozenset[str] | None" = None
) -> Any:
    """The validator both SQL / Cypher choices' Cypher is refined against: with the role's label map, an
    unbound name that is a bound variable's property is offered as it in the refusal the retry is
    given (REQ-778), as every other Cypher surface offers it. ``scope`` (REQ-2253): a label
    outside the selected domains is unknown to it."""
    from provisa.nl.scope import label_map_within

    if surface is None:
        # No schema for the role: no graph to read a label map from. The SQL branch refuses the
        # job by name ("No schema context for role"); Cypher is checked for its syntax alone.
        return make_cypher_compiler()
    return make_cypher_compiler(
        label_map_within(_build_cypher_label_map(surface.context, role, app_state), scope)
    )


def _build_cypher_label_map(
    ctx: object,  # object-ok: circular-import boundary — CompilationContext lives in provisa.compiler
    role: str,
    app_state: AppState,
) -> "CypherLabelMap":
    from provisa.gql.label_map import CypherLabelMap

    from provisa.security.rights import require_role

    role_obj = require_role(app_state.roles, role)
    schema_build_cache = getattr(app_state, "schema_build_cache", {})
    return CypherLabelMap.from_schema(
        ctx,
        domain_access=role_obj["domain_access"],
        all_tables=schema_build_cache.get("tables"),
    )


def best_effort_cypher_for_sql(
    sql: str,
    ctx: object,  # object-ok: circular-import boundary — CompilationContext lives in provisa.compiler
    role: str,
    app_state: AppState,
) -> str | None:
    """Best-effort semantic-SQL -> Cypher translation for SQL written on its own (/nl-to-sql).

    Reuses the same translator as the API choice (GraphQL-backed). There is no compiled-query
    list here with per-query result_limit/params, so the whole SQL string is passed through once.
    Returns None (not an error) when the SQL has no Cypher-representable pattern — the SQL result
    is still valid and useful on its own. A join no one relationship type resolves raises
    UnresolvedRelationship (REQ-464), which names the pair for the caller to report.
    """
    from provisa.cypher.sql_to_cypher import semantic_sql_to_cypher

    label_map = _build_cypher_label_map(ctx, role, app_state)
    return semantic_sql_to_cypher(sql, label_map, ctx)


async def _generate_graphql_sql_from_nl(
    nl_query: str,
    role: str,
    app_state: AppState,
    check: "Callable[[NlTarget, str, Any], Awaitable[str | None]] | None" = None,
    *,
    scope: "frozenset[str] | None" = None,
    paths: str = "",
    context: QuestionContext = NO_CONTEXT,
    tables: "frozenset[str] | None" = None,
) -> tuple[str | None, str | None, str | None, str | None]:
    """Generate GraphQL, SQL, and Cypher via the GraphQL-backed pipeline (the API choice,
    REQ-1400). :class:`CannotAnswer` when the API languages cannot express the question, or no
    approved relationship joins its tables: nothing is added to an API answer to finish it.

    ``scope`` (REQ-2253): the SDL sent to the model and the schema its query is validated against
    are the role's narrowed to the selected domains, so nothing outside them is sent or read.

    The NL question is first compiled to a schema-validated GraphQL query, then to SQL via
    the same compiler the GraphQL Explorer uses — join reachability and aggregate/group-by
    shape come from the approved schema relationships, not prompt discipline, closing the
    class of hallucinated-join/column bugs the direct-SQL path can only catch after the fact.
    The Cypher form reuses ``semantic_sql_to_cypher`` (the same translator behind the GraphQL
    Explorer's Cypher tab) since the compiled SQL is already ARRAY_AGG-shaped (flat=False),
    which is what that translator requires as input.

    Returns (graphql, sql, cypher, None) on success or (None, None, None, error_message) on
    failure. ``cypher`` is None when the query structure has no Cypher-representable pattern
    (not itself an error).

    ``check`` (the NL page, REQ-603): the GraphQL and its SQL are run through the governed path as
    the loop's last validation, so an error -- a V002 refusal among them -- is regenerated against,
    never shown. An API answer is exact or refused. It is given each statement's
    target and text, and the SQL's compiled tree: a statement Provisa wrote, run as its own, so the
    names governance wrote into it are not refused as a client's (REQ-266).

    ``paths`` (REQ-603, paths first): the root that reaches every table the question names and
    the path to each, given in the first prompt.

    ``context`` (REQ-2473): the terms and cited passages the question is read with.

    ``tables`` (REQ-603): the type names of the tables the question names and of those on the path
    connecting them; the SDL sent and the schema its query is validated against hold no other
    table. ``None`` when no table was selected: every table within ``scope``.
    """
    from graphql import GraphQLSchema
    from provisa.api.admin.dev_queries import compile_query as _compile_query_governed
    from provisa.llm.client import ProvisaLLMClient

    schema = getattr(app_state, "schemas", {}).get(role)
    if not isinstance(schema, GraphQLSchema):
        return None, None, None, f"No GraphQL schema for role: {role}"
    if scope is not None or tables is not None:
        surface = role_surface(app_state, role)
        if surface is None:
            return None, None, None, f"No schema context for role: {role}"
        from provisa.nl.scope import schema_of_tables, schema_within

        # The selected tables are chosen within ``scope``, so they alone narrow the schema.
        schema = (
            schema_within(schema, surface.context, scope)
            if tables is None
            else schema_of_tables(schema, surface.context, tables)
        )

    from graphql import print_schema

    schema_sdl = print_schema(schema)
    validate_graphql = make_graphql_compiler(schema)
    llm_config, llm_api_keys = await _resolve_llm_org_ctx(app_state)
    llm = ProvisaLLMClient("sql_generation", config=llm_config, api_keys=llm_api_keys)

    # The SQL the panel shows is what has to be valid, so the loop validates all the way through
    # the real compile rather than stopping at "the GraphQL type-checks": generate → schema-validate
    # → compile to semantic SQL → check its tree. Anything that fails becomes the prior_error the
    # next iteration refines against, so a SQL error is regenerated instead of rendered.
    compiled_for: dict[str, dict] = {}
    # REQ-603: the errors that say the question was not expressed, not that its query did not run.
    inexpressible: set[str | None] = set()

    def _not_expressed(result: CompileResult) -> CompileResult:
        inexpressible.add(result.error)
        return result

    async def _compile_through_to_sql(query: str) -> CompileResult:
        gql = validate_graphql(query)
        if not gql.valid:
            return _not_expressed(gql)
        try:
            results = await _compile_query_governed(role, query, {})
        except ValueError as exc:
            return _not_expressed(
                CompileResult(valid=False, error=f"The query does not compile to SQL: {exc}")
            )
        if not results:
            return _not_expressed(
                CompileResult(
                    valid=False, error="The query compiled to no fields. Select a root field."
                )
            )
        # One root field per document is what the GraphQL validator enforces, and
        # _compile_query_governed returns one entry per root field, so this is the one statement.
        compiled = results[0]
        # REQ-913: the group-by checks read the compiled semantic tree, never its rendered text.
        sql = check_sql_tree(compiled["semantic_tree"])
        if not sql.valid:
            # The model wrote GraphQL and never sees this SQL: the correction names the GraphQL
            # to change, with the SQL check's own words after it (REQ-355).
            return _not_expressed(
                CompileResult(valid=False, error=_graphql_correction(query, sql.error))
            )
        if check is not None:
            for target, statement, own in (
                ("graphql", query, None),
                ("sql", compiled["semantic_sql"], compiled["semantic_tree"]),
            ):
                run_error = await check(target, statement, own)  # type: ignore[arg-type]
                if run_error:
                    return CompileResult(valid=False, error=run_error)
        compiled_for[query] = compiled
        return CompileResult(valid=True)

    note_context(context)
    valid_query, error = await generation_loop(
        nl_query,
        "graphql",
        schema_sdl,
        _compile_through_to_sql,
        CountedLLM(llm),  # type: ignore[arg-type]
        relevant_entities=format_context(context, "graphql", tables),
        paths=paths,
    )
    if error in inexpressible and error is not None:
        raise CannotAnswer("LANGUAGE", error)
    if error or valid_query is None:
        return None, None, None, error or "GraphQL generation failed"

    compiled = compiled_for[valid_query]
    return valid_query, compiled["semantic_sql"], compiled.get("compiled_cypher"), None


def _graphql_correction(query: str, sql_error: str | None) -> str:  # REQ-355, REQ-464
    """The correction for a GraphQL query whose compiled SQL fails its check, in GraphQL terms:
    the root field the query wrote and what in it to change, then the SQL check's own error."""
    from graphql import FieldNode, OperationDefinitionNode
    from graphql import parse as gql_parse

    operation = next(
        d for d in gql_parse(query).definitions if isinstance(d, OperationDefinitionNode)
    )
    root = next(
        s for s in operation.selection_set.selections if isinstance(s, FieldNode)
    ).name.value
    shape = (
        " A group-by groups only by its root type's own columns, named in by: [...]; a related "
        "type's fields go under nodes."
        if root.endswith(("_group_by", "GroupBy"))
        else ""
    )
    return (
        f"The GraphQL root field {root} compiles to SQL this engine refuses: rewrite the GraphQL "
        f"(no SQL is written by you).{shape} The compiled SQL failed with: {sql_error}"
    )


async def select_question_tables(
    app_state: Any,
    role: str,
    question: str,
    scope: "frozenset[str] | None",
    ctx: Any,
    label_map: "CypherLabelMap",
    question_context: Any,
) -> set[str]:
    """The tables (type names) ``question`` names, as the job's one table selection chooses them
    from the role's tables within ``scope``, read with ``question_context`` (REQ-2473); empty when
    the reply names none. ``label_map`` is the role's narrowed to ``scope``. A table read only by
    its argument, selected beside tables a path connects, is left out (REQ-603,
    ``joinable_selection``). /query/nl/examples holds each example to the same selection."""
    from provisa.api.data.endpoint_dev import (
        _collect_nl_user_tables,
        _nl_junctions,
        _run_table_selection,
    )
    from provisa.compiler.naming import domain_to_sql_name
    from provisa.security.rights import require_role

    tables, nodes, table_types, _ = _collect_nl_user_tables(
        ctx, require_role(app_state.roles, role)["domain_access"], scope
    )
    config, api_keys = await _resolve_llm_org_ctx(app_state)
    selected = await _run_table_selection(
        nodes,
        # A table named otherwise than the question says is chosen by its term.
        "\n\n".join(p for p in (question, format_context(question_context, "sql")) if p),
        lambda d: domain_to_sql_name(d) if d else "default",
        table_types,
        junctions=_nl_junctions(tables, ctx, label_map, nodes),
        config=config,
        api_keys=api_keys,
    )
    return joinable_selection(label_map, selected)


def _question_paths(
    surface: Any,
    role: str,
    app_state: AppState,
    scope: "frozenset[str] | None",
    schema: Any,
    named_types: "set[str]",
) -> "ConnectingPath | Unconnected | None":
    """REQ-603, paths first: the shortest registered path connecting every table of
    ``named_types`` (the tables the question names) in the role's graph narrowed to ``scope``,
    for each language's first prompt; Unconnected naming the tables no path connects; None when
    fewer than two tables are named, including a selection that named none (no path hint). ``schema``: the role's GraphQL schema as the job narrowed it
    (None: the role has none). A table read only by its argument, named beside tables a path
    connects, is left out (``joinable_selection``)."""
    from provisa.compiler.naming import domain_to_sql_name
    from provisa.nl.paths import paths_first
    from provisa.nl.scope import label_map_within

    label_map = label_map_within(_build_cypher_label_map(surface.context, role, app_state), scope)
    return paths_first(
        label_map,
        schema,
        sorted(joinable_selection(label_map, named_types)),
        lambda domain_id: domain_to_sql_name(domain_id) if domain_id else "default",
    )


async def run_nl_job(  # REQ-355, REQ-357, REQ-358, REQ-359
    job_id: str,
    nl_query: str,
    role: str,
    app_state: AppState,
    job_store: JobStore,
    llm: LLMClient,
    choice: QueryChoice = API,
    *,
    deliver: "Delivery | None",
    scope: "frozenset[str] | None" = None,
    languages: "Collection[str] | None" = None,
) -> None:
    """Background coroutine: runs the generation branches, writes results.

    ``languages`` (REQ-2465): the languages the queries are wanted in; ``None`` is all six. SQL is
    always written, since the answer's rows are its own, and what a wanted language is derived from
    is made without being answered (:func:`_branches_for`).

    ``scope`` (REQ-2253): the domain filter's selection within the role's authority
    (``provisa.nl.scope.selected_scope``). Every branch's model input -- the table list, the
    schema block, the SDL, the label map and the metrics -- is narrowed to it, so nothing outside
    the selected domains is sent to the model or chosen. ``None`` is no selection.

    ``deliver``: the delivery the request forced (REQ-1194), or None; each branch's statement is
    delivered to the results store and its handle is the branch's result.

    ``choice`` (REQ-603, REQ-1400) is what the queries may use. ``api``: NL -> GraphQL first
    (schema-validated), then GraphQL -> SQL, and the Cypher printed from its IR (exact, or not
    available), so join reachability and aggregate shape come from the approved relationships
    rather than prompt discipline. ``sql_cypher`` and ``any_join``: SQL, GraphQL and Cypher are
    each written on their own, along approved relationships only or with any join; any_join alone
    carries the relationship guard's opt-out. grpc/jsonapi/openapi are derived from the GraphQL in
    every choice. A role that may not bypass the relationship guard is never answered with any
    join (:func:`choice_in_force`).

    A question a language cannot answer with what the choice allows says why, and names the next
    choice that can when the role may use it; no nearest query is written (``nl.declined``).

    No panel shows a query with an error (REQ-603): every query is run through the governed path
    before it is answered, a generator's retries are refined against that run, and a panel with no
    valid query answers ``Not available: <reason>``.
    """
    branches, answered = _branches_for(languages)
    await job_store.set_state(job_id, "running")
    may_bypass = nl_may_bypass(role, app_state)
    choice = allowed_choice(choice, may_bypass)
    of_api, any_join = choice == API, choice == ANY_JOIN

    def _reason(said: CannotAnswer) -> str:
        return with_next_choice(said, choice, may_bypass)

    # One snapshot of the role's surface for the whole job: its schema and its context.
    surface = role_surface(app_state, role)
    graphql_schema = None if surface is None else surface.schema
    if scope is not None and surface is not None and graphql_schema is not None:
        from provisa.nl.scope import schema_within

        graphql_schema = schema_within(graphql_schema, surface.context, scope)
    if scope is None:
        schema_sdl = _get_schema_sdl(app_state, role)
    else:
        from graphql import print_schema

        # A role with no schema has no SDL to narrow: the same empty SDL as _get_schema_sdl's.
        schema_sdl = "" if graphql_schema is None else print_schema(graphql_schema)

    # Semantic entity matching: surface exact schema names for the LLM prompt.
    from provisa.nl.schema_matcher import get_matcher, make_embed_fn
    from provisa.nl.prompt import format_entities

    embed_fn = make_embed_fn(app_state)
    # REQ-1319: metrics visible to this role join the matcher vocabulary; REQ-1320: table
    # modeling roles ground the star shape in the prompt and metric resolution.
    _registry = getattr(app_state, "metrics", {}) or {}
    _metrics = [m for m in _registry.values() if role in m.visible_to]
    if scope is not None and surface is not None:
        from provisa.nl.scope import metrics_within

        # REQ-2253: a metric over a table outside the selected domains is no vocabulary. Its
        # metric('name') references resolve in the whole registry, seen by the role or not.
        _metrics = metrics_within(_metrics, surface.context, scope, _registry)
    _table_roles = {
        t["table_name"]: t["modeling_role"]
        for t in getattr(app_state, "tables", [])
        if t.get("modeling_role")
    }
    # Cached per role and selection, so a narrowed question does not evict the role's matcher.
    matcher_key = role if scope is None else f"{role}|{','.join(sorted(scope))}"
    matcher = await get_matcher(
        matcher_key, schema_sdl, embed_fn, metrics=_metrics, table_roles=_table_roles
    )
    query_emb: list[float] | None = None
    if embed_fn is not None:
        try:
            import asyncio as _aio

            query_emb = await _aio.get_event_loop().run_in_executor(
                None, lambda: embed_fn([nl_query])[0]
            )
        # complexity-gate: allow-ble=3 reason="[file ceiling 3] Best-effort query embedding via a pluggable embed_fn (local/remote model) with an unbounded failure taxonomy — a failure only drops entity hints (query_emb stays None) and is logged; NL processing must continue without it."
        except Exception as exc:
            log.debug("Query embedding failed: %s", exc)
    relevant_entities = format_entities(matcher.top_k(query_emb), table_roles=_table_roles)

    # A role may have no GraphQL schema. The GraphQL branch is never validated with the Cypher
    # compiler (that masks the absence); instead the graphql compiler is omitted so the graphql
    # branch fails independently as a per-branch error (see _run_branch), leaving the other
    # branches unaffected. The API choice's graphql/sql/cypher branches run through the shared
    # chain below instead of this compiler map.
    compilers: dict[str, Any] = {}
    if not of_api:
        # Each of SQL, GraphQL and Cypher is written from the question on its own (REQ-603).
        compilers["cypher"] = _nl_cypher_compiler(surface, role, app_state, scope)
        if graphql_schema is not None:
            compilers["graphql"] = make_graphql_compiler(graphql_schema)

    ctx = None if surface is None else surface.context

    # Shared table selection for SQL and protocol-based branches (one LLM call). A failure here
    # (e.g. a missing/invalid per-org LLM API key, REQ-1395) must not crash the whole job — it is
    # captured and surfaced as the error for each branch that depends on it, the same way
    # _run_branch converts a branch-local exception into that branch's error string.
    shared_selected_types: set[str] = set()
    shared_user_nodes: dict = {}
    # REQ-1586: what the API languages follow to the rows of a junction the question names.
    junction_ends: set[str] = set()
    # REQ-2427: the tables the SDL describes, every one of the role's within ``scope``.
    sdl_tables = 0
    table_selection_error: str | None = None
    # REQ-2473: the terms the question means and what they cite, read once for every language.
    question_context = NO_CONTEXT
    if ctx is not None:
        from provisa.nl.scope import label_map_within

        scoped_label_map = label_map_within(_build_cypher_label_map(ctx, role, app_state), scope)
        question_context = await read_context(
            app_state,
            role,
            nl_query,
            scope,
            ctx,
            scoped_label_map,
            {m.name for m in _metrics},
        )
        from provisa.api.data.endpoint_dev import _collect_nl_user_tables

        from provisa.security.rights import require_role

        _all_tables, _u_nodes, _, _ = _collect_nl_user_tables(
            ctx, require_role(app_state.roles, role)["domain_access"], scope
        )
        sdl_tables = len({t.table_id for t in _all_tables})

        try:
            shared_selected_types = await select_question_tables(
                app_state, role, nl_query, scope, ctx, scoped_label_map, question_context
            )
        # complexity-gate: allow-ble=3 reason="[file ceiling 3] Shared table-selection LLM call has
        # an unbounded failure taxonomy (auth, rate limit, network); a failure must become each
        # dependent branch's error string, not abort the whole NL job."
        except Exception as exc:
            log.warning("NL shared table selection failed: %s", exc)
            table_selection_error = str(exc)
        shared_user_nodes = _u_nodes
        junction_ends = ends_of(
            shared_selected_types - scoped_label_map.nodes.keys(), scoped_label_map
        )

    # REQ-603, paths first: before the first generation, the shortest registered path connecting
    # every table the question names. Each language's first prompt is given it. An API query reaches
    # every table from one root, so tables no path connects make every panel Not available, naming
    # them, with no generation; SQL and Cypher may read them side by side, and say so of a question
    # that needs them joined.
    question_paths = (
        None
        if surface is None
        else _question_paths(surface, role, app_state, scope, graphql_schema, shared_selected_types)
    )
    connecting = question_paths if isinstance(question_paths, ConnectingPath) else None
    unconnected = question_paths if of_api and isinstance(question_paths, Unconnected) else None

    def _paths(target: NlTarget) -> str:
        return "" if connecting is None else connecting.for_target(target)

    # The API choice (REQ-1400): graphql/sql/cypher come from a single NL -> GraphQL -> SQL ->
    # Cypher chain, run once and shared by all three branches, instead of being generated
    # independently. The chain's future caches its result, so awaiting it from three branches
    # only runs the chain once.
    #
    # REQ-1882: the chain and every branch run in parallel, each on its OWN thread and connection
    # loop (run_on_own_thread), never as sibling tasks on one loop — a sibling holding a shared
    # connection across an await while another blocks the thread inline would deadlock. Branches
    # that depend on another await its thread-safe future via asyncio.wrap_future.
    from provisa.core.connection_loop import run_on_own_thread
    from provisa.nl.executor import execute as _execute
    from provisa.nl.executor import bind_run, execute_own_sql

    # REQ-603: no panel shows a query with an error. Each query is run through the governed path
    # it would run on -- parse, translate, governance (V002 among it) and execution -- before it
    # is answered; a generator's loop is refined against that run, and its result is the panel's.
    checked: dict[tuple[str, str], Any] = {}
    # REQ-2427: how long each of those runs took, and the route it was answered by.
    runs: dict[tuple[str, str], tuple[int, str | None]] = {}
    # REQ-2427 (5): what each of them used, and what each language's generation sent the model.
    accounts: dict[tuple[str, str], Account | None] = {}
    sent: dict[NlTarget, ModelInput] = {}

    api_graphql: list[str] = []  # the one query the API choice's three languages are of
    outside: set[str] = set()  # the errors that refuse a join outside the relationships

    def _how(target: NlTarget, query: str) -> dict | None:
        """How ``target``'s answer was reached. The API choice's SQL and Cypher are compiled from
        its GraphQL, the one query the model wrote: that query's own run says what all three used."""
        source: NlTarget = "graphql" if of_api and target in ("sql", "cypher") else target
        if source not in sent:
            return None
        key = (source, query if source == target else api_graphql[0])
        account = accounts[key]
        return None if account is None else account.to_dict(sent[source], key[1], nl_query)

    async def _governed(
        target: NlTarget, query: str, own: Any = None, *, by_model: bool = False
    ) -> str | None:
        """``own``: the SQL tree Provisa wrote ``query`` from (the API choice's compiled GraphQL), run as
        Provisa's own statement (REQ-266) with the hints ``query`` carries; None: ``query`` is
        run as a client's text. ``by_model``: the model wrote ``query``, so the choice's own
        limit on its joins is checked; a metric's query is Provisa's."""
        from provisa.compiler.sql_validator import GovernanceRefused

        run = bind_run()
        started = time.perf_counter()
        try:
            if by_model and choice == SQL_CYPHER:
                refuse_unapproved_joins(target, query, role, app_state)
            checked[(target, query)] = (
                await _execute(query, target, role, app_state, deliver=deliver)
                if own is None
                else await execute_own_sql(own, role, app_state, shown=query, deliver=deliver)
            )
        except GovernanceRefused as refused:
            # Two tables joined outside a relationship: the retry is given the registered path
            # between them, and a "Not available" names it (REQ-603).
            error = "\n".join([str(refused), *_relationship_hints(refused, role, app_state, scope)])
            if any(v.code == "V002" for v in refused.violations):
                outside.add(error)
            return error
        # complexity-gate: allow-ble=3 reason="[file ceiling 3] Per-branch NL execution boundary: running a generated query against the pluggable engine has an unbounded failure surface; a failure is that query's error, which its generation loop refines against or its panel shows as the reason it has no query -- never an abort of the other branches."
        except Exception as exc:
            note_run_error()
            return str(exc)
        elapsed_ms = round((time.perf_counter() - started) * 1000)
        runs[(target, query)] = (elapsed_ms, run.route())
        accounts[(target, query)] = run.account
        return None

    def _run_checked(compiler: Any, target: NlTarget) -> Any:
        async def _check(query: str) -> CompileResult:
            compiled = compiler(query)
            if not compiled.valid:
                return compiled
            shown = opted_out_cypher(query) if any_join and target == "cypher" else query
            error = await _governed(target, shown, by_model=True)
            return CompileResult(valid=error is None, error=error)

        return _check

    api_chain_fut: "concurrent.futures.Future[tuple[str | None, str | None, str | None, str | None]] | None" = None
    if of_api and unconnected is None:
        # The question's own tables and those its path goes through (REQ-603). A selection naming no
        # table says nothing of which are needed: the generation reads every one.
        chain_tables = (
            frozenset(shared_selected_types | junction_ends).union(
                () if connecting is None else connecting.tables
            )
            if shared_selected_types
            else None
        )

        async def _run_api_chain() -> tuple[str | None, str | None, str | None, str | None]:
            sent["graphql"] = bind_model_input(len(shared_user_nodes))
            note_described(sdl_tables if chain_tables is None else len(chain_tables))
            try:
                chain = await _generate_graphql_sql_from_nl(
                    nl_query,
                    role,
                    app_state,
                    check=_governed,
                    scope=scope,
                    paths=_paths("graphql"),
                    context=question_context,
                    tables=chain_tables,
                )
                if chain[0] is not None:
                    api_graphql.append(chain[0])
                return chain
            except CannotAnswer as said:
                return None, None, None, _reason(said)
            # complexity-gate: allow-ble=3 reason="[file ceiling 3] The API chain runs an
            # LLM + compiler pipeline with an unbounded failure surface; a failure must become
            # the shared error surfaced to the graphql/sql/cypher branches, not crash the job."
            except Exception as exc:
                log.warning("NL API chain failed: %s", exc)
                return None, None, None, str(exc)

        api_chain_fut = run_on_own_thread(_run_api_chain, name="nl-api-chain")

    async def _generate_branch(target: NlTarget) -> tuple[NlTarget, str | None, str | None]:
        # Each branch is independent: a failure in one (e.g. SQL generation
        # raising) must not abort the asyncio.as_completed loop and discard the
        # other branches' results. Convert any exception into a branch error.
        try:
            if unconnected is not None:
                raise CannotAnswer("RELATIONSHIP", unconnected.reason)
            if target in ("graphql", "sql", "cypher") and api_chain_fut is not None:
                graphql_query, chain_sql, chain_cypher, chain_error = await asyncio.wrap_future(
                    api_chain_fut
                )
                if target == "graphql":
                    return target, graphql_query, chain_error if graphql_query is None else None
                if target == "sql":
                    return target, chain_sql, chain_error if chain_sql is None else None
                if chain_sql is None:
                    return target, None, chain_error
                if chain_cypher is None:
                    # Exact or refused: the query's IR has no Cypher form.
                    return target, None, "the question's query has no Cypher form"
                # REQ-2376: a generated query names every label and type; the SQL's Cypher form
                # with a wildcard (a join no relationship type resolves) is refused, by name.
                named, refused = named_or_refused(chain_cypher)
                return target, named, refused
            if target in ("sql", "graphql", "cypher"):
                sent[target] = bind_model_input(len(shared_user_nodes))
            if target == "sql":
                # REQ-1319: a metric-shaped question resolves to the governed semantic
                # form (metric + matched dimension columns) instead of asking the model
                # to invent a raw aggregation.
                metric_sql = matcher.resolve_metric(nl_query)
                if metric_sql is not None:
                    return target, metric_sql, None
                if table_selection_error is not None:
                    return target, None, table_selection_error
                valid_query, error = await _generate_sql_from_nl(
                    nl_query,
                    role,
                    app_state,
                    pre_selected_types=shared_selected_types,
                    check=lambda query: _governed("sql", query, by_model=True),
                    scope=scope,
                    paths=_paths("sql"),
                    context=question_context,
                    any_join=any_join,
                )
                if error in outside:
                    raise CannotAnswer("RELATIONSHIP", error)
                return target, valid_query, error
            if target in _DERIVED:
                # REQ-1359: wait for the SQL branch's compiled semantic SQL so these three
                # protocol surfaces target the identical table/GROUP BY it resolved to,
                # instead of independently guessing from the raw table-selection set.
                if table_selection_error is not None:
                    return target, None, table_selection_error
                plan = None
                # REQ-1408: these three surfaces expose variants of the GraphQL shape, so the plan
                # is a mechanical rewrite of the GraphQL branch's own query, in every choice. The
                # SQL-derived plan cannot express it: a query whose GraphQL carries a nodes
                # sub-selection compiles to SQL with a subquery in its outer FROM, so no table
                # resolves and every surface degrades to a plain row fetch of another table.
                # A question GraphQL has no query for has none in them (REQ-603), and the same reason.
                _, graphql_query, graphql_error = await asyncio.wrap_future(branch_futs["graphql"])
                if graphql_error is not None:
                    return target, None, graphql_error
                if graphql_query is not None and ctx is not None:
                    plan = _aggregation_plan_from_graphql(ctx, graphql_query)
                if plan is None:
                    _, sql_query, sql_error = await asyncio.wrap_future(branch_futs["sql"])
                    if sql_query is not None and sql_error is None and ctx is not None:
                        plan = _resolve_aggregation_plan(ctx, app_state, sql_query)
                if plan is None:
                    return target, None, "the query that answers the question has no form here"
                gen_fn = {
                    "grpc": _generate_grpc_query,
                    "jsonapi": _generate_jsonapi_query,
                    "openapi": _generate_openapi_query,
                }[target]
                q, e = gen_fn(plan, shared_selected_types, shared_user_nodes)
                return target, q, e
            compiler = compilers.get(target)  # type: ignore[arg-type]
            if compiler is None:
                return target, None, f"No GraphQL schema for role: {role}"
            note_described(sdl_tables)
            note_context(question_context)
            read_with = format_context(question_context, target)
            valid_query, error = await generation_loop(
                nl_query,
                target,
                schema_sdl,
                _run_checked(compiler, target),
                CountedLLM(llm),  # type: ignore[arg-type]
                relevant_entities="\n\n".join(p for p in (relevant_entities, read_with) if p),
                any_join=any_join and target == "cypher",
                paths=_paths(target),
            )
            if error in outside:
                raise CannotAnswer("RELATIONSHIP", error)
            if valid_query is not None and any_join and target == "cypher":
                valid_query = opted_out_cypher(valid_query)
            return target, valid_query, error
        except CannotAnswer as said:
            return target, None, _reason(said)
        # complexity-gate: allow-ble=3 reason="[file ceiling 3] Per-branch NL compilation boundary: each target (graphql/cypher/…) runs an LLM + compiler pipeline with an unbounded failure surface; a failing branch must be captured as that branch's error string and returned so sibling branches still complete — never abort the whole NL run."
        except Exception as exc:
            log.warning("NL branch %s failed: %s", target, exc)
            return target, None, str(exc)

    async def _run_branch(target: NlTarget) -> tuple[NlTarget, str | None, str | None]:
        # A query no loop ran (a metric's, the API choice's Cypher, a protocol plan's) is run here, once:
        # one that fails is not answered, its error is (REQ-603).
        target, query, error = await _generate_branch(target)
        if query is not None and error is None and (target, query) not in checked:
            error = await _governed(target, query)
        return target, (None if error else query), error

    # The sql and graphql branches must be scheduled before grpc/jsonapi/openapi so those can
    # await the compiled semantic SQL and the GraphQL query they rewrite (see _generate_branch)
    # without a forward reference.
    def _branch(
        target: NlTarget,
    ) -> "concurrent.futures.Future[tuple[NlTarget, str | None, str | None]]":
        return run_on_own_thread(lambda: _run_branch(target), name=f"nl-branch-{target}")

    # SQL and GraphQL first: the derived languages wait for them by name.
    branch_futs: dict[
        NlTarget, concurrent.futures.Future[tuple[NlTarget, str | None, str | None]]
    ] = {}
    for t in sorted(branches, key=lambda t: t not in ("sql", "graphql")):
        branch_futs[t] = _branch(t)
    branch_tasks = [asyncio.wrap_future(f) for f in branch_futs.values()]

    for coro in asyncio.as_completed(branch_tasks):
        target, valid_query, error = await coro
        if target not in answered:
            continue
        if valid_query is None:
            # A panel with no valid query shows none: only the reason, in the user's terms.
            branch = BranchResult(error=not_available(error or "no query was produced"))
        else:
            elapsed_ms, route = runs[(target, valid_query)]
            branch = BranchResult(
                query=valid_query,
                result=checked[(target, valid_query)],
                elapsed_ms=elapsed_ms,
                route=route,
                how=_how(target, valid_query),
            )
        await job_store.update_branch(job_id, target, branch)
        log.debug("Branch %s complete: valid=%s", target, valid_query is not None)

    await job_store.set_state(job_id, "complete")


def _get_schema_sdl(app_state: AppState, role: str) -> str:
    """Return role-scoped GraphQL SDL string, or empty string if unavailable."""
    schema = getattr(app_state, "schemas", {}).get(role)
    if schema is None:
        return ""
    from graphql import print_schema

    return print_schema(schema)
