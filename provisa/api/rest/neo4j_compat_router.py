# Copyright (c) 2026 Kenneth Stott
# Canary: 7d3f1a2e-4c8b-4e9f-a5d2-1b6c3e8f2a4d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without expected written
# permission from the copyright holder.

"""Neo4j Browser compatibility layer.

Exposes the Neo4j HTTP Query API v2 surface so that Neo4j Browser
(connected via https://) can execute Cypher queries against Provisa.

Endpoints:
  GET  /                           — discovery (version + query endpoint URL)
  POST /db/{database}/query/v2    — Query API v2 (Neo4j 5.5+ format)

Neo4j Browser uses https:// mode when Bolt (port 7687) is unavailable,
falling back to the HTTP Query API.  No Bolt implementation required.
"""

from __future__ import annotations

# Requirements: REQ-345, REQ-346, REQ-347, REQ-349, REQ-350, REQ-351, REQ-352, REQ-778

import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from provisa.api.json_response import AppJSONResponse
from pydantic import BaseModel
from provisa.cache.middleware import build_cache_headers
from provisa.api.errors import ApiError
from provisa.core.read_refusal import ReadRefused
from provisa.compiler.complexity import ComplexityLimitExceeded
from provisa.api.engine_error_names import client_value

log = logging.getLogger(__name__)

router = APIRouter()


def _federation_error(exc: Exception) -> str:
    """Format execution errors without leaking the engine backend name. Duck-typed on the
    structured-query-error shape (type/name/message) so no engine-specific exception is imported."""
    _fields = ("error_type", "error_name", "message")
    if all(hasattr(exc, a) for a in _fields):
        v = {a: getattr(exc, a) for a in _fields}
        parts = [f"type={v['error_type']}", f"name={v['error_name']}", f'message="{v["message"]}"']
        query_id = getattr(exc, "query_id", None)
        if query_id:
            parts.append(f"query_id={query_id}")
        return "FederationUserError(" + ", ".join(parts) + ")"
    return str(exc)


_NEO4J_VERSION = "5.26.0"
_NEO4J_EDITION = "community"


# ── Discovery ─────────────────────────────────────────────────────────────────


@router.get("/")
async def neo4j_discovery(request: Request) -> JSONResponse:  # REQ-345
    """Neo4j discovery endpoint — tells Browser where to send queries."""
    base = str(request.base_url).rstrip("/")
    return JSONResponse(
        {
            "neo4j_version": _NEO4J_VERSION,
            "neo4j_edition": _NEO4J_EDITION,
            "transaction": f"{base}/db/{{databaseName}}/tx",
            "query": f"{base}/db/{{databaseName}}/query/v2",
        }
    )


# ── Query API v2 ──────────────────────────────────────────────────────────────


class QueryV2Request(BaseModel):
    statement: str
    parameters: dict[str, Any] = {}


@router.post("/db/{database}/query/v2")
async def neo4j_query_v2(  # REQ-345, REQ-346, REQ-347, REQ-349, REQ-350, REQ-351, REQ-352
    database: str,  # pyright: ignore[reportUnusedParameter]
    body: QueryV2Request,
    request: Request,
) -> JSONResponse:
    """Execute a Cypher query and return Neo4j Query API v2 format."""
    from provisa.api.app import state
    from provisa.cypher.parser import parse_cypher, CypherParseError
    from provisa.gql.label_map import CypherLabelMap
    from provisa.gql.translator import (
        cypher_to_sql,
        CypherCrossSourceError,
        CypherTranslateError,
    )
    from provisa.gql.graph_rewriter import apply_graph_rewrites
    from provisa.gql.mistakes import UnservedHopRefused
    from provisa.api.rest.cypher_plan import record_unserved_hop
    from provisa.cypher.params import collect_param_names, bind_params, CypherParamError
    from provisa.ephemeral import seam
    from provisa.executor.money_typing import number_texts
    from provisa.gql.assembler import (
        assemble_rows,
        non_finite,
        non_finite_message,
        take_overrun,
        to_serializable,
    )
    from provisa.compiler.sql_rewrite import make_semantic_sql
    from provisa.compiler.directives import (
        cache_hint_for,
        extract_directives_from_cypher_comments,
        request_cache_hint,
    )
    from provisa.pgwire._pipeline import _govern_and_route_compiled, _execute_plan

    role_id = _resolve_role_id(request, state)
    ctx = state.contexts.get(role_id)
    if ctx is None:
        return _error_response("Schema not loaded", "ServiceUnavailable")

    from provisa.api.rest.cypher_plan import GraphModel

    model = GraphModel(state, role_id, ctx, body.statement)
    label_map = CypherLabelMap.from_schema(
        ctx, domain_access=model.role["domain_access"], masked=model.masked()
    )

    try:
        # With the role's label map: a table's internal type name is refused as a label.
        ast = parse_cypher(body.statement, label_map)
    except CypherParseError as exc:
        return _error_response(str(exc), "SyntaxError")

    param_names = collect_param_names(body.statement)
    try:
        bind_params(param_names, body.parameters)
    except CypherParamError as exc:
        return _error_response(str(exc), "ParameterMissing")

    try:
        sql_ast, ordered_params, graph_vars = cypher_to_sql(ast, label_map, body.parameters)
    except UnservedHopRefused as refused:
        await record_unserved_hop(refused, body.statement, role_id, state)
        return _error_response(str(refused), "Forbidden")
    except (CypherCrossSourceError, CypherTranslateError) as exc:
        return _error_response(str(exc), "SyntaxError")

    sql_ast = apply_graph_rewrites(sql_ast, graph_vars, label_map)

    from provisa.compiler.params import entry_statement

    # REQ-913: the semantic statement stays the translator's tree, carrying its values; the
    # pipeline governs it as it is.
    from provisa.graph_analytics import node_numbers

    try:
        put = await node_numbers.put(  # REQ-394: id(n)
            make_semantic_sql(sql_ast, ctx),
            state,
            role_id,
            label_map,
            ordered_params,
            body.parameters,
        )
    except ComplexityLimitExceeded:
        raise  # REQ-1174: answered as 413 by the app's handler
    except PermissionError as exc:
        return _error_response(str(exc), "Forbidden")
    except (ReadRefused, ApiError) as exc:
        return _refused(exc)
    statement = entry_statement(
        put.tree, bind_params(list(put.ordered_params), body.parameters), cypher=True
    )

    # REQ-544: the statement's `// @provisa cache` opt-in, the request's x-provisa-cache headers
    # and its Cache-Control header; two that disagree are refused, naming them.
    try:
        cache_hint = request_cache_hint(cache_hint_for("cypher", body.statement), request.headers)
    except ValueError as exc:
        return _error_response(str(exc), "ArgumentError")
    try:
        plan = await _govern_and_route_compiled(
            statement,
            role_id,
            cache_hint=cache_hint,
            # REQ-030: the statement's own `// @provisa route=...` comment.
            steward_hint=extract_directives_from_cypher_comments(body.statement).steward_hint,
            # REQ-1897: an opted-in read is looked up in the response cache before it is routed.
            serve_cached=True,
            sdl_joins=False,
        )
    except ComplexityLimitExceeded:
        raise  # REQ-1174: answered as 413 by the app's handler
    except PermissionError as exc:
        return _error_response(str(exc), "Forbidden")
    except (ReadRefused, ApiError) as exc:
        return _refused(exc)
    except Exception as exc:
        log.exception("Cypher governance failed")
        return _error_response(f"Governance failed: {exc}", "DatabaseError")

    try:
        result = await _execute_plan(plan)
        rows = take_overrun([dict(zip(result.column_names, row)) for row in result.rows])
    except (ReadRefused, ApiError) as exc:
        return _refused(exc)
    except Exception as exc:
        refused = state.federation_engine.refusal_of(exc)
        if refused is not None:
            return _refused(refused)  # REQ-778: said by name, as Cypher over HTTP says it
        log.exception("Cypher execution failed")
        return _error_response(f"Execution failed: {_federation_error(exc)}", "DatabaseError")

    try:
        assembled = assemble_rows(rows, graph_vars)
        # REQ-778: refused as Cypher over HTTP refuses it: JSON has no Infinity or NaN.
        found = non_finite(
            assembled, await number_texts(result, plan.result_shape, label_map, ctx.column_types)
        )
    except Exception as exc:
        return _error_response(f"Assembly failed: {exc}", "DatabaseError")
    if found is not None:
        return _error_response(non_finite_message(*found), "ArgumentError")

    columns = list(rows[0].keys()) if rows else []
    # REQ-394: a node by the number id(n) answers, as over Bolt; this endpoint has no session.
    identified = await seam.identified([to_serializable(r) for r in assembled], state, None, None)
    serializable_rows = await node_numbers.numbered(identified, put.columns, state)

    # REQ-1961 (amended 2026-11-24): the app's JSON response, which writes a decimal a node or
    # relationship property holds as its exact digits (REQ-2171); the standard library's
    # refuses a Decimal.
    return AppJSONResponse(
        {
            "data": {
                "fields": columns,
                "values": [_to_query_v2_row(columns, r) for r in serializable_rows],
            },
            "bookmarks": [],
        },
        # REQ-536: a header, so Neo4j's body is unchanged.
        headers=build_cache_headers(result.cache_entry),
    )


# ── Helpers ───────────────────────────────────────────────────────────────────


def _to_query_v2_row(columns: list[str], row: dict) -> list[Any]:
    """Convert an assembled row dict to a Query API v2 values array."""
    return [_to_query_v2_value(row.get(col)) for col in columns]


def _to_query_v2_value(value: Any) -> Any:
    """Convert a serialized Node/Edge/Path/scalar to Neo4j Query API v2 wire format."""
    if not isinstance(value, dict):
        return value

    # Node: has "id", "label", "properties"
    if "label" in value and "properties" in value and "type" not in value:
        return {
            "elementId": str(value.get("id", "")),
            "labels": [value["label"]] if value.get("label") else [],
            "properties": value.get("properties", {}),
        }

    # Edge: has "type", "startNode", "endNode"
    if "type" in value and "startNode" in value and "endNode" in value:
        start = value["startNode"]
        end = value["endNode"]
        return {
            "elementId": str(value["identity"]),
            "type": value["type"],
            "startNodeElementId": str(start.get("id", "") if isinstance(start, dict) else start),
            "endNodeElementId": str(end.get("id", "") if isinstance(end, dict) else end),
            "properties": value.get("properties", {}),
        }

    # Path: has "nodes", "edges"
    if "nodes" in value and "edges" in value:
        return {
            "nodes": [_to_query_v2_value(n) for n in value["nodes"]],
            "relationships": [_to_query_v2_value(e) for e in value["edges"]],
        }

    return value


def _refused(refused: ReadRefused | ApiError) -> JSONResponse:
    """A read refused by name, in this endpoint's error format, with the refusal's own message --
    the table and what is wrong with it -- and not as a governance or execution failure: a read the
    deployment cannot answer now (core/read_refusal.py) is 503, as every HTTP surface answers the
    family; a coded refusal of the statement (ApiError, e.g. a row-level table read without a
    filter its source can apply, REQ-1915) has its own status, as on every other surface
    (REQ-1350)."""
    if isinstance(refused, ApiError):
        return _error_response(str(refused.detail), "ArgumentError", refused.status_code)
    return _error_response(str(refused), "DatabaseError", 503)


def _error_response(message: str, code: str, status: int = 400) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={
            "errors": [
                {"message": client_value(message), "code": f"Neo.ClientError.Statement.{code}"}
            ]
        },
    )


def _resolve_role_id(
    request: Request,
    state: object,  # noqa: ARG001  # object-ok: circular-import boundary (AppState)
) -> str:  # pyright: ignore[reportUnusedParameter]
    """The role the caller was authenticated as.

    REQ-486: AuthMiddleware resolves every request that reaches a router and writes the settled
    role to ``request.state.role`` — on a secured server from the identity's assignments, on an
    unsecured one from X-Provisa-Role. Reading it here is what makes the graph surfaces obey the
    same governance as every other surface; picking an arbitrary entry out of ``state.roles``
    instead would hand one role's schema to whoever asked."""
    return request.state.role
