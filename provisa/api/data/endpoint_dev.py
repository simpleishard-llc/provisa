# Copyright (c) 2026 Kenneth Stott
# Canary: 4d5e6f7a-8b9c-0123-def0-123456789004
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Developer-facing data endpoints: compile, submit, proto, sql.

These endpoints are split from endpoint.py (which hit 1000+ lines) to keep
each module under the project's 1000-line limit.
"""

# Requirements: REQ-161, REQ-163, REQ-264, REQ-266, REQ-267, REQ-345,
#               REQ-354, REQ-355, REQ-356, REQ-357, REQ-358, REQ-359

from __future__ import annotations

from provisa.api.person_schema import served_proto
from provisa.api.role_surface import role_surface

import logging
import re
from typing import TYPE_CHECKING, Any, Literal

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    from provisa.api.http_sql import Written
    from provisa.gql.label_map import CypherLabelMap
    from provisa.pgwire._pipeline import StatementOutcome

from provisa.core.read_refusal import ReadRefused
from provisa.core.parameter_binding import ParameterBindingRefused
from provisa.transpiler.function_macros import FunctionRefused
from provisa.transpiler.metadata_functions import MetadataFunctionRefused
from provisa.transpiler.metadata_settings import CatalogViewRefused
from provisa.compiler.params import ParametersDoNotFit
from provisa.compiler.definitions import NotAvailableHere
from provisa.federation.pgwire_replica import SourceStillStartingError
from provisa.agents.contract import ANY_JOIN, API, SentChoice
from provisa.api.admin._dev_shared import detect_target
from provisa.api.errors import ApiError
from provisa.api.error_answer import error_answer
from provisa.core import domain_policy
from provisa.compiler.sql_rewrite import lowered_to_physical
from provisa.compiler.sql_validator import GovernanceRefused
from provisa.security.rights import Capability
from provisa.api.data.endpoint_helpers import _check_role_capability
from provisa.compiler.complexity import ComplexityLimitExceeded

log = logging.getLogger(__name__)

router = APIRouter(prefix="/data", tags=["data"])


class SQLRequest(BaseModel):
    sql: str
    # REQ-1937: the values of the statement's $1…$n placeholders, sent apart from its text. They
    # are bound by the engine or driver that runs the statement, never written into it.
    params: list[Any] | None = Field(
        default=None,
        description=(
            "Values for the statement's $1…$n placeholders, in order. They are bound when the "
            "statement runs and never written into its text. Sent with exactly one statement "
            "whose placeholders number them exactly; anything else is refused before the "
            "statement runs. Omit for a statement without placeholders."
        ),
    )
    paged: bool = Field(
        default=False,
        description=(
            "True when the statement is one page its caller bounds with its own LIMIT (a grid "
            "reading pageSize+1 rows to learn whether another page exists). Such a result is "
            "not measured against the large-result threshold. Omit for any other statement."
        ),
    )
    role: str = "org_admin"  # REQ-1327: dev default is the DATA-plane admin; "admin"≡platform_admin is control-plane
    results: Literal["last", "each"] = Field(
        default="last",
        description=(
            "'last' (the default): a batch answers its last statement's result, as psql and JDBC "
            "do. 'each': one result per statement, in order -- its rows, or the error that "
            "stopped it, the statements after it still run -- always as JSON."
        ),
    )


def _resolve_role_id(raw_request: Request, x_provisa_role: str | None, body: BaseModel) -> str:
    """The role the request runs as (REQ-273): the acting role the auth layer established; a
    body ``role`` that differs from it is refused (``api.acting_role``)."""
    from provisa.api.acting_role import acting_role, sent_role

    return acting_role(raw_request, x_provisa_role, sent_role(body), "org_admin")


@router.get("/catalog")
async def catalog_endpoint(request: Request):  # REQ-128, REQ-1263
    """The caller's catalog: what the Arrow Flight listing gives, over HTTP.

    One builder, two transports (``flight.catalog``): the tables the acting role is served, each
    as its path and its Arrow schema — columns under their SQL names with their registered
    types, descriptions and key metadata — serialized as Flight serializes it. A client that
    cannot reach the Flight port (the JDBC driver) reads the same catalog here, field for field.
    As on Flight, a deployment that authenticates nobody has no role to narrow by and lists the
    whole catalog. Commands and metrics are not catalog tables and are not listed.
    """
    import base64

    from provisa.api.app import state
    from provisa.api.flight.catalog import (
        _build_catalog_tables_async,
        catalog_table_to_arrow_schema,
    )
    from provisa.auth.bearer import auth_active

    role = None
    if auth_active(state, "http"):
        role = getattr(request.state, "role", None)
        if role is None:
            raise ApiError(
                422, "data.missing_x_provisa_role_header", "Missing X-Provisa-Role header"
            )
    if not state.model_db:
        return {"tables": []}
    return {
        "tables": [
            {
                "path": [table.domain_id, table.table_name],
                "schema": base64.b64encode(
                    catalog_table_to_arrow_schema(table).serialize().to_pybytes()
                ).decode("ascii"),
            }
            for table in await _build_catalog_tables_async(state, role)
        ]
    }


@router.get("/proto/{role_id}")
async def proto_endpoint(role_id: str, request: Request, domains: str = ""):  # REQ-525
    """Return the .proto file content for a role as text/plain.

    Pass ?domains=a,b to restrict to specific domains. The path names one role the caller holds,
    or a comma-separated set of them served as their meta-role (``acting_role.named_role``).
    """
    from provisa.api.acting_role import named_role
    from provisa.api.app import state

    role_id = named_role(request, role_id)
    from provisa.grpc.proto_gen import generate_proto

    domain_list = [d for d in domains.split(",") if d and d != "all"]

    if domain_list:
        role = state.roles.get(role_id)
        if role is None:
            raise ApiError(404, "data.no_role", f"No role {role_id!r}", role_id=role_id)
        from provisa.api.data.sdl import require_reached_domains

        # A requested domain narrows the role's proto; it never adds a domain the role lacks.
        require_reached_domains(role_id, role, domain_list)
        if not state.schema_build_cache:
            raise ApiError(503, "data.schema_cache_not_ready", "Schema build cache not ready")
        from provisa.api.data.sdl import _reachable_table_ids
        from provisa.core.settings_catalog_responses import exact_decimals
        from provisa.compiler.schema_gen import SchemaInput

        cache = state.schema_build_cache
        tables = cache["tables"]
        relationships = cache["relationships"]
        seed_ids: set[int] = set()
        reachable: set[int] = set()
        for domain_id in domain_list:
            reachable |= _reachable_table_ids(domain_id, tables, relationships)
            seed_ids |= {t["id"] for t in tables if t["domain_id"] == domain_id}
        reachable |= seed_ids
        filtered_tables = [t for t in tables if t["id"] in reachable]
        from provisa.mv.time_travel import relation_kinds
        from provisa.security.masking import columns_masked_for

        si = SchemaInput(
            tables=filtered_tables,
            root_table_ids=seed_ids,
            root_domain_ids=set(domain_list),
            relationships=relationships,
            column_types=cache["column_types"],
            naming_rules=cache["naming_rules"],
            role=role,
            domains=cache["domains"],
            source_types=state.source_types,
            masked_columns=columns_masked_for(state.masking_rules, role["id"]),  # REQ-2131
            time_travel=relation_kinds(state, filtered_tables),  # REQ-1163
            domain_prefix=cache["domain_prefix"],
            physical_table_map=cache["physical_table_map"],
            functions=cache["functions"],
            webhooks=cache["webhooks"],
            enum_types=cache["enum_types"],
            governed_gql_types={
                tbl.get("gql_type_name")
                for reg in getattr(state, "graphql_remote_sources", {}).values()
                for tbl in reg.get("tables", [])
                if tbl.get("gql_type_name")
            },
            exact_decimals=exact_decimals(),  # REQ-2171
        )
        try:
            proto = generate_proto(si)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        # REQ-2478: as the person is served it.
        return Response(content=served_proto(state, role_id, proto), media_type="text/plain")

    if role_id not in state.proto_files:
        # Each reason is its own answer: the model has not been built, the role does not exist,
        # or the role exists and is given no data surface (it reaches no domain, or it is a
        # control-plane role — app_loaders._build_and_register_schemas).
        if not state.role_build_inputs:
            raise ApiError(503, "data.schema_cache_not_ready", "Schema build cache not ready")
        if role_id not in state.roles:
            raise ApiError(404, "data.no_role", f"No role {role_id!r}", role_id=role_id)
        raise ApiError(
            404,
            "data.no_proto_for_role",
            f"Role {role_id!r} has no proto: it is given no data surface, because it reaches "
            "no domain or holds only control-plane rights",
            role_id=role_id,
        )
    return Response(
        content=served_proto(state, role_id, state.proto_files[role_id]), media_type="text/plain"
    )


def _with_cache_headers(payload, cache_headers: dict[str, str]):  # REQ-536
    """``payload`` as a response carrying the X-Provisa-Cache headers. A payload that is already
    a response gets them added; a plain body is encoded by AppJSONResponse (REQ-1867)."""
    from fastapi.responses import Response

    from provisa.api.json_response import AppJSONResponse

    if isinstance(payload, Response):
        payload.headers.update(cache_headers)
        return payload
    return AppJSONResponse(payload, headers=cache_headers)


async def _column_types(result) -> list[str] | None:  # REQ-1961
    """The result's column types, parallel to its columns, as text; ``None`` when the engine reported
    none. The UI types a column's filter from them (REQ-1937). A registered integer column is
    listed as the ``integer`` its values are written as (:func:`_typed_rows`), not the engine's
    decimal(10,0), and a column written as its JSON that the engine types otherwise as ``json``;
    any other column keeps the engine's type."""
    from provisa.compiler.sql_types import is_json_type

    types = result.column_types
    if types is None:
        return None
    integers = await _registered_integers(result)
    return [
        "integer" if integer else "json" if json and not is_json_type(str(t)) else str(t)
        for t, integer, json in zip(types, integers, await _json_columns(result), strict=True)
    ]


async def _registered_integers(result) -> list[bool]:  # REQ-1961
    """For each result column, whether it is a registered column the model types integer
    (:func:`_registered_as`)."""
    from provisa.compiler.sql_types import is_integer_type

    return await _registered_as(result, is_integer_type)


async def _registered_as(result, is_type) -> list[bool]:  # REQ-1961
    """For each result column, whether it is a registered column whose type in the model ``is_type``.

    A result column that IS a registered column (``compiler.result_shape.RegisteredType``) is
    written as its registered type, whatever the engine read it as: Trino reads Oracle's
    NUMBER(10), registered integer, as decimal(10,0), and its value is the number GraphQL writes
    for it (``ctx.integer_columns``). Matched by name, as every surface reads the shape
    (``federation.runtime_support.read_targets``). Any other column keeps the engine's type."""
    from provisa.compiler.result_shape import RegisteredType

    shape = None if result.result_shape is None else await result.result_shape()
    by_name = dict(shape or [])
    return [
        isinstance(declared := by_name.get(name), RegisteredType) and is_type(declared)
        for name in result.column_names
    ]


async def _written_integers(result) -> list[bool]:  # REQ-1867, REQ-1961
    """For each result column, whether it is written as a JSON number: a registered integer, or
    a column the engine types an integer, whatever its reader represented the value as (a DuckDB
    HUGEINT read through Arrow is a Decimal; ``serialize.result_records`` reads it the same)."""
    from provisa.compiler.sql_types import is_integer_type

    registered = await _registered_integers(result)
    types = result.column_types or [None] * len(result.column_names)
    return [
        integer or is_integer_type(None if t is None else str(t))
        for integer, t in zip(registered, types, strict=True)
    ]


async def _json_columns(result) -> list[bool]:  # REQ-1867, REQ-1965
    """For each result column, whether it is written as the JSON its text holds: a registered json
    or jsonb column, whatever the engine types it (DuckDB types one it reads of a PostgreSQL source
    VARCHAR, and the same one held hot JSON), or one the engine types so (a replica's array),
    unless it is written as an integer."""
    from provisa.compiler.sql_types import is_json_type

    integers = await _written_integers(result)
    registered = await _registered_as(result, is_json_type)
    types = result.column_types or [None] * len(result.column_names)
    return [
        not integer and (json or is_json_type(None if t is None else str(t)))
        for integer, json, t in zip(integers, registered, types, strict=True)
    ]


async def _typed_rows(result) -> list[list]:  # REQ-1867, REQ-1961
    """The result's rows, each integer column's value as the number it is, each element of an
    array of decimals as a decimal is written (REQ-2171), and each value of a JSON column
    (:func:`_json_columns`) handed over as its text as the JSON that text holds, as the answer's
    other formats write it (REQ-1965)."""
    from provisa.compiler.sql_types import ColumnRef
    from provisa.core.settings_catalog_responses import exact_decimals
    from provisa.executor.money_typing import decimal_arrays, decimal_elements
    from provisa.executor.serialize import column_value, integer_value

    integers = await _written_integers(result)
    arrays = await decimal_arrays(result, result.result_shape)
    names = result.column_names
    exact = exact_decimals()
    jsons = [
        ColumnRef(None, name, name, None, json=True, exact_decimals=exact) if json else None
        for name, json in zip(names, await _json_columns(result), strict=True)
    ]
    if not any(integers) and not any(arrays) and not any(jsons):
        return [list(row) for row in result.rows]
    return [
        [
            integer_value(v, name)
            if integer
            else decimal_elements(v)
            if array
            else column_value(v, json)
            if json is not None and isinstance(v, str)
            else v
            for v, name, integer, array, json in zip(
                row, names, integers, arrays, jsons, strict=True
            )
        ]
        for row in result.rows
    ]


async def _json_answer(result, state) -> tuple[Any, Any, Any, str | None]:  # REQ-1867, REQ-1961
    """A JSON answer's rows (each a dict of its columns, a registered column written as its
    registered type), its columns and their types; and the field its encoded form is kept as
    beside a response-cache hit, None when none is.

    On a response-cache hit they are the bytes kept beside its entry (``json_response.Fragment``
    each, written as they are), or encoded once from the Arrow entry and kept (REQ-1867, ENCODED
    RESPONSES); otherwise the values, encoded with the response."""
    from provisa.api.json_response import Fragment, dumps
    from provisa.cache import encoded
    from provisa.core.settings_catalog_responses import exact_decimals
    from provisa.core.statement_warnings import raised

    entry = result.cache_entry
    if entry is None:
        return *await _answer_values(result), None
    exact = exact_decimals()  # REQ-2171: the form a decimal has in this answer
    field = encoded.shape_field("sql_http", "json", exact)
    kept = await encoded.served(state, entry, field)
    held = kept is not None
    if kept is None:
        raised_before = raised()
        values = await _answer_values(result)
        kept = encoded.Encoded(
            tuple(dumps(v, exact_decimals=exact) for v in values),
            {"rows": len(values[0])},  # REQ-2404: the adapter's record of a request it answers
            encoded.warnings_since(raised_before),
        )
        held = await encoded.keep(state, entry, field, kept)
    rows, columns, types = (Fragment(p) for p in kept.parts)
    return rows, columns, types, field if held else None


async def _answer_values(result) -> tuple[list[dict], list[str], list[str] | None]:
    # REQ-1961: a registered column is written as its registered type.
    rows = [dict(zip(result.column_names, row)) for row in await _typed_rows(result)]
    return rows, list(result.column_names), await _column_types(result)


def _with_warnings(body: dict) -> dict:
    """``body`` with what the request's answer says about itself (REQ-1350) in
    ``extensions.warnings``, as the GraphQL endpoint does; unchanged when there is nothing."""
    from provisa.core.statement_warnings import as_entries

    if warnings := as_entries():
        body.setdefault("extensions", {})["warnings"] = warnings
    return body


#: Errors of the server's own code, never of the statement: a request reading the model while a
#: build changes it, a broken invariant. Matched by exact type -- a driver's or engine's error
#: subclassing one of them (pyarrow's NotImplementedError is a RuntimeError) stays the statement's.
_SERVER_FAULTS = (
    RuntimeError,
    AssertionError,
    AttributeError,
    KeyError,
    IndexError,
    TypeError,
    NameError,
    UnboundLocalError,
    RecursionError,
)


def _sql_error(exc: Exception) -> Exception:
    """The error /data/sql answers for ``exc``, raised by a statement it ran (the request
    boundary, mirroring pgwire's handle_query). A governance denial (RLS, masking, visibility, a
    relationship guard) raises PermissionError: 403. Any other error from an arbitrary user
    query -- a source or engine rejection, a parse error -- is a client error: 400 with the
    detail, as pgwire answers it with a SQLSTATE. A fault of the server's own code
    (``_SERVER_FAULTS``) is a 500, ``data.statement_failed``, logged with its traceback. An error
    the app answers by its own handler (its code and parameters) is itself."""
    if isinstance(exc, ParametersDoNotFit):
        # The values sent are not the values the statement's placeholders number: refused by
        # name, before the statement was governed or run.
        return ApiError(400, "data.sql_parameters_do_not_fit", str(exc), reason=str(exc))
    if isinstance(
        exc,
        # REQ-1174 (413), a refusal by name (core/read_refusal.py), a source still starting
        # (503, REQ-1824), a statement this surface or the table cannot take: the app answers each.
        ComplexityLimitExceeded
        | ReadRefused
        | SourceStillStartingError
        | NotAvailableHere
        | CatalogViewRefused  # REQ-2190
        | MetadataFunctionRefused  # REQ-2190
        | FunctionRefused  # REQ-2167
        | GovernanceRefused  # REQ-2222: the app answers it under its code
        | ParameterBindingRefused  # REQ-1986: the app answers it under its code
        | HTTPException,
    ):
        return exc
    if isinstance(exc, PermissionError):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, TimeoutError):
        # REQ-1905: the statement outran its request deadline (the message names the transport
        # and the setting), or the server is stopping -- not a client error.
        from provisa.api.errors import timeout_error

        return timeout_error(exc)
    if type(exc) in _SERVER_FAULTS:
        # A fault of the server's code is not the client's: a 500 naming it, logged with its
        # traceback, never a 400 carrying a bare Python message.
        log.error("statement failed inside the server: %r", exc, exc_info=exc)
        return ApiError(
            500,
            "data.statement_failed",
            f"The statement failed inside the server ({type(exc).__name__}): {exc}",
            kind=type(exc).__name__,
            error=str(exc),
        )
    return HTTPException(status_code=400, detail=str(exc))


async def _each_body(
    raw_request: Request, outcomes: list[StatementOutcome], stats_enabled: bool, t0: float
):
    """A batch's answer, one entry per statement in order: its statement and warnings, and its
    rows (with columns and their types), the handle of the results store it landed in, or the
    error that stopped it. Each row is its values in column order, so two columns of one name
    (``SELECT a.id, b.id``) each keep their own."""
    import time as _time

    from provisa.api.json_response import AppJSONResponse
    from provisa.executor import stats as _qs_mod

    entries: list[dict] = []
    for o in outcomes:
        entry: dict[str, Any] = {
            "statement": o.statement,
            "warnings": [w.as_dict() for w in o.warnings],
        }
        if o.error is not None:
            entry["error"] = await error_answer(raw_request, _sql_error(o.error))
            entries.append(entry)
            continue
        assert o.result is not None  # an outcome holds its result or its error
        if o.result.redirect is not None:
            entry["redirect"] = o.result.redirect
        else:
            entry["data"] = await _typed_rows(o.result)
            entry["columns"] = list(o.result.column_names)
            entry["column_types"] = await _column_types(o.result)
        entries.append(entry)
    body: dict[str, Any] = {"results": entries}
    if stats_enabled:
        qs = _qs_mod.current()
        if qs is not None:
            qs.wall_ms = (_time.perf_counter() - t0) * 1000
            body["provisa_stats"] = qs.to_dict()
    return AppJSONResponse(body)


@router.post("/sql")
async def sql_endpoint(  # REQ-264, REQ-266, REQ-267
    raw_request: Request,
    request: SQLRequest,
    x_provisa_role: str | None = Header(None),
    accept: str | None = Header(None),
    x_provisa_stats: str | None = Header(None),
):
    """Execute raw SQL through Stage 2 governance (REQ-264, REQ-266, REQ-267).

    Pipeline:
      1. Parse incoming SQL with SQLGlot.
      2. Construct GovernanceContext from the request role.
      3. Reject (HTTP 403) any table not in the role's schema scope.
      4. Apply Stage 2 governance: RLS, masking, visibility, ceiling.
      5. Route and execute the governed SQL.
    """
    from provisa.api import http_sql
    from provisa.api.app import state
    from provisa.api.data.endpoint_helpers import _parse_accept, _format_response

    observed = await http_sql.observe(raw_request)  # REQ-2404
    role_id = _resolve_role_id(raw_request, x_provisa_role, request)
    output_format = _parse_accept(accept)
    stats_enabled = (x_provisa_stats or "").lower() == "true"

    import time as _time
    from provisa.executor import stats as _qs_mod

    if stats_enabled:
        # REQ-1517: this surface records nothing itself — the pipeline terminal records each
        # governed plan it executes, under the "sql" label.
        _qs_mod.begin(plan_entries=True)
    _t0 = _time.perf_counter()

    encoded_as: str | None = None  # the field a response-cache hit's encoded form is kept as

    async def _finalize(result):
        nonlocal encoded_as
        # REQ-536: HIT (with the entry's age) when the pipeline served this result from the
        # response cache, else MISS — reported on every response shape below.
        from provisa.cache.middleware import build_cache_headers

        cache_headers = build_cache_headers(result.cache_entry)
        if result.redirect is not None:
            from provisa.api.json_response import AppJSONResponse

            # REQ-1194 / REQ-1224: landed in the results store; the handle names where it is.
            return AppJSONResponse(
                _with_warnings({"data": {"sql": None}, "redirect": result.redirect}),
                headers=cache_headers,
            )
        # Read only by the JSON answers below.
        rows_as_dicts = json_columns = json_types = None
        if output_format == "json":
            rows_as_dicts, json_columns, json_types, encoded_as = await _json_answer(result, state)
        if stats_enabled:
            # REQ-1517: the entries and the execution DAG are recorded by the pipeline terminal
            # (provisa.executor.plan_stats), which knows the real route, source and optimizations.
            # This surface only attaches what was recorded.
            qs = _qs_mod.current()
            if qs is not None:
                # The true end-to-end wall clock for the request, which the accumulator reports as
                # the total instead of its own construction time.
                qs.wall_ms = (_time.perf_counter() - _t0) * 1000
            if qs is not None and output_format == "json":
                from provisa.api.json_response import AppJSONResponse

                # REQ-1867: the response encodes the body directly; a value it does not know
                # (a Decimal, a Pydantic model) goes through jsonable_encoder on its own.
                return AppJSONResponse(
                    _with_warnings(
                        {
                            "data": {"sql": rows_as_dicts},
                            "columns": json_columns,
                            "column_types": json_types,
                            "provisa_stats": qs.to_dict(),
                        }
                    ),
                    headers=cache_headers,
                )
            # non-json formats fall through to standard response (no stats injection)

        if output_format == "json":
            # REQ-1436: the projection is carried alongside the rows. A client that reads the
            # column names off the first row has none when the result is empty, so a filter that
            # matches nothing collapsed the grid to bare text — taking the header row, and with it
            # the filter inputs, away. There was then no control left to clear the filter with.
            return _with_cache_headers(
                _with_warnings(
                    {
                        "data": {"sql": rows_as_dicts},
                        "columns": json_columns,
                        "column_types": json_types,
                    }
                ),
                cache_headers,
            )
        from provisa.compiler.sql_gen import ColumnRef
        from provisa.core.settings_catalog_responses import exact_decimals

        # A json or jsonb column is written as its JSON (REQ-1867); a registered integer column
        # as its number (REQ-1961).
        jsons = await _json_columns(result)
        integers = await _written_integers(result)
        exact = exact_decimals()
        columns = [
            ColumnRef(
                alias=None,
                column=c,
                field_name=c,
                nested_in=None,
                json=j,
                integer=i,
                exact_decimals=exact,
            )
            for c, j, i in zip(result.column_names, jsons, integers, strict=True)
        ]
        return _with_cache_headers(
            _format_response(result, columns, "sql", output_format), cache_headers
        )

    # ONE pipeline: /data/sql runs through the single governed chokepoint. execute_sql_batch splits a
    # multi-statement batch statement-aware and governs+executes EACH (last result returned) — so the
    # tail is never silently dropped, and a per-statement registered command still routes through the
    # shared function hook. As_of (REQ-1163) is a query-shaping param threaded in.
    if role_id not in state.schemas:
        raise ApiError(
            400, "data.no_schema_for_role", f"No schema for role {role_id!r}", role_id=role_id
        )
    if stats_enabled:
        # REQ-2155: reading needs no query_development; the physical SQL the stats show does.
        _check_sql_capabilities(state.roles.get(role_id))
    from provisa.api.redirect_headers import delivery_from_headers
    from provisa.pgwire._pipeline import execute_sql_batch, execute_sql_batch_each

    # REQ-1194: a redirect the request forces (X-Provisa-Redirect*); else REQ-1224's threshold
    # decides, SQL over HTTP being a buffered transport. REQ-029 (amended 2026-11-08): a page the
    # caller bounds with its own LIMIT (``paged``) is not measured against it.
    delivery = delivery_from_headers(raw_request.headers, role_id)
    # Request-boundary error handling (mirrors the pgwire handle_query handler): a governance denial
    # (RLS/masking/visibility/relationship guard) raises PermissionError → 403; any OTHER error from an
    # arbitrary user query — a source/engine rejection (UndefinedTable, syntax, type mismatch, ...) or a
    # parse error — is a client error → 400 with the detail, exactly as pgwire converts it to a SQLSTATE
    # error response. Converting a bad query to an error RESPONSE (not crashing the request) is the
    # documented boundary contract, not silent error handling.
    if request.results == "each":
        try:
            outcomes = await execute_sql_batch_each(
                request.sql,
                role_id,
                state,
                deliver=delivery,
                buffered=not request.paged,
                params=request.params,
                may_create=True,  # REQ-1926
            )
        except Exception as exc:  # allow-ble: request boundary -- answered as _sql_error maps it
            mapped = _sql_error(exc)
            if mapped is exc:
                raise
            raise mapped from exc
        return await _each_body(raw_request, outcomes, stats_enabled, _t0)
    try:
        result = await execute_sql_batch(
            request.sql,
            role_id,
            state,
            deliver=delivery,
            buffered=not request.paged,
            params=request.params,
            answered=None if observed is None else observed.answered,
            may_create=True,  # REQ-1926
        )
    except Exception as exc:  # allow-ble: request boundary -- answered as _sql_error maps it
        mapped = _sql_error(exc)
        if mapped is exc:
            raise
        raise mapped from exc
    response = await _finalize(result)
    if observed is not None and output_format == "json" and not stats_enabled:
        plain = result.redirect is None and result.cache_entry is None
        written = await _written_as(result) if plain else encoded_as
        await observed.keep(
            raw_request, state, role_id, request.sql, request.params, response, written
        )
    return response


async def _written_as(result) -> "Written":  # REQ-2404
    """How :func:`_answer_values` writes ``result``, for the adapter to write a later run of its
    statement so."""
    from provisa.api.http_sql import Written
    from provisa.executor.money_typing import decimal_arrays

    return Written(
        list(result.column_names),
        await _column_types(result),
        await _written_integers(result),
        await _json_columns(result),
        any(await decimal_arrays(result, result.result_shape)),
    )


class SplitRequest(BaseModel):
    sql: str


@router.post("/sql/statements")
async def sql_statements_endpoint(request: SplitRequest) -> dict:
    """The statements of a batch, as /data/sql splits it (``split_sql_statements``: a ``;``
    inside a string, a comment or a dollar-quoted block does not split). Nothing is governed or
    run: the SQL page samples each statement before it sends the batch answered one result per
    statement."""
    from provisa.compiler.sql_rewrite import split_sql_statements

    return {"statements": split_sql_statements(request.sql)}


@router.get("/sql/approved-joins")
async def sql_approved_joins_endpoint(
    raw_request: Request, x_provisa_role: str | None = Header(None)
) -> dict:
    """The joins the SQL page's canvas draws for the acting role: exactly the joins its statements
    may write (sql_validator.canvas_joins), each by its tables' ids and columns."""
    from provisa.api.acting_role import acting_role
    from provisa.api.app import state
    from provisa.compiler.sql_validator import canvas_joins

    role_id = acting_role(raw_request, x_provisa_role, None, "org_admin")
    ctx = state.contexts.get(role_id)
    if ctx is None:
        raise ApiError(
            400, "data.no_schema_for_role", f"No schema for role {role_id!r}", role_id=role_id
        )
    return {
        "joins": [
            {"fromTableId": a, "fromColumn": ac, "toTableId": b, "toColumn": bc}
            for a, ac, b, bc in canvas_joins(ctx)
        ]
    }


class ExplainRequest(BaseModel):
    sql: str
    role: str = "org_admin"
    # REQ-1519: True runs the statement and reports real timings (the dialect's EXPLAIN ANALYZE);
    # False describes it without running it.
    analyze: bool = False


@router.post("/sql/explain")
async def sql_explain_endpoint(  # REQ-1519
    raw_request: Request,
    request: ExplainRequest,
    x_provisa_role: str | None = Header(None),
):
    """Explain a statement's governed plan — the engine's own EXPLAIN, annotated with the Provisa
    rewrites that produced the statement it describes.

    The plan comes from the ONE pipeline (``_govern_and_route(..., explain=...)``), so the tree is
    the tree for the statement that would have run: governed, optimized, routed. The optimizations
    that fired are returned alongside it, because they are what the engine plan cannot say — a
    table the user wrote that no scan node mentions was inlined, cache-served, or dropped.
    """
    from provisa.api.app import state
    from provisa.executor.explain import ExplainUnsupported, analyze_sql

    role_id = _resolve_role_id(raw_request, x_provisa_role, request)
    if role_id not in state.schemas:
        raise ApiError(
            400, "data.no_schema_for_role", f"No schema for role {role_id!r}", role_id=role_id
        )
    _check_sql_capabilities(state.roles.get(role_id))

    # Same request-boundary contract as /data/sql: a governance denial is 403, an unsupported
    # dialect or an arbitrary query the source rejects is a 400 carrying the reason.
    try:
        return await analyze_sql(request.sql, role_id, state, analyze=request.analyze)
    except ComplexityLimitExceeded:
        raise  # REQ-1174: answered as 413 by the app's handler
    except ReadRefused:
        raise  # refused by name; the app answers it (core/read_refusal.py)
    except ParameterBindingRefused:
        raise  # REQ-1986: a condition that binds no parameter; the app answers it (400)
    except SourceStillStartingError:
        raise  # a source still starting: the app answers 503 data.source_starting (REQ-1824)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ExplainUnsupported as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except HTTPException:
        raise
    except Exception as exc:  # allow-ble: request boundary — an arbitrary user query can raise ANY engine/driver exception type
        raise HTTPException(status_code=400, detail=str(exc))


def _check_sql_capabilities(role: dict | None) -> None:
    """Refuse (403) a role without QUERY_DEVELOPMENT. A missing or empty role record holds no
    capability (REQ-042), so it is refused too."""
    if not role:
        _check_role_capability(None, Capability.QUERY_DEVELOPMENT)
    _check_role_capability(role, Capability.QUERY_DEVELOPMENT)


def _check_qualifier_binding(tree) -> str | None:
    """Return an error if any column's table qualifier binds to no FROM relation.

    sqlglot accepts undefined aliases (e.g. SELECT u.name with no `u` table) as
    valid syntax. Collect every table name, table alias, CTE name and derived-table
    alias across the tree, then flag column qualifiers that match none of them.
    Comparison is case-insensitive (unquoted SQL identifiers fold case), and the
    binding set is a tree-wide over-approximation, so only genuinely-undefined
    qualifiers are reported.
    """
    from sqlglot import exp

    bindings: set[str] = set()
    for t in tree.find_all(exp.Table):
        bindings.add(t.alias_or_name.lower())
    for cte in tree.find_all(exp.CTE):
        bindings.add(cte.alias_or_name.lower())
    for sub in tree.find_all(exp.Subquery):
        if sub.alias:
            bindings.add(sub.alias.lower())

    unresolved: set[str] = set()
    schema_qualified: set[str] = set()
    for col in tree.find_all(exp.Column):
        # A column carrying a schema/catalog part (schema.table.column) embeds the
        # semantic domain prefix, which is not rewritten in column position and will
        # not match the physical relation. Columns must use the bare table name.
        if col.args.get("db"):
            schema_qualified.add(col.sql(dialect="postgres"))
        elif col.table and col.table.lower() not in bindings:
            unresolved.add(col.table)
    if schema_qualified:
        names = ", ".join(sorted(schema_qualified))
        return (
            f"Schema-qualified column reference(s): {names}. Qualify columns with the "
            "bare table name only (e.g. inquiries.user_id), never the domain/schema prefix."
        )
    if unresolved:
        names = ", ".join(sorted(unresolved))
        return (
            f"Unknown table qualifier(s): {names}. Every column must be qualified by a "
            "table name that appears in the FROM/JOIN clauses (no aliases)."
        )
    return None


def _collect_nl_user_tables(
    ctx, domain_access: list[str], scope: "frozenset[str] | None"
) -> tuple[list, dict, dict, "CypherLabelMap"]:
    """Return (all_tables, user_nodes, table_name_to_type, label_map) from a schema context.

    ``scope`` is the domain filter's selection intersected with the role's authority
    (``provisa.nl.scope.selected_scope``, REQ-2253): the tables, nodes and paths returned are only
    its domains', so nothing outside it reaches table selection or SQL generation. ``None`` is no
    selection: the role's whole surface.
    """
    from provisa.compiler.sql_gen import TableMeta as _TableMeta
    from provisa.gql.label_map import CypherLabelMap as _CLM
    from provisa.nl.scope import label_map_within

    seen_type_names: set[str] = set()
    all_tables: list[_TableMeta] = []
    for tbl in ctx.tables.values():
        if tbl.type_name not in seen_type_names:
            seen_type_names.add(tbl.type_name)
            all_tables.append(tbl)
    for jm in ctx.joins.values():
        if jm.target.type_name not in seen_type_names:
            seen_type_names.add(jm.target.type_name)
            all_tables.append(jm.target)
    if scope is not None:
        all_tables = [t for t in all_tables if t.domain_id in scope]

    _lm = label_map_within(_CLM.from_schema(ctx, domain_access=domain_access), scope)
    if domain_policy.single_domain():
        # Single-domain mode: nodes carry no domain label — include all non-traversal nodes.
        _user_nodes = {tn: nm for tn, nm in _lm.nodes.items() if not nm.traversal_only}
    else:
        _user_domains = {
            d
            for d in (n.domain_id for n in _lm.nodes.values())
            if d not in (None, "ops", "meta", "ontology")
        }
        _user_nodes = {
            tn: nm
            for tn, nm in _lm.nodes.items()
            if nm.domain_id in _user_domains and not nm.traversal_only
        }
    _table_name_to_type: dict[str, str] = {nm.table_name: tn for tn, nm in _user_nodes.items()}
    return all_tables, _user_nodes, _table_name_to_type, _lm


def _nl_junctions(all_tables: list, ctx, lm, user_nodes: dict) -> list:
    """The junction tables a question may name beside the nodes it may (REQ-1586)."""
    from provisa.nl.junctions import junction_tables

    return junction_tables(all_tables, ctx, lm, {n.domain_id for n in user_nodes.values()})


async def _run_table_selection(
    user_nodes: dict,
    question: str,
    sql_domain_fn,
    table_name_to_type: dict[str, str],
    *,
    junctions: Sequence[Any] = (),
    config: dict | None = None,
    api_keys: dict[str, str] | None = None,
) -> set[str]:
    """``junctions`` (REQ-1586): the tables relationships go through, which are no nodes of the
    graph: a question about the rows of one names it as any other table."""
    from provisa.llm.client import ProvisaLLMClient

    from provisa.compiler.sql_rewrite import semantic_table_name

    def _listed(nm) -> str:
        # REQ-603: a table that requires a parameter answers only for a value the question gives.
        required = [p.name for p in nm.parameters if p.required]
        name = f"{sql_domain_fn(nm.domain_id)}.{nm.table_name}"
        return f"{name} (requires {' and '.join(required)})" if required else name

    table_list = ", ".join(
        [
            *(_listed(nm) for nm in user_nodes.values()),
            *(f"{sql_domain_fn(t.domain_id)}.{semantic_table_name(t)}" for t in junctions),
        ]
    )
    table_name_to_type = {
        semantic_table_name(t): t.type_name for t in junctions
    } | table_name_to_type
    _table_selector = ProvisaLLMClient("table_selection", config=config, api_keys=api_keys)
    pass1_text = await _table_selector.complete(
        prompt=f"Tables: {table_list}\n\nQuestion: {question}",
        system=(
            "You are a table selector. Given a natural-language question and a list of available tables, "
            "reply with ONLY a comma-separated list of the table names (without domain prefix) that are "
            "needed to answer the question. A table marked (requires ...) returns rows only for a "
            "value of each parameter it names: choose it only when the question states that value, "
            "and otherwise choose a table that lists such rows without one. "
            "No explanation. No punctuation other than commas."
        ),
        # Room for the names of every table of a large schema (about 4 tokens a name).
        max_tokens=1024,
    )
    selected_raw = [t.strip().split(".")[-1] for t in pass1_text.split(",") if t.strip()]
    # REQ-603 (amended 2026-12-15): an empty set says the reply named no table. It never stands
    # for every table: no path hint is given for it, and the schema the generation reads is
    # chosen by _build_relevant_type_names.
    return {table_name_to_type[name] for name in selected_raw if name in table_name_to_type}


def _build_multihop_lines(selected_types: set[str], lm, sql_domain_fn) -> list[str]:
    multihop_lines: list[str] = []
    _seen_path_keys: set[tuple[str, ...]] = set()
    for src_tn in selected_types:
        src_nm = lm.nodes[src_tn]
        for tgt_tn in selected_types:
            if src_tn == tgt_tn:
                continue
            paths = lm.find_paths(src_tn, tgt_tn, max_hops=4)
            multihop_paths = [p for p in paths if len(p) >= 2]
            if not multihop_paths:
                continue
            shortest = min(multihop_paths, key=len)
            path_key = tuple(
                f"{r.source_label}:{r.join_source_column}:{r.target_label}" for r in shortest
            )
            if path_key in _seen_path_keys:
                continue
            _seen_path_keys.add(path_key)
            node_chain = [src_nm] + [lm.nodes[r.target_label] for r in shortest]
            hops_str = " → ".join(
                f"{sql_domain_fn(n.domain_id)}.{n.table_name}" for n in node_chain
            )
            multihop_lines.append(f"Multi-hop path ({len(shortest)} hops): {hops_str}")
            for r in shortest:
                s_nm = lm.nodes[r.source_label]
                t_nm = lm.nodes[r.target_label]
                multihop_lines.append(
                    f"  JOIN {sql_domain_fn(t_nm.domain_id)}.{t_nm.table_name}"
                    f" ON {s_nm.table_name}.{r.join_source_column}"
                    f" = {t_nm.table_name}.{r.join_target_column}"
                )
    return multihop_lines


def _build_relevant_type_names(selected_types: set[str], lm, user_nodes: dict) -> set[str]:
    """The tables the generation's schema lists: the selected tables and those on the paths
    between them. When the selection named no table (REQ-603, amended 2026-12-15), the generation
    still reads a schema, every table of ``user_nodes`` the role may query, with no path between
    them given."""
    if not selected_types:
        return set(user_nodes)
    hop_type_names: set[str] = set()
    for src_tn in selected_types:
        for tgt_tn in selected_types:
            if src_tn == tgt_tn:
                continue
            for path in lm.find_paths(src_tn, tgt_tn, max_hops=4):
                for r in path:
                    hop_type_names.add(r.source_label)
                    hop_type_names.add(r.target_label)
    return selected_types | hop_type_names


def _parameters_in_sql(ctx, table_id: int) -> dict:  # REQ-355, REQ-1986
    """Each parameter of a table, by the name SQL binds it under: its own, or its column's where
    its own name is read as a result column (``CompilationContext.parameter_names``)."""
    bound = ctx.parameter_names.get(table_id, {})
    return {
        (fact.name if fact.name.lower() in bound else fact.column): fact
        for fact in ctx.parameters.get(table_id, ())
    }


def _build_schema_block(
    all_tables: list,
    relevant_type_names: set[str],
    ctx,
    sql_domain_fn,
    multihop_lines: list[str],
    scope: "frozenset[str] | None",
) -> tuple[str, dict[str, set[str]]]:
    """``scope`` (REQ-2253): no approved join to a table outside the selected domains is listed;
    ``None`` lists every join of the role's surface. A table's parameters are listed apart from its
    columns (REQ-355)."""
    from provisa.compiler.sql_rewrite import semantic_table_name
    from provisa.nl.junctions import junction_joins

    schema_lines: list[str] = []
    table_columns: dict[str, set[str]] = {}
    for tbl in all_tables:
        if tbl.type_name not in relevant_type_names:
            continue
        cols = ctx.aggregate_columns.get(tbl.table_id, [])
        col_names = [
            ctx.physical_to_sql.get((tbl.table_id, col_name), col_name) for col_name, _ in cols
        ]
        col_list = ", ".join(col_names)
        tbl_sql = semantic_table_name(tbl)
        parameters = _parameters_in_sql(ctx, tbl.table_id)
        table_columns[tbl_sql.lower()] = {c.lower() for c in (*col_names, *parameters)}
        schema_lines.append(f"Table {sql_domain_fn(tbl.domain_id)}.{tbl_sql}")
        schema_lines.append(f"  Columns: {col_list or '(unknown)'}")
        for label, required in (("Needs a value", True), ("Takes a value", False)):
            if named := [
                f"{name} ({fact.type})"
                for name, fact in parameters.items()
                if fact.required is required
            ]:
                schema_lines.append(f"  {label}: {', '.join(named)}")
        for (src_type, _), jm in ctx.joins.items():
            if src_type == tbl.type_name and (scope is None or jm.target.domain_id in scope):
                tgt_sql = semantic_table_name(jm.target)
                schema_lines.append(
                    f"  Approved JOIN: {sql_domain_fn(jm.target.domain_id)}.{tgt_sql} "
                    f"ON {tbl_sql}.{jm.source_column} = {tgt_sql}.{jm.target_column}"
                )
        schema_lines += [
            f"  Approved JOIN: {join}"
            for join in junction_joins(
                tbl, ctx, lambda t: f"{sql_domain_fn(t.domain_id)}.{semantic_table_name(t)}", scope
            )
        ]

    schema_block = "\n".join(schema_lines)
    if multihop_lines:
        schema_block += (
            "\n\nMulti-hop join paths (use these when tables are not directly joined):\n"
            + "\n".join(multihop_lines)
        )
    return schema_block, table_columns


def _check_columns_exist(tree, table_columns: dict[str, set[str]]) -> str | None:
    """Return an error if a column is referenced that does not exist on its table.

    `_check_qualifier_binding` only confirms the table qualifier itself is a real
    FROM/JOIN relation; it does not check the column exists on that table. This is
    the gap that let a plausible-looking, structurally-valid column reference (e.g.
    a typo'd or hallucinated name) reach the query engine, where it fails as a
    catalog/analyzer error instead of a caught, retryable generation error.
    """
    from sqlglot import exp

    for col in tree.find_all(exp.Column):
        if not col.table:
            continue
        columns = table_columns.get(col.table.lower())
        if columns is None:
            continue  # unresolved qualifier — reported by _check_qualifier_binding
        if col.name.lower() not in columns:
            valid = ", ".join(sorted(columns))
            return (
                f"Unknown column '{col.table}.{col.name}' — this table's columns are: "
                f"{valid}. Use only the column names listed for this table in the schema."
            )
    return None


def _check_tables_within(tree, table_columns: dict[str, set[str]]) -> str | None:  # REQ-2253
    """Return an error if a table outside the selected domains' schema block is read.

    Run only when the domain filter narrowed the question: the schema block then lists every
    table the statement may read, and a table the model named from elsewhere is refused before
    it is run, so nothing outside the selected domains is read.
    """
    from sqlglot import exp

    from provisa.compiler.cte_utils import names_a_cte_in_scope

    outside = sorted(
        {
            t.name
            for t in tree.find_all(exp.Table)
            if t.name and t.name.lower() not in table_columns and not names_a_cte_in_scope(t)
        }
    )
    if outside:
        return (
            f"Table(s) not in the available tables: {', '.join(outside)}. Use only the tables "
            "listed in the schema."
        )
    return None


# REQ-1362: phrase -> aggregate function(s) it implies, checked against the generated SQL after
# parsing so a plain SELECT that drops the implied aggregate (observed for AVG) triggers a retry
# instead of silently returning unaggregated rows.
_AGG_KEYWORD_FUNCS: dict[str, tuple[str, ...]] = {
    "average": ("AVG",),
    "avg": ("AVG",),
    "mean": ("AVG",),
    "sum": ("SUM",),
    "total": ("SUM", "COUNT"),  # of an amount, or of things
    "count": ("COUNT", "SUM"),  # of rows, or of a column that holds counts
    "number of": ("COUNT", "SUM"),
    "how many": ("COUNT", "SUM"),
    "minimum": ("MIN", "ORDER BY"),  # the value itself, or the row that has it
    "lowest": ("MIN", "ORDER BY"),
    "smallest": ("MIN", "ORDER BY"),
    "maximum": ("MAX", "ORDER BY"),
    "highest": ("MAX", "ORDER BY"),
    "largest": ("MAX", "ORDER BY"),
}


def _check_missing_aggregate(question: str, tree) -> str | None:  # REQ-1362
    """Flag a generated SQL tree that omits an aggregate function implied by the question's
    phrasing (e.g. "average price" -> AVG). Returns a retry error message, or None if the
    question implies no aggregate or the SQL already contains a matching one."""
    from sqlglot import exp

    agg_types_by_name = {
        "AVG": exp.Avg,
        "SUM": exp.Sum,
        "COUNT": exp.Count,
        "MIN": exp.Min,
        "MAX": exp.Max,
        "ORDER BY": exp.Order,
    }
    present = {name for name, cls in agg_types_by_name.items() if tree.find(cls) is not None}
    q = question.lower()
    for phrase, funcs in _AGG_KEYWORD_FUNCS.items():
        if not re.search(r"\b" + re.escape(phrase) + r"\b", q):
            continue
        if any(f in present for f in funcs):
            continue
        names = " or ".join(f if f == "ORDER BY" else f"{f}()" for f in funcs)
        return (
            f"The question's phrase {phrase!r} implies {names}, and the generated SQL has none. "
            f"Use {names} on the measure the question asks for."
        )
    return None


#: How often a statement is asked for before its last error is the answer.
_SQL_ATTEMPTS = 3


async def _run_sql_generation_loop(
    question: str,
    schema_block: str,
    ctx,
    gov_ctx,
    role_obj,
    raw_tables: list,
    table_columns: dict[str, set[str]],
    *,
    config: dict | None = None,
    api_keys: dict[str, str] | None = None,
    check: "Callable[[str], Awaitable[str | None]] | None" = None,
    any_join: bool,
    scoped: bool,
) -> tuple[str, int, str]:
    """``check``: the governed run of a generated statement, answering its error or None -- given,
    it takes the place of the local governance check, so the statement is refined against the
    path it runs on (the NL page shows no statement with an error). ``any_join`` (REQ-603): it may
    join tables outside the approved relationships. :class:`~provisa.nl.declined.CannotAnswer`
    when the writer says, and says again when asked once more, that no statement answers the
    question.
    ``scoped`` (REQ-2253): the domain filter narrowed the schema block, so a statement reading a
    table it does not list is refined against, never run."""
    import sqlglot
    from provisa.llm.client import ProvisaLLMClient
    from provisa.compiler.sql_validator import validate_sql
    from provisa.nl.declined import RETRY, CannotAnswer, asked_again, declined, how_to_decline
    from provisa.nl.prompt import EVERY_COLUMN, NEEDS_A_VALUE
    from provisa.compiler import pivot
    from provisa.nl.sql_group_by import (
        GROUP_BY_GUIDANCE,
        PIVOT_GUIDANCE,
        check_distinct_json_agg,
        check_group_by_semantics,
    )

    joins = (
        "where an 'Approved JOIN' condition listed above relates two tables, use it. Where none "
        "does, join them on the listed columns that hold the same thing (e.g. orders.customer_id "
        "= customers.id).\n"
        if any_join
        else "use ONLY the 'Approved JOIN' conditions listed above, character for character. "
        "Never write a JOIN ON condition that is not in the list above.\n"
    )
    declining = how_to_decline(*(() if any_join else ("RELATIONSHIP",)), "DATA")
    sql_gen_system = (
        "You are a SQL generator for the Provisa data platform.\n"
        "Output ONLY a valid PostgreSQL SELECT statement, or the one line rule 6 gives for a "
        "question none can answer — no explanation, no markdown, no code fences.\n\n"
        f"Available tables and approved joins:\n{schema_block}\n\n"
        "STRICT RULES — violating any rule causes a validation error:\n"
        "1. Table names: use domain.table_name exactly as listed (e.g. pet_store.pets). Never quote schema names.\n"
        "2. Column names: use ONLY the column names listed under each table, exactly as shown (case-sensitive). Never invent names. "
        f"{NEEDS_A_VALUE} In SQL such a name is listed under 'Needs a value' or 'Takes a value': "
        "give it by equality in WHERE or an approved join, and never select it.\n"
        f"3. JOINs: {joins}"
        "4. Include a LIMIT clause (default 100).\n"
        "5. Never use table aliases. In SELECT, ON, and WHERE, qualify every column "
        "with the BARE table name only — never the domain/schema prefix. Use "
        "table.column exactly as written in the approved joins (e.g. inquiries.user_id "
        "and animal_breeds.name — NOT pet_store.inquiries.user_id, NOT ab.name). "
        "The domain prefix (pet_store., shelter.) is used ONLY in FROM/JOIN table refs, "
        "never in a column reference. A FROM/JOIN clause must not introduce an alias "
        "either (write 'JOIN pet_store.pets ON ...', never 'JOIN pet_store.pets p ON ...').\n"
        f"6. {declining}\n"
        "7. Aggregate every measure/quantity phrase in the question: 'average'/'mean' -> AVG(), "
        "'sum' -> SUM(), 'total' -> SUM() of an amount or COUNT() of things, "
        "'count'/'number of'/'how many' -> COUNT(), or SUM() of a column that holds counts, "
        "'minimum'/'lowest'/'smallest' -> MIN(), 'maximum'/'highest'/'largest' -> MAX(), or "
        "ORDER BY where the question asks for the row that has it. "
        "Never return the bare column when the question asks for one of these — wrap it in the "
        "matching aggregate function.\n"
        f"8. {GROUP_BY_GUIDANCE}\n"
        f"9. {PIVOT_GUIDANCE} Its source's alias and its name are the only aliases allowed.\n"
        f"10. {EVERY_COLUMN['sql']}\n"
        "11. Output only the SQL statement, or the one line of rule 6 — no explanation, no "
        "markdown fences."
    )

    _sql_gen = ProvisaLLMClient("sql_generation", config=config, api_keys=api_keys)
    last_error: str = ""
    last_sql: str = ""
    attempt: int = 0
    current_prompt: str = question
    said: CannotAnswer | None = None
    outside: str | None = None  # the error that refused a join outside the relationships

    for attempt in range(1, _SQL_ATTEMPTS + 1):
        if last_error:
            current_prompt = (
                f"{question}\n\nPrevious attempt:\n{last_sql}\n\n"
                f"Error: {last_error}\nFix this error and output only the corrected SQL. {RETRY}"
            )

        last_sql = await _sql_gen.complete(
            prompt=current_prompt,
            system=sql_gen_system,
            max_tokens=1024,
        )
        last_sql = last_sql.strip()
        decline = declined(last_sql)
        if decline is not None:
            if said is not None or attempt == _SQL_ATTEMPTS:
                raise decline
            said = decline
            last_error = asked_again(decline)
            continue
        if last_sql.startswith("```"):
            last_sql = "\n".join(
                line for line in last_sql.splitlines() if not line.strip().startswith("```")
            ).strip()

        try:
            tree = sqlglot.parse_one(last_sql, read="postgres")
        except Exception as exc:
            last_error = str(exc)
            continue

        try:
            # REQ-2474: judged as the plain SQL a PIVOT stands for; the statement keeps it.
            pivot.rewrite(tree, pivot.served_columns(gov_ctx))
        except pivot.PivotRefused as exc:
            last_error = str(exc)
            continue

        binding_error = _check_qualifier_binding(tree)
        if binding_error:
            last_error = binding_error
            continue

        column_error = _check_columns_exist(tree, table_columns)
        if column_error:
            last_error = column_error
            continue

        outside_error = _check_tables_within(tree, table_columns) if scoped else None
        if outside_error:
            last_error = outside_error
            continue

        missing_agg_error = _check_missing_aggregate(question, tree)
        if missing_agg_error:
            last_error = missing_agg_error
            continue

        group_by_error = check_group_by_semantics(tree) or check_distinct_json_agg(tree)
        if group_by_error:
            last_error = group_by_error
            continue

        if check is not None:
            checked_error = await check(last_sql)
            if checked_error:
                last_error = checked_error
                continue
        else:
            # REQ-913: the statement's tree, lowered, is judged; it is never written back to text.
            physical = lowered_to_physical(tree.copy(), ctx)
            violations = validate_sql(
                physical, ctx, gov_ctx, role_obj, raw_tables, bypass_relationship_guard=any_join
            )
            if violations:
                last_error = "; ".join(f"[{v.code}] {v.message}" for v in violations)
                if any(v.code == "V002" for v in violations):
                    outside = last_error
                continue

        last_error = ""
        break

    if last_error and last_error == outside:
        # REQ-603: every attempt needed a join the choice does not allow.
        raise CannotAnswer("RELATIONSHIP", last_error)
    return last_sql, attempt, last_error


class NLToSQLRequest(BaseModel):
    question: str
    # REQ-2253: the domain filter's selection; absent is every domain the role reaches. A list,
    # not one joined string: the no-domain domain's id is the empty string.
    domains: list[str] | None = None
    role: str = "org_admin"  # REQ-1327: dev default is the DATA-plane admin; "admin"≡platform_admin is control-plane
    strict: SentChoice = API  # REQ-603, REQ-1400: what the statement may use


@router.post("/nl-to-sql")
async def nl_to_sql_endpoint(  # REQ-354, REQ-355, REQ-356, REQ-357, REQ-358, REQ-359, REQ-2469
    raw_request: Request,
    request: NLToSQLRequest,
    x_provisa_role: str | None = Header(None),
):
    """Translate a natural-language question to Semantic SQL via Claude.

    Validates the generated SQL with sqlglot and retries (up to 3 attempts)
    feeding parse errors back to Claude.
    """
    from provisa.api.admin.capabilities import require_capability_request
    from provisa.api.app import state
    from provisa.compiler.naming import domain_to_sql_name
    from provisa.core.org_secrets import read_org_api_keys
    from provisa.pgwire.governed_plan import role_governance
    from provisa.core.org_settings import resolve_org_config

    # REQ-2469: the right the SQL page asks for, before anything is spent on the question.
    require_capability_request(raw_request, Capability.QUERY_DEVELOPMENT.value)

    role_id = _resolve_role_id(raw_request, x_provisa_role, request)
    surface = role_surface(state, role_id)  # one snapshot: the parts are of one build
    if surface is None:
        raise ApiError(
            400, "data.no_schema_for_role", f"No schema for role {role_id!r}", role_id=role_id
        )

    from provisa.nl.scope import selected_scope
    from provisa.security.rights import require_role

    role_obj = require_role(state.roles, role_id)
    scope = selected_scope(role_obj, request.domains)

    from provisa.nl.declined import CannotAnswer, with_next_choice
    from provisa.nl.runner import choice_in_force, nl_may_bypass

    choice = choice_in_force(request.strict, role_id, state)

    def _declined(said: CannotAnswer) -> ApiError:
        reason = with_next_choice(said, choice, nl_may_bypass(role_id, state))
        return ApiError(422, "data.question_not_answered", f"Not answered: {reason}", reason=reason)

    if choice == API:
        from provisa.nl.runner import _generate_graphql_sql_from_nl

        try:
            _graphql, sql, cypher, error = await _generate_graphql_sql_from_nl(
                request.question, role_id, state, scope=scope
            )
        except CannotAnswer as said:
            raise _declined(said) from said
        if error:
            raise ApiError(
                422,
                "data.sql_generation_failed",
                f"Could not generate valid SQL by way of the API languages: {error}",
                error=str(error),
            )
        return {"sql": sql, "cypher": cypher, "attempts": 1}

    ctx = surface.context
    gov_ctx = role_governance(state, surface, role_id)
    raw_tables = getattr(state, "tables", [])

    all_tables, _user_nodes, _table_name_to_type, _lm = _collect_nl_user_tables(
        ctx, role_obj["domain_access"], scope
    )

    def _sql_domain(domain_id: str | None) -> str:
        return domain_to_sql_name(domain_id) if domain_id else "default"

    assert state.model_db is not None
    llm_config = await resolve_org_config(state.model_db)
    llm_api_keys = await read_org_api_keys(state.model_db)

    selected_types = await _run_table_selection(
        _user_nodes,
        request.question,
        _sql_domain,
        _table_name_to_type,
        junctions=_nl_junctions(all_tables, ctx, _lm, _user_nodes),
        config=llm_config,
        api_keys=llm_api_keys,
    )

    multihop_lines = _build_multihop_lines(selected_types & _lm.nodes.keys(), _lm, _sql_domain)
    relevant_type_names = _build_relevant_type_names(selected_types, _lm, _user_nodes)
    schema_block, table_columns = _build_schema_block(
        all_tables, relevant_type_names, ctx, _sql_domain, multihop_lines, scope
    )

    try:
        last_sql, attempt, last_error = await _run_sql_generation_loop(
            request.question,
            schema_block,
            ctx,
            gov_ctx,
            role_obj,
            raw_tables,
            table_columns,
            config=llm_config,
            api_keys=llm_api_keys,
            any_join=choice == ANY_JOIN,
            scoped=scope is not None,
        )
    except CannotAnswer as said:
        raise _declined(said) from said

    if last_error:
        raise ApiError(
            422,
            "data.sql_generation_failed",
            f"Could not generate valid SQL after 3 attempts: {last_error}",
            error=str(last_error),
        )

    from provisa.cypher.sql_to_cypher_helpers import UnresolvedRelationship
    from provisa.nl.runner import GUARD_OPT_OUT, best_effort_cypher_for_sql

    assert last_sql is not None
    # REQ-603: with any join it opts out of the relationship guard, as it was judged.
    shown = f"{GUARD_OPT_OUT}\n{last_sql}" if choice == ANY_JOIN else last_sql
    try:
        cypher = best_effort_cypher_for_sql(last_sql, ctx, role_id, state)
    except UnresolvedRelationship as exc:
        # REQ-464: a join no one relationship type resolves has no Cypher form; it says so by name.
        return {"sql": shown, "cypher": None, "cypher_error": str(exc), "attempts": attempt}

    return {"sql": shown, "cypher": cypher, "attempts": attempt}


@router.get("/engine/state")
async def engine_state_endpoint(raw_request: Request):  # REQ-1516
    """What the engine THIS request's org queries is doing, without starting it.

    The org is taken off the request, not a parameter, so the answer is about the engine the caller
    actually dispatches to: the shared shard on the pooled lane, the org's own coordinator on the
    dedicated one (REQ-1510), and ``always-on`` for a BYO engine or a non-provisioning install. A
    Pro org watching the shared shard's state would be told its engine is ready while its own is
    still coming up.

    ``stopped``/``starting`` is what the UI waits on instead of rendering an unexplained spinner for
    the ~2-4min a cold start takes. Reporting only — a poll must never wake the shard it is
    watching, or an idle tab keeps a pod alive indefinitely (REQ-1448, REQ-1464).
    """
    from provisa.api.app import state
    from provisa.federation.engine_wake import engine_state

    from provisa.core.request_context import require_current_org

    org_id = require_current_org()
    return {"org_id": org_id, "state": await engine_state(state, org_id)}


@router.post("/engine/prewarm", status_code=202)
async def engine_prewarm_endpoint(raw_request: Request):  # REQ-1516
    """Start this org's engine now, and return without waiting for it.

    Sign-in already prewarms (REQ-1471), which covers a session that queries soon after it starts.
    It does not cover the tab left open past the idle window — the shard is reaped underneath it and
    the next query pays the full cold start. The UI calls this when the operator arrives at a query
    surface, so the node is provisioning while they are still reading schemas and composing.

    202, not 200: the wake is accepted, not completed. Whether it finished is
    ``GET /data/engine/state``, and the query path runs the same wake regardless, so a prewarm that
    fails costs the session the head start and nothing else.
    """
    from provisa.api.app import state
    from provisa.federation.engine_wake import prewarm_engine

    from provisa.core.request_context import require_current_org

    org_id = require_current_org()
    prewarm_engine(state, org_id)
    return {"org_id": org_id, "accepted": True}


class QueryRequest(BaseModel):
    query: str
    params: dict = {}  # REQ-352: refused with a Cypher query, whose values are its variables
    variables: dict | None = None
    role: str = "org_admin"  # REQ-1327: dev default is the DATA-plane admin; "admin"≡platform_admin is control-plane


@router.post("/query")
async def unified_query_endpoint(  # REQ-001, REQ-267, REQ-345
    raw_request: Request,
    request: QueryRequest,
    x_provisa_role: str | None = Header(None),
    accept: str | None = Header(None),
    x_provisa_stats: str | None = Header(None),
    x_provisa_trace: str | None = Header(None),  # REQ-1910: forwarded to the GraphQL endpoint
):
    """Execute a GraphQL, SQL, Cypher or SPARQL query; auto-detected from syntax.

    Returns { columns, rows } for Cypher/SQL, and for a SPARQL SELECT (REQ-2070) one row per
    solution and one column per projected variable.
    Returns { data } for GraphQL (native format).

    The three targets are called as plain functions, so FastAPI resolves no parameter of theirs:
    every header they declare has to be declared here and passed by keyword, or the callee receives
    the ``Header(...)`` default object itself — a Query default is truthy and an Accept default is
    not a string, which is what produced the 410 on Cypher and the 500 on SQL (issue #104).
    """

    role_id = _resolve_role_id(raw_request, x_provisa_role, request)

    target = detect_target(request.query)

    if target == "sparql":  # REQ-2070
        from provisa.api.rest.sparql_router import sparql_table

        return await sparql_table(request.query, raw_request)

    if target == "cypher":
        from provisa.api.rest.cypher_router import CypherRequest, cypher_query

        # What was sent, and no more: the Cypher request refuses ``params`` by name (REQ-352).
        body = CypherRequest.model_validate(
            request.model_dump(include={"query", "params", "variables"}, exclude_unset=True)
        )
        return await cypher_query(body, raw_request, query_id=None, x_provisa_stats=x_provisa_stats)

    if target == "graphql":
        from provisa.api.data.endpoint import graphql_endpoint, graphql_header_parameters
        from provisa.api.data.endpoint import GraphQLRequest as GQLRequest

        # REQ-137: read as /data/graphql reads them; SQL and Cypher read theirs from raw_request.
        sent = graphql_header_parameters(raw_request)
        gql_req = GQLRequest(query=request.query, variables=request.variables, role=role_id)
        return await graphql_endpoint(
            raw_request,
            gql_req,
            x_provisa_role=x_provisa_role,
            accept=accept,
            x_provisa_redirect=sent["x_provisa_redirect"],
            x_provisa_redirect_threshold=sent["x_provisa_redirect_threshold"],
            x_provisa_redirect_format=sent["x_provisa_redirect_format"],
            x_provisa_stats=x_provisa_stats,
            x_provisa_normalized=None,
            x_provisa_trace=x_provisa_trace,
        )

    # SQL
    sql_req = SQLRequest(sql=request.query, role=role_id)
    return await sql_endpoint(
        raw_request,
        sql_req,
        x_provisa_role=x_provisa_role,
        accept=accept,
        x_provisa_stats=x_provisa_stats,
    )
