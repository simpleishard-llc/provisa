# Copyright (c) 2026 Kenneth Stott
# Canary: a874cd53-3038-4bd6-a624-d4dae6bd845e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""/data/graphql endpoint (REQ-043).

Pipeline: parse -> compile -> MV rewrite -> sampling -> make_semantic_sql
  -> governance (RLS/masking/visibility) -> cache check -> route
  -> rewrite_to_physical -> transpile -> execute -> cache store -> serialize.
Mutations: parse -> compile_mutation -> RLS inject -> direct execute (never the engine).
"""

# complexity-gate: allow-loc=2930 allow-cc=45 reason="REQ-848 api-cache landing on the SQLAlchemy write face; REQ-941/REQ-392 route parameterized (native-filter) graphql_remote tables to a real-time fetch + schema-less-store VALUES-CTE path; endpoint.py breakup into per-route modules is separately-tracked debt (already flagged by the gate)"

# Requirements: REQ-001, REQ-002, REQ-027, REQ-028, REQ-029, REQ-032, REQ-033,
#               REQ-034, REQ-035, REQ-036, REQ-038, REQ-040, REQ-043, REQ-047,
#               REQ-049, REQ-137, REQ-140, REQ-161, REQ-172, REQ-173, REQ-174,
#               REQ-176, REQ-196, REQ-203, REQ-204, REQ-205, REQ-208, REQ-209,
#               REQ-262, REQ-263, REQ-288, REQ-289, REQ-290, REQ-291, REQ-300,
#               REQ-360, REQ-361, REQ-362

from __future__ import annotations

import asyncio
import contextvars
import copy
import inspect
import logging
import time as _time
from collections.abc import AsyncGenerator, Sequence
from typing import Any, cast


from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import JSONResponse as StarletteJSONResponse, Response
from graphql import GraphQLError, GraphQLSyntaxError, OperationType
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

from provisa.api.person_schema import served_schema
from provisa.api.role_surface import RoleSurface, role_surface
from provisa.core import request_deadline
from provisa.core.read_refusal import ReadRefused
from provisa.core.parameter_binding import ParameterBindingRefused
from provisa.core.statement_warnings import collecting, raised, warn
from provisa.api.engine_error_names import client_text, client_value
from provisa.api.errors import ApiError
from provisa.api.json_response import loads
from provisa.cache import encoded
from provisa.cache.middleware import build_cache_headers
from provisa.federation.replica_state import ReplicaBuilding
from provisa.compiler.hints import extract_graphql_hints
from provisa.compiler.conditional_selection import selected, selects_nothing
from provisa.compiler.left_out import NotAvailable
from provisa.compiler.parser import GraphQLValidationError, coerce_variable_defaults, parse_query
from provisa.compiler.sql_gen import SampleRefused, compile_query
from provisa.executor import stats as _qs_mod
from provisa.observability.request_facts import DocumentResponse
from provisa.observability.request_facts import TimedJSONResponse as JSONResponse  # REQ-1910
from provisa.otel_compat import annotate_request
from provisa.api import http_graphql
from provisa.audit.context import note_request_route, note_request_rows
from provisa.security.rights import Capability
from provisa.transpiler.router import Route, RouteDecision
from provisa.api.data.mutations import (
    _execute_action_field,
    _handle_mutation,
    _split_action_fields,
)
from provisa.executor.serialize import to_one_truncated
from graphql.language.ast import OperationDefinitionNode
from provisa.api.data.graphql_http import (
    GraphQLDocumentError,
    document_error_response,
    get_parameters,
    negotiated,
    post_parameters,
)
from provisa.api.data.endpoint_helpers import (
    _format_response,
    _append_mermaid,
    _build_directives_with_legacy,
    _build_redirect_params,
    _check_role_capability,
    _detect_introspection,
    _inject_stats_into_response,
    _inject_timings_into_response,
    _inject_warnings_into_response,
    _parse_accept,
    StreamedDocument,
    _record_per_source_stats,
)
from provisa.federation.engine_wake import ensure_engine_awake
from provisa.federation.model_answers import wakes_engine
from provisa.compiler.complexity import ComplexityLimitExceeded
from provisa.core.operator_floor import OperatorFloorError


log = logging.getLogger(__name__)


router = APIRouter(prefix="/data", tags=["data"])


class GraphQLRequest(BaseModel):
    query: str | None = None
    operationName: str | None = None  # noqa: N815 -- the GraphQL-over-HTTP parameter's own name
    variables: dict | None = None
    role: str = "org_admin"  # test mode: role passed in request
    extensions: dict | None = None  # APQ: {"persistedQuery": {"sha256Hash": "..."}}


async def _resolve_apq(
    request: GraphQLRequest,
    apq_hash: str | None,
    state,
    tenant_id: str | None = None,
) -> GraphQLRequest | JSONResponse:
    """Handle APQ lookup (hash-only) or validation (hash+query).

    Returns updated request on success, or a JSONResponse on cache-miss,
    or raises HTTPException on hash mismatch.
    """
    if apq_hash and not request.query:
        apq_cache = getattr(state, "apq_cache", None)
        cached_query = await apq_cache.get(apq_hash, tenant_id=tenant_id) if apq_cache else None
        if cached_query is None:
            return JSONResponse(
                status_code=200,
                content={
                    "errors": [
                        {
                            "message": "PersistedQueryNotFound",
                            "extensions": {"code": "PERSISTED_QUERY_NOT_FOUND"},
                        }
                    ]
                },
            )
        # The body's role is carried over only when the client sent one (REQ-273: a role the
        # client did not name is not one to check against the acting role).
        if "role" in request.model_fields_set:
            return GraphQLRequest(
                query=cached_query, variables=request.variables, role=request.role
            )
        return GraphQLRequest(query=cached_query, variables=request.variables)
    if apq_hash and request.query:
        from provisa.apq.cache import compute_apq_hash

        expected = compute_apq_hash(request.query)
        if expected != apq_hash:
            raise ApiError(400, "data.apq_hash_mismatch", "APQ hash mismatch")
    return request


async def _graphql_post_request(raw_request: Request) -> GraphQLRequest:
    """A POST's GraphQL request, from its JSON body; 400 for a request that is not one."""
    return GraphQLRequest(**await post_parameters(raw_request))


def _graphql_get_request(raw_request: Request) -> GraphQLRequest:
    """A GET's GraphQL request, from its URL; 400 for a request that is not one."""
    return GraphQLRequest(**get_parameters(raw_request))


class CompileRequest(BaseModel):
    query: str
    variables: dict | None = None


@router.post("/compile")
async def compile_endpoint(  # REQ-161, REQ-163
    raw_request: Request,
    request: CompileRequest,
    x_provisa_role: str | None = Header(None),
):
    """REQ-161: compile-only — return governed SQL / route / sources / params without executing.

    The REST companion to the GraphQL `compileQuery` mutation; the role is the authenticated
    role (header used only when unauthenticated).
    """
    from provisa.api.admin.dev_queries import compile_query as _compile_only
    from provisa.api.app import state

    auth_role = getattr(raw_request.state, "role", None)
    role_id = auth_role or x_provisa_role
    if not role_id or role_id not in state.contexts:
        raise ApiError(403, "data.no_accessible_schema_for_role", "No accessible schema for role")
    from dataclasses import asdict

    try:
        results = await _compile_only(role_id, request.query, request.variables)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    # The semantic tree is in-process only (dev_queries.compile_query); the client is given
    # semantic_sql.
    serializable_results = [
        {
            **{key: value for key, value in r.items() if key != "semantic_tree"},
            "enforcement": asdict(r["enforcement"]),
        }
        for r in results
    ]
    return JSONResponse({"compiled": serializable_results})


async def _handle_normalized(document, ctx, state, variables, role_id):
    """REQ-049: emit one governed, deduplicated relational table per entity.

    Each entity's scoped SELECT DISTINCT is read through the one pipeline with a forced delivery:
    governed as any read is, and landed by the pipeline's materialize stage (the denormalized
    product never forms). The answer is a manifest of the delivered files. A computed-join query
    that cannot be normalized returns 400.
    """
    from provisa.compiler.directives import NO_CACHE_HINT
    from provisa.compiler.normalize import NormalizeError, compile_normalized
    from provisa.executor.redirect import delivery_from_request
    from provisa.pgwire._pipeline import _execute_plan, _govern_and_route_compiled

    try:
        ntables = compile_normalized(document, ctx, variables, use_catalog=True)
    except NormalizeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    manifest: list[dict] = []
    for nt in ntables:
        delivery = delivery_from_request(
            force_redirect=True, redirect_format="parquet", threshold=None, role=role_id
        )
        plan = await _govern_and_route_compiled(
            nt.compiled.pipeline_statement(),
            role_id,
            state=state,
            deliver=delivery,
            cache_hint=NO_CACHE_HINT,
            compiled=nt.compiled,
            sdl_joins=True,
        )
        with _qs_mod.phase("query"):  # REQ-2441
            handle = (await _execute_plan(plan, state)).redirect
        assert handle is not None, "a forced delivery answers with its handle"
        manifest.append(
            {
                "table": nt.table_name,
                "path": list(nt.path),
                "url": handle["redirect_url"],
                "rowCount": handle["row_count"],
            }
        )
    return JSONResponse({"normalized": manifest})


async def answered_status(request: Request, exc: Exception) -> int:
    """The HTTP status the client is sent for ``exc`` raised out of the route: an HTTP error's own,
    else that of the handler the app registers for its type (or the nearest base it has one for).
    A ``status_code`` any other error carries is not the client's: redis-py's errors hold None
    there, an upstream service's error the status that service gave Provisa."""
    if isinstance(exc, StarletteHTTPException):
        return exc.status_code
    handlers = request.app.exception_handlers
    answering = next((cls for cls in type(exc).__mro__ if cls in handlers), Exception)
    # These two log the failure, and the app runs them when the error reaches it: not run twice.
    if answering is Exception:
        return 500
    if answering is TimeoutError:
        return 504
    response = handlers[answering](request, exc)
    if inspect.isawaitable(response):
        response = await response
    return response.status_code


# REQ-2403 (small-query fix 8): the routes read their eight headers from the raw request, not as
# FastAPI ``Header()`` parameters: solving them and the body dependency cost about 0.15 ms a request.
# OpenAPI still lists them, through ``openapi_extra``.
_GRAPHQL_HEADERS: tuple[tuple[str, str, str], ...] = (
    ("x_provisa_role", "x-provisa-role", "string"),
    ("accept", "accept", "string"),
    ("x_provisa_redirect", "x-provisa-redirect", "string"),
    ("x_provisa_redirect_threshold", "x-provisa-redirect-threshold", "integer"),
    ("x_provisa_redirect_format", "x-provisa-redirect-format", "string"),
    ("x_provisa_stats", "x-provisa-stats", "string"),
    ("x_provisa_normalized", "x-provisa-normalized", "string"),
    ("x_provisa_trace", "x-provisa-trace", "string"),
)
_GRAPHQL_OPENAPI = {
    "parameters": [
        {"name": name, "in": "header", "required": False, "schema": {"type": kind}}
        for _, name, kind in _GRAPHQL_HEADERS
    ]
}


def graphql_header_parameters(raw_request: Request) -> dict[str, Any]:
    """The request's eight GraphQL headers as ``graphql_endpoint``'s keyword arguments, an absent
    one as None. A threshold that is not a whole number of rows is refused (400), as on every other
    HTTP data surface (``provisa.api.redirect_headers``)."""
    headers = raw_request.headers
    params: dict[str, Any] = {param: headers.get(name) for param, name, _ in _GRAPHQL_HEADERS}
    threshold = params["x_provisa_redirect_threshold"]
    if threshold is not None:
        if not threshold.strip().isdigit():
            raise ApiError(
                400,
                "data.invalid_redirect_threshold",
                f"X-Provisa-Redirect-Threshold must be a whole number of rows, not {threshold!r}",
                threshold=threshold,
            )
        params["x_provisa_redirect_threshold"] = int(threshold)
    return params


@router.get("/graphql", openapi_extra=_GRAPHQL_OPENAPI)
async def graphql_get_endpoint(raw_request: Request):  # REQ-2167, REQ-2403
    """GraphQL over GET: the request's parameters URL-encoded, ``variables`` and ``extensions``
    each a JSON string; a mutation is refused with 405. Answered as POST is."""
    request = _graphql_get_request(raw_request)
    return await graphql_endpoint(raw_request, request, **graphql_header_parameters(raw_request))


@router.post("/graphql", openapi_extra=_GRAPHQL_OPENAPI)
async def graphql_post_endpoint(raw_request: Request):  # REQ-2403
    """Execute a GraphQL query or mutation (``graphql_endpoint``), its headers read from the raw
    request."""
    observed = await http_graphql.observe(raw_request)
    request = await _graphql_post_request(raw_request)
    response = await graphql_endpoint(
        raw_request, request, **graphql_header_parameters(raw_request)
    )
    if observed is not None:
        from provisa.api.app import state

        if isinstance(response, StreamedDocument):
            # REQ-2399, REQ-2404: an answer past the held room is sent as its cursor is read, and
            # its fields' records and rows are known only once the body has ended: the read is
            # kept then, when the whole answer was sent.
            async def _keep_once_sent(sent: bool) -> None:
                if sent:
                    observed.keep(raw_request, state, request, response)

            response.when_ended(_keep_once_sent)
        else:
            observed.keep(raw_request, state, request, response)  # REQ-2404
    return response


@negotiated  # REQ-2167: the answer's media type, and a document error, as Accept asks
async def graphql_endpoint(  # REQ-001, REQ-002, REQ-043, REQ-047, REQ-049, REQ-288, REQ-289, REQ-290, REQ-291, REQ-300
    raw_request: Request,
    request: GraphQLRequest,
    *,
    x_provisa_role: str | None,
    accept: str | None,
    x_provisa_redirect: str | None,
    x_provisa_redirect_threshold: int | None,
    x_provisa_redirect_format: str | None,
    x_provisa_stats: str | None,
    x_provisa_normalized: str | None,
    x_provisa_trace: str | None,  # REQ-1910: "debug" asks for a debug trace
):
    """Execute a GraphQL query or mutation. Content negotiation via Accept header.

    Redirect behavior:
    - X-Provisa-Redirect: true — force redirect regardless of row count
    - X-Provisa-Redirect-Threshold: N — redirect a result over N rows (at most the server's)
    - X-Provisa-Redirect-Format: <mime> — format for redirected file
      (defaults to server config or parquet)

    When result rows exceed the threshold, the response is JSON with a redirect
    URL to the file on S3 in the requested redirect format.  Below threshold,
    the inline response uses the Accept header format (default JSON).
    """
    from provisa.api.app import state

    # REQ-2441: the request's time is measured in its phases from here, and returned with its answer.
    clock = _qs_mod.begin_phases()

    # REQ-273: the acting role is the auth layer's (identity, or X-Provisa-Role when unsecured);
    # a body `role` that differs from it is refused.
    from provisa.api.acting_role import acting_role, sent_role

    role_id = acting_role(raw_request, x_provisa_role, sent_role(request), "org_admin")

    # ONE snapshot of the role's surface for this request: its schema, context and row filters
    # all come from this object, so a rebuild cannot hand it parts of two builds (#213).
    surface = role_surface(state, role_id)
    if surface is None:
        raise ApiError(
            400,
            "data.no_schema_available_for_role",
            f"No schema available for role {role_id!r}",
            role_id=role_id,
        )

    from provisa.api.governed_model import governed_on

    # The request is governed, planned and recorded on the model that surface was built for, to
    # its end: every statement it lowers to takes its surface in here.
    try:
        with governed_on(state, surface, role_id, request.query or ""):
            response = await _answer_graphql(
                raw_request,
                request,
                surface,
                role_id,
                accept=accept,
                x_provisa_redirect=x_provisa_redirect,
                x_provisa_redirect_threshold=x_provisa_redirect_threshold,
                x_provisa_redirect_format=x_provisa_redirect_format,
                x_provisa_stats=x_provisa_stats,
                x_provisa_normalized=x_provisa_normalized,
                x_provisa_trace=x_provisa_trace,
                clock=clock,
            )
    except GraphQLDocumentError as exc:
        # REQ-2167: a document that did not parse, validate or coerce is answered as negotiated
        # answers one -- here, so that its document carries its time too (REQ-2441).
        response = document_error_response(exc, accept)
    return _timed(response, clock)


def _timed(response: Any, clock: _qs_mod.PhaseClock) -> Any:  # noqa: ANN401 -- a handler's answer
    """``response`` with the request's phase timings in its document's ``extensions.timings``
    (REQ-2441). A streamed document writes them at its end, once its rows are read and its
    request recorded (``StreamedDocument.clock``); a subscription's event stream and a file
    format's bytes are no GraphQL document, and carry none."""
    if isinstance(response, StreamedDocument):
        if response.clock is not clock:
            raise RuntimeError("a streamed GraphQL document was not given its request's clock")
        return response
    if isinstance(response, (StarletteJSONResponse, dict)):
        return _inject_timings_into_response(response, clock.to_dict())
    return response


async def _answer_graphql(
    raw_request: Request,
    request: GraphQLRequest,
    surface: RoleSurface,
    role_id: str,
    *,
    accept: str | None,
    x_provisa_redirect: str | None,
    x_provisa_redirect_threshold: int | None,
    x_provisa_redirect_format: str | None,
    x_provisa_stats: str | None,
    x_provisa_normalized: str | None,
    x_provisa_trace: str | None,
    clock: _qs_mod.PhaseClock,
):
    """:func:`graphql_endpoint` for ``role_id`` on ``surface``, the one it took; ``clock`` times
    its phases (REQ-2441)."""
    from provisa.api.app import state
    from provisa.security.rights import require_role

    role = require_role(state.roles, role_id)

    # --- APQ (Automatic Persisted Queries, Phase AN) ---
    apq_hash: str | None = None
    if request.extensions:
        pq = request.extensions.get("persistedQuery", {})
        apq_hash = pq.get("sha256Hash")

    apq_result = await _resolve_apq(
        request, apq_hash, state, tenant_id=getattr(raw_request.state, "tenant_id", None)
    )
    if isinstance(apq_result, JSONResponse):
        return apq_result
    request = apq_result

    if not request.query:
        raise ApiError(400, "data.query_required", "query is required")

    # Legacy comment hints (kept for backwards compat)
    _legacy_hints = extract_graphql_hints(request.query)

    output_format = _parse_accept(accept)
    # REQ-2478: an agent the person is not entitled to is no field of theirs, to validate or read.
    schema = served_schema(state, role_id, surface.schema)
    # REQ-2171: a file that is not JSON holds a relationship's JSON as text, with a decimal's
    # exact digits under either value of the setting.
    ctx = (
        surface.context
        if output_format in ("json", "ndjson")
        else surface.context.with_exact_decimals()
    )
    rls = surface.rls

    # REQ-259: the role whose schema the org's subgraph publishes is served the federated form of
    # it -- its tables plus _service and _entities. Any other role is served its own schema; what
    # a router asks as that role by the published one is read below (routed_read).
    from provisa.api.data import federation as _federation

    _subgraph = _federation.subgraph(state)
    fed = (
        _federation.federated(surface, state.active_org_id, role_id, schema)
        if _subgraph.enabled and _subgraph.sdl_role == role_id
        else None
    )
    if fed is not None:
        schema = fed.schema

    # REQ-1877 (amended 2026-09-30): a plain query whose governed plan is already cached skips
    # parse, validation, the complexity guard, compilation and governance — the plan is their
    # result. A normalized read needs the document itself, so it is not offered the plan path.
    from provisa.api.data.graphql_plan import PlanRequest

    def _compile_text(text: str, variables: dict) -> tuple[Any, list]:
        # REQ-1877: the same request with other values, as the stages below compile it. Its own
        # text's document is already kept; another's is read for the proof alone.
        of_text = (
            plan_request.document(schema, text, ctx, parse_query)
            if text == request.query
            else parse_query(schema, text, ctx=ctx)
        )
        values = coerce_variable_defaults(of_text, variables)
        of_text = selected(of_text, values)
        return (
            _build_directives_with_legacy(text, of_text, extract_graphql_hints(text)),
            compile_query(of_text, ctx, values),
        )

    plan_request = PlanRequest(
        state,
        role_id=role_id,
        surface=surface,
        schema=schema,
        query=request.query,
        variables=request.variables,
        exact_decimals=ctx.exact_decimals,
        eligible=(x_provisa_normalized or "").lower() != "true",
        compile_text=_compile_text,
    )
    plan = plan_request.cached()

    from provisa.audit.graphql import unoffered_writes_recorded

    fed_read = None
    if plan is not None:
        document = None
        directives = plan.directives
        effective_variables = None
    else:
        # Parse and validate
        # REQ-2167: a document that does not parse or validate is a GraphQL error, answered as the
        # media type asks (graphql_http.negotiated).
        try:
            with unoffered_writes_recorded(request.query, role_id, ctx, state):  # REQ-1386
                document = plan_request.document(schema, request.query, ctx, parse_query)
        except _federation.UNSEEN as e:
            routed = (
                _federation.routed_read(
                    state, surface, role_id, schema, request.query, request.variables
                )
                if fed is None
                and output_format == "json"
                and (x_provisa_normalized or "").lower() != "true"
                else None
            )
            if routed is not None:
                document, fed_read = routed
            elif isinstance(e, GraphQLValidationError):
                raise GraphQLDocumentError([err.message for err in e.errors]) from e
            else:
                raise
        except GraphQLSyntaxError as e:
            raise GraphQLDocumentError([e.message]) from e
        # REQ-2167: a mutation is never executed over GET.
        if getattr(raw_request, "method", "POST") == "GET" and any(
            isinstance(d, OperationDefinitionNode) and d.operation == OperationType.MUTATION
            for d in document.definitions
        ):
            raise ApiError(
                405,
                "data.graphql_mutation_over_get",
                "A mutation is sent with POST, never GET.",
                headers={"Allow": "POST"},
            )

        # What @skip and @include leave out is out of every step below.
        effective_variables = coerce_variable_defaults(document, request.variables)
        try:
            document = selected(document, effective_variables)
        except GraphQLError as e:
            raise GraphQLDocumentError([e.message]) from e
        directives = _build_directives_with_legacy(request.query, document, _legacy_hints)

        if fed is not None:
            fed_read = _federation.federation_read(
                document,
                effective_variables,
                fed,
                _federation.reader(state, surface, role_id, schema),
            )
            if isinstance(fed_read, _federation.ServiceRead):
                return JSONResponse(fed_read.answer(fed.sdl))

        # Introspection: execute directly against GraphQL schema
        if _detect_introspection(document):
            from graphql import execute as gql_execute
            from graphql.execution.execute import ExecutionResult as _ExecutionResult
            from typing import cast as _cast

            result = _cast(
                _ExecutionResult,
                gql_execute(
                    schema,
                    document,
                    variable_values=effective_variables,
                    operation_name=request.operationName,
                ),
            )
            if result.errors and result.data is None:
                # Variables that do not coerce, or no operation to run: nothing was executed.
                raise GraphQLDocumentError([err.message for err in result.errors])
            from provisa.api.graphql_answer import graphql_body

            return JSONResponse(graphql_body(result))

    steward_hint = directives.steward_hint
    observed = http_graphql.observed_request()
    if observed is not None and fed is None and fed_read is None:
        observed.decide(role, role_id, schema, ctx, directives)  # REQ-2404

    # REQ-1910: request entry for GraphQL over HTTP — the same resolution the pipeline's other
    # entries make: the operator's debug-trace windows for this org and role, and the request's
    # own hint (``@debugTrace``, a `-- @provisa trace=debug` comment, or the X-Provisa-Trace
    # header), which is rejected for a role the operator has not permitted.
    from provisa.compiler.directives import debug_trace_from_header
    from provisa.pgwire._pipeline import resolve_trace_scope

    trace_hint = directives.debug_trace or debug_trace_from_header(x_provisa_trace)
    await resolve_trace_scope(state, role_id, hint=trace_hint)

    # REQ-544: the request's response-cache opt-in -- `@cached(ttl:)` (or its comment), the
    # x-provisa-cache headers and Cache-Control, refused by name when two disagree.
    from provisa.compiler.directives import CacheHint, request_cache_hint

    try:
        cache_hint = request_cache_hint(
            CacheHint(opt_in=directives.cache_opt_in, ttl=directives.cache_ttl),
            raw_request.headers,
        )
    except ValueError as exc:
        raise ApiError(400, "data.invalid_cache_control", str(exc), error=str(exc))

    # REQ-1448: the wake belongs to every executing surface, not only the SQL pipeline's
    # _execute_plan. Introspection returned above without touching the engine; everything below
    # dispatches to it, so this is the point where the active org's shard must be serving and
    # holding its catalogs. Without it a shard that had scaled to zero was never woken by GraphQL
    # and every query dialed the retired coordinator's address until some other surface ran.
    if wakes_engine(state):
        await ensure_engine_awake(state)

    from graphql.language.ast import OperationDefinitionNode as _ODN

    # A cached plan is only ever recorded for a plain query (see _handle_query).
    _definitions = document.definitions if document is not None else ()
    is_mut = any(
        isinstance(d, _ODN) and d.operation == OperationType.MUTATION for d in _definitions
    )
    is_sub = any(
        isinstance(d, _ODN) and d.operation == OperationType.SUBSCRIPTION for d in _definitions
    )

    # REQ-074/REQ-1386: one audit record per request — a query, a plan- or response-cache hit, a
    # mutation, a normalized read, a subscription being opened — handed to the audit writer (an
    # in-memory enqueue: no parse, no database).
    from provisa.audit.graphql import audit_graphql_request, start_graphql_request

    # REQ-2410: at Guaranteed, recorded as started before any of it runs.
    _audit_start = start_graphql_request(state, role_id, request.query, surface)

    if is_sub:
        from provisa.api.data.subscription_sse import handle_subscription_sse

        # The row records the subscription being opened; the stream outlives the request.
        audit_graphql_request(
            state,
            role_id,
            request.query,
            surface,
            200,
            _time.monotonic(),
            start=_audit_start,
        )
        return await handle_subscription_sse(
            document,
            ctx,
            rls,
            state,
            effective_variables,
            role,
            role_id,
            raw_request,
            directives=directives,
        )

    redirect_format, effective_threshold, force_redirect = _build_redirect_params(
        x_provisa_redirect, x_provisa_redirect_threshold, x_provisa_redirect_format, directives
    )

    stats_enabled = (x_provisa_stats or "").lower() == "true"
    if stats_enabled:
        # REQ-2155: reading needs no query_development; the physical SQL the stats show does.
        _check_role_capability(role, Capability.QUERY_DEVELOPMENT)
        _qs_mod.begin()

    # REQ-049: X-Provisa-Normalized returns one governed, deduplicated relational table per
    # entity (PK/FK preserved) as a manifest of S3 URLs, instead of the denormalized result.
    from provisa.audit.context import bind_request_audit

    _audit_started = _time.monotonic()
    # What the request's terminal notes for that record: the route(s), the rows, and whether a
    # statement of the request already wrote its own row (a command field).
    _audit_outcome = bind_request_audit()
    # REQ-1350: one collector for the request: whatever its statements find to say about their
    # answers (an API answer cut at max_pages) goes into extensions.warnings below.
    with collecting() as _request_warnings:
        try:
            try:
                if (x_provisa_normalized or "").lower() == "true" and not is_mut:
                    response = await _handle_normalized(
                        document, ctx, state, effective_variables, role_id
                    )
                elif is_mut:
                    response = await _handle_mutation(
                        document,
                        ctx,
                        state,
                        effective_variables,
                        role_id,
                        raw_request,
                    )
                elif fed_read is not None:
                    if isinstance(fed_read, _federation.EntitiesRead):
                        # REQ-259: an entity the caller's rights refuse is null, and the others
                        # are answered.
                        fed_read = await _federation.answerable(fed_read, state, surface, role_id)
                    # What the caller can see nothing of is not read.
                    body: dict = {"data": {}}
                    if fed_read.document is not None:
                        # REQ-259: what a router asks is read as the governed query it was
                        # rewritten into, as the caller, and answered in the router's shape.
                        governed = await _handle_query(
                            fed_read.document,
                            ctx,
                            state,
                            fed_read.variables,
                            role,
                            "json",
                            role_id,
                            steward_hint=steward_hint,
                            query_session_props=directives.to_session_props(),
                            cache_ttl=cache_hint.ttl,
                            cache_opt_in=cache_hint.opt_in,
                            debug_trace=trace_hint,
                            directives=directives,
                            streamed=False,
                        )
                        body = loads(bytes(governed.body))
                    response = JSONResponse(fed_read.answer(body))
                else:
                    response = await _handle_query(
                        document,
                        ctx,
                        state,
                        effective_variables,
                        role,
                        output_format,
                        role_id,
                        force_redirect=force_redirect,
                        redirect_threshold=effective_threshold,
                        redirect_format=redirect_format,
                        steward_hint=steward_hint,
                        query_session_props=directives.to_session_props(),
                        cache_ttl=cache_hint.ttl,
                        cache_opt_in=cache_hint.opt_in,  # REQ-544 (amended): per-request opt-in
                        # REQ-1910: the request's own trace hint, which each field's pipeline
                        # entry resolves again with the request's org and role.
                        debug_trace=trace_hint,
                        plan=plan,
                        plan_request=plan_request,
                        directives=directives,
                    )
                if isinstance(response, dict):
                    # A handler's dict body (a mutation's) is encoded here, never by
                    # FastAPI's jsonable_encoder pass over a returned dict (REQ-1867).
                    response = JSONResponse(content=response)
            except PermissionError as exc:
                # A read's refusal by the pipeline — validation, governance, the approval hook — is
                # the caller's: 403, never the global handler's 500. A refusal the app answers
                # itself (the complexity guard's 413, the operator floor's own code) and a
                # mutation's keep their own answers.
                if is_mut or isinstance(exc, (ComplexityLimitExceeded, OperatorFloorError)):
                    raise
                raise _forbidden(exc) from exc
        except Exception as exc:
            # The refusal or failure is the fact the row records (policy_denials reads the 403s).
            audit_graphql_request(
                state,
                role_id,
                request.query,
                surface,
                await answered_status(raw_request, exc),
                _audit_started,
                _audit_outcome,
                _audit_start,
            )
            raise
    # REQ-2441: the handler has its answer; what is sent from here is the client's round trip.
    clock.answered()
    # A handler that returned a body rather than a Response completed normally.
    _status = response.status_code if isinstance(response, Response) else 200
    if isinstance(response, StreamedDocument):
        # REQ-074, REQ-2399: a streamed answer's lists may be sent as their cursors are read,
        # their rows noted as each drain ends: the request's record follows its fields' records
        # once every row is read, with every row it returned, under the request's own identity
        # wherever the body is sent from -- before the document's end, which carries its time
        # (REQ-2441), or, for a body that never reached its end, once it has ended.
        _audit_context, _query = contextvars.copy_context(), request.query
        _recorded: list[bool] = []

        def _audit_once() -> None:
            if _recorded:
                return
            _recorded.append(True)
            with clock.phase("audit"):
                _audit_context.run(
                    audit_graphql_request,
                    state,
                    role_id,
                    _query,
                    surface,
                    _status,
                    _audit_started,
                    _audit_outcome,
                    _audit_start,
                )

        async def _audit_once_ended(sent: bool) -> None:  # noqa: ARG001 -- recorded either way
            _audit_once()

        response.clock = clock
        response.finishing = _audit_once
        response.when_ended(_audit_once_ended)
    else:
        with clock.phase("audit"):
            audit_graphql_request(
                state,
                role_id,
                request.query,
                surface,
                _status,
                _audit_started,
                _audit_outcome,
                _audit_start,
            )
    if _request_warnings:
        if observed is not None:
            observed.warnings = list(_request_warnings)
        response = _inject_warnings_into_response(response, _request_warnings)
    if (x_provisa_normalized or "").lower() == "true" and not is_mut:
        return response

    if stats_enabled:
        with clock.phase("stats"):
            qs = _qs_mod.current()
            if qs is not None:
                log.info(
                    "[STATS] entries=%d fields=%s", len(qs.entries), [e.field for e in qs.entries]
                )
                response = _inject_stats_into_response(response, qs.to_dict())

    # AN (REQ-291): store APQ hash only after successful execution
    if apq_hash and request.query and response is not None:
        apq_cache = getattr(state, "apq_cache", None)
        if apq_cache:
            await apq_cache.set(
                apq_hash,
                request.query,
                tenant_id=getattr(raw_request.state, "tenant_id", None),
            )

    return response


def _forbidden(exc: PermissionError) -> Exception:
    """The 403 a pipeline refusal answers: the approval hook's denial keeps its own code and
    reason (REQ-203); any other refusal is named by its message."""
    from provisa.compiler.sql_validator import GovernanceRefused
    from provisa.pgwire._pipeline import ApprovalDenied

    if isinstance(exc, ApprovalDenied):
        return ApiError(403, exc.code, str(exc), reason=exc.reason)
    if isinstance(exc, GovernanceRefused):  # REQ-2222: the rule that refused, by its code
        return ApiError(403, exc.code, str(exc), violations=exc.params["violations"])
    return HTTPException(status_code=403, detail=str(exc))


async def _executed(plan, state, root_field: str):
    """``_execute_plan`` with what its failure answers the caller (:func:`_answer_error`)."""
    from provisa.pgwire._pipeline import _execute_plan

    try:
        return await _execute_plan(plan, state)
    except (HTTPException, PermissionError, ReplicaBuilding, ReadRefused, ParameterBindingRefused):
        raise  # refused by name: the app answers each (REQ-1922, REQ-1661, REQ-1986)
    except Exception as exc:
        answered = _answer_error(exc, root_field)
        if answered is exc:
            raise
        raise answered from exc


def _answer_error(exc: Exception, root_field: str) -> Exception:
    """What a root field's failed read answers the caller: a delivery that fails is the request
    failing by name (REQ-1194 / REQ-171, never an inline answer in its place); a resource error is
    a 503; the request's deadline passing goes up as the timeout it is (REQ-1905), ``exc`` itself,
    and a client that disconnected goes up as that cancellation, unlogged; any other failure is a
    500 naming its cause. A refusal or an already-shaped error never reaches here: each caller
    lets it through by name, ahead of its broad handler, so the app's handler answers it
    (REQ-1922, REQ-1661, REQ-1986)."""
    from provisa.executor.redirect import DeliveryFailed

    if isinstance(exc, DeliveryFailed):
        if exc.forced:
            return ApiError(
                502,
                "data.redirect_failed",
                f"The result could not be written to the results store: {exc}",
                error=str(exc),
            )
        return ApiError(
            502,
            "data.redirect_upload_failed",
            f"Redirect upload failed: {exc}",
            error=str(exc),
        )
    if isinstance(exc, (MemoryError, ConnectionError)):
        log.error("Query resource error for %s: %s", root_field, exc)
        return HTTPException(status_code=503, detail=str(exc))
    deadline = request_deadline.current()
    if deadline is not None and deadline.client_left:
        # The client disconnected: its deadline was ended, so whatever the execution failed with
        # (a pool wait given no budget, a cancelled statement) is that cancellation, not a query
        # failure. Nobody reads the answer; the transport ends it quietly.
        return deadline.expired_error()
    if isinstance(exc, TimeoutError) and deadline is not None and deadline.fired:
        return exc
    log.error("Query execution failed for %s", root_field, exc_info=exc)
    return HTTPException(status_code=500, detail=str(exc))


async def _execute_one_field(  # REQ-027, REQ-028, REQ-029, REQ-137, REQ-140, REQ-196
    compiled,
    ctx,
    state,
    role_id,
    output_format,
    *,
    delivery,
    steward_hint: str | None,
    query_session_props: dict | None,
    cache_hint,
):
    """One root field through the ONE compiled pipeline (``_govern_and_route_compiled`` →
    ``_execute_plan``): validation, governance, the approval hook, the response cache, routing,
    API-table hydration, residency and the materialize stage are the pipeline's. This only shapes
    the rows it gets back into the field's answer.

    Returns (root_field, answer, redirect_or_None, cache_hit_record_or_None): the answer is the
    Rust encoder's (a FieldAnswer, its JSON written from the result's Arrow batches, REQ-2194), or
    a Response for a file format.
    """
    from provisa.executor.json_encoders import (
        FieldAnswer,
        graphql_aggregate,
        result_batches,
        single_row_body,
        written_by,
    )

    from provisa.pgwire._pipeline import _govern_and_route_compiled

    root_field = compiled.root_field
    _t0 = _time.perf_counter()
    common = {
        "state": state,
        "cache_hint": cache_hint,
        "serve_cached": delivery is None,
        "steward_hint": steward_hint,
        "session_props": query_session_props,
    }
    plan = await _govern_and_route_compiled(
        compiled.pipeline_statement(),
        role_id,
        deliver=delivery,
        # REQ-1224: a buffered transport — the terminal inlines a result under the threshold and
        # lands one over it. An aggregate's answer is always small.
        buffered=not compiled.has_nodes,
        compiled=compiled,
        **common,
        sdl_joins=True,
    )
    route = cast(Route, plan.route)
    hit = plan.cache_hit[1] if route == Route.CACHE and plan.cache_hit else None
    note_request_route(route.name.lower())  # REQ-074: the route this field is answered by
    if not compiled.is_aggregate:
        from provisa.compiler.sql_types import answer_names
        from provisa.executor.redirect import name_deliveries

        # REQ-1224 (amended 2026-12-14): a result saved to a file names its columns as the
        # field's answer does, by their fields.
        name_deliveries(plan, answer_names(compiled.columns))
    # REQ-2441: the field's query phase -- its statement run, and its answer written.
    with _qs_mod.phase("query"):
        result = await _executed(plan, state, root_field)
        if result.redirect is not None:
            return root_field, None, result.redirect, hit

        # REQ-1867 (ENCODED RESPONSES): a hit answers the field's bytes kept beside its entry for
        # this field's shape; a shape not yet kept is encoded from the Arrow entry below and kept.
        entry = result.cache_entry
        encoded_field = (
            _graphql_encoded_field(compiled, output_format)
            if entry is not None and output_format == "json"
            else None
        )
        answer = None
        if encoded_field is not None and entry is not None:
            kept = await encoded.served(state, entry, encoded_field)
            if kept is not None:
                facts = kept.facts
                answer = FieldAnswer(
                    kept.parts[0], facts["rows"], facts["joined"], facts["truncated"]
                )
        if answer is None:
            raised_before = raised()
            if compiled.is_aggregate:
                # REQ-196: an aggregate's answer is a map ({aggregate, nodes}), not rows.
                body = graphql_aggregate(
                    result_batches(result),
                    compiled.columns,
                    compiled.agg_alias,
                    written_by(plan, result),
                )
                answer = FieldAnswer(body, None, {}, [])
            else:
                answer = _format_response(
                    result,
                    compiled.columns,
                    root_field,
                    output_format,
                    result_limit=compiled.result_limit,
                    written_by=written_by(plan, result),
                )
                if compiled.single_row and isinstance(answer, FieldAnswer):
                    # REQ-194: a Hasura _by_pk read answers its row, or null.
                    answer = FieldAnswer(
                        single_row_body(answer), answer.rows, answer.joined, answer.truncated
                    )
            if encoded_field is not None and entry is not None and isinstance(answer, FieldAnswer):
                await encoded.keep(
                    state,
                    entry,
                    encoded_field,
                    encoded.Encoded(
                        (answer.body,),
                        {
                            "rows": answer.rows,
                            "joined": answer.joined,
                            "truncated": answer.truncated,
                        },
                        encoded.warnings_since(raised_before),
                    ),
                )
    if isinstance(answer, FieldAnswer):
        # What the encoder found about the answer (a to-one that matched several rows) goes to
        # the request's warnings, which reach the client's extensions.warnings (REQ-1350).
        for path in answer.truncated:
            warn(to_one_truncated(path))
    _elapsed_ms = (_time.perf_counter() - _t0) * 1000
    _n_rows = answer.rows or 0 if isinstance(answer, FieldAnswer) else 0
    with _qs_mod.phase("stats"):  # REQ-2441
        _record_field_stats(
            compiled, plan, route, answer, ctx, state, root_field, _elapsed_ms, _n_rows
        )
    return root_field, answer, None, hit


def _record_field_stats(
    compiled: Any,  # noqa: ANN401 -- a CompiledQuery
    plan: Any,  # noqa: ANN401 -- a governed plan
    route: Route,
    answer: Any,  # noqa: ANN401 -- a FieldAnswer or a Response
    ctx: Any,  # noqa: ANN401
    state: Any,  # noqa: ANN401
    root_field: str,
    elapsed_ms: float,
    n_rows: int,
) -> None:
    """A buffered field's query stats: its per-source entries and its part of the diagram."""
    from provisa.executor.json_encoders import FieldAnswer

    _record_per_source_stats(
        root_field,
        set(plan.sources or ()),
        elapsed_ms,
        n_rows,
        ctx,
        state,
        compiled.canonical_field,
        RouteDecision(
            route=route,
            source_id=plan.source_id or None,
            dialect=plan.dialect,
            reason=plan.route_reason or "",
        ),
        joined=answer.joined if isinstance(answer, FieldAnswer) else None,
        physical_sql=plan.sql,
    )
    qs = _qs_mod.current()
    if qs is not None and compiled.sources:
        _append_mermaid(qs, compiled, ctx, root_field, None, elapsed_ms, n_rows, None)


# Each part entry is the roots one cursor batch closed (the field writer's bytes for that batch),
# so an entry is pushed, and read back, on its own: what is held is one batch's roots.
_PART_SIZES = {"batch_rows": 1, "range_rows": 1}


def _field_shape(prepared: list) -> str:
    """What shapes an answer's bytes beyond its statements (``cache.parts.answer_keep``): each root
    field's encoder shape, in document order. A root's name is not: a hit is answered under the
    names its own request reads the roots by (REQ-544: an alias reads the same answer)."""
    return repr([_graphql_encoded_field(c, "json") for c in prepared])


def _row_kinds(rows: Any) -> list | None:  # noqa: ANN401 — a PlanRows
    """Each column's engine type name, as the encoder reads a row result (``result_batches``)."""
    if not rows.column_types:
        return None
    return [None if t is None else str(t) for t in rows.column_types]


# Bytes a streamed list's entry is joined up to: few enough entries that a kept list is read back in
# a few steps, small enough that what an answer holds stays within its memory (REQ-2399): about four
# entries are in flight (joined, sent, being written) beside the room held in the process.
_LIST_ENTRY_BYTES = 384 * 1024


def _part_entry(chunk: bytes) -> bytes:
    """The field writer's bytes as a part entry: the roots they close, without the list's
    brackets or the comma before them (the part's entries are joined by commas)."""
    if chunk.startswith(b"["):
        chunk = chunk[1:]
    if chunk.endswith(b"]"):
        chunk = chunk[:-1]
    if chunk.startswith(b","):
        chunk = chunk[1:]
    return chunk


class _StreamedField:
    """One root field of a streamed answer: its compiled read and its governed plan."""

    def __init__(self, compiled: Any, plan: Any, ctx: Any, state: Any) -> None:  # noqa: ANN401
        self.compiled = compiled
        self.plan = plan
        self.ctx = ctx
        self.state = state
        self.started = _time.perf_counter()
        self.rows_written = 0
        self.libpq_columns: list[tuple[int, Any]] | None = None  # PlanRows.libpq_columns
        self.scratch = plan.scratch  # the tables landed for the plan alone, until it is run

    async def route(self) -> None:
        """Route the plan, when it was held for the cache's answer and there is none."""
        from provisa.pgwire._pipeline import route_held

        self.plan = await route_held(self.plan, self.state)
        self.scratch = self.plan.scratch

    async def open(self) -> Any:  # noqa: ANN401 — a PlanRows
        """The plan's rows, read by its terminal."""
        from provisa.pgwire._pipeline import open_plan_rows

        self.scratch = ()  # dropped by the plan's terminal, however the read ends
        rows = await open_plan_rows(self.plan, self.state)
        self.libpq_columns = rows.libpq_columns
        return rows

    def drop_unread(self) -> None:  # REQ-1986
        """Drop the scratch tables landed for the plan when its terminal, which drops them, was
        never given it: the response cache answers, or the request ended first. Dropped on a background
        worker: no answer waits for it, and a request whose deadline passed runs no statement."""
        from provisa.pgwire._pipeline import drop_scratch_later

        scratch, self.scratch = self.scratch, ()
        drop_scratch_later(scratch, self.state)

    def recorded(self, rows: int, joined: dict | None, truncated: list[str]) -> None:
        """What the field's answer said, as ``_execute_one_field`` records it: its truncated
        to-one paths as the request's warnings (REQ-1350), its rows on the audit outcome
        (REQ-074) and its per-source stats."""
        for path in truncated:
            warn(to_one_truncated(path))
        self.rows_written = rows
        note_request_rows(rows)
        with _qs_mod.phase("stats"):  # REQ-2441
            self._record_stats(rows, joined)

    def _record_stats(self, rows: int, joined: dict | None) -> None:
        compiled, plan = self.compiled, self.plan
        elapsed_ms = (_time.perf_counter() - self.started) * 1000
        _record_per_source_stats(
            compiled.root_field,
            set(plan.sources or ()),
            elapsed_ms,
            rows,
            self.ctx,
            self.state,
            compiled.canonical_field,
            RouteDecision(
                route=cast(Route, plan.route),
                source_id=plan.source_id or None,
                dialect=plan.dialect,
                reason=plan.route_reason or "",
            ),
            joined=joined,
            physical_sql=plan.sql,
        )
        qs = _qs_mod.current()
        if qs is not None and compiled.sources:
            _append_mermaid(
                qs, compiled, self.ctx, compiled.root_field, None, elapsed_ms, rows, None
            )

    async def value(self) -> Any:  # noqa: ANN401 — a cache.parts.ValueRoot
        """An aggregate's map or a ``_by_pk`` row (REQ-196, REQ-194): one value, written whole
        from the read's rows (at most the one row a key names, or the aggregate's)."""
        from provisa.cache.parts import ValueRoot
        from provisa.executor.json_encoders import (
            graphql_aggregate,
            graphql_field,
            row_batches,
            single_row_body,
            written_by,
        )

        compiled = self.compiled
        try:
            rows = await self.open()
            batches = row_batches([b async for b in rows.batches if b], _row_kinds(rows))
        except (
            HTTPException,
            PermissionError,
            ReplicaBuilding,
            ReadRefused,
            ParameterBindingRefused,
        ):
            raise  # refused by name: the app answers each (REQ-1922, REQ-1661, REQ-1986)
        except Exception as exc:
            answered = _answer_error(exc, compiled.root_field)
            if answered is exc:
                raise
            raise answered from exc
        if compiled.is_aggregate:
            body = graphql_aggregate(
                batches, compiled.columns, compiled.agg_alias, written_by(self.plan)
            )
            self.recorded(0, None, [])
            return ValueRoot(compiled.root_field, body)
        answer = graphql_field(
            batches, compiled.columns, compiled.result_limit, written_by(self.plan)
        )
        self.recorded(answer.rows or 0, answer.joined, answer.truncated)
        return ValueRoot(compiled.root_field, single_row_body(answer))

    async def rows(self) -> AsyncGenerator[bytes, None]:
        """A list root's rows as part entries, written by the field writer batch by batch as the
        cursor gives them (REQ-2399). libpq's batches are 1,000 rows, and the store takes and gives
        an entry at a time: what they wrote is joined up to ``_LIST_ENTRY_BYTES``, so a long list
        is a few entries. A read that fails part way gives what it wrote first. A failure before the first batch is written is the
        request's (:class:`~provisa.cache.parts.Unanswered`): its status and error are a buffered
        answer's."""
        from provisa.cache.parts import Unanswered
        from provisa.executor.json_encoders import (
            _encoded,
            _encoders,
            plan_tuples,
            row_batches,
            written_by,
        )

        compiled = self.compiled
        writer = _encoders().graphql.open_field(
            plan_tuples(compiled.columns, written_by(self.plan)), compiled.result_limit
        )

        def push(batch: Sequence[tuple], kinds: list | None) -> bytes:
            return _part_entry(_encoded(lambda: writer.push(row_batches([batch], kinds))))

        try:
            rows = await self.open()
            # PlanRows' batches are an async generator (the cursor's drain): closed below.
            batches = cast(AsyncGenerator[Sequence[tuple], None], rows.batches)
            first = await anext(batches, None)
        except (
            HTTPException,
            PermissionError,
            ReplicaBuilding,
            ReadRefused,
            ParameterBindingRefused,
        ) as exc:
            raise Unanswered(exc) from None  # refused by name: the app answers it (REQ-1986)
        except Exception as exc:
            answered = _answer_error(exc, compiled.root_field)
            raise Unanswered(answered) from (None if answered is exc else exc)
        kinds = _row_kinds(rows)
        try:
            try:
                entry = push(first, kinds) if first else b""
            except Exception as exc:
                raise Unanswered(exc) from None  # refused as a buffered answer's encoding is
            held, size = ([entry], len(entry)) if entry else ([], 0)
            try:
                while True:
                    if size >= _LIST_ENTRY_BYTES:
                        entry, held, size = b",".join(held), [], 0
                        yield entry
                    batch = await anext(batches, None)
                    if batch is None:
                        break
                    if batch and (entry := push(batch, kinds)):
                        held.append(entry)
                        size += len(entry)
                tail, count, joined, truncated = _encoded(writer.finish)
            except Exception:
                if held:
                    yield b",".join(held)  # the rows read before the failure are answered
                raise
        finally:
            await batches.aclose()  # the cursor is closed however the rows end
        entry = _part_entry(tail)
        if entry:
            held.append(entry)
        if held:
            yield b",".join(held)
        self.recorded(count, joined, truncated)


async def _streamed_answer(  # REQ-2399
    prepared: list,
    ctx: Any,
    state: Any,
    role_id: str,
    field_args: dict,  # noqa: ANN401
) -> Response:
    """A GraphQL answer over HTTP, never held whole (REQ-2399): each root field governed as a
    read that streams (``govern_graphql_stream``); a request the response cache keeps an answer
    for is streamed from that entry's parts, before any field is routed or its tables landed
    (REQ-1897); otherwise each root list's rows are read from its cursor, written by the field
    writer as they arrive and landed as a part (``PartsStore.land``), and once every part is
    landed -- the status and errors known -- the body is streamed from them and the answer kept
    (or its parts deleted) after it is sent. The scratch tables of a field that is not read are
    dropped however the answer ends (REQ-1986)."""
    fields: list[_StreamedField] = []
    try:
        return await _answer_of_parts(fields, prepared, ctx, state, role_id, field_args)
    except BaseException:
        for f in fields:
            f.drop_unread()
        raise


async def _answer_of_parts(  # REQ-2399
    fields: list[_StreamedField],
    prepared: list,
    ctx: Any,
    state: Any,
    role_id: str,
    field_args: dict,  # noqa: ANN401
) -> Response:
    """:func:`_streamed_answer`'s answer, each root field added to ``fields`` once governed."""
    from provisa.audit.provenance import read_from
    from provisa.cache.parts import (
        HELD_ANSWER_BYTES,
        ListRoot,
        Unanswered,
        answer_keep,
        answer_parts,
    )
    from provisa.pgwire._pipeline import (
        _response_cache_org_id,
        finalize_audit,
        govern_graphql_stream,
        graphql_part_keep,
    )

    before = raised()
    for compiled in prepared:
        plan = await govern_graphql_stream(
            compiled.pipeline_statement(),
            role_id,
            state=state,
            deliver=None,
            cache_hint=field_args["cache_hint"],
            steward_hint=field_args["steward_hint"],
            session_props=field_args["query_session_props"],
            compiled=compiled,
        )
        fields.append(_StreamedField(compiled, plan, ctx, state))
    observed = http_graphql.observed_request()
    if observed is not None:
        observed.fields = fields  # REQ-2404
    parts = await answer_parts(state, _response_cache_org_id(state), **_PART_SIZES)
    shape = _field_shape(prepared)

    def _keep() -> Any:  # noqa: ANN401 — a cache.parts.Keep or None
        return answer_keep([graphql_part_keep(f.plan, state) for f in fields], shape)

    # REQ-1897: the kept answer is looked for before any field is routed. A field the pipeline did
    # not hold for it (one that reads a row-level table by no key, REQ-1915) is routed already,
    # and may be refused: the answer is then looked for once every field is routed.
    held = all(f.plan.route_when_missed is not None for f in fields)
    keep = _keep() if held else None
    with _qs_mod.phase("query"):  # REQ-2441: the answer read from the cache is the query's
        kept = None if keep is None else await parts.kept(keep.key)
    if kept is None:
        for f in fields:
            await f.route()
        keep = _keep()
        if not held and keep is not None:
            with _qs_mod.phase("query"):
                kept = await parts.kept(keep.key)
    if kept is not None:
        for n, f in enumerate(fields):
            f.drop_unread()
            note_request_route("cache")  # REQ-074: the field is answered by the cache
            await finalize_audit(
                f.plan, 200, state, cache_hit=True, cache_entry=kept.cached, cache_statement=n
            )
        note_request_rows(kept.rows)  # REQ-074: the rows the kept answer holds
        annotate_request(db__row_count=kept.rows)  # REQ-1910
        # Answered under this request's root names: an alias reads the same answer (REQ-544).
        named = kept.named([c.root_field for c in prepared])
        if observed is not None:
            observed.hit = kept.cached  # REQ-2404
        return StreamedDocument(named.body(), headers=build_cache_headers(kept.cached))
    roots = []
    # REQ-2441: each root's read, and the rows landed before the body, are the query phase; the
    # rows read as the body is sent are its too (StreamedDocument.clock).
    with _qs_mod.phase("query"):
        for f in fields:
            note_request_route(cast(Route, f.plan.route).name.lower())  # REQ-074
            if f.compiled.is_aggregate or f.compiled.single_row:
                roots.append(await f.value())
            else:
                roots.append(ListRoot(f.compiled.root_field, f.rows()))
        try:
            # An answer the cache will not keep is held in the process while it fits in one
            # batch's room, and past it is sent as its cursor is read, never landed (REQ-2399:
            # flat memory, first byte without waiting for the cursor).
            landing = await parts.land(roots, held_bytes=HELD_ANSWER_BYTES if keep is None else 0)
        except Unanswered as exc:
            raise exc.error from exc.__cause__  # the request's answer, as a buffered answer's
    landing.rows = sum(f.rows_written for f in fields)
    landing.reads = [read_from(f.plan) for f in fields]  # REQ-1920: every root has been read
    # A warned answer (a to-one cut to its first row) is the request's, never kept as the
    # statements' answer: a hit would answer it without its warnings.
    if [w for w in raised() if w not in before]:
        keep = None

    async def _after(sent: bool) -> None:  # noqa: ARG001 -- Landing.finish reads its own sent
        # REQ-1910: every root's rows are written by now, those streamed straight through included.
        annotate_request(db__row_count=sum(f.rows_written for f in fields))
        try:
            await landing.finish(keep)
        finally:
            for f in fields:
                f.drop_unread()  # a root the body had not reached, its client gone

    return StreamedDocument(landing.body(), after=_after, headers=build_cache_headers(None))


def _graphql_encoded_field(compiled: Any, output_format: str) -> str:  # noqa: ANN401 — CompiledQuery
    """The field a root field's encoded answer is kept under beside its cached result (REQ-1867,
    ENCODED RESPONSES): everything that shapes the encoder's bytes -- the selection as the encoder
    reads it (each column's field name or alias, nesting, cardinality and JSON typing), the
    aggregate alias, the result limit and whether it answers one row."""
    from provisa.executor.json_encoders import plan_tuples

    return encoded.shape_field(
        "graphql",
        output_format,
        plan_tuples(compiled.columns),
        compiled.has_nodes,
        compiled.is_aggregate,
        compiled.is_group_by,
        compiled.agg_alias,
        compiled.result_limit,
        compiled.single_row,
    )


def _note_field_outcome(answer: Any) -> None:  # noqa: ANN401 — a FieldAnswer, a Response or None
    """Note one executed root field's rows on the request's audit outcome (REQ-074); its route,
    the cache's included, is noted where the pipeline decides it, in ``_execute_one_field``."""
    from provisa.executor.json_encoders import FieldAnswer

    if isinstance(answer, FieldAnswer) and answer.rows is not None:
        note_request_rows(answer.rows)


def _field_value(answer: Any) -> Any:  # noqa: ANN401 — a FieldAnswer, or None for a landed field
    """A root field's value in the response document: the encoder's JSON, embedded as its bytes."""
    from provisa.api.json_response import Fragment

    return None if answer is None else Fragment(answer.body)


def _without_root_fields(document, sels: list):
    """``document`` with the root selections ``sels`` removed: the table fields of a query that
    also holds command fields, for the compiled path, which knows no command field (REQ-205)."""
    from graphql.language.ast import DocumentNode, SelectionSetNode

    dropped = {id(sel) for sel in sels}
    definitions = []
    for defn in document.definitions:
        if isinstance(defn, OperationDefinitionNode):
            defn = copy.copy(defn)
            defn.selection_set = SelectionSetNode(
                selections=tuple(s for s in defn.selection_set.selections if id(s) not in dropped)
            )
        definitions.append(defn)
    return DocumentNode(definitions=tuple(definitions))


def _field_error(field: str, exc: ApiError) -> dict:
    """A root field's error in the GraphQL ``errors`` list: its message, the field's path, and the
    error's code and params under ``extensions`` (GraphQL spec, "Errors"). Its text and params are
    told as a client is told them (REQ-2087): the 200 passes the error-response middleware."""
    return {
        "message": client_text(str(exc.detail)),
        "path": [field],
        "extensions": {"code": exc.code, "params": client_value(exc.params)},
    }


async def _answer_mixed_fields(  # REQ-205
    document, command_sels: list, prepared: list, ctx, state, variables, role_id, field_args: dict
):
    """:func:`_answer_fields_in_order`, the agents the document calls sharing one budget
    (REQ-2478)."""
    from provisa.api.mcp.polly_helpers import one_budget

    with one_budget(state, role_id):
        return await _answer_fields_in_order(
            document, command_sels, prepared, ctx, state, variables, role_id, field_args
        )


async def _answer_fields_in_order(
    document, command_sels: list, prepared: list, ctx, state, variables, role_id, field_args: dict
):
    """A query holding read-command fields and table fields: each root field answered by its own
    path — the command call for a command field, the ONE compiled pipeline for a table field —
    and merged into one ``data`` object in document order. A field refused by name is null in
    ``data`` with its error in ``errors`` naming its path, and the other fields are still
    answered, as the GraphQL spec places field errors."""
    from graphql import FieldNode

    commands = {id(sel) for sel in command_sels}
    compiled_fields = iter(prepared)
    data: dict = {}
    errors: list[dict] = []
    redirects: dict = {}
    for defn in document.definitions:
        if not isinstance(defn, OperationDefinitionNode):
            continue
        for sel in defn.selection_set.selections:
            if not isinstance(sel, FieldNode):
                continue  # as compile_query and _split_action_fields: only a field is a root field
            if id(sel) in commands:
                name = sel.name.value
                try:
                    data[name] = await _execute_action_field(
                        name, sel, state, variables, ctx=ctx, role_id=role_id
                    )
                except ApiError as exc:
                    data[name] = None
                    errors.append(_field_error(name, exc))
                continue
            compiled = next(compiled_fields)
            try:
                root_field, field_rows, redirect_info, _cached = await _execute_one_field(
                    compiled, ctx, state, role_id, "json", **field_args
                )
            except ApiError as exc:
                data[compiled.root_field] = None
                errors.append(_field_error(compiled.root_field, exc))
                continue
            _note_field_outcome(field_rows)  # REQ-074: the request's audit row
            if redirect_info is not None:
                data[root_field] = None
                redirects[root_field] = redirect_info
            else:
                data[root_field] = _field_value(field_rows)
    response: dict = {"data": data}
    if errors:
        response["errors"] = errors
    if redirects:
        response["redirects"] = redirects
    return DocumentResponse(response, headers=build_cache_headers(None))


async def _handle_query(
    document,
    ctx,
    state,
    variables,
    role,
    output_format="json",
    role_id="org_admin",
    *,
    force_redirect=False,
    redirect_threshold=None,
    redirect_format=None,
    steward_hint: str | None = None,
    query_session_props: dict | None = None,
    cache_ttl: int | None,
    cache_opt_in: bool,
    debug_trace: bool,
    plan=None,
    plan_request=None,
    directives=None,
    streamed: bool = True,
):  # REQ-001, REQ-027, REQ-028, REQ-029, REQ-043, REQ-047, REQ-049, REQ-137, REQ-140, REQ-196
    """Handle a GraphQL query operation with content negotiation.

    Each root field is compiled here and then read through the ONE compiled pipeline
    (``_execute_one_field``); multiple root fields are executed one after another and merged.

    ``streamed`` (REQ-2399): a JSON answer is streamed from its landed parts; False for a caller
    that reads the document itself (``_entities``, answered in the router's shape).

    ``plan`` (REQ-1877): the request's kept compiled fields — compiling is skipped; governance is
    the pipeline's, kept there. ``plan_request`` keeps the fields this call compiles when there
    was none; ``directives`` is recorded with it.
    """
    # REQ-1174: cap execution wall-time at the tighter of this transport's request timeout
    # (REQ-1905: GraphQL's own value, else the default) and the role's max_query_time_ms (None →
    # the transport's only). Applied to every wait_for below.
    from provisa.compiler.limits import role_max_query_time_ms
    from provisa.core.limits import request_timeout_for, request_timeout_setting

    _transport_timeout = request_timeout_for("graphql")
    _rt_ms = role_max_query_time_ms(role)
    _role_timeout = (
        _transport_timeout if _rt_ms is None else min(_transport_timeout, _rt_ms / 1000.0)
    )
    observed = http_graphql.observed_request()
    if observed is not None:
        observed.limit_s = _role_timeout  # REQ-2404
    # What a timed-out request's error names (REQ-1905): the setting its timeout came from.
    _timeout_setting = (
        f"role {role_id!r} max_query_time_ms"
        if _rt_ms is not None and _rt_ms / 1000.0 < _transport_timeout
        else request_timeout_setting("graphql")
    )

    # A kept plan is never one with command fields (see where plans are recorded below).
    command_sels: list = []
    if plan is not None:
        prepared = plan.prepared_copies()
    elif selects_nothing(document):
        return JSONResponse(content={"data": {}}, headers=build_cache_headers(None))
    else:
        # REQ-1365: the meta domain's resolve(uri, as_of, as_recorded) dereferences a semantic
        # address through the one pipeline.
        from provisa.api.data.resolve import (
            AddressError,
            AddressNotFound,
            execute_resolve_fields,
            may_resolve,
            resolve_selections,
        )
        from provisa.compiler.schema_gen import resolve_field
        from provisa.core.request_context import require_current_org

        resolver = None
        if may_resolve(document):
            surface = role_surface(state, role_id)
            if surface is None:
                raise ApiError(
                    400,
                    "data.no_schema_available_for_role",
                    f"No schema available for role {role_id!r}",
                    role_id=role_id,
                )
            resolver = resolve_field(surface.schema)
        resolve_sels, other_names = (
            resolve_selections(document, resolver) if resolver is not None else ([], [])
        )
        if resolve_sels:
            if other_names:
                raise ApiError(
                    400,
                    "data.mixed_resolve_and_other_fields",
                    f"{resolver} cannot be combined with other root fields in one operation",
                )
            try:
                resolved = await execute_resolve_fields(
                    resolve_sels,
                    state,
                    role_id,
                    variables,
                    org_id=require_current_org(),
                )
            except AddressNotFound as exc:
                raise ApiError(404, "data.address_not_found", str(exc), reason=str(exc)) from exc
            except AddressError as exc:
                raise ApiError(400, "data.address_invalid", str(exc), reason=str(exc)) from exc
            return JSONResponse(content={"data": resolved}, headers=build_cache_headers(None))

        # REQ-205 (amended 2026-12-05): a command field of a query is a read field, answered by
        # the command call; it shares the document with table fields, each answered by its own
        # path and merged in document order (_answer_mixed_fields below).
        command_sels, regular_names = _split_action_fields(document, state)

        if command_sels and not regular_names:
            from provisa.api.mcp.polly_helpers import one_budget

            data = {}
            with one_budget(state, role_id):  # REQ-2478: the document's agents share one
                for sel in command_sels:
                    data[sel.name.value] = await _execute_action_field(
                        sel.name.value, sel, state, variables, ctx=ctx, role_id=role_id
                    )
            return JSONResponse(content={"data": data}, headers=build_cache_headers(None))

        # REQ-478: a sample the compiler cannot apply is the argument's fault, answered as a
        # GraphQL error naming it, never a server error.
        try:
            if command_sels:
                prepared = compile_query(
                    _without_root_fields(document, command_sels), ctx, variables
                )
                # Not recorded as a kept plan (REQ-1877): a plan holds compiled table fields
                # only, so a kept plan of this document would answer it without its command fields.
            else:
                if plan_request is None:
                    prepared = compile_query(document, ctx, variables)
                else:
                    prepared = plan_request.compiled(
                        directives, lambda: compile_query(document, ctx, variables)
                    )
        except SampleRefused as exc:
            raise GraphQLDocumentError([str(exc)]) from exc
        except NotAvailable as exc:
            # REQ-2426: what @skip left is a relationship left out for the reader alone.
            raise GraphQLDocumentError([exc.message]) from exc
        if not command_sels and not prepared:
            raise ApiError(400, "data.no_query_fields", "No query fields found")

    # REQ-1194/REQ-137: the X-Provisa-Redirect* headers and @redirect name a delivery, handled by
    # the pipeline like every transport's: forced, or, when they name a threshold, landed only
    # over it and inlined otherwise. REQ-029: a request threshold may only lower the operator's
    # (the platform's floor).
    from provisa.compiler.directives import CacheHint
    from provisa.executor.redirect import delivery_from_request

    delivery = delivery_from_request(
        force_redirect=force_redirect,
        redirect_format=redirect_format,
        threshold=redirect_threshold,
        role=role_id,
    )
    _cache_hint = CacheHint(
        opt_in=cache_opt_in,
        ttl=cache_ttl,
        debug_trace=debug_trace,
    )
    _field_args = {
        "delivery": delivery,
        "steward_hint": steward_hint,
        "query_session_props": query_session_props,
        "cache_hint": _cache_hint,
    }

    if command_sels:
        try:
            with request_deadline.within(_role_timeout) as deadline:
                async with request_deadline.timing_out(deadline):
                    return await _answer_mixed_fields(
                        document,
                        command_sels,
                        prepared,
                        ctx,
                        state,
                        variables,
                        role_id,
                        _field_args,
                    )
        except ReplicaBuilding as exc:
            raise ApiError(504, "data.replica_building", str(exc), replica=exc.replica)
        except asyncio.TimeoutError:
            raise ApiError(
                504,
                "data.query_timeout",
                f"graphql request timed out after {_role_timeout:g}s ({_timeout_setting})",
                timeout_s=f"{_role_timeout:g}",
                transport="graphql",
                setting=_timeout_setting,
            )

    # REQ-2399: a JSON answer is streamed, never held whole: each root list lands as a part as
    # its cursor is read, and the body streams from the parts. A redirect the request asks for is
    # the materialize stage's, and a file format the single field's below.
    if streamed and delivery is None and (len(prepared) > 1 or output_format == "json"):
        try:
            with request_deadline.within(_role_timeout) as deadline:
                async with request_deadline.timing_out(deadline):
                    return await _streamed_answer(prepared, ctx, state, role_id, _field_args)
        except ReplicaBuilding as exc:
            raise ApiError(504, "data.replica_building", str(exc), replica=exc.replica)
        except asyncio.TimeoutError:
            raise ApiError(
                504,
                "data.query_timeout",
                f"graphql request timed out after {_role_timeout:g}s ({_timeout_setting})",
                timeout_s=f"{_role_timeout:g}",
                transport="graphql",
                setting=_timeout_setting,
            )

    # --- Single root field: preserve existing behavior for binary formats ---
    if len(prepared) == 1:
        try:
            # The deadline is bound for the work, as on the multi-field path below: without it
            # nothing under this call knows how long the request may wait (REQ-1882).
            with request_deadline.within(_role_timeout) as deadline:
                async with request_deadline.timing_out(deadline):
                    root_field, field_rows, redirect_info, cached_entry = await _execute_one_field(
                        prepared[0], ctx, state, role_id, output_format, **_field_args
                    )
        except ReplicaBuilding as exc:
            # Not a slow query: the table's replica is still being built, and the message says so.
            raise ApiError(504, "data.replica_building", str(exc), replica=exc.replica)
        except asyncio.TimeoutError:
            raise ApiError(
                504,
                "data.query_timeout",
                f"graphql request timed out after {_role_timeout:g}s ({_timeout_setting})",
                timeout_s=f"{_role_timeout:g}",
                transport="graphql",
                setting=_timeout_setting,
            )
        _note_field_outcome(field_rows)  # REQ-074: the request's audit row
        if redirect_info is not None:
            return JSONResponse(content={"data": {root_field: None}, "redirect": redirect_info})
        # Binary format passthrough (parquet/arrow/csv single-field). An aggregate's answer is a
        # map ({aggregate, nodes}), not rows, and is answered in the envelope as rows are.
        if isinstance(field_rows, Response):
            return field_rows
        return DocumentResponse(
            {"data": {root_field: _field_value(field_rows)}},
            headers=build_cache_headers(cached_entry),
        )

    # --- Multiple root fields: execute one after another on this request's thread, merge ---
    # REQ-1882 (amended 2026-09-29): sequential, not asyncio.gather. The request runs on its own
    # thread, whose loop executes blocking work inline; concurrent sibling tasks there gain no
    # parallelism, and one blocked inline would starve a sibling holding an engine connection or
    # lock — the two-tasks-on-one-connection-loop deadlock. Parallelism is across requests.
    merged_data: dict = {}
    merged_redirects: dict = {}

    async def _execute_fields() -> list:
        return [
            # multi-field always answers JSON
            await _execute_one_field(compiled, ctx, state, role_id, "json", **_field_args)
            for compiled in prepared
        ]

    try:
        # The deadline watchdog cancels an in-flight blocking statement; wait_for alone cannot
        # fire while inline driver work holds the request thread (REQ-1882).
        with request_deadline.within(_role_timeout) as deadline:
            async with request_deadline.timing_out(deadline):
                results = await _execute_fields()
    except ReplicaBuilding as exc:
        # Not a slow query: the table's replica is still being built, and the message says so.
        raise ApiError(504, "data.replica_building", str(exc), replica=exc.replica)
    except asyncio.TimeoutError:
        raise ApiError(
            504,
            "data.query_timeout",
            f"graphql request timed out after {_role_timeout:g}s ({_timeout_setting})",
            timeout_s=f"{_role_timeout:g}",
            transport="graphql",
            setting=_timeout_setting,
        )

    for root_field, field_rows, redirect_info, cached_entry in results:
        _note_field_outcome(field_rows)  # REQ-074: the request's audit row
        if redirect_info is not None:
            merged_data[root_field] = None
            merged_redirects[root_field] = redirect_info
        else:
            merged_data[root_field] = _field_value(field_rows)

    response = {"data": merged_data}
    if merged_redirects:
        response["redirects"] = merged_redirects

    return DocumentResponse(response, headers=build_cache_headers(None))


@router.post("/touch/{table}", status_code=204)
async def touch_table(  # REQ-174
    table: str,
    request: Request,
    x_provisa_role: str | None = Header(None),
):
    """Emit a change event for a table without mutating any data (REQ-174).

    Useful for triggering downstream sinks or SSE subscribers when an external
    system has modified a table that Provisa tracks.
    """
    from provisa.api.app import state
    from provisa.kafka.change_events import emit_change_event

    # Find the table in config
    table_obj = next(
        (t for t in state.config.tables if t.table_name == table),
        None,
    )
    if table_obj is None:
        raise ApiError(404, "data.table_not_found", f"Table {table!r} not found", table=table)

    emit_change_event(table_obj.table_name, table_obj.source_id, "touch")
    return Response(status_code=204)


# Dev endpoints (compile, submit, proto, sql) have been moved to endpoint_dev.py
