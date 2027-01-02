# Copyright (c) 2026 Kenneth Stott
# Canary: 3f1a2b4c-5d6e-7f8a-9b0c-1d2e3f4a5b6c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Business logic for compile and submit developer operations (admin GQL mutations)."""

# Requirements: REQ-001, REQ-002, REQ-007, REQ-009, REQ-040, REQ-041, REQ-066, REQ-067, REQ-262, REQ-263, REQ-345, REQ-347, REQ-478, REQ-554

from __future__ import annotations

import sqlglot
from provisa.api.role_surface import role_surface

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from provisa.compiler.rls import rule_text
from provisa.core.domain_policy import without_key_marks

if TYPE_CHECKING:
    from provisa.transpiler.sqlite_direct import FileDeclared


log = logging.getLogger(__name__)


@dataclass
class EnforcementMetadata:
    rls_filters_applied: list[str]
    columns_excluded: list[str]
    schema_scope: str
    masking_applied: list[str]
    ceiling_applied: int | None
    route: str


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _build_enforcement_metadata(  # REQ-040, REQ-041, REQ-263
    compiled, ctx, rls, masking_rules: dict, role_id: str, route_value: str
) -> EnforcementMetadata:
    rls_filters: list[str] = []
    root_table = ctx.tables.get(compiled.root_field)
    if root_table and root_table.table_id in rls.rules:
        rls_filters.append(rule_text(rls.rules[root_table.table_id]))
    for (type_name, _), join_meta in ctx.joins.items():
        if root_table and type_name == root_table.type_name:
            if join_meta.target.table_id in rls.rules:
                rls_filters.append(rule_text(rls.rules[join_meta.target.table_id]))

    compiled_column_names = {c.column for c in compiled.columns}
    excluded: list[str] = []
    if root_table:
        for col_name in (c.column for c in getattr(root_table, "columns", [])):
            if col_name not in compiled_column_names:
                excluded.append(f"{root_table.table_name}.{col_name}")

    masking_applied: list[str] = []
    for (table_id, r_id), col_map in masking_rules.items():
        if r_id != role_id:
            continue
        table_name = ""
        for meta in ctx.tables.values():
            if meta.table_id == table_id:
                table_name = meta.table_name
                break
        for col_name, (rule, _) in col_map.items():
            label = f"{table_name}.{col_name} -> {rule.mask_type.value}" if table_name else col_name
            masking_applied.append(label)

    return EnforcementMetadata(
        rls_filters_applied=rls_filters,
        columns_excluded=excluded,
        schema_scope=f"role:{role_id}",
        masking_applied=masking_applied,
        ceiling_applied=None,
        route=route_value,
    )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def _parse_directives(query: str) -> tuple[Any, str]:
    """Return (directives, sql_comment_prefix) for a GraphQL query string."""
    from provisa.compiler.directives import (
        extract_directives,
        extract_directives_from_sql_comments,
        merge_directives,
    )
    from provisa.compiler.hints import graphql_comments_to_sql
    from graphql import parse as gql_parse_raw

    _comment_directives = extract_directives_from_sql_comments(query)
    try:
        _ast_directives = extract_directives(gql_parse_raw(query))
    except Exception:
        _ast_directives = _comment_directives.__class__()
    directives = merge_directives(_comment_directives, _ast_directives)
    sql_comment_prefix = graphql_comments_to_sql(query)
    return directives, sql_comment_prefix


async def _apply_pipeline_transforms(  # REQ-040, REQ-041, REQ-134, REQ-198, REQ-262, REQ-263
    compiled, surface, role_id: str, fresh_mvs, state
) -> tuple[Any, bool, tuple[int, ...]]:
    """Govern, then the MV rewrite and Kafka filters. Returns (compiled, mv_applied, routed): the
    registered tables the run routes by (``routed``) are those the governed statement reads, a row
    rule's included, and ``compiled.sources`` are their sources (REQ-1366, as
    ``stage2.extract_sources`` and ``_route_by_model`` count them for the run).

    Governed by the compiled pipeline's own stage (pgwire._pipeline ``_govern_compiled``), the one
    the statement runs through: its views expanded, its validation, then row filters, masks
    wherever a column is referenced (a join on a masked key included, REQ-740), hidden columns and
    the row cap -- so the SQL shown is the SQL that runs, refused where the run would be."""
    from provisa.compiler.sql_rewrite import lowered_to_catalog_physical
    from provisa.core.request_context import current_session_vars
    from provisa.core.session_terms import as_written, holds_reference
    from provisa.mv.exactness import held_on, holds_special
    from provisa.mv.view_reinject import reinject
    from provisa.pgwire._pipeline import _compiled_for_session, _govern_compiled
    from provisa.pgwire.governed_plan import ModelView

    # REQ-913: the compiler's own tree, never a parse of its text (sql_gen.compiled_statement).
    # Governed with no bound values: the SQL shown is the statement's, its values beside it.
    ctx = surface.context
    session_vars = current_session_vars.get()
    statement = compiled.entry_statement([])
    governed = await _compiled_for_session(
        await _govern_compiled(
            statement,
            ModelView(state, role_id, statement.text, surface),
            session_vars,
            sdl_joins=True,
        ),
        session_vars,
    )
    # REQ-913: the governed statement's tree beside its text, so what reads it next (the semantic
    # statement shown) starts from the tree, not a parse of the text. REQ-2086: shown, never run:
    # a role constant's reference is shown as the role holds it.
    shown_sql, shown_tree = governed.governed_sql, governed.governed_tree
    if holds_reference(shown_tree):
        shown_tree = as_written(shown_tree)
        shown_sql = shown_tree.sql(dialect="postgres")
    compiled.sql = shown_sql
    compiled.built = (shown_sql, shown_tree)
    # REQ-1366: routed as the run routes it -- by every table the governed statement reads, a
    # table only a row rule reads included, and that table's source.
    from provisa.compiler.stage2 import extract_sources, read_table_ids

    compiled.sources = extract_sources(governed.governed_tree, governed.gov_ctx, ctx)
    routed = tuple(
        dict.fromkeys(
            (*governed.table_ids, *read_table_ids(governed.governed_tree, governed.gov_ctx))
        )
    )

    # The view the pipeline's optimize stage would read in place of the governed statement
    # (pgwire._pipeline._view_answering): shown as the view's catalog among the sources.
    lowered = lowered_to_catalog_physical(governed.governed_tree.copy(), ctx)
    hit = reinject(lowered, fresh_mvs, ctx, held=held_on(state, ctx))
    if hit is not None and await holds_special(hit, state):
        hit = None
    mv_applied = hit is not None
    if hit is not None:
        compiled.sources = {hit.mv.target_catalog}

    if hasattr(state, "kafka_table_configs") and state.kafka_table_configs:
        from provisa.kafka.window import inject_kafka_filters

        compiled = inject_kafka_filters(
            compiled, ctx, state.source_types, state.kafka_table_configs
        )

    return compiled, mv_applied, routed


def _of_file(
    sources: Any, tree: sqlglot.Expr, ctx: Any, state: Any
) -> tuple[sqlglot.Expr, str | None, FileDeclared | None] | None:
    """A read of SQLite sources alone in its file's own names, why the engine keeps it, as the run
    decides it (REQ-1660), and what the file declared; None for any other statement."""
    from provisa.core import source_indexes
    from provisa.compiler.sql_rewrite import lowered_to_physical
    from provisa.pgwire._pipeline import answered_by_file, file_keeps

    if not answered_by_file(sources, state):
        return None
    physical = lowered_to_physical(tree.copy(), ctx)
    source_id = min(sources)
    declared = source_indexes.declared_of(state, source_id)
    return physical, file_keeps(physical, state, source_id, declared), declared


def _decide_transpile(  # REQ-066, REQ-067, REQ-068, REQ-152, REQ-229, REQ-030
    compiled, ctx, state, steward_hint: str | None, operator_floor: dict[str, str]
) -> tuple[Any, str | None, str | None, str]:
    """Return (decision, engine_sql, direct_sql, route_str)."""
    from provisa.fakes.read_sql import reads_fakes
    from provisa.transpiler.router import Route, decide_route
    from provisa.core import source_indexes
    from provisa.transpiler.nested_reads import mark_indexes, mark_values
    from provisa.pgwire._pipeline import mark_file_columns
    from provisa.transpiler.null_order import mark_required
    from provisa.transpiler.transpile import transpile
    from provisa.federation.typed_transpile import direct_engine_kind

    has_json_extract = "->>" in compiled.sql
    # REQ-913: client-statement -- the GraphQL compiler hands its statement as text
    # (CompiledQuery.sql), read once here for the route's gates and the source's form.
    tree = sqlglot.parse_one(compiled.sql, read="postgres")
    of_file = _of_file(compiled.sources, tree, ctx, state)
    decision = decide_route(
        sources=compiled.sources,
        source_types=state.source_types,
        source_dialects=state.source_dialects,
        steward_hint=steward_hint,
        statement=compiled.sql,
        tree=tree,
        has_json_extract=has_json_extract,
        source_dsns=getattr(state, "source_dsns", None),
        operator_floor=operator_floor,
        reads_fakes=reads_fakes(compiled.sql),  # REQ-1494
        forced=() if of_file is None or of_file[1] is None else (of_file[1],),
    )
    if of_file is not None and decision.route == Route.DIRECT:
        tree = of_file[0]
        mark_file_columns(tree, state, str(decision.source_id), of_file[2])

    engine_sql = (
        state.federation_engine.transpile_physical(compiled.sql, generated=True)
        if decision.route == Route.ENGINE
        else None
    )
    direct_sql = (
        transpile(
            # REQ-2404: each nested read is stated by the indexes its table has at the source, and
            # a key its source never holds a null in is ordered by alone.
            mark_required(
                mark_values(
                    mark_indexes(tree, source_indexes.of_source(state, decision.source_id)),
                    source_indexes.values_of(state, decision.source_id),
                ),
                source_indexes.required_of(state, decision.source_id),
            ),
            decision.dialect,
            generated=True,
            engine_kind=direct_engine_kind(  # REQ-2236
                decision.dialect, state.source_types.get(decision.source_id)
            ),
            # As the source is sent it (pgwire._pipeline).
            json_build_object=decision.dialect == "postgres",
        )
        if decision.route == Route.DIRECT and decision.dialect
        else None
    )

    route_str = decision.route.value
    if decision.route == Route.DIRECT and decision.dialect:
        route_str = f"direct:{decision.dialect}"

    return decision, engine_sql, direct_sql, route_str


def _build_optimizations_and_warnings(
    compiled,
    pre_mv_sources: set,
    mv_applied: bool,
    directives,
    decision,
    sampling: bool,
) -> tuple[list[str], list[str]]:
    """Return (optimizations, warnings) lists."""
    from provisa.transpiler.router import Route

    optimizations: list[str] = []
    warnings: list[str] = []
    if mv_applied:
        new_sources = compiled.sources - pre_mv_sources
        optimizations.append(
            f"Materialized view rewrite: sources → {', '.join(sorted(new_sources))}"
        )
    if directives.route == "DIRECT":
        if len(compiled.sources) > 1:
            warnings.append(
                "route=direct ignored: query spans multiple sources and requires federation"
            )
        elif decision.route != Route.DIRECT:
            warnings.append("route=direct ignored: source has no direct driver")
    for k, v in directives.to_session_props().items():
        optimizations.append(f"Federation hint: {k}={v} (via @provisa directive)")
    if sampling:
        optimizations.append("Sampling applied (role lacks FULL_RESULTS capability)")
    return optimizations, warnings


def _compile_cypher_for_result(  # REQ-345, REQ-347, REQ-349, REQ-350, REQ-351, REQ-2135
    ctx,
    state,
    role,
    document,
    effective_variables: dict | None,
    flat_cypher: bool,
    node_only_cypher: bool,
    root_index: int,
) -> tuple[str | None, str | None]:
    """Return (compiled_cypher, cypher_error) for the query's root field at ``root_index``: the
    read lowered to the graph IR and printed, each root field its own statement. The pane's
    options are what it projects: its nodes and relationships alone (node_only), its fields under
    the graph's names (flat), or its answer as GraphQL shapes it. A read the front end does not
    lower says what, by name."""
    from provisa.cypher.printer import CypherPrintRefused, print_cypher
    from provisa.gql.label_map import CypherLabelMap
    from provisa.graphql_front.lower import (
        FIELDS,
        GRAPHQL,
        NODES,
        GraphQLLoweringRefused,
        lower_root,
    )

    # A missing role would silently grant unrestricted domain_access — require it.
    if role is None:
        raise ValueError("role is required to compile Cypher (domain_access unknown)")

    _cache = getattr(state, "schema_build_cache", {})
    label_map = CypherLabelMap.from_schema(
        ctx,
        domain_access=role["domain_access"],
        all_tables=_cache.get("tables"),
    )
    projection = NODES if node_only_cypher else FIELDS if flat_cypher else GRAPHQL
    try:
        root = lower_root(document, root_index, ctx, label_map, effective_variables, projection)
        return print_cypher(root.statement), None
    except (GraphQLLoweringRefused, CypherPrintRefused) as e:
        return None, f"Not expressible as Cypher yet: {e}"


async def _compile_sparql_for_result(  # REQ-2136, REQ-2135
    compiled_cypher: str | None, cypher_error: str | None, ctx, state, role_id: str
) -> tuple[str | None, str | None]:
    """Return (compiled_sparql, sparql_error) for a root field: its Cypher export written as
    SPARQL over the role's vocabulary, exact or refused by name. A root with no Cypher form has
    no SPARQL one, for the same reason. The SPARQL is one more view of the compiled read: a reason
    it has none -- no public address for its IRIs, a construct with no SPARQL form, a vocabulary
    that cannot be read -- is its sparql_error, never the compile's failure (the SQL and Cypher
    are answered as before), as a Cypher export's is its cypher_error."""
    from provisa.api.rest.cypher_exec import _build_label_map
    from provisa.api.rest.sparql_router import vocabulary_for
    from provisa.cypher.parser import parse_cypher
    from provisa.sparql_query.export import SparqlExportRefused, ir_to_sparql

    if compiled_cypher is None:
        return None, cypher_error
    from provisa.gql.iri import IriBaseUnset

    try:
        label_map = _build_label_map(ctx, role_id, state)
        vocab = await vocabulary_for(state, role_id, ctx, label_map)
        return ir_to_sparql(parse_cypher(compiled_cypher), vocab, label_map), None
    except (SparqlExportRefused, IriBaseUnset) as exc:
        return None, str(exc)
    except Exception as exc:  # allow-ble: an export's failure is its sparql_error, as _compile_cypher_for_result's is its cypher_error; the compile still answers
        return None, f"{type(exc).__name__}: {exc}"


async def compile_query(  # REQ-001, REQ-002, REQ-007, REQ-009, REQ-038, REQ-039, REQ-262, REQ-263, REQ-266
    role_id: str,
    query: str,
    variables: dict | None,
    flat_sql: bool = False,
    flat_cypher: bool = False,
    node_only_cypher: bool = False,
) -> list[dict[str, Any]]:
    """Compile a GraphQL query → SQL. Returns list of compile result dicts."""
    from provisa.api.app import state
    from provisa.api.governed_model import governed_on

    surface = role_surface(state, role_id)  # one snapshot: the parts are of one build
    if surface is None:
        raise ValueError(f"No schema for role {role_id!r}")
    with governed_on(state, surface, role_id, query):
        return await _compile_on_surface(
            state,
            surface,
            role_id,
            query,
            variables,
            flat_sql=flat_sql,
            flat_cypher=flat_cypher,
            node_only_cypher=node_only_cypher,
        )


async def _compile_on_surface(
    state: Any,
    surface: Any,
    role_id: str,
    query: str,
    variables: dict | None,
    *,
    flat_sql: bool,
    flat_cypher: bool,
    node_only_cypher: bool,
) -> list[dict[str, Any]]:
    """:func:`compile_query` on ``surface``, the model it was built for being the one read."""
    from provisa.api.data.endpoint_convert import answer_of
    from provisa.api.odata.request import odata_writer
    from provisa.compiler.graphql_to_api import api_requests
    from provisa.compiler.conditional_selection import selected, selects_nothing
    from provisa.compiler.left_out import NotAvailable
    from provisa.compiler.params import render_with_params, with_params
    from provisa.compiler.parser import (
        GraphQLValidationError,
        coerce_variable_defaults,
        parse_query,
    )
    from provisa.compiler.sql_gen import compile_query as _compile_query
    from provisa.compiler.sql_rewrite import make_semantic_sql
    from provisa.security.rights import has_capability, Capability
    from graphql import GraphQLError, GraphQLSyntaxError

    schema = surface.schema
    ctx = surface.context
    rls = surface.rls
    role = state.roles.get(role_id)

    directives, sql_comment_prefix = _parse_directives(query)
    steward_hint = directives.steward_hint

    from provisa.audit.graphql import unoffered_writes_recorded

    try:
        with unoffered_writes_recorded(query, role_id, ctx, state):  # REQ-1386
            document = parse_query(schema, query, variables, ctx=ctx)
    except (GraphQLValidationError, GraphQLSyntaxError) as e:
        raise ValueError(str(e))

    effective_variables = coerce_variable_defaults(document, variables)
    try:
        document = selected(document, effective_variables)
    except GraphQLError as e:
        raise ValueError(e.message) from e
    if selects_nothing(document):
        return []  # every root field was left out: there is no statement to show
    # The statement is shown and run as SQL: its rows are the answer (REQ-2405).
    try:
        compiled_queries = _compile_query(
            document, ctx, effective_variables, flat=flat_sql, row_ids=False
        )
    except NotAvailable as e:
        # REQ-2426: what @skip left is a relationship left out for the reader alone.
        raise ValueError(e.message) from e
    if not compiled_queries:
        raise ValueError("No query fields found")

    # REQ-062: the same read on gRPC, JSON:API and OpenAPI, for the plan panel's links. REQ-2136: and
    # on OData, for a graph view's Open as query.
    requests = api_requests(
        document,
        effective_variables,
        schema,
        ctx,
        surface.table_path_map,
        {"odata": odata_writer(surface)},
    )

    fresh_mvs = state.mv_registry.get_fresh()
    results = []
    from provisa.federation.registry_view import operator_floor

    for root_index, _compiled_orig in enumerate(compiled_queries):
        pre_mv_sources = set(_compiled_orig.sources)
        # REQ-266, REQ-603: the statement shown and handed to SQL Explorer is the one the role can
        # send itself -- the compiled statement before governance, which its run applies again. The
        # governed one names governance's own relations (_provisa_source), refused V008 as a
        # role's text. Taken before governing, which replaces the compiled query's statement.
        sendable_tree = _compiled_orig.statement_copy()
        compiled, mv_applied, routed = await _apply_pipeline_transforms(
            _compiled_orig, surface, role_id, fresh_mvs, state
        )

        sampling = not has_capability(role, Capability.FULL_RESULTS) if role else True
        decision, engine_sql, direct_sql, route_str = _decide_transpile(
            compiled, ctx, state, steward_hint, operator_floor(state, routed)
        )

        enforcement = _build_enforcement_metadata(
            compiled=compiled,
            ctx=ctx,
            rls=rls,
            masking_rules=state.masking_rules,
            role_id=role_id,
            route_value=route_str,
        )

        optimizations, warnings = _build_optimizations_and_warnings(
            compiled, pre_mv_sources, mv_applied, directives, decision, sampling
        )

        # REQ-603: the statement shown carries its values as the provisa-params directive, written
        # from the tree's metadata where the statement leaves as text.
        semantic_tree = make_semantic_sql(with_params(sendable_tree, compiled.params), ctx)
        raw_semantic_sql = render_with_params(semantic_tree)
        semantic_sql_str = sql_comment_prefix + raw_semantic_sql

        compiled_cypher, cypher_error = _compile_cypher_for_result(
            ctx,
            state,
            role,
            document,
            effective_variables,
            flat_cypher,
            node_only_cypher,
            root_index,
        )
        compiled_sparql, sparql_error = await _compile_sparql_for_result(
            compiled_cypher, cypher_error, ctx, state, role_id
        )

        results.append(
            {
                # REQ-039: no internal name leaves in a statement shown.
                "sql": without_key_marks(compiled.sql),
                "semantic_sql": without_key_marks(semantic_sql_str),
                # REQ-913: the tree semantic_sql is written from, for in-process checks (the NL
                # loop's group-by check); never serialized, the client is given semantic_sql.
                "semantic_tree": semantic_tree,
                "engine_sql": None if engine_sql is None else without_key_marks(engine_sql),
                "direct_sql": None if direct_sql is None else without_key_marks(direct_sql),
                "route": decision.route.value,
                "route_reason": decision.reason,
                "sources": list(compiled.sources),
                "root_field": compiled.root_field,
                "canonical_field": compiled.canonical_field or compiled.root_field,
                "column_aliases": [
                    {"field_name": c.field_name, "column": c.column}
                    for c in compiled.columns
                    if c.field_name != c.column
                ],
                "enforcement": enforcement,
                "optimizations": optimizations,
                "warnings": warnings,
                # An aggregate or group-by's nodes are a column of its one statement.
                "has_nodes": compiled.has_nodes,
                "compiled_cypher": compiled_cypher,
                "cypher_error": cypher_error,
                "compiled_sparql": compiled_sparql,
                "sparql_error": sparql_error,
                "apis": answer_of(requests[root_index]),
            }
        )

    # One result per root field, in the query's order, each with its own Cypher statement or the
    # reason it has none: a root that can't be Cypher leaves the others theirs.
    return results
