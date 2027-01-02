# Copyright (c) 2026 Kenneth Stott
# Canary: 8b87946f-5300-4b32-9dad-a261b03987ba
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
#
# complexity-gate: allow-loc=1250 reason="REQ-392 exclude parameterized (native-filter) nodes from the schema-wide count sweep so one uncountable label no longer zeroes the whole panel; cypher_router.py breakup into per-stage modules is separately-tracked debt (already flagged by the gate)"

"""POST /query/cypher — Cypher query endpoint (Phase AU, REQ-345–353).

Five-stage pipeline:
  1. Cypher parser + translator → SQLGlot AST (physical refs)
  2. Graph type rewriter → CAST(ROW(...) AS JSON) for node/edge columns
  3. make_semantic_sql → semantic refs; apply_governance → RLS/masking/visibility
  4. rewrite_semantic_to_physical → catalog-qualified refs
  5. Federation executor → flat rows → assembler → typed response
"""

from __future__ import annotations

from provisa.api.engine_error_names import client_text, client_value
from provisa.api.role_surface import role_surface


# Requirements: REQ-345, REQ-346, REQ-347, REQ-348, REQ-349, REQ-350, REQ-351, REQ-352, REQ-353, REQ-392, REQ-398, REQ-778


from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
import logging
import time as _time
from typing import TYPE_CHECKING, Annotated, Any, Literal, TypeVar

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import Response

from provisa.api.json_response import AppJSONResponse as JSONResponse
from provisa.api.json_response import dumps, loads
from provisa.core.settings_catalog_responses import exact_decimals
from pydantic import BaseModel, BeforeValidator, model_validator
import sqlglot.expressions as exp

if TYPE_CHECKING:
    from provisa.gql.assembler import NumberTexts
    from provisa.gql.label_map import CypherLabelMap  # noqa: F401
    from provisa.api.app import AppState  # noqa: F401
    from provisa.compiler.sql_validator import ValidationViolation
    from provisa.core.database import Connection  # noqa: F401
    from provisa.gql.translator_types import CypherMistake  # noqa: F401
    from provisa.pgwire.governed_plan import ModelView

from provisa.core import request_deadline
from provisa.core.parameter_binding import ParameterBindingRefused, ParameterRequired
from provisa.api.errors import ApiError
from provisa.core.read_refusal import ReadRefused
from provisa.executor.result import QueryResult
from provisa.api.rest.registered_call import (
    _detect_procedure,  # noqa: F401 — re-exported for tests
    _handle_procedure,  # noqa: F401 — re-exported for tests
    intercept_precompile,
)
from provisa.compiler.naming import apply_cql_property as _cql_prop
from provisa.entities.served import junction_name


from provisa.executor import stats as _qs_mod
from provisa.cache import encoded
from provisa.cache.middleware import build_cache_headers
from provisa.core.statement_warnings import raised
from provisa.compiler.directives import (
    NO_CACHE_HINT,
    cache_hint_for,
    extract_directives_from_cypher_comments,
    request_cache_hint,
)
from provisa.api.rest.cypher_exec import (
    _build_label_map,
    _resolve_role_id,
)
from provisa.api.rest.cypher_plan import CypherTranslation, record_unserved_hop
from provisa.compiler.complexity import ComplexityLimitExceeded
from provisa.compiler.params import GUARD_OPTED_OUT
from provisa.gql.mistakes import UnservedHopRefused
from provisa.graph_analytics import node_numbers

_T = TypeVar("_T")
log = logging.getLogger(__name__)

router = APIRouter()


def _federation_error(exc: Exception) -> str:
    """Format execution errors without leaking the engine backend name."""
    import re as _re_mod

    from provisa.api.app import state

    _engine_name = state.federation_engine.name  # scrub bound engine name, not hardcoded

    def _scrub(s: str) -> str:
        return _re_mod.sub(
            rf"\b{_re_mod.escape(_engine_name)}\b", "the query engine", s, flags=_re_mod.IGNORECASE
        )

    # Structured engine query error (duck-typed, so no engine-specific exception import): any
    # driver error exposing type/name/message formats into the neutral FederationUserError shape.
    _fields = ("error_type", "error_name", "message")
    if all(hasattr(exc, a) for a in _fields):
        v = {a: getattr(exc, a) for a in _fields}
        parts = [
            f"type={v['error_type']}",
            f"name={v['error_name']}",
            f'message="{_scrub(str(v["message"]))}"',
        ]
        query_id = getattr(exc, "query_id", None)
        if query_id:
            parts.append(f"query_id={query_id}")
        return "FederationUserError(" + ", ".join(parts) + ")"
    return _scrub(str(exc))


def cypher_error(
    status: int,
    code: str,
    message: str,
    *,
    sql: str | None = None,
    violations: list[dict[str, str]] | None = None,
    **params: Any,
) -> JSONResponse:
    """An error of a graph surface over HTTP, in the app's ApiError body (REQ-1350): the English
    ``detail``, a stable ``code`` and its ``params``, so every client reads the reason the same
    way. ``sql`` is the statement that failed, where there is one; ``violations`` lists each
    access violation (``code``, ``message``) that ``detail`` joins."""
    content: dict[str, Any] = {"detail": message, "code": code, "params": params}
    if sql is not None:
        content["sql"] = sql
    if violations is not None:
        content["violations"] = violations
    return JSONResponse(status_code=status, content=content)


def mistake_error(exc: "CypherMistake") -> JSONResponse:
    """REQ-778: a mistake in the user's statement, refused before any engine ran it -- 400, its
    own code and params, its message in the user's terms."""
    return cypher_error(400, exc.code, str(exc), **exc.params)


def sql_shown_to(state: Any, role_id: str) -> bool:
    """Whether the role may read the SQL its statement compiled to: it holds query_development,
    as the physical SQL of every other surface asks (REQ-2155). The SQL holds the role's row rules
    and its masks."""
    from provisa.security.rights import Capability, has_capability

    role = state.roles.get(role_id)
    return role is not None and has_capability(role, Capability.QUERY_DEVELOPMENT)


def refuse_sql_unshown(state: Any, role_id: str) -> None:
    """Refuse (403) the stats of a statement to a role that may not read its SQL
    (:func:`sql_shown_to`): they show the physical SQL (REQ-2155). Asked before it runs."""
    from fastapi import HTTPException

    from provisa.security.rights import Capability, InsufficientRightsError

    if not sql_shown_to(state, role_id):
        said = InsufficientRightsError(role_id, Capability.QUERY_DEVELOPMENT)
        raise HTTPException(status_code=403, detail=str(said))


def _exec_error(status: int, exc: Exception, sql: str | None) -> JSONResponse:
    """Neutral execution-error response (scrubbed message, and the physical SQL where the role may
    read it)."""
    error = _federation_error(exc)
    return cypher_error(
        status, "cypher.execution_failed", f"Execution failed: {error}", sql=sql, error=error
    )


class CypherRequest(BaseModel):  # REQ-345
    query: str
    # REQ-352: the values of the query's parameters, by name without the ``$``: what every client
    # sends a query's values in, whatever its language or transport. None sent is none given.
    variables: Annotated[
        dict[str, Any], BeforeValidator(lambda sent: {} if sent is None else sent)
    ] = {}
    # "last" (the default): the query is one statement, as Neo4j takes it. "each": the query holds
    # statements separated by ";" (as Neo4j Browser's editor holds them), each run on its own in
    # order and answered by its own result or error; the parameters are shared.
    results: Literal["last", "each"] = "last"

    @model_validator(mode="before")
    @classmethod
    def _params_refused(cls, sent: Any) -> Any:
        """REQ-352: a request that sends its values as ``params`` is refused by name, never run
        without them."""
        if isinstance(sent, dict) and "params" in sent:
            said = "A Cypher query's parameters are sent as 'variables', not as 'params'."
            raise ApiError(400, "cypher.refused", said, reason=said)
        return sent


async def _call_block(
    call_body: Any,
    label_map: CypherLabelMap,
    params: dict[str, Any],
    state: AppState,
    role_id: str,
    surface: Any,
    view: ModelView,
) -> tuple[list[dict], dict, NumberTexts, frozenset[str]] | Response:
    """The rows and graph variables of one independent CALL block, with where a text of it is a
    number (REQ-778) and its node id columns (REQ-394), or its refusal: the block is
    checked, governed and run by the stages a statement of its own is, so a role is refused it
    under the same status, code and text, its denial recorded once, under the
    statement the client sent (``view.statement``)."""
    from provisa.compiler.params import entry_statement
    from provisa.compiler.sql_rewrite import make_semantic_sql
    from provisa.cypher.params import bind_params
    from provisa.executor.money_typing import money_rows, number_texts
    from provisa.gql.graph_rewriter import apply_graph_rewrites
    from provisa.gql.translator import cypher_to_sql

    try:
        sql_ast, ordered_params, graph_vars = cypher_to_sql(call_body, label_map, params)
        sql_ast = apply_graph_rewrites(sql_ast, graph_vars, label_map)
        # An unsupplied parameter is refused, never bound as NULL.
        bind_params(list(ordered_params), params)
        put = await node_numbers.put(  # REQ-394
            make_semantic_sql(sql_ast, surface.context),
            state,
            role_id,
            label_map,
            ordered_params,
            params,
        )
        semantic = put.tree
        values = bind_params(list(put.ordered_params), params)
    except UnservedHopRefused as refused:
        return await _unserved_hop(refused, view.statement, role_id, state)
    except (ApiError, ReadRefused):
        raise  # REQ-1350: a refusal by name is answered by the app's handler for it
    except Exception as exc:
        log.exception("Cypher multi-CALL translation failed")
        error = _federation_error(exc)
        return cypher_error(
            500, "cypher.execution_failed", f"Execution failed: {error}", error=error
        )
    refusal = await recorded_refusal(semantic, surface, view)
    if refusal is not None:
        return refusal
    plan = await _governed_plan(
        entry_statement(semantic, values, cypher=True),
        role_id,
        # A CALL block is one fragment of a composed result, never a cache entry of its own.
        cache_hint=NO_CACHE_HINT,
        sdl_joins=False,
    )
    if isinstance(plan, Response):
        return plan
    result = await _run_plan(plan, state, sql_shown=sql_shown_to(state, role_id))
    if isinstance(result, Response):
        return result
    # REQ-2171: a money column is its number, typed by the statement's result shape.
    rows = await money_rows(result, plan.result_shape)
    texts = await number_texts(result, plan.result_shape, label_map, surface.context.column_types)
    return rows, graph_vars, texts, put.columns


def _independent_blocks(ast: Any) -> list:
    """The CALL { } blocks of a statement that is nothing but independent blocks, each read as
    the statement it is on its own; empty for any other. Its RETURN, where it has one, names what
    several blocks return, as they return it: one that reads, orders, limits or matches on it is
    one statement over them (REQ-2168)."""
    from provisa.gql.expr_ast import Variable

    blocks = ast.call_subqueries
    if ast.pipeline or any(b.imported_vars for b in blocks):
        return []
    returned = ast.return_clause
    if returned is None:
        return blocks
    as_they_are = (
        len(blocks) > 1
        and not (returned.distinct or ast.order_by or ast.skip or ast.limit)
        and all(isinstance(i.expression, Variable) and not i.alias for i in returned.items)
        and [i.expression.name for i in returned.items] == [n for b in blocks for n in b.returned]
    )
    return blocks if as_they_are else []


async def _execute_multi_call(
    non_corr_calls: list,
    label_map: CypherLabelMap,
    body: CypherRequest,
    state: AppState,
    role_id: str,
    surface: Any,
    assemble_rows: Any,
    to_serializable: Any,
    view: ModelView,
    temp: Any,
) -> Response:
    """Execute independent (non-correlated) CALL subqueries and CROSS JOIN results. ``view``: the
    model as the request took it, under whose statement a refusal is recorded. ``temp``: the
    graph session ``label_map`` holds the objects of (REQ-2176)."""
    from provisa.ephemeral import seam
    from provisa.gql.assembler import NumberTexts, take_overrun

    all_rows: list[list[dict]] = []
    merged_graph_vars: dict = {}
    texts = NumberTexts()
    node_id_columns: frozenset[str] = frozenset()  # REQ-394
    for call_sq in non_corr_calls:
        block = await _call_block(
            call_sq.body, label_map, body.variables, state, role_id, surface, view
        )
        if isinstance(block, Response):
            return block
        rows_i, gvars_i, texts_i, ids_i = block
        node_id_columns |= ids_i
        # Each block says for itself whether a walk of it was cut: joined, one would hide another's.
        all_rows.append(take_overrun(rows_i))
        # Its nodes and relationships are the one label map's, whichever block they are of.
        texts = replace(texts_i, columns=texts.columns | texts_i.columns)
        merged_graph_vars.update(gvars_i)

    combined: list[dict] = [{}]
    for rs in all_rows:
        combined = [{**a, **b} for a in combined for b in (rs or [{}])]

    from provisa.executor.money_typing import (
        number_attributes,
        number_graph_values,
        number_properties,
    )

    numbered = number_properties(label_map, surface.context.number_columns)  # REQ-2171
    numbered_edges = number_attributes(label_map)
    try:
        assembled = assemble_rows(combined, merged_graph_vars)
        refusal = _number_refusal(assembled, texts)
        if refusal is not None:
            return refusal
        assembled = [number_graph_values(r, numbered, numbered_edges) for r in assembled]
    except Exception as exc:
        return cypher_error(
            500, "cypher.assembly_failed", f"Assembly failed: {exc}", error=str(exc)
        )
    try:
        columns = list(combined[0].keys()) if combined else []
        serializable_rows = [to_serializable(r) for r in assembled]
    except Exception as exc:
        log.exception("Cypher serialization failed")
        return cypher_error(
            500, "cypher.serialization_failed", f"Serialization failed: {exc}", error=str(exc)
        )
    # REQ-394: a node it returns and an id(n) of it are one number.
    serializable_rows = await seam.identified(serializable_rows, state, temp, label_map)
    serializable_rows = await node_numbers.numbered(serializable_rows, node_id_columns, state)
    return JSONResponse(
        content={"columns": columns, "rows": serializable_rows, "type": "cypher"},
        headers=build_cache_headers(None),  # REQ-536
    )


def _build_sql_from_ast(
    ast: Any,
    label_map: CypherLabelMap,
    body: CypherRequest,
    cypher_to_sql: Any,
    apply_graph_rewrites: Any,
    role_id: str,
    state: Any,
    *,
    expand: Any = None,
) -> tuple[Any, list, dict] | Response:
    """Stages 1-2: translate Cypher AST → SQL AST with graph rewrites. Returns (sql_tree, ordered_params, graph_vars) or error Response.
    ``expand`` puts the graph session's relations in place (REQ-2176, ``ephemeral.seam.expand``)."""
    try:
        sql_ast, ordered_params, graph_vars = cypher_to_sql(ast, label_map, body.variables)
    except Exception as exc:
        from provisa.gql.translator_types import CypherMistake
        from provisa.gql.translator_types import CypherCrossSourceError, CypherTranslateError

        if isinstance(exc, CypherMistake):
            return mistake_error(exc)
        if isinstance(exc, (CypherCrossSourceError, CypherTranslateError)):
            return cypher_error(400, "cypher.refused", str(exc), reason=str(exc))
        raise

    # REQ-2168: functions named by their Cypher command bindings, as the role may use them.
    from provisa.api.data.cypher_commands import expand_functions

    sql_ast = expand_functions(sql_ast, role_id, state)

    try:
        sql_ast = apply_graph_rewrites(sql_ast, graph_vars, label_map)
        if expand is not None:
            sql_ast = expand(sql_ast)
    except Exception as exc:
        log.exception("Cypher graph rewrite failed")
        return cypher_error(
            500, "cypher.rewrite_failed", f"Graph rewrite failed: {exc}", error=str(exc)
        )

    # REQ-913: the Cypher statement's comments ride on the tree as node comments, ahead of any the
    # translation put there, on the node a parse of them as leading line comments puts them on.
    if ast.comments:
        lead = _leading_node(sql_ast)
        lead.comments = [*ast.comments, *(lead.comments or [])]
    return sql_ast, ordered_params, graph_vars


def _leading_node(tree: Any) -> Any:
    """The node of ``tree`` that holds its first token, which SQLGlot's parser gives a statement's
    leading comments to: the WITH clause, else the left branch of a set operation, else the
    statement. No SQLGlot helper names it; its generator writes a node's comments at that node."""
    node = tree
    while True:
        with_ = node.args.get("with_")
        if with_ is not None:
            return with_
        if not isinstance(node, exp.SetOperation):
            return node
        node = node.this


async def _governed_plan(statement: Any, role_id: str, **route: Any) -> Any:
    """The Cypher read's plan, governed and routed by the one pipeline, or the failure as this
    transport answers it. A refusal by name -- the app's coded errors (ApiError: a row-level
    table read without a filter its source can apply, REQ-1915) and a read the deployment cannot
    answer now (ReadRefused) -- is answered by the app's own handler for it, with its own status
    and code, as on every other surface (REQ-1350); only what nothing names is a 500 here."""
    from provisa.pgwire._pipeline import _govern_and_route_compiled

    try:
        return await _govern_and_route_compiled(statement, role_id, **route)
    except (ComplexityLimitExceeded, ApiError, ReadRefused):
        raise  # REQ-1174 (413), REQ-1350, REQ-1915: answered by the app's handlers
    except PermissionError as exc:
        return cypher_error(403, "cypher.permission_denied", str(exc), reason=str(exc))
    except ParameterBindingRefused as exc:
        # REQ-1986: a condition that binds a parameter no value, or a read leaving a required one
        # without a value, under the refusal's own code.
        return cypher_error(400, exc.code, str(exc), **exc.params)
    except Exception as exc:
        log.exception("Cypher governance/routing failed")
        return cypher_error(
            500, "cypher.governance_failed", f"Governance failed: {exc}", error=str(exc)
        )


async def _run_plan(plan: Any, state: AppState, *, sql_shown: bool) -> QueryResult | Response:
    """Execute a governed Cypher plan through the one pipeline terminal (``_execute_plan``). The
    terminal lands what the plan reads, holds its live-read permits, reads and writes the response
    cache, runs the statement on its route and audits it; a failure is :func:`run_answered`'s."""
    from provisa.pgwire._pipeline import _execute_plan

    return await run_answered(plan, state, lambda: _execute_plan(plan, state), sql_shown=sql_shown)


async def run_answered(
    plan: Any, state: AppState, run: Callable[[], Awaitable[_T]], *, sql_shown: bool
) -> _T | Response:
    """What ``run`` makes of the governed ``plan``, run under this transport's request timeout
    (REQ-1905), or its failure answered the way a graph query over HTTP always has: the timeout as
    504, a lost connection as 503, a query error as 400, anything else as 500, each naming the SQL
    when ``sql_shown`` (:func:`sql_shown_to`)."""
    import asyncio as _asyncio

    from provisa.core.limits import request_timeout_for, request_timeout_setting
    from provisa.executor.json_encoders import EncoderFailed
    from provisa.pgwire._pipeline import require_governed_plan

    require_governed_plan(plan)  # REQ-1176: verify at the last moment, before the engine executes
    physical_sql = plan.physical_sql or plan.exec_sql or ""
    answered_sql = physical_sql if sql_shown else None
    _timeout = request_timeout_for("cypher_http")  # REQ-1905: this transport's own
    log.info("Cypher final SQL: %s", physical_sql)
    try:
        # REQ-1882: the deadline watchdog cancels an in-flight blocking statement at _timeout;
        # wait_for alone cannot fire while inline driver work holds the request thread.
        with request_deadline.within(_timeout) as deadline:
            async with request_deadline.timing_out(deadline):
                return await run()
    except _asyncio.TimeoutError:
        # REQ-1905: names the transport and the setting its timeout came from.
        setting = request_timeout_setting("cypher_http")
        return cypher_error(
            504,
            "data.query_timeout",
            f"cypher_http request timed out after {_timeout:g}s ({setting})",
            sql=answered_sql,
            timeout_s=f"{_timeout:g}",
            transport="cypher_http",
            setting=setting,
        )
    except (PermissionError, ReadRefused, ApiError, EncoderFailed):
        raise  # a refusal is answered by its own handler, not as an execution failure
    except OSError as exc:
        log.warning("Cypher execution: network error: %s", exc)
        return _exec_error(503, exc, answered_sql)
    except Exception as exc:
        # Engine driver errors are classified through the seam (no engine-specific exception
        # import): connection loss → 503, query error → 400. Then HTTP-transport failures → 503,
        # else an unexpected 500.
        refused = state.federation_engine.refusal_of(exc)
        if refused is not None:
            raise refused from exc  # REQ-778: said by name, by the ReadRefused handler
        kind = state.federation_engine.classify_error(exc)
        if kind == "connection":
            log.warning("Cypher execution: engine connection failed: %s", exc)
            return _exec_error(503, exc, answered_sql)
        if kind == "query":
            log.warning("Cypher execution: engine query error: %s", exc)
            # REQ-778: a statement the engine refused, after the translation took it: the
            # engine's own text, said as the engine's.
            error = _federation_error(exc)
            return cypher_error(
                400,
                "cypher.engine_refused",
                f"The engine refused the query: {error}",
                sql=answered_sql,
                error=error,
            )

        import httpx as _httpx

        if isinstance(
            exc,
            (
                _httpx.ConnectError,
                _httpx.NetworkError,
                _httpx.TimeoutException,
                _httpx.InvalidURL,
                _httpx.UnsupportedProtocol,
            ),
        ):
            log.warning("Cypher execution: HTTP network error: %s", exc)
            return _exec_error(503, exc, answered_sql)
        log.exception("Cypher execution failed: %s", physical_sql)
        return _exec_error(500, exc, answered_sql)


def access_violations(semantic: exp.Expr, surface: Any, view: ModelView) -> Response | None:
    """The 403 naming each access violation of a graph statement the role sent, or None: the
    validation every graph surface over HTTP runs before the pipeline (Cypher's, SPARQL's), by
    :func:`recorded_refusal`. ``view``: the model as the request took it for the statement, which
    the role is read from; a role removed since is refused as its governance is read."""
    from provisa.compiler.sql_validator import validate_sql
    from provisa.pgwire._pipeline import relationship_guard_bypassed
    from provisa.pgwire.governed_plan import role_governance

    state, role = view.state, view.role
    ctx = surface.context
    governance = role_governance(state, surface, view.role_id, view.statement)
    violations = validate_sql(
        semantic,
        ctx,
        governance,
        role,
        getattr(state, "tables", []),
        # REQ-264: the relationship guard is held by the pipeline for every graph surface
        # (provisa.pgwire._pipeline._govern_compiled), by the one bypass rule; here it is
        # decided by that same rule, never switched off for the surface.
        bypass_relationship_guard=relationship_guard_bypassed(
            role, state, statement_opts_out=GUARD_OPTED_OUT in semantic.meta
        ),
        bypass_uncovered_relationships=True,
    )
    return _violations_answer(violations) if violations else None


async def recorded_refusal(  # REQ-074, REQ-1386
    semantic: exp.Expr, surface: Any, view: ModelView
) -> Response | None:
    """:func:`access_violations`, its denial recorded: the one call by which a graph surface over
    HTTP answers a refusal of its own. A statement refused here never reaches the pipeline, which
    records the denial of each it refuses; this writes the same record: ``view.statement``, the
    text the client sent, and the tables ``semantic`` names."""
    from provisa.audit.pipeline import write_denial
    from provisa.pgwire.governed_plan import role_governance

    refusal = access_violations(semantic, surface, view)
    if refusal is not None:
        state, role_id, statement = view.state, view.role_id, view.statement
        governance = role_governance(state, surface, role_id, statement)
        await write_denial(statement, role_id, semantic, governance, state, language="cypher")
    return refusal


async def _unserved_hop(  # REQ-442, REQ-1386
    refused: UnservedHopRefused, statement: str, role_id: str, state: Any
) -> Response:
    """The 403 of a hop to a table the role is served no column of, its denial recorded under
    ``statement``, the text the client sent."""
    await record_unserved_hop(refused, statement, role_id, state)
    return _violations_answer(refused.violations)


def _violations_answer(violations: list[ValidationViolation]) -> Response:
    """The 403 naming each of a graph statement's access violations."""
    listed = [{"code": v.code, "message": client_value(v.message)} for v in violations]
    return cypher_error(
        403,
        "cypher.access_violations",
        # A statement of many parts repeats one violation in each: said once, and listed for each.
        "; ".join(dict.fromkeys(v["message"] for v in listed)),
        violations=listed,
        count=len(listed),
    )


def _dict_rows(result: QueryResult) -> list[dict]:
    return [dict(zip(result.column_names, row)) for row in result.rows]


def _answered_columns(result: QueryResult) -> list[str]:
    """The columns a read answers, rows or none (gql/assembler.answered_columns)."""
    from provisa.gql.assembler import answered_columns

    return answered_columns(list(result.column_names))


def _serialize_rows(
    rows: list[dict],
    graph_vars: dict,
    assemble_rows: Any,
    to_serializable: Any,
    columns_of_none: list[str],
    *,
    numbered: dict[str, frozenset[str]],
    numbered_edges: dict[str, frozenset[str]],
    texts: NumberTexts,
) -> tuple[list[str], list] | Response:
    """Assemble and serialize rows. Returns (columns, serializable_rows) or error Response;
    ``columns_of_none`` names the columns where there are no rows; ``numbered``, each node label's
    number-declared properties and ``numbered_edges`` each junction table's number-declared
    attributes (REQ-2171: written as numbers); ``texts``, where a text is a number
    (``money_typing.number_texts``)."""
    from provisa.executor.money_typing import number_graph_values

    try:
        assembled = assemble_rows(rows, graph_vars)
        refusal = _number_refusal(assembled, texts)
        if refusal is not None:
            return refusal
        assembled = [number_graph_values(r, numbered, numbered_edges) for r in assembled]
    except Exception as exc:
        return cypher_error(
            500, "cypher.assembly_failed", f"Assembly failed: {exc}", error=str(exc)
        )

    try:
        columns = list(rows[0].keys()) if rows else columns_of_none
        serializable_rows = [to_serializable(r) for r in assembled]
    except Exception as exc:
        log.exception("Cypher serialization failed")
        return cypher_error(
            500, "cypher.serialization_failed", f"Serialization failed: {exc}", error=str(exc)
        )
    return columns, serializable_rows


def _number_refusal(rows: list[dict], texts: NumberTexts) -> Response | None:
    """REQ-778: JSON has no Infinity or NaN (t.id / 0, log(0)): an answer of assembled ``rows``
    holding one is refused, naming the column, rather than failing as it is written."""
    from provisa.gql.assembler import non_finite, non_finite_message

    found = non_finite(rows, texts)
    if found is None:
        return None
    column, value = found
    return cypher_error(
        400,
        "cypher.non_finite_number",
        non_finite_message(column, value),
        column=column,
        value=value,
    )


def statement_stats(field: str, rows: int, physical_sql: str, t0: float) -> dict | None:
    """A graph statement's provisa_stats (X-Provisa-Stats: true): its execution since ``t0``
    recorded as one entry on the federation engine, beside what the pipeline recorded. Shared by
    the Cypher and SPARQL endpoints."""
    from provisa.api.app import state  # noqa: PLC0415

    _qs_mod.record(
        field=field,
        source=state.federation_engine.name,
        strategy="federated",
        elapsed_ms=(_time.perf_counter() - t0) * 1000,
        rows=rows,
        physical_sql=physical_sql,
    )
    qs = _qs_mod.current()
    return qs.to_dict() if qs is not None else None


async def _each_statement(
    body: CypherRequest, request: Request, x_provisa_stats: str | None
) -> Response:
    """The statements of ``body.query``, split as Neo4j Browser splits them
    (``split_cypher_statements``), each run on its own by this route -- its own governed run, in
    order -- and answered as it alone would be: ``{"results": [{statement, status, body}]}``. A
    statement that fails is its entry's error, with the status and body the app answers it with,
    and the statements after it still run."""

    from provisa.api import graph_session
    from provisa.api.app import state
    from provisa.api.error_answer import error_answer
    from provisa.api.rest import cypher_session
    from provisa.cypher.parser import split_cypher_statements

    from provisa.cypher.counters import counting_apart

    results: list[dict[str, Any]] = []
    for statement in split_cypher_statements(body.query):
        one = CypherRequest(query=statement, variables=body.variables)
        graph_session.begin()
        try:
            with counting_apart():
                answered = await cypher_session.settled(
                    await _answer(one, request, x_provisa_stats), state
                )
        except (
            Exception
        ) as exc:  # allow-ble: answered as this statement's error, by the app's own handler for it
            await graph_session.undo(state)
            failed = await error_answer(request, exc)
            if graph_session.MODEL_PART_KEPT in str(exc):
                # Beside the text: a client that words the error by its code says this too.
                failed["body"]["model_part_kept"] = True
            results.append({"statement": statement, **failed})
            continue
        results.append(
            {
                "statement": statement,
                "status": answered.status_code,
                "body": loads(bytes(answered.body)),
            }
        )
    return JSONResponse(content={"results": results})


@router.post("/data/cypher")
async def cypher_query(  # REQ-345, REQ-346, REQ-347, REQ-349, REQ-350, REQ-351, REQ-352
    body: CypherRequest,
    request: Request,
    query_id: str | None = Query(None),
    x_provisa_stats: str | None = Header(None),
    domains: Annotated[list[str] | None, Query()] = None,
) -> Response:
    """Execute a Cypher read or write query and return typed rows or affected_rows. A request
    runs in its principal's graph session (REQ-2176), and its answer says when it wrote to it.

    ``domains`` (repeated): the navbar domain filter's selection, which the explorer sends. Its
    statement's wildcards -- a node no label names, a hop no type names, a walk of no type --
    reach only those domains and the system domains (REQ-2376); what it names is governed by the
    role alone. A request sending none is narrowed by nothing."""
    from provisa.api import http_cypher
    from provisa.api.app import state
    from provisa.api.rest import cypher_session
    from provisa.security.selected_domains import wildcards_within

    observed = await http_cypher.observe(request)  # REQ-2404
    if query_id:
        return cypher_error(
            410,
            "cypher.query_id_removed",
            "execute-by-approved-query-id is removed; submit the Cypher query "
            "directly — access is governed by table/view and relationship rights",
        )

    from provisa.cypher.parser import writes_in

    with wildcards_within(None if domains is None else frozenset(domains)):
        if writes_in(body.query):
            async with cypher_session.statement(request, body.query) as held:
                response = await _answer(body, request, x_provisa_stats)
                if body.results != "each":
                    await cypher_session.settled(response, state)
            # Written back as the binding ends: only then does it say it wrote.
            response = cypher_session.answered(response, held)
        else:
            # A read refused on this worker's copy of the session is read again when another
            # worker's write had moved past it (REQ-2176); a read never changes the session.
            response = await cypher_session.read(
                request,
                lambda _held: _answer(body, request, x_provisa_stats),
                lambda answer: answer.status_code >= 400,
            )
    if observed is not None:
        await observed.keep(request, state, body, response)
    return response


class _SessionReadRefused(Exception):
    """A read or write the ephemeral layer made was answered by an error: its answer too."""

    def __init__(self, response: Response) -> None:
        super().__init__(response.status_code)
        self.response = response


async def _session_write(
    body: CypherRequest, request: Request, x_provisa_stats: str | None, state: Any
) -> Response | None:
    """REQ-2176: a statement of the principal's graph session the governing rule does not make wholly the
    governed write is done by the ephemeral layer (its governed parts through this route's own
    governed write); None for every other statement."""
    from provisa.api import graph_session
    from provisa.api.rest import cypher_session
    from provisa.compiler import temp_tables
    from provisa.cypher.counters import counting, standing
    from provisa.cypher.parser import CypherParseError
    from provisa.ephemeral import seam
    from provisa.ephemeral.judge import judging

    temp = temp_tables.current()
    if temp is None:
        return None
    role_id = _resolve_role_id(request, state)
    surface = role_surface(state, role_id)
    if surface is None:
        return cypher_error(
            503, "data.no_schema_for_role", f"No schema for role '{role_id}'", role_id=role_id
        )

    #: The answer of each read made for the statement, in order: a write followed by reads
    #: answers with its rest's, the last read made (ephemeral.then).
    reads: list[dict] = []

    async def run(statement: str, values: dict) -> dict:
        answer = await _answer(
            CypherRequest(query=statement, variables=values),
            request,
            x_provisa_stats,
            internal=True,
            written_by=body.query,
        )
        if answer.status_code != 200:
            raise _SessionReadRefused(answer)
        content = loads(bytes(answer.body))
        if isinstance(answer, RowsAnswer):
            content["columns"], content["rows"] = answer.columns, answer.rows
        return content

    async def run_read(statement: str, values: dict) -> list[dict]:
        content = await run(statement, values)
        if not judging():  # a read only judged answers nothing
            reads.append(content)
        return [
            dict(zip(content["columns"], r)) if not isinstance(r, dict) else r
            for r in content["rows"]
        ]

    #: Whether model data was written, which stays written if the statement then fails.
    model_written = False

    async def run_write(statement: str, values: dict) -> None:
        nonlocal model_written
        before = standing()
        await run(statement, values)
        model_written = model_written or (not judging() and standing() != before)

    model_map = _build_label_map(surface.context, role_id, state, body.query)
    try:
        with counting() as counted:
            made = await graph_session.write(
                body.query,
                body.variables,
                model_map,
                temp,
                state,
                run_read,
                run_write,
            )
    except _SessionReadRefused as refused:
        if model_written:
            return cypher_session.model_part_said(refused.response)
        return refused.response
    except CypherParseError as exc:
        return cypher_error(400, "cypher.refused", str(exc), reason=str(exc))
    if made is None:
        return None
    # A write followed by reads answers with the rest's rows (REQ-2176), as a read answers them:
    # each row keyed by the names returned, and the columns drawn as the rest's read draws them.
    columns, rows = await seam.rows_of(made, state, temp, model_map)
    return JSONResponse(
        content={
            "type": "cypher",
            "columns": columns,
            "rows": [dict(zip(columns, row, strict=True)) for row in rows],
            **_drawn_of(body.query, columns, reads),
            **_counters(counted, body.query),
        }
    )


def _drawn_of(statement: str, columns: list[str], reads: list[dict]) -> dict[str, Any]:
    """The ``graph_columns`` of a session write's answer of ``columns``: none drawn for a write
    that answers no columns, nor for an index ``statement``, whose listing (SHOW INDEXES) reads
    no node or relationship; else its rest's, the last read the write made (ephemeral.then), as
    that read answers them -- a read whose answer names none (a CALL's) draws nothing, and the
    write's answer names none either."""
    from provisa.ephemeral.indexes import is_index_statement

    if not columns or is_index_statement(statement):
        return {"graph_columns": {}}
    assert reads, "a session write answering columns answers its rest's read"
    rest = reads[-1]
    if "graph_columns" not in rest:
        return {}
    drawn = rest["graph_columns"]
    assert set(drawn) <= set(columns), (drawn, columns)
    return {"graph_columns": drawn}


def _counters(counted: Any, statement: str) -> dict[str, Any]:
    """A write's answer's ``counters``: the Bolt summary's ``stats`` (provisa.cypher.counters),
    so both surfaces agree. A count that could not be made is no counters, and a warning."""
    from provisa.core.statement_warnings import warn
    from provisa.cypher.counters import count_unknown_warning

    if counted.unknown:
        for reason in counted.unknown:
            warn(count_unknown_warning(statement, reason))
        return {}
    return {"counters": counted.stats()}


async def _answer(
    body: CypherRequest,
    request: Request,
    x_provisa_stats: str | None,
    *,
    internal: bool = False,
    written_by: str | None = None,
) -> Response:
    """The answer to one Cypher request, in the graph session bound for it. ``internal``
    is a statement the ephemeral layer makes of its own: done as the governed statement it is,
    and its nodes keep their graph identities. ``written_by``: as on :func:`planned_read`."""
    from provisa.api.app import state

    if (x_provisa_stats or "").lower() == "true":
        refuse_sql_unshown(state, _resolve_role_id(request, state))

    if body.results == "each":
        return await _each_statement(body, request, x_provisa_stats)

    if not internal:
        _made = await _session_write(body, request, x_provisa_stats, state)
        if _made is not None:
            return _made

    # --- Write path (REQ-670): CREATE / DELETE / UPDATE ---
    from provisa.cypher.write_translator import (  # noqa: PLC0415
        CypherWriteParseError as _CWPE,
        parse_cypher_write as _pwc,
    )

    _write_ast = None
    try:
        _write_ast = _pwc(body.query)
    except _CWPE:
        pass  # not a write query; fall through to read path

    if _write_ast is not None:
        from provisa.api.rest.graph_write import CypherReads, run_graph_writes, write_refusal

        _role_id = _resolve_role_id(request, state)
        _ctx = state.contexts.get(_role_id)
        if _ctx is None:
            return cypher_error(
                503, "data.no_schema_for_role", f"No schema for role '{_role_id}'", role_id=_role_id
            )
        # A relationship's ends and a RETURN are read as this route reads any query.
        sent = body.query if written_by is None else written_by
        _reads = CypherReads(request, x_provisa_stats, sent)
        try:
            # ONE write path (REQ-2074): the translated statements go through the pipeline every
            # other surface's write goes through. The request's parameters are bound into the
            # statement (``$name`` → ``$k``), so the admission's new-row check and the source see
            # the values, never their names.
            done = await run_graph_writes(
                [_write_ast],
                _build_label_map(_ctx, _role_id, state, sent),
                _role_id,
                state,
                body.variables,
                _reads,
            )
        except Exception as exc:  # allow-ble: request boundary — a refusal, or a source or driver error of any type, is this write's outcome, answered by write_refusal
            return write_refusal(exc, "cypher")
        if _write_ast.returns:
            # The RETURN, read of the node the write created, with what the write did.
            returned = _reads.answered[-1]
            content = loads(bytes(returned.body))
            content.update(_counters(done.counted, body.query))
            headers = {k: v for k, v in returned.headers.items() if k.lower() != "content-length"}
            return JSONResponse(content=content, status_code=returned.status_code, headers=headers)

        # The steps after a write (cache, views, change events, sinks, hot copy) ran at the
        # pipeline's terminal (pgwire._pipeline._after_write), as on every surface.
        return JSONResponse(
            content={
                "affected_rows": done.affected,
                "type": "cypher",
                **_counters(done.counted, body.query),
            }
        )

    planned = await planned_read(body, request, written_by=written_by)
    if isinstance(planned, Response):
        return planned
    return await _answered_read(
        planned,
        body,
        x_provisa_stats,
        state,
        internal=internal,
        for_write=written_by is not None,
        sql_shown=sql_shown_to(state, _resolve_role_id(request, state)),
    )


class RowsAnswer(Response):
    """A read the product makes for a write: its answer, and the values it was written from, which
    the write takes -- a decimal's exact digits, whatever form the answer gives it (REQ-2171)."""

    def __init__(self, columns: list[str], rows: list, **kwargs: Any) -> None:  # noqa: ANN401 — Response kwargs
        self.columns = columns
        self.rows = rows
        super().__init__(**kwargs)


@dataclass(frozen=True)
class PlannedRead:
    """A Cypher read as the pipeline planned it, with what its answer is assembled from."""

    plan: Any
    graph_vars: Any
    drawn: Any
    involved: bool
    label_map: Any
    temp: Any
    #: REQ-2171: the role's number-declared registered columns (CompilationContext.number_columns),
    #: by which a returned node's money properties are written as numbers.
    number_columns: frozenset[tuple[int, str]]
    #: REQ-2426: the relationships left out for the reader (CypherTranslation.left_out).
    left_out: tuple[Any, ...] = ()
    #: REQ-394: the returned columns that hold node ids (CypherTranslation.node_ids).
    node_ids: frozenset[str] = frozenset()
    #: REQ-778: the role's registered columns' types (CompilationContext.column_types), by which a
    #: number JSON cannot carry is told from a text inside a returned node.
    column_types: Mapping[tuple[int, str], str] = field(kw_only=True)
    #: REQ-2404: the translation, when every request like it is given the same one; None for one
    #: made for this request alone, whose read the compiled adapter is not given.
    shared: CypherTranslation | None = None


async def planned_read(  # REQ-345, REQ-2222
    body: CypherRequest,
    request: Request,
    *,
    explain: bool | None = None,
    written_by: str | None = None,
    row_bound: int | None = None,
) -> PlannedRead | Response:
    """A Cypher read, translated and handed to the one pipeline, or the refusal as this transport
    answers it. Its one lowering: the route runs the plan, and an EXPLAIN stops here (REQ-2222).

    ``explain``: as on ``_govern_and_route_compiled``. Nothing runs for an EXPLAIN: the statements
    that do their work while they are translated (a registered CALL, a composed command, CALL
    blocks with no MATCH) are refused by name rather than performed.

    ``written_by``: the client's statement, where ``body`` is a read the product makes for it (a
    write's reads of what it matches and returns); None: ``body`` is the client's own. A refusal
    is recorded under the statement the client sent (REQ-1386).

    ``row_bound``: the most rows the read is asked for, whatever the role's own cap, and its rows
    are answered inline (the Neo4j export's read, REQ-713); None: the role's cap alone.
    """
    from provisa.api.app import state

    sent = body.query if written_by is None else written_by

    try:
        from provisa.cypher.parser import parse_cypher, CypherParseError
        from provisa.gql.translator import translate_cypher
        from provisa.gql.graph_rewriter import apply_graph_rewrites
        from provisa.cypher.params import collect_param_names, bind_params, CypherParamError
        from provisa.gql.assembler import assemble_rows, to_serializable
        from provisa.compiler.sql_rewrite import make_semantic_sql
    except Exception as exc:
        log.exception("Cypher imports failed")
        return cypher_error(500, "cypher.import_failed", f"Import failed: {exc}", error=str(exc))

    role_id = _resolve_role_id(request, state)
    surface = role_surface(state, role_id)  # one snapshot: context and row filters of one build
    if surface is None:
        return cypher_error(
            503, "data.no_schema_for_role", f"No schema for role '{role_id}'", role_id=role_id
        )
    ctx = surface.context

    # REQ-2176: a read while the graph session holds ephemeral objects compiles over the
    # session's overlay of the model, and is never kept: its answer is the session's own.
    from provisa.compiler import temp_tables
    from provisa.ephemeral import read as ephemeral_read
    from provisa.ephemeral import seam

    temp = temp_tables.current()
    involved = ephemeral_read.involved(temp)
    from provisa.api.rest.cypher_plan import GraphModel, TranslationRequest

    # The role as this request reads it, taken once: one removed later is read nowhere else.
    view = GraphModel(state, role_id, ctx, sent, surface)
    model_map = _build_label_map(ctx, role_id, state, sent, view)
    label_map = seam.label_map(model_map, temp)

    if explain is None:
        _pre = await intercept_precompile(body, state, role_id, model_map)  # procs, REQ-872 CALLs
        if _pre is not None:
            return _pre

    # Stage 4 (its delivery): REQ-1194: a redirect the request forces (X-Provisa-Redirect*), landed
    # by the pipeline's materialize stage; else REQ-1224's threshold decides (a buffered
    # transport), when the operator has enabled it. A header that cannot be read is refused (400)
    # here.
    from provisa.api.redirect_headers import delivery_from_headers

    delivery = (
        None
        if explain is not None or row_bound is not None
        else delivery_from_headers(request.headers, role_id)
    )
    landed = delivery is not None and not delivery.over_threshold

    # REQ-1877: a read this role already translated and was admitted for under this schema
    # generation is not parsed, translated or validated again — only its values are bound.
    kept = TranslationRequest(
        state,
        role_id,
        context=ctx,
        # REQ-394: a file's node ids are the engine's own column, never numbered as an answer's.
        surface="http-landed" if landed else "http",
        domain_access=view.role.get("domain_access"),
        cypher=body.query,
        params=body.variables,
        sent=sent,
    )

    shared = not involved  # one found kept is, and translate() says of the one it makes

    # REQ-2404: the translation and whether it is one to keep, or what answers in its place: a
    # refusal, or the independent CALL blocks to run.
    async def translate(
        query_text: str, params: dict
    ) -> tuple[CypherTranslation | Response | list, bool]:
        # Stage 1: Parse
        from provisa.gql.translator_types import CypherMistake

        try:
            ast = parse_cypher(query_text, label_map)
        except CypherMistake as exc:
            return mistake_error(exc), False
        except CypherParseError as exc:
            return cypher_error(400, "cypher.refused", str(exc), reason=str(exc)), False

        # Validate and bind params
        param_names = collect_param_names(query_text)
        try:
            bind_params(param_names, params)
        except CypherParamError as exc:
            return cypher_error(400, "cypher.refused", str(exc), reason=str(exc)), False

        # Multi-CALL pattern: independent (non-correlated) CALL blocks and nothing else.
        blocks = _independent_blocks(ast)
        if blocks:
            if explain is not None:
                return _not_explainable("independent CALL blocks run one statement each"), False
            if row_bound is not None:
                why = "Independent CALL blocks run one statement each: export each on its own"
                return cypher_error(400, "cypher.export_call_blocks", why), False
            return blocks, False

        # Stages 1-2: Translate + graph rewrites
        # REQ-2426: the relationships the translation leaves out for the reader, which the kept
        # translation records.
        left_out: list[Any] = []

        def translating(ast: Any, label_map: Any, params: dict) -> tuple[Any, list, dict]:
            sql_ast, ordered, graph_vars, found = translate_cypher(ast, label_map, params)
            left_out[:] = found
            return sql_ast, ordered, graph_vars

        try:
            _sql_result = _build_sql_from_ast(
                ast,
                label_map,
                body.model_copy(update={"variables": params}),
                translating,
                apply_graph_rewrites,
                role_id,
                state,
                expand=lambda sql_ast: seam.expand(sql_ast, label_map, model_map, temp),
            )
        except UnservedHopRefused as refused:
            return await _unserved_hop(refused, sent, role_id, state), False
        if isinstance(_sql_result, Response):
            return _sql_result, False
        sql_tree, ordered_params, graph_vars = _sql_result

        # Stage 3: Semantic conversion + access validation (transport responsibility). REQ-913:
        # the semantic statement stays the translator's tree, which the pipeline governs as it is.
        semantic = make_semantic_sql(sql_tree, ctx)
        # REQ-2168: a command composed in the statement runs now, as the role, and its rows take
        # its place. Its argument values are in the statement, so it is never kept.
        from provisa.api.data.cypher_commands import calls_commands, put_command_rows

        composed = calls_commands(semantic)
        if composed and explain is not None:
            why = "a composed command runs while the statement is translated"
            return _not_explainable(why), False
        if composed:
            semantic = await put_command_rows(
                semantic, role_id, state, [params.get(p) for p in ordered_params]
            )
        # REQ-394: id(n), the number every graph client knows the node by.
        put = await node_numbers.put(
            semantic,
            state,
            role_id,
            label_map,
            ordered_params,
            params,
            landed=landed,
            reads=explain is None,
        )
        _refusal = await recorded_refusal(put.tree, surface, view)
        if _refusal is not None:
            return _refusal, False

        nonlocal shared
        shared = put.kept and not composed
        made = CypherTranslation(
            semantic=put.tree,
            ordered_params=put.ordered_params,
            param_names=tuple(param_names),
            graph_vars=graph_vars,
            left_out=tuple(left_out),  # REQ-2426
            node_ids=put.columns,
        )
        return made, shared

    translation = (
        (await translate(body.query, body.variables))[0]
        if involved
        else await kept.planned(translate)
    )
    if isinstance(translation, Response):
        return translation
    if isinstance(translation, list):
        return await _execute_multi_call(
            translation,
            label_map,
            body,
            state,
            role_id,
            surface,
            assemble_rows,
            to_serializable,
            view,
            temp,
        )

    if row_bound is not None:
        from provisa.compiler.stage2 import apply_row_cap

        # The kept translation is shared: the bound is put on a copy of its tree.
        translation = replace(
            translation, semantic=apply_row_cap(translation.semantic.copy(), row_bound)
        )
        shared = False

    graph_vars = translation.graph_vars
    from provisa.api.rest.cypher_drawing import graph_columns

    # A read that returns nodes, relationships or paths is drawn: answered inline, never delivered
    # to a file -- the redirect threshold is a rule for rows. The row limits apply as to any read.
    drawn = graph_columns(graph_vars)
    try:
        resolved_params = translation.bind(body.variables)
    except CypherParamError as exc:
        return cypher_error(400, "cypher.refused", str(exc), reason=str(exc))

    # Stage 4: Pipeline (governance + routing)
    # A drawing, and a read whose node ids are numbered as it is answered (REQ-394), are answered
    # inline: a threshold, the request's own included, is a rule for rows.
    inline = bool(drawn or translation.node_ids)
    if inline and not landed:
        delivery = None
    # REQ-544: the request's `// @provisa cache` opt-in, its x-provisa-cache headers and its
    # Cache-Control header; two that disagree are refused (400), naming them.
    try:
        cache_hint = request_cache_hint(cache_hint_for("cypher", body.query), request.headers)
    except ValueError as exc:
        return cypher_error(400, "cypher.refused", str(exc), reason=str(exc))
    plan = await _governed_plan(
        translation.statement(resolved_params),
        role_id,
        deliver=delivery,
        buffered=not inline and explain is None,
        cache_hint=cache_hint,
        # REQ-030: the statement's own `// @provisa route=...` comment.
        steward_hint=extract_directives_from_cypher_comments(body.query).steward_hint,
        # REQ-1897: an opted-in read is looked up in the response cache before it is routed.
        serve_cached=explain is None,
        sdl_joins=False,
        explain=explain,
    )
    if isinstance(plan, Response):
        return plan
    return PlannedRead(
        plan,
        graph_vars,
        drawn,
        involved,
        label_map,
        temp,
        frozenset(ctx.number_columns),
        translation.left_out,
        translation.node_ids,
        column_types=ctx.column_types,
        shared=translation if shared else None,
    )


def _not_explainable(why: str) -> Response:
    return cypher_error(400, "cypher.not_explainable", f"EXPLAIN cannot describe this: {why}")


async def _answered_read(
    planned: PlannedRead,
    body: CypherRequest,
    x_provisa_stats: str | None,
    state: Any,
    *,
    internal: bool,
    for_write: bool,
    sql_shown: bool,
) -> Response:
    """Stage 5 of a read: the planned statement run and its rows answered; ``for_write``, with the
    values themselves (:class:`RowsAnswer`); a failure names its SQL when ``sql_shown``."""
    from provisa.api import http_cypher

    plan, drawn = planned.plan, planned.drawn

    stats_enabled = (x_provisa_stats or "").lower() == "true"
    if stats_enabled:
        _qs_mod.begin()
    _t0 = _time.perf_counter()

    # Stage 5: Execute, through the one pipeline terminal: a response-cache HIT (answered before
    # routing, REQ-1897), the landing of what the plan reads (REQ-1661/REQ-1865), its live-read
    # permits (REQ-1909), the statement on its route with the API stage's fetches already in it,
    # the cache write and the audit row (REQ-074/REQ-1386) are all the terminal's.
    if plan.span_attrs is not None:
        # The statement span names the Cypher the caller sent, not the SQL it became (the ops
        # `queries` report reads it).
        plan.span_attrs["provisa.query_text"] = body.query
    _executed = await _run_plan(plan, state, sql_shown=sql_shown)
    if isinstance(_executed, Response):
        return _executed
    if _executed.redirect is not None:
        # Landed in the results store: no row crossed the wire, the handle names where it is.
        return JSONResponse(
            content={"type": "cypher", "columns": [], "rows": [], "redirect": _executed.redirect}
        )
    physical_sql = plan.physical_sql or plan.exec_sql or ""
    # REQ-1867 (ENCODED RESPONSES): a hit answers the columns and rows kept beside its entry for
    # this statement; one not yet kept is answered from the Arrow entry below and kept.
    entry = _executed.cache_entry
    exact = exact_decimals()  # REQ-2171: the form a decimal has in this answer
    encoded_field = None
    kept = None
    answered = None
    if entry is not None and not for_write:
        encoded_field = encoded.shape_field(
            "cypher_http", body.query, sorted(body.variables.items()), internal, drawn, exact
        )
        kept = await encoded.served(state, entry, encoded_field)
    observed = http_cypher.observed_request()  # REQ-2404
    if observed is not None and not internal and not for_write:
        observed.read(planned, _executed, encoded_field)
    if kept is None:
        raised_before = raised()
        answered = await _answered_rows(_executed, planned, internal, state)
        if isinstance(answered, Response):
            return answered
        kept = encoded.Encoded(
            (dumps(answered[0]), dumps(answered[1], exact_decimals=exact)),
            {"rows": len(answered[1])},
            encoded.warnings_since(raised_before),
        )
        if encoded_field is not None:
            assert entry is not None
            await encoded.keep(state, entry, encoded_field, kept)
    columns_json, rows_json = kept.parts
    stats = (
        statement_stats("cypher", kept.facts["rows"], physical_sql, _t0) if stats_enabled else None
    )
    content = b'{"columns":' + columns_json + b',"rows":' + rows_json
    if stats is not None:
        content += b',"provisa_stats":' + dumps(stats)
    content += b',"type":"cypher","graph_columns":' + dumps(drawn) + b"}"
    # REQ-536: HIT (with the entry's age) when the rows came from the response cache, else MISS.
    headers = build_cache_headers(_executed.cache_entry)
    if for_write:
        assert answered is not None, "a read for a write is answered from its rows"
        return RowsAnswer(
            *answered, content=content, media_type="application/json", headers=headers
        )
    return Response(content=content, media_type="application/json", headers=headers)


async def _answered_rows(
    _executed: Any, planned: PlannedRead, internal: bool, state: Any
) -> tuple[list[str], list] | Response:
    """A read's columns and rows as it answers them: assembled, serialized and with its nodes and
    relationships registered under their stable ids."""
    from provisa.ephemeral import seam
    from provisa.gql.assembler import assemble_rows, take_overrun, to_serializable

    from provisa.executor.money_typing import (
        money_rows,
        number_attributes,
        number_properties,
        number_texts,
    )

    graph_vars = planned.graph_vars
    label_map, temp = planned.label_map, planned.temp
    # REQ-2171: a money column is its number, typed by the statement's result shape.
    rows = take_overrun(await money_rows(_executed, planned.plan.result_shape))

    # Assemble & serialize
    _ser_result = _serialize_rows(
        rows,
        graph_vars,
        assemble_rows,
        to_serializable,
        _answered_columns(_executed),
        numbered=number_properties(label_map, planned.number_columns),
        numbered_edges=number_attributes(label_map),
        texts=await number_texts(
            _executed, planned.plan.result_shape, label_map, planned.column_types
        ),
    )
    if isinstance(_ser_result, Response):
        return _ser_result
    columns, serializable_rows = _ser_result

    if not internal:
        serializable_rows = await seam.identified(serializable_rows, state, temp, label_map)
    serializable_rows = await node_numbers.numbered(serializable_rows, planned.node_ids, state)
    return columns, serializable_rows


def _with_withdrawn(state: Any, role_id: str, surface: Any) -> tuple[Any, frozenset[int], set]:
    """REQ-1921: the role's label map with the withdrawn tables it may preview (table
    registration reaching their domains) and their withdrawn relationships, built for this one
    answer and kept nowhere; with the ids of those tables and the names of the junctions among
    them. No context a statement is compiled in holds them."""
    from provisa.api.app_loaders import schema_input_with_withdrawn
    from provisa.compiler.context import build_context
    from provisa.gql.label_map import CypherLabelMap
    from provisa.security.rights import effective_domain_access_role, registers_tables_in

    inputs = state.role_build_inputs
    role = state.roles[role_id]
    shown = [
        t
        for t in inputs["withdrawn_tables"]
        if registers_tables_in(role, state.roles, t["domain_id"])
    ]
    shown_ids = frozenset(t["id"] for t in shown)
    served_ids = {t["id"] for t in inputs["tables"]}
    edges = [
        r
        for r in inputs["withdrawn_relationships"]
        if all(
            t in shown_ids or t in served_ids
            for t in (r["source_table_id"], r["target_table_id"], r["via_table_id"])
            if t is not None
        )
    ]
    if not shown:
        return _build_label_map(surface.context, role_id, state), shown_ids, set()
    from dataclasses import replace

    si = schema_input_with_withdrawn(state, role, shown)
    si = replace(si, relationships=[*si.relationships, *edges])
    cache = state.schema_build_cache
    label_map = CypherLabelMap.from_schema(
        build_context(si),
        domain_access=effective_domain_access_role(role_id, state.roles)["domain_access"],
        all_tables=[*cache.get("tables", []), *shown],
    )
    return label_map, shown_ids, {t["table_name"] for t in shown}


@router.get("/data/graph-schema")
async def graph_schema(  # REQ-392, REQ-398, REQ-2376
    request: Request,
    include_withdrawn: bool = False,
    domains: Annotated[list[str] | None, Query()] = None,
) -> JSONResponse:
    """Return node labels and relationship types for the current role. REQ-1921: a withdrawn
    table and its relationships are left out; ``include_withdrawn`` returns them, marked
    withdrawn, to a role that may preview them (table registration reaching their domains).

    ``domains`` (repeated): the navbar domain filter's selection. A schema listing is a wildcard,
    so it lists only those domains' labels, relationships, tables and commands and the system
    domains' (REQ-2376); a request sending none is narrowed by nothing."""
    from provisa.security.selected_domains import wildcards_within

    with wildcards_within(None if domains is None else frozenset(domains)):
        return _graph_schema(request, include_withdrawn)


def _graph_schema(request: Request, include_withdrawn: bool) -> JSONResponse:
    """:func:`graph_schema`'s answer, within the bound wildcard selection."""
    from provisa.api.app import state

    from provisa.api.role_surface import role_surface
    from provisa.security.rights import SYSTEM_DOMAINS
    from provisa.security.selected_domains import wildcard_admits

    role_id = _resolve_role_id(request, state)
    # One surface, taken once: its context and its root fields come from the same build.
    surface = role_surface(state, role_id)
    if surface is None or surface.context is None:
        return cypher_error(
            503, "data.no_schema_for_role", f"No schema for role '{role_id}'", role_id=role_id
        )
    ctx = surface.context

    withdrawn_ids: frozenset[int] = frozenset()
    withdrawn_junctions: set[str] = set()
    if include_withdrawn:
        label_map, withdrawn_ids, withdrawn_junctions = _with_withdrawn(state, role_id, surface)
    else:
        label_map = _build_label_map(ctx, role_id, state)
    all_tables: list[dict] = getattr(state, "schema_build_cache", {}).get("tables", [])
    col_types: dict = getattr(state, "schema_build_cache", {}).get("column_types", {})
    from provisa.gql.label_map import _table_label_from_table_name

    cluster_by_name: dict[str, dict] = {
        _table_label_from_table_name(t["table_name"], t.get("domain_id")): {
            "scl1": t.get("l1_cluster"),
            "scl2": t.get("l2_cluster"),
            "scl3": t.get("l3_cluster"),
        }
        for t in all_tables
    }

    def _property_types(n: Any) -> dict[str, str]:
        col_metas = col_types.get(n.table_id, [])
        col_type_map = {cm.column_name: cm.data_type for cm in col_metas}
        return {
            cypher_prop: col_type_map[phys_col]
            for cypher_prop, phys_col in n.physical_properties.items()
            if phys_col in col_type_map
        }

    return JSONResponse(
        content={
            "node_labels": [
                {
                    "label": n.label,
                    "domain_label": n.domain_label,
                    "domain_id": n.domain_id,
                    # REQ-2135: whether the label's domain is a system domain (meta, ontology,
                    # ops: rights.SYSTEM_DOMAINS), which a drop's path never passes through
                    # unless an end of it is of that domain.
                    "system_domain": n.domain_id in SYSTEM_DOMAINS,
                    "table_label": n.table_label,
                    # The registered table the label reads, so a client can link a node to it.
                    "table_id": n.table_id,
                    "properties": list(n.properties.keys()),
                    # REQ-392: singular primary-key column name (first designated PK), or null.
                    "pk": n.property_of(n.pk_columns[0]) if n.pk_columns else None,
                    "pk_columns": [n.property_of(c) for c in n.pk_columns],
                    "id_column": n.property_of(n.id_column),
                    "native_filter_columns": sorted(
                        (
                            {"name": _cql_prop(k[4:] if k.startswith("_nf_") else k), "type": v}
                            for k, v in {
                                (kk[4:] if kk.startswith("_nf_") else kk): vv
                                for kk, vv in n.native_filter_columns.items()
                            }.items()
                        ),
                        key=lambda x: x["name"],
                    ),
                    # REQ-1986: the table's limits as its metadata states them -- each
                    # parameter's name, type, kind, whether it is opaque (an input to the source's
                    # call) or a real column, and whether it is required; with a required one the
                    # label gives no count, profile or sample.
                    "requires_parameters": bool(n.required_parameters),
                    "parameters": [
                        {**f.as_dict(), "name": _cql_prop(f.name)} for f in n.parameters
                    ],
                    "property_types": _property_types(n),
                    "traversal_only": n.traversal_only,
                    "withdrawn": n.table_id in withdrawn_ids,  # REQ-1921
                    **cluster_by_name.get(
                        n.table_label, {"scl1": None, "scl2": None, "scl3": None}
                    ),
                }
                for type_name, n in label_map.nodes.items()
                if label_map.wildcard_reaches(type_name)
            ],
            # REQ-2128: every table's root query field in this role's GraphQL schema and the name
            # it is registered under, so a client queries a table by the field the compiler named
            # it rather than re-deriving the name. Every table the role has a root field for,
            # including the junctions a relationship traverses, which are no node label.
            "root_fields": [
                {
                    "domain_id": info["domain_id"],
                    "table_name": info["table_name"],
                    "graphql_field": field,
                }
                for field, info in surface.table_path_map.items()
                if wildcard_admits(info["domain_id"])
            ],
            # REQ-1159 (amended 2026-11-27): every command the role may use, by the names it is
            # called by on each surface, so a client writes its call (a command's Query it line) by
            # the field and names the compiler gave it rather than re-deriving them.
            "commands": [
                c
                for c in served_commands(surface.schema, state, role_id)
                if wildcard_admits(c["domain_id"])
            ],
            "relationship_types": [
                {
                    "type": r.rel_type,
                    "source": label_map.nodes[r.source_label].label,
                    "target": label_map.nodes[r.target_label].label,
                    # REQ-1586: the associative table a junction-backed edge traverses, by the
                    # name it is registered under, and the columns of it that read as
                    # relationship properties. Both are absent on an
                    # FK/PK-backed edge, which is how a client tells the two apart. REQ-2281: a
                    # domain's entity link or edge view by its kind's name, never its stored name.
                    "junction_table_name": (
                        junction_name(r.via.schema_name, r.via.registered_name) if r.via else None
                    ),
                    "properties": sorted(r.properties.keys()),
                    # REQ-2135: what it joins, the same for a join declared from both ends.
                    "join": r.join,
                    # REQ-2135: a link from a constant (HAS_TABLE: every row of a table to its one
                    # registration) is read only as a hop of its own; a variable-length walk leaves
                    # it out unless named, and named it does not read the constant.
                    "constant_source": r.constant_source,
                    # REQ-1921: an end, or the junction, is withdrawn.
                    "withdrawn": label_map.nodes[r.source_label].table_id in withdrawn_ids
                    or label_map.nodes[r.target_label].table_id in withdrawn_ids
                    or (r.via is not None and r.via.table_name in withdrawn_junctions),
                }
                for r in label_map.relationships.values()
                if label_map.wildcard_reaches(r.source_label)
                and label_map.wildcard_reaches(r.target_label)
            ],
        }
    )


#: The languages a command is called in by its own name. REST (and JSON:API, bound by its REST
#: name) offers only a command GraphQL offers (api/command_fields.py), so its name is read from the
#: GraphQL field; the others offer every command the role may use that they are not excluded from.
_CALL_LANGUAGES = ("sql", "cypher")


def served_commands(schema: Any, state: Any, role_id: str) -> list[dict]:
    """Each command ``role_id`` may use (REQ-1159, amended 2026-11-27): its registered name and
    domain, its implementation kind, its GraphQL root type and field (None when its schema offers
    no field for it: excluded from GraphQL, REQ-2168), and its name in each language it is called
    by (None where it is not offered). SQL, Cypher and MCP recognise every command the role may use
    by its binding (action_exec.usable_commands, mcp/command_tools); GraphQL, gRPC (which takes the
    GraphQL binding, served as its ``grpc`` name), REST and JSON:API only the commands the role's
    GraphQL schema has a field for."""
    from provisa.agents.as_command import withheld
    from provisa.api.command_fields import command_fields
    from provisa.api.mcp import command_tools
    from provisa.core.command_bindings import binding_name, offered_name
    from provisa.security.mutation_authz import command_reachable

    fields = {cf.command: cf for cf in command_fields(schema)}
    role = state.roles[role_id]
    out: list[dict] = []
    seen: set[str] = set()
    for command in [
        *(getattr(state, "tracked_functions", None) or {}).values(),
        *(getattr(state, "tracked_webhooks", None) or {}).values(),
    ]:
        name = command["name"]
        # The registry also keys a command by its domain-prefixed name (app_loaders).
        if name in seen or not command.get("domain_id") or not command_reachable(command, role):
            continue
        if withheld(state, role_id, command):  # REQ-2478: an agent the person may not use
            continue
        seen.add(name)
        cf = fields.get(name)
        out.append(
            {
                "command": name,
                "domain_id": command["domain_id"],
                "impl_kind": command.get("impl_kind"),
                "graphql_root": (
                    None
                    if cf is None
                    else (schema.query_type if cf.is_read else schema.mutation_type).name
                ),
                "graphql_field": None if cf is None else cf.field_name,
                "names": {
                    **{language: binding_name(command, language) for language in _CALL_LANGUAGES},
                    # The MCP tool it is called as: a system command's is its tool face.
                    "mcp": command_tools.mcp_name(command),
                    "rest": None if cf is None else cf.name_in("rest"),
                    # gRPC (CallCommand, /data/grpc-command) binds a command by its GraphQL
                    # binding and offers only a command GraphQL offers (api/data/endpoint_grpc_proxy).
                    "grpc": None if cf is None else offered_name(command, "graphql"),
                },
            }
        )
    return out


def _countable_labels(label_map, reads_domain) -> tuple[list[str], list[str]]:
    """The node labels and relationship types the schema-wide count sweep may safely count.

    ``reads_domain(domain_id)``: whether the role reads that domain's tables directly. A count is a
    direct read of the label's table, so a label the role reaches only by traversal (the meta
    domain, for a role not granted it — REQ-1132) is not counted: its count statement is refused
    (V001) on every surface, as a direct FROM of it is. A Class is read by the rights on its tables,
    whatever the role's domains (REQ-2163): one that is a label of the role's graph is counted.

    A node whose table's metadata states a REQUIRED parameter (REQ-1986) gives no count without
    it: ``MATCH (n:Label) RETURN count(n)`` has no value to give, so it is left out with any
    relationship that touches it -- asked of the metadata, never found out by counting (one refused
    count would, because ``_run_count`` re-raises, zero the WHOLE panel). A node whose parameters
    are all optional is counted as any other. The sweep is a listing, a wildcard: it counts only
    the labels of the domain filter's selection bound for the request and the system domains'
    (REQ-2376, ``wildcard_admits``), and only relationships both of whose ends it counts.
    """
    from provisa.compiler.ontology_classes import is_class_table_id
    from provisa.security.selected_domains import wildcard_admits

    node_labels = [
        nm.label
        for nm in label_map.nodes.values()
        if wildcard_admits(nm.domain_id)
        and not nm.required_parameters
        and (reads_domain(nm.domain_id) or is_class_table_id(nm.table_id))
    ]
    seen: set[str] = set()
    rel_types: list[str] = []
    for rel in label_map.relationships.values():
        src_nm = label_map.nodes[rel.source_label]
        tgt_nm = label_map.nodes[rel.target_label]
        if not (wildcard_admits(src_nm.domain_id) and wildcard_admits(tgt_nm.domain_id)):
            continue
        if src_nm.required_parameters or tgt_nm.required_parameters:
            continue  # a rel to/from a node that requires a parameter is uncountable without it
        if not (reads_domain(src_nm.domain_id) and reads_domain(tgt_nm.domain_id)):
            continue  # its count reads both ends' tables directly
        if rel.rel_type not in seen:
            seen.add(rel.rel_type)
            rel_types.append(rel.rel_type)
    return node_labels, rel_types


@router.get("/data/graph-counts")
async def graph_counts(  # REQ-392, REQ-2376
    request: Request, domains: Annotated[list[str] | None, Query()] = None
) -> JSONResponse:
    """Count nodes and relationships via the normal Cypher pipeline.

    ``domains`` (repeated): the navbar domain filter's selection. The sweep is a listing, a
    wildcard, so it counts only those domains' labels and the system domains' (REQ-2376); a
    request sending none is narrowed by nothing."""
    from provisa.federation.query_residency import first_builds_not_awaited
    from provisa.security.selected_domains import wildcards_within

    within = wildcards_within(None if domains is None else frozenset(domains))
    with within, first_builds_not_awaited():
        return await _graph_counts(request)


async def _graph_counts(request: Request) -> JSONResponse:
    """:func:`graph_counts`'s answer, within the bound wildcard selection."""
    from provisa.api.app import state
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.translator import cypher_to_sql
    from provisa.gql.graph_rewriter import apply_graph_rewrites
    from provisa.compiler.params import entry_statement
    from provisa.compiler.sql_rewrite import make_semantic_sql
    from provisa.pgwire._pipeline import _govern_and_route_compiled

    role_id = _resolve_role_id(request, state)
    ctx = state.contexts.get(role_id)
    if ctx is None:
        return cypher_error(
            503, "data.no_schema_for_role", f"No schema for role '{role_id}'", role_id=role_id
        )

    label_map = _build_label_map(ctx, role_id, state)

    async def _run_count(cypher: str) -> dict[str, Any]:
        """``{"count": n}``, or ``{"count": None, "error": why}`` when the statement could not be
        built or run: an uncounted label is said with its reason, never counted as 0 rows."""
        ast = parse_cypher(cypher)
        body = CypherRequest(query=cypher)
        result = _build_sql_from_ast(
            ast, label_map, body, cypher_to_sql, apply_graph_rewrites, role_id, state
        )
        if isinstance(result, Response):
            return _uncounted(cypher, result)
        sql_tree, _, _ = result
        try:
            plan = await _govern_and_route_compiled(
                entry_statement(make_semantic_sql(sql_tree, ctx), [], cypher=True),
                role_id,
                cache_hint=NO_CACHE_HINT,
                sdl_joins=False,
            )
            executed = await _run_plan(plan, state, sql_shown=sql_shown_to(state, role_id))
        except ParameterRequired as exc:
            # A parameterized table: a count gives no parameter, so the read is refused -- said,
            # with that refusal's reason.
            log.warning("graph-counts: %s not counted: %s", cypher, exc)
            return {"count": None, "error": client_text(str(exc))}
        except PermissionError as exc:
            # REQ-392 (d97fa5321d): a label is counted or said uncounted with its reason. One
            # whose read is refused -- by governance (GovernanceRefused: a derived table whose
            # view reads a table since deleted, V006), the operator's floor, or any other refusal
            # of that one read -- is that label's entry, not a 403 for every label of the page.
            log.warning("graph-counts: %s not counted: %s", cypher, exc)
            return {"count": None, "error": client_text(str(exc))}
        except ReadRefused as exc:
            # So is one the deployment cannot answer now: a view whose first build has not
            # finished (REQ-1922), or a source that is down, leaves the other labels counted.
            log.warning("graph-counts: %s not counted: %s", cypher, exc)
            return {"count": None, "error": client_text(str(exc))}
        if isinstance(executed, Response):
            # A label the engine cannot count (its catalog is not attached on this engine): said,
            # with the engine's reason.
            return _uncounted(cypher, executed)
        rows = _dict_rows(executed)
        return {"count": int(rows[0]["cnt"]) if rows else 0}

    from provisa.security.rights import reaches_domain

    _domain_access = state.roles[role_id]["domain_access"]

    def _reads_domain(domain_id: str | None) -> bool:
        return not domain_id or reaches_domain(_domain_access, domain_id)

    node_labels, rel_types = _countable_labels(label_map, _reads_domain)

    # Counts run SEQUENTIALLY, not via asyncio.gather: a native engine (DuckDB) executes on ONE
    # connection whose ATTACH/cache state is not reentrant, so concurrent count queries race and
    # return sporadic zeros for attached/materialized sources. Sequential matches the single-query
    # path (/data/cypher) exactly.
    #
    # Each label's entry is its count, or null with the reason the engine could not count it. A
    # total is a total only when every label in it was counted: with any uncounted, it is null, and
    # the entries say which and why.
    label_counts: dict[str, dict[str, Any]] = {}
    for lbl in node_labels:
        label_counts[lbl] = await _run_count(f"MATCH (n:{lbl}) RETURN count(n) AS cnt")
    rel_counts: dict[str, dict[str, Any]] = {}
    for rt in rel_types:
        rel_counts[rt] = await _run_count(f"MATCH ()-[r:{rt}]->() RETURN count(r) AS cnt")

    return JSONResponse(
        content={
            "node_count": _total(label_counts),
            "rel_count": _total(rel_counts),
            "label_counts": label_counts,
            "rel_counts": rel_counts,
        }
    )


def _uncounted(cypher: str, refused: Response) -> dict[str, Any]:
    """A count statement's refusal, as its entry: no count, and the reason it gave."""
    import json as _json

    why = _json.loads(bytes(refused.body))["detail"]
    log.warning("graph-counts: %s not counted (%s): %s", cypher, refused.status_code, why)
    return {"count": None, "error": client_value(why)}


def _total(counts: dict[str, dict[str, Any]]) -> int | None:
    """The sum of the counts, or None when any entry has none."""
    if any(c["count"] is None for c in counts.values()):
        return None
    return sum(c["count"] for c in counts.values())


# Register the graph-tools routes (/impute-relationships, /neo4j-export) on `router`.
from provisa.api.rest import graph_tools_router as _graph_tools_router  # noqa: E402,F401
