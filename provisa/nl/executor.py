# Copyright (c) 2026 Kenneth Stott
# Canary: 6eefbd91-a0db-4ac0-80da-896de4017488
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Execute a validated NL-generated query through the appropriate pipeline (Phase AV, REQ-357).

Cypher  → Phase AU pipeline (cypher_router._execute)
GraphQL → existing compiler pipeline
SQL     → Stage 2 governance + the engine
"""

# Requirements: REQ-357, REQ-359, REQ-2427

from __future__ import annotations

import json
import logging
import re
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from provisa.compiler.sql_types import CompiledQuery
    from provisa.executor.redirect import Delivery
    from provisa.executor.result import QueryResult
    from provisa.nl.answered import Account

log = logging.getLogger(__name__)

NlTarget = Literal["cypher", "graphql", "sql", "grpc", "jsonapi", "openapi"]


@dataclass
class BranchRun:  # REQ-2427
    """What the run of one branch's query took: the routes its statements were answered by, and
    what they used and had enforced (``account``; None where no plan of this module ran)."""

    routes: list[str] = field(default_factory=list)
    account: "Account | None" = None

    def route(self) -> str | None:
        """``direct``, ``engine`` or ``cache``; several, comma-separated, when its statements took
        different ones. None: no governed plan of this module answered it (a JSON:API or OpenAPI
        row read runs through its own endpoint)."""
        return ",".join(dict.fromkeys(self.routes)) or None


_current_run: ContextVar[BranchRun | None] = ContextVar("provisa_nl_branch_run", default=None)


def bind_run() -> BranchRun:
    """Bind a fresh :class:`BranchRun` for the query about to run, and return it."""
    run = BranchRun()
    _current_run.set(run)
    return run


def _note_run(plan: Any, result: "QueryResult", statement: Any, role: str, app_state: Any) -> None:
    """Note the route ``plan``'s ``result`` was answered by, as its audit row names it, and what
    ``statement``, the tree it governed, used. ``statement`` None: Provisa
    compiled it from another query of the job, whose own run says what it used."""
    run = _current_run.get()
    if run is None:
        return
    hit = result.cache_entry is not None
    run.routes.append("cache" if hit else plan.route.name.lower())
    if statement is not None:
        from provisa.nl.answered import Account

        if run.account is None:
            run.account = Account(role)
        run.account.add(plan, statement, app_state)


class _Delivered(Exception):
    """A branch's statement was delivered to the results store (REQ-1194, REQ-1224): there are no
    rows to shape, and the handle is the branch's answer. Raised by the statement's runner and
    answered by :func:`execute`."""

    def __init__(self, handle: dict) -> None:
        super().__init__("delivered to the results store")
        self.handle = handle


async def execute(
    query: str, target: NlTarget, role: str, app_state: Any, *, deliver: "Delivery | None"
) -> Any:  # REQ-357, REQ-359
    """Execute a validated query and return raw result.

    Args:
        query: Validated query string (Cypher, GraphQL, or SQL).
        target: Query language.
        role: Role string for authorization/compilation context.
        app_state: AppState instance.
        deliver: the delivery the NL request forced (REQ-1194), or None. An NL result is buffered,
            so the operator's threshold also delivers one over it (REQ-1224).

    Returns:
        Result dict with {"columns", "rows"} for Cypher/SQL or
        {"data"} for GraphQL; ``{"redirect": handle}`` for a result delivered to the results
        store.

    Raises:
        RuntimeError on execution failure.
    """
    dispatch = {
        "cypher": _execute_cypher,
        "graphql": _execute_graphql,
        "sql": _execute_sql,
        "grpc": _execute_grpc,
        "jsonapi": _execute_jsonapi,
        "openapi": _execute_openapi,
    }
    fn = dispatch.get(target)
    if fn is None:
        raise ValueError(f"Unknown target: {target}")
    try:
        return await fn(query, role, app_state, deliver)
    except _Delivered as delivered:
        # REQ-1194/REQ-1224: the branch's result went to the results store; its handle is the
        # branch's answer (there are no rows to shape).
        return {"redirect": delivered.handle}


async def _execute_cypher(
    query: str, role: str, app_state: Any, deliver: "Delivery | None"
) -> dict:
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.label_map import CypherLabelMap
    from provisa.gql.translator import cypher_to_sql
    from provisa.api.rest.cypher_plan import record_unserved_hop
    from provisa.gql.graph_rewriter import apply_graph_rewrites
    from provisa.gql.mistakes import UnservedHopRefused
    from provisa.cypher.params import collect_param_names, bind_params
    from provisa.gql.assembler import assemble_rows, take_overrun, to_serializable
    from provisa.compiler.sql_rewrite import make_semantic_sql
    from provisa.compiler.directives import NO_CACHE_HINT
    from provisa.pgwire._pipeline import _govern_and_route_compiled, _execute_plan

    ctx = _get_ctx(app_state, role)
    from provisa.api.rest.cypher_plan import GraphModel

    model = GraphModel(app_state, role, ctx, query)
    label_map = CypherLabelMap.from_schema(
        ctx, domain_access=model.role["domain_access"], masked=model.masked()
    )
    # The role's label map: an unbound name that is a bound variable's property is offered as it
    # in the refusal the NL retry gives back to the model (REQ-778).
    ast = parse_cypher(query, label_map)
    param_names = collect_param_names(query)
    bind_params(param_names, {})
    try:
        sql_ast, _, graph_vars = cypher_to_sql(ast, label_map, {})
    except UnservedHopRefused as refused:
        await record_unserved_hop(refused, query, role, app_state)
        raise
    sql_ast = apply_graph_rewrites(sql_ast, graph_vars, label_map)
    # Semantic refs on the tree (make_semantic_sql handles catalog-qualified refs); REQ-913: the
    # pipeline takes that tree as it is.
    # REQ-394: id(n), the number every graph client knows the node by; a file's is the engine's own.
    from provisa.graph_analytics import node_numbers

    landed = deliver is not None and not deliver.over_threshold
    put = await node_numbers.put(
        make_semantic_sql(sql_ast, ctx), app_state, role, label_map, [], {}, landed=landed
    )

    # Route through the ONE compiled pipeline (_govern_and_route_compiled → _execute_plan) —
    # same entrypoint the real Bolt/Cypher session uses (provisa/bolt/session.py) — so governance,
    # API-table hydration/materialization, and cache rewrites all apply exactly as they do there.
    from provisa.compiler.params import entry_statement

    plan = await _govern_and_route_compiled(
        entry_statement(put.tree, [], cypher=True),
        role,
        state=app_state,
        # A read whose node ids are numbered as it is answered is answered inline.
        deliver=deliver if landed or not put.columns else None,
        buffered=not put.columns,
        cache_hint=NO_CACHE_HINT,
        sdl_joins=False,
    )
    result = await _execute_plan(plan, app_state)
    _note_run(plan, result, put.tree, role, app_state)
    if result.redirect is not None:
        raise _Delivered(result.redirect)
    # REQ-2171: money is a number, typed by the compiled statement's result shape (or the engine's
    # own column type), never by the value.
    from provisa.executor.money_typing import (
        money_rows,
        number_attributes,
        number_graph_values,
        number_properties,
    )

    rows = take_overrun(await money_rows(result, plan.result_shape))
    assembled = assemble_rows(rows, graph_vars)
    # REQ-2171: a number-declared property (money) of a returned node or relationship is its
    # number too, typed by the label's registered column (the model the node was built from).
    numbered = number_properties(label_map, ctx.number_columns)
    numbered_edges = number_attributes(label_map)
    assembled = [number_graph_values(r, numbered, numbered_edges) for r in assembled]
    columns = list(rows[0].keys()) if rows else []
    answered = [to_serializable(r) for r in assembled]
    return {
        "columns": columns,
        "rows": await node_numbers.numbered(answered, put.columns, app_state),
    }


async def _compile_and_execute_graphql(
    query: str, role: str, app_state: Any, deliver: "Delivery | None"
) -> "list[tuple[CompiledQuery, QueryResult]]":
    """Compile ``query`` and run each root field through the ONE compiled pipeline
    (``_govern_and_route_compiled`` → ``_execute_plan``), returning the raw (compiled_query, result)
    pairs — the step both ``_execute_graphql`` (GraphQL-shaped merge) and the
    gRPC/JSON:API/OpenAPI aggregate branches (protocol-shaped envelopes, REQ-1359) build on.
    Governance, API-table hydration, the response cache and the terminal are the pipeline's, exactly
    as for REST and JSON:API reading the same compiled SQL."""
    from graphql import GraphQLSchema

    from provisa.audit.graphql import unoffered_writes_recorded
    from provisa.compiler.directives import NO_CACHE_HINT
    from provisa.compiler.conditional_selection import selected
    from provisa.compiler.parser import coerce_variable_defaults, parse_query
    from provisa.compiler.sql_gen import compile_query
    from provisa.pgwire._pipeline import _execute_plan, _govern_and_route_compiled

    schema = app_state.schemas.get(role)
    if not isinstance(schema, GraphQLSchema):
        raise RuntimeError(f"No GraphQL schema for role: {role}")
    ctx = _get_ctx(app_state, role)
    with unoffered_writes_recorded(query, role, ctx, app_state):  # REQ-1386
        document = parse_query(schema, query, {}, ctx=ctx)
        document = selected(document, coerce_variable_defaults(document, {}))
    compiled_queries = compile_query(document, ctx, {})
    if not compiled_queries:
        raise RuntimeError("No query fields found")

    out: list[tuple[CompiledQuery, QueryResult]] = []
    for cq in compiled_queries:
        statement = cq.pipeline_statement()
        plan = await _govern_and_route_compiled(
            statement,
            role,
            state=app_state,
            deliver=deliver,
            # An aggregate's answer is always small (its nodes aside): only a row read, or one
            # carrying the rows it aggregates, is landed on the threshold.
            buffered=not cq.has_nodes,
            cache_hint=NO_CACHE_HINT,
            sdl_joins=True,
        )
        result = await _execute_plan(plan, app_state)
        _note_run(plan, result, statement.tree, role, app_state)
        if result.redirect is not None:
            raise _Delivered(result.redirect)
        out.append((cq, result))
    return out


async def _run_single_compiled_graphql(
    query: str, role: str, app_state: Any, deliver: "Delivery | None"
) -> "tuple[CompiledQuery, QueryResult]":
    """The single-root-field case (gRPC/JSON:API/OpenAPI aggregate/group-by NL query text always
    targets exactly one root field) — returns (compiled_query, result)."""
    return (await _compile_and_execute_graphql(query, role, app_state, deliver))[0]


async def _execute_graphql(
    query: str, role: str, app_state: Any, deliver: "Delivery | None"
) -> dict:
    compiled_results = await _compile_and_execute_graphql(query, role, app_state, deliver)

    merged: dict = {}
    for cq, result in compiled_results:
        merged[cq.root_field] = _graphql_value(cq, result, aggregate=cq.is_aggregate)

    return {"data": merged}


def _graphql_value(cq: Any, result: Any, *, aggregate: bool) -> Any:  # noqa: ANN401
    """A root field's value as GraphQL answers it (the Rust encoder's JSON, REQ-2194): its rows,
    or an aggregate's map; read back as the Python value this executor hands its caller."""
    from provisa.api.json_response import loads
    from provisa.executor.json_encoders import graphql_aggregate, graphql_field, result_batches

    batches = result_batches(result)
    if aggregate:
        return loads(graphql_aggregate(batches, cq.columns, cq.agg_alias))
    return loads(graphql_field(batches, cq.columns, cq.result_limit).body)


async def _execute_sql(query: str, role: str, app_state: Any, deliver: "Delivery | None") -> dict:
    # Route through the ONE raw-SQL pipeline (execute_sql_batch → _govern_and_route → _execute_plan)
    # — the exact entrypoint /data/sql uses — so governance, API-table hydration/materialization,
    # and cache rewrites all apply exactly as they do for Explore/SQL running the same query text.
    import sqlglot

    from provisa.pgwire._pipeline import execute_sql_batch

    def _answered(plan: Any, result: "QueryResult") -> None:
        # A metric's statement names no table: its expansion, in the model's names, does.
        # REQ-913: client-statement -- the statement run, read once more to say what it used.
        used = sqlglot.parse_one(plan.semantic_sql or query, read="postgres")
        _note_run(plan, result, used, role, app_state)

    result = await execute_sql_batch(
        query, role, app_state, deliver=deliver, buffered=True, answered=_answered
    )
    return await _sql_answer(result)


async def execute_own_sql(
    tree: Any, role: str, app_state: Any, *, shown: str, deliver: "Delivery | None"
) -> dict:  # REQ-266, REQ-357
    """Run ``tree``, a SQL statement Provisa wrote from a request it judged (the API choice's compiled
    GraphQL, REQ-603), as :func:`execute` runs the SQL branch's text: governed as ``role`` in the
    one pipeline, its rows the answer. It is governed as Provisa's own statement, so the names
    governance wrote into it (its governed relations' ``_provisa_source``) are not refused as a
    client's (REQ-266); its provisa-params values are bound, never written into it. ``shown``:
    its text as the panel shows it; the hints written ahead of it there are its hints, read as
    the SQL branch reads them from that text (``own_statement.hint_lines``)."""
    from provisa.compiler.params import params_of
    from provisa.pgwire._pipeline import _execute_plan
    from provisa.pgwire.own_statement import govern_own_statement, hint_lines

    plan = await govern_own_statement(
        tree,
        role,
        params=params_of(tree) or None,
        answer=True,
        deliver=deliver,
        hints=hint_lines(shown),
    )
    result = await _execute_plan(plan, app_state)
    _note_run(plan, result, None, role, app_state)
    result.result_shape = plan.result_shape
    return await _sql_answer(result)


async def _sql_answer(result: "QueryResult") -> dict:
    """The SQL branch's answer from its statement's ``result``: its rows, or the handle of the
    delivery that sent them to the results store (REQ-1194)."""
    from provisa.executor.money_typing import money_rows

    if result.redirect is not None:
        return {"redirect": result.redirect}
    columns = list(result.column_names)
    rows = await money_rows(result, result.result_shape)
    return {"columns": columns, "rows": rows}


async def _execute_grpc(query: str, role: str, app_state: Any, deliver: "Delivery | None") -> dict:
    import json

    from provisa.grpc.query_ir import (
        grpc_table_to_graphql,
        nodes_index,
        split_agg_columns,
        split_group_by_columns,
    )
    from provisa.executor.serialize import column_value

    ctx = _get_ctx(app_state, role)

    # REQ-1359: Query{Type}Aggregate / Query{Type}GroupBy(by=[...]) — synthesized by
    # runner.py's _generate_grpc_query when the SQL branch resolved a GROUP BY/aggregate
    # question — are run through the same compile_query pipeline GraphQL uses, not a
    # second aggregation implementation. The result is then shaped into the same
    # (group_key, aggregate) / flat-aggregate-fields structure the real gRPC servicer's
    # {Type}AggregateResult/{Type}GroupByRow messages carry (provisa/grpc/server.py), not
    # GraphQL's raw {"data": ...} envelope — the NL preview must look like what the gRPC
    # client actually receives, same as the JSON:API/OpenAPI previews below.
    m = re.match(
        r"^Query(.+)GroupBy\(by=\[(.*?)\](?:, funcs=\[(.*?)\])?"
        r"(?:, include_nodes=true, include=\[(.*?)\])?\)$",
        query,
    )
    if m is not None:
        type_name = m.group(1)
        by_columns = [c.strip() for c in m.group(2).split(",") if c.strip()]
        funcs = [c.strip() for c in m.group(3).split(",") if c.strip()] if m.group(3) else None
        include_nodes = m.group(4) is not None
        include = [c.strip() for c in m.group(4).split(",") if c.strip()] if m.group(4) else None
        graphql_text = _grpc_group_by_graphql_text(
            ctx, app_state.schemas.get(role), type_name, by_columns, funcs, include_nodes, include
        )
        if graphql_text is None:
            raise RuntimeError(f"No table matches gRPC type: {type_name}")
        cq, result = await _run_single_compiled_graphql(graphql_text, role, app_state, deliver)
        group_key_cols, group_key_idx, agg_cols, agg_idx = split_group_by_columns(cq.columns)
        # Each group's nodes are a column of its own row (aggregates._nodes_column).
        at = nodes_index(cq.columns) if include_nodes else None
        rows = []
        for row in result.rows:
            group_key = {c.column: row[i] for c, i in zip(group_key_cols, group_key_idx)}
            agg_row = tuple(row[i] for i in agg_idx)
            top, nested = split_agg_columns(agg_cols, agg_row)
            out_row = {
                "group_key": json.dumps(group_key, default=str),
                "aggregate": {**top, **nested},
            }
            if at is not None:
                out_row["nodes"] = column_value(row[at], cq.columns[at])
            rows.append(out_row)
        return {"group_by": rows}

    m = re.match(r"^Query(.+)Aggregate(?:\(funcs=\[(.*)\]\))?$", query)
    if m is not None:
        type_name = m.group(1)
        funcs = [c.strip() for c in m.group(2).split(",") if c.strip()] if m.group(2) else None
        graphql_text = _grpc_aggregate_graphql_text(ctx, type_name, funcs)
        if graphql_text is None:
            raise RuntimeError(f"No table matches gRPC type: {type_name}")
        cq, result = await _run_single_compiled_graphql(graphql_text, role, app_state, deliver)
        row = result.rows[0] if result.rows else ()
        top, nested = split_agg_columns(cq.columns, row)
        return {**top, **nested}

    m = re.match(r"^Query(\w+)\(read_mask=\[(.*)\]\)$", query)
    if m is not None:
        return await _execute_grpc_masked_read(
            m.group(1),
            [p.strip() for p in m.group(2).split(",") if p.strip()],
            role,
            app_state,
            deliver,
        )

    # Query{Type}: the row read the servicer runs, lowered to GraphQL and compiled as it is.
    type_name = query[len("Query") :] if query.startswith("Query") else query
    lowered = grpc_table_to_graphql(ctx, app_state.schemas.get(role), type_name, limit=20)
    if lowered is None:
        raise RuntimeError(f"No table matches gRPC type: {type_name}")
    graphql_text, _no_variables = lowered  # no filter or parameter is passed
    cq, result = await _run_single_compiled_graphql(graphql_text, role, app_state, deliver)
    if any(c.nested_in is not None for c in cq.columns):
        # An object column's fields are columns of their own in the statement: put together again.
        return {
            "columns": list(dict.fromkeys(c.nested_in or c.field_name for c in cq.columns)),
            "rows": _graphql_value(cq, result, aggregate=False),
        }
    columns = list(result.column_names)
    return {"columns": columns, "rows": [dict(zip(columns, row)) for row in result.rows]}


async def _execute_grpc_masked_read(
    type_name: str, paths: list[str], role: str, app_state: Any, deliver: "Delivery | None"
) -> dict:
    """``Query{Type}`` with a ``read_mask`` (REQ-803, REQ-1929): the servicer's own lowering
    (``resolve_read_mask`` → ``grpc_table_to_graphql``), compiled and run as every row read is,
    and each row keyed by proto field with its relations nested, as the servicer and the HTTP
    proxy answer it (a to-one an object, a to-many a list)."""
    from provisa.api.json_response import loads
    from provisa.executor.json_encoders import graphql_field, result_batches
    from provisa.grpc.query_ir import grpc_table_to_graphql, resolve_read_mask

    ctx = _get_ctx(app_state, role)
    read_mask = resolve_read_mask(ctx, type_name, paths)
    lowered = grpc_table_to_graphql(
        ctx, app_state.schemas.get(role), type_name, limit=20, read_mask=read_mask
    )
    if read_mask is None or lowered is None:
        raise RuntimeError(f"No table matches gRPC type: {type_name}")
    graphql_text, _no_variables = lowered  # no filter or parameter is passed
    cq, result = await _run_single_compiled_graphql(graphql_text, role, app_state, deliver)
    answer = graphql_field(result_batches(result), cq.columns)
    rows = [read_mask.restrict_row(row) for row in loads(answer.body)]
    columns = [*read_mask.columns, *(relation.field for relation in read_mask.relations)]
    return {"columns": columns, "rows": rows}


def _grpc_aggregate_graphql_text(
    ctx: Any, type_name: str, funcs: list[str] | None = None
) -> str | None:
    from provisa.grpc.query_ir import grpc_table_to_aggregate_graphql_text

    return grpc_table_to_aggregate_graphql_text(ctx, type_name, funcs)


def _grpc_group_by_graphql_text(
    ctx: Any,
    schema: Any,
    type_name: str,
    by_columns: list[str],
    funcs: list[str] | None = None,
    include_nodes: bool = False,
    include: list[str] | None = None,
) -> str | None:
    from provisa.grpc.query_ir import grpc_table_to_group_by_graphql_text

    return grpc_table_to_group_by_graphql_text(
        ctx, type_name, by_columns, funcs, include_nodes, include, schema=schema
    )


def _parse_aggregate_funcs(raw: str) -> list[str] | None:
    """``aggregate=true`` means every function; ``aggregate=count,sum`` (REQ-1361) restricts to
    that subset — mirrors JSON:API/REST's own ``_parse_aggregate_param`` convention."""
    return None if raw == "true" else [f.strip() for f in raw.split(",") if f.strip()]


def _has_include_nodes(query: str) -> bool:
    return re.search(r"[?&]includeNodes=[^&]+(&|$)", query) is not None


def _include_relations(query: str) -> list[str]:
    """What the URL's ``nodes`` projection selects (REQ-1408).

    The two surfaces express it differently: JSON:API carries relationships in its own
    ``?include=rel1,rel2`` (its ``includeNodes`` is a true/1 flag), while REST has no ``include``
    and puts the whole projection into ``?includeNodes=`` as dot-paths (``id,user.email``). Both
    forms are what ``grpc_table_to_group_by_graphql_text``'s ``include`` already accepts
    (query_ir._include_node_fields), so the list passes through unchanged.
    """
    m = re.search(r"[?&]include=([^&]+)(&|$)", query)
    if m is None:
        m = re.search(r"[?&]includeNodes=([^&]+)(&|$)", query)
    if m is None or m.group(1) in ("true", "1"):
        return []
    return [p.strip() for p in m.group(1).split(",") if p.strip()]


async def _execute_jsonapi(
    query: str, role: str, app_state: Any, deliver: "Delivery | None"
) -> dict:
    # REQ-1361: _generate_jsonapi_query appends `&includeNodes=true` to every group-by URL, so
    # the groupBy+aggregate match must tolerate (and act on) that trailing param instead of
    # anchoring `$` right after `aggregate=...` — an anchored match falls through to the plain
    # `/data/jsonapi/{domain}/{table}` case below and silently drops the aggregation.
    m = re.match(r"^/data/jsonapi/([^/]+)/([^/?]+)\?groupBy=([^&]+)&aggregate=([^&]+)", query)
    if m is not None:
        return await _execute_domain_table_aggregate(
            m.group(1),
            m.group(2),
            m.group(3).split(","),
            role,
            app_state,
            "jsonapi",
            _parse_aggregate_funcs(m.group(4)),
            _has_include_nodes(query),
            _include_relations(query),
            deliver=deliver,
        )
    m = re.match(r"^/data/jsonapi/([^/]+)/([^/?]+)\?aggregate=([^&]+)$", query)
    if m is not None:
        return await _execute_domain_table_aggregate(
            m.group(1),
            m.group(2),
            [],
            role,
            app_state,
            "jsonapi",
            _parse_aggregate_funcs(m.group(3)),
            deliver=deliver,
        )
    if re.match(r"^/data/jsonapi/[^/]+/[^/?]+(\?.*)?$", query) is None:
        raise RuntimeError(f"Malformed jsonapi query: {query}")
    return await _endpoint_read(query, _JSONAPI_MEDIA_TYPE, role, app_state, deliver)


async def _execute_openapi(
    query: str, role: str, app_state: Any, deliver: "Delivery | None"
) -> dict:
    m = re.match(r"^GET /data/rest/([^/]+)/([^/?]+)\?groupBy=([^&]+)&aggregate=([^&]+)", query)
    if m is not None:
        return await _execute_domain_table_aggregate(
            m.group(1),
            m.group(2),
            m.group(3).split(","),
            role,
            app_state,
            "openapi",
            _parse_aggregate_funcs(m.group(4)),
            _has_include_nodes(query),
            _include_relations(query),
            deliver=deliver,
        )
    m = re.match(r"^GET /data/rest/([^/]+)/([^/?]+)\?aggregate=([^&]+)$", query)
    if m is not None:
        return await _execute_domain_table_aggregate(
            m.group(1),
            m.group(2),
            [],
            role,
            app_state,
            "openapi",
            _parse_aggregate_funcs(m.group(3)),
            deliver=deliver,
        )
    m = re.match(r"^GET (/data/rest/[^/]+/[^/?]+(\?.*)?)$", query)
    if m is None:
        raise RuntimeError(f"Malformed openapi query: {query}")
    return await _endpoint_read(m.group(1), "application/json", role, app_state, deliver)


_JSONAPI_MEDIA_TYPE = "application/vnd.api+json"


async def _endpoint_read(
    path: str, accept: str, role: str, app_state: Any, deliver: "Delivery | None"
) -> Any:
    """A REST or JSON:API row read run through its real route (REQ-1929): the request the panel
    shows is the one the endpoint accepts, and the panel's answer is the endpoint's body, its
    relationships nested (REST ``?fields=`` dot-paths) or included (JSON:API ``?include=``).

    The routes are the app's own (``create_rest_router`` / ``create_jsonapi_router``), served
    in-process as ``role``, the role the auth layer establishes for a request. The NL request's
    forced delivery (REQ-1194) rides the ``X-Provisa-Redirect*`` headers the routes read it
    from. A refusal the route answers (4xx/5xx) is this read's error, in the route's words."""
    from collections.abc import MutableMapping

    import httpx
    from fastapi import FastAPI

    from provisa.api.jsonapi.generator import create_jsonapi_router
    from provisa.api.rest.generator import create_rest_router

    app = FastAPI()
    app.include_router(create_rest_router(app_state))
    app.include_router(create_jsonapi_router(app_state))

    async def _as_role(scope: MutableMapping[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            scope = {**scope, "state": {**scope.get("state", {}), "role": role}}
        await app(scope, receive, send)

    headers = {"accept": accept}
    if deliver is not None:
        headers["x-provisa-redirect"] = "true"
        headers["x-provisa-redirect-format"] = deliver.output_format
    transport = httpx.ASGITransport(app=_as_role)
    async with httpx.AsyncClient(transport=transport, base_url="http://nl") as client:
        response = await client.get(path, headers=headers)
    body = response.json()
    if response.status_code >= 400:
        raise RuntimeError(_endpoint_refusal(body))
    meta = body.get("meta") if isinstance(body, dict) else None
    if isinstance(meta, dict) and meta.get("redirect") is not None:
        raise _Delivered(meta["redirect"])
    return body


def _endpoint_refusal(body: Any) -> str:
    """The reason a route's error body gives: JSON:API's first error's detail (or title), or the
    ``detail`` of FastAPI's HTTP error body."""
    if isinstance(body, dict) and body.get("errors"):
        error = body["errors"][0]
        return str(error.get("detail") or error["title"])
    if isinstance(body, dict) and "detail" in body:
        return str(body["detail"])
    return json.dumps(body, default=str)


def _physical_include_path(ctx: Any, meta: Any, entry: str) -> str:
    """One ``?include=`` entry translated from the schema's naming to the physical one.

    ``exposed_to_physical`` carries an entry only where the two names differ, so an unrenamed
    column maps to itself. A bare relationship name (no dot) and a base-table scalar both pass
    through — neither addresses a related column.
    """
    rel, _, column = entry.partition(".")
    if not column:
        return entry
    join_meta = ctx.joins.get((meta.type_name, rel))
    if join_meta is None:
        return entry
    return f"{rel}.{ctx.exposed_to_physical.get((join_meta.target.table_id, column), column)}"


async def _execute_domain_table_aggregate(
    domain_id: str,
    table_name: str,
    by_columns: list[str],
    role: str,
    app_state: Any,
    protocol: Literal["jsonapi", "openapi"],
    funcs: list[str] | None = None,
    include_nodes: bool = False,
    include: list[str] | None = None,
    *,
    deliver: "Delivery | None",
) -> dict:
    """REQ-1359: JSON:API/REST aggregate|groupBy params, routed through the same compile_query
    pipeline GraphQL/gRPC aggregate queries use (grpc_table_to_*_graphql_text), then shaped into
    each protocol's actual response envelope — JSON:API's ``{"data": null, "meta": {"aggregate":
    ...}}``/typed-resourceless-row shape (provisa/api/jsonapi/generator.py:588-615) or REST's flat
    ``{"data": ...}`` shape (provisa/api/rest/generator.py:479-497) — instead of returning
    GraphQL's raw ``{"data": {root_field: ...}}`` body unmodified.

    ``include_nodes`` (REQ-1361/REQ-1401) mirrors ``?includeNodes=true`` — the per-group
    row-level detail JSON:API/REST's real group-by endpoints attach via a ``nodes { ... }``
    sub-selection."""
    ctx = _get_ctx(app_state, role)
    meta = next(
        (m for m in ctx.tables.values() if m.domain_id == domain_id and m.table_name == table_name),
        None,
    )
    if meta is None:
        raise RuntimeError(f"No table matches {domain_id}/{table_name}")
    if by_columns:
        if protocol == "jsonapi" and include:
            # JSON:API's ?include= names related columns as the schema exposes them
            # (jsonapi/generator.py::_build_group_by_node_selection validates against the
            # relationship's GraphQL fields), while the group-by GraphQL synthesis takes the
            # physical names gRPC and REST use. Translate, or every renamed column silently
            # drops out of the nodes selection here.
            include = [_physical_include_path(ctx, meta, entry) for entry in include]
        graphql_text = _grpc_group_by_graphql_text(
            ctx,
            app_state.schemas.get(role),
            meta.type_name,
            by_columns,
            funcs,
            include_nodes,
            include,
        )
    else:
        graphql_text = _grpc_aggregate_graphql_text(ctx, meta.type_name, funcs)
    if graphql_text is None:
        raise RuntimeError(f"No aggregate/group-by fields for {domain_id}/{table_name}")

    cq, result = (await _compile_and_execute_graphql(graphql_text, role, app_state, deliver))[0]

    if by_columns:
        # A group's nodes, when selected, are a column of its own row.
        group_rows = _graphql_value(cq, result, aggregate=False)
        if protocol == "jsonapi":
            return {
                "data": [
                    {"type": f"{table_name}GroupBy", "id": str(idx), "attributes": row}
                    for idx, row in enumerate(group_rows)
                ]
            }
        return {"data": group_rows}

    agg_payload = _graphql_value(cq, result, aggregate=True).get(cq.agg_alias, {})
    if protocol == "jsonapi":
        return {"data": None, "meta": {"aggregate": agg_payload}}
    return {"data": agg_payload}


def _get_ctx(app_state: Any, role: str) -> Any:
    ctx = app_state.contexts.get(role)
    if ctx is None:
        raise RuntimeError(f"Schema not loaded for role: {role}")
    return ctx
