# Copyright (c) 2026 Kenneth Stott
# Canary: e9ec7585-63a1-4efa-85e7-47d8275bf404
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``POST /data/sql/convert``: a SQL statement's equivalent on every other API (REQ-2377).

One converter for every caller -- the SQL explorer's Convert to API button and a metric's GraphQL
Query it (REQ-1319) alike. The statement's syntax tree is read as a root-field read and written as
GraphQL, and from it as REST, JSON:API, gRPC and MCP (``compiler/sql_to_api.py``); Cypher is the
statement through the SQL-to-Cypher translator (``cypher/sql_to_cypher.py``) -- or, for a
statement Provisa wrote from a GraphQL query that the translator has no form for, that query lowered
to Cypher as the GraphQL page lowers it (``graphql_front/lower.py``) -- and SPARQL that Cypher
through the Cypher-to-SPARQL export (``sparql_query/export.py ir_to_sparql``). A read of
the reserved ``metrics`` schema is the metric expanded to its SQL first (REQ-1317). Each surface
answers its query, or the clause with no equivalent there and why.
"""

# Requirements: REQ-2377, REQ-1319

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, Header, Request
from pydantic import BaseModel
from sqlglot import expressions as exp

from provisa.api.errors import ApiError
from provisa.api.role_surface import role_surface
from provisa.compiler.sql_to_api import (
    Equivalent,
    NoEquivalent,
    graphql_equivalents,
    parse_statement,
    qualify_tables,
)

router = APIRouter(prefix="/data", tags=["data"])


class ConvertRequest(BaseModel):
    sql: str
    role: str | None = None


def _expanded(tree: exp.Expr, state: Any) -> exp.Expr:  # object-ok: AppState
    """``tree`` with a read of the metrics schema expanded to the metric's SQL (REQ-1317), as the
    pipeline expands it; ``tree`` itself when it reads no metric. An unknown metric or dimension
    is refused by name."""
    from provisa.compiler.metric_expand import expand_metric_query, reads_metric
    from provisa.compiler.prepared import metric_tables_from_state

    if not reads_metric(tree):
        return tree
    try:
        expanded = expand_metric_query(
            tree.copy(),
            getattr(state, "metrics", {}),
            metric_tables_from_state(state),
            getattr(state, "relationships", []),
        )
    except ValueError as exc:
        raise NoEquivalent(None, str(exc)) from exc
    if expanded is None:
        raise NoEquivalent(None, "The metric's read has no SQL form to convert.")
    return expanded


def _lowered(
    graphql: str,
    form: str,
    schema: Any,  # object-ok: GraphQLSchema
    label_map: Any,  # object-ok: CypherLabelMap
    ctx: Any,  # object-ok: CompilationContext
) -> Equivalent:
    """``graphql`` lowered to Cypher in the shape of the ``form`` it was read from (shaped: as
    GraphQL answers it; plain: its fields), or the reason it has no form."""
    from provisa.compiler.parser import parse_query
    from provisa.cypher.printer import CypherPrintRefused, print_cypher
    from provisa.graphql_front.lower import FIELDS, GRAPHQL, GraphQLLoweringRefused, lower_root

    document = parse_query(schema, graphql, None, ctx=ctx)
    try:
        projection = GRAPHQL if form == "shaped" else FIELDS
        root = lower_root(document, 0, ctx, label_map, None, projection)
        return Equivalent(print_cypher(root.statement))
    except (GraphQLLoweringRefused, CypherPrintRefused) as exc:
        return Equivalent(None, None, f"The statement has no Cypher form: {exc}")


def _cypher(
    tree: exp.Expr,
    label_map: Any,  # object-ok: CypherLabelMap
    ctx: Any,  # object-ok: CompilationContext
    graphql: Equivalent,
    schema: Any,  # object-ok: GraphQLSchema
) -> Equivalent:
    """The statement through the SQL-to-Cypher translator. The translator answers no form
    without saying why (its documented None), so the clause named is the one with no root-field
    form when there is one, the HAVING it refuses when it has one (sql_to_cypher: a group's
    condition), else the statement as a whole."""
    from provisa.cypher.sql_to_cypher import semantic_sql_to_cypher
    from provisa.cypher.sql_to_cypher_helpers import UnresolvedRelationship

    try:
        cypher = semantic_sql_to_cypher(tree.sql(dialect="postgres"), label_map, ctx, rows=True)
    except UnresolvedRelationship as exc:
        if graphql.form is None:
            # REQ-464: a join no one relationship type resolves has no Cypher form.
            return Equivalent(None, None, str(exc))
        cypher = None
    if cypher is not None:
        return Equivalent(cypher)
    if graphql.form is not None:
        # REQ-2377 (amended 2026-12-26): Provisa's own statement has the Cypher of the GraphQL
        # query it was written from, answered in the statement's shape: nested, or each field
        # under its own name.
        return _lowered(graphql.query, graphql.form, schema, label_map, ctx)
    if graphql.reason is not None:
        return Equivalent(None, graphql.clause, graphql.reason)
    having = tree.args.get("having")
    if having is not None:
        return Equivalent(
            None, having.sql(dialect="postgres"), "a group's condition has no Cypher form"
        )
    return Equivalent(None, None, "SQL-to-Cypher has no form for the statement's shape.")


async def _sparql(
    cypher: Equivalent,
    label_map: Any,  # object-ok: CypherLabelMap
    ctx: Any,  # object-ok: CompilationContext
    state: Any,  # object-ok: AppState
    role_id: str,
) -> Equivalent:
    """The Cypher equivalent written as SPARQL over the role's vocabulary (REQ-2136): none where
    the statement has no Cypher equivalent, for the same reason."""
    from provisa.api.rest.sparql_router import vocabulary_for
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.iri import IriBaseUnset
    from provisa.sparql_query.export import SparqlExportRefused, ir_to_sparql

    if cypher.query is None:
        return Equivalent(None, cypher.clause, cypher.reason)
    try:
        vocab = await vocabulary_for(state, role_id, ctx, label_map)
        return Equivalent(ir_to_sparql(parse_cypher(cypher.query), vocab, label_map))
    except SparqlExportRefused as exc:
        return Equivalent(None, None, f"The statement does not convert to SPARQL: {exc}")
    except IriBaseUnset as exc:
        return Equivalent(None, None, str(exc))


def answer_of(equivalents: dict[str, Equivalent]) -> dict[str, dict[str, Any]]:
    """Each surface's equivalent as the client reads it."""
    answer = {
        surface: {"query": e.query, "clause": e.clause, "reason": e.reason}
        for surface, e in equivalents.items()
    }
    # A GraphQL query's equivalents (REQ-062) are the other APIs': it has none of its own.
    if "graphql" in equivalents:
        answer["graphql"]["missing"] = [
            {
                "source_table_id": m.source.table_id,
                "source_columns": m.source_columns,
                "target_table_id": m.target.table_id,
                "target_columns": m.target_columns,
                "cardinality": m.cardinality,
            }
            for m in equivalents["graphql"].missing
        ]
    page = equivalents["jsonapi"].first_page
    answer["jsonapi"]["first_page"] = None if page is None else asdict(page)
    return answer


@router.post("/sql/convert")
async def sql_convert_endpoint(  # REQ-2377
    raw_request: Request,
    request: ConvertRequest,
    x_provisa_role: str | None = Header(None),
) -> dict[str, dict[str, Any]]:
    """The statement's equivalent on GraphQL, REST, JSON:API, gRPC, MCP, Cypher and SPARQL: each
    ``{query, clause, reason}``, ``query`` null where the surface has none and ``clause`` the
    part of the statement with none, null where ``reason`` is of what it lacks or of all of it.
    GraphQL's has ``missing`` as well: the relationships that would give the statement one, empty
    where it has one or something else is in its way. JSON:API's has ``first_page``: ``{rows, limit, linked}`` where its query is the first page of
    more rows, null where it is all of them."""
    from provisa.api.acting_role import acting_role, sent_role
    from provisa.api.app import state
    from provisa.api.rest.cypher_exec import _build_label_map

    role_id = acting_role(raw_request, x_provisa_role, sent_role(request), "org_admin")
    surface = role_surface(state, role_id)  # one snapshot: the parts are of one build
    if surface is None:
        raise ApiError(
            400, "data.no_schema_for_role", f"No schema for role {role_id!r}", role_id=role_id
        )
    ctx = surface.context
    path_map = surface.table_path_map or {}
    try:
        tree = _expanded(parse_statement(request.sql), state)
        qualify_tables(tree, ctx, path_map)
    except NoEquivalent as exc:
        refused = Equivalent.refused(exc)
        return answer_of(
            {s: refused for s in ("graphql", "rest", "jsonapi", "grpc", "mcp", "cypher", "sparql")}
        )
    equivalents = graphql_equivalents(tree, request.sql, surface.schema, ctx, path_map)
    label_map = _build_label_map(ctx, role_id, state, request.sql)
    cypher = _cypher(tree, label_map, ctx, equivalents["graphql"], surface.schema)
    equivalents["cypher"] = cypher
    equivalents["sparql"] = await _sparql(cypher, label_map, ctx, state, role_id)
    return answer_of(equivalents)
