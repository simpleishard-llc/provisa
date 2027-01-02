# Copyright (c) 2026 Kenneth Stott
# Canary: 2f87c2de-a092-4613-b94c-3899f4b2b39a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""gRPC Arrow Flight server for Provisa (REQ-045, REQ-126).

Clients send a GraphQL query as the Flight ticket, receive Arrow record batches.
When Trino is the engine, its results reach Provisa through the Zaychik Flight SQL
proxy, which is required: there is no other route, and when the proxy can't be reached
the request fails once its retries are spent.

The catalog path exposes the semantic layer as a read-only JDBC catalog.
"""

# Requirements: REQ-045, REQ-051, REQ-126, REQ-143, REQ-144, REQ-145, REQ-146, REQ-267, REQ-345, REQ-369

from __future__ import annotations

from provisa.api.flight.redaction import redact_errors as _redact_errors

from provisa.api.role_surface import role_surface

import contextvars
import functools
import inspect
import json
import logging
import re
from collections.abc import Callable, Iterable, Iterator
from typing import TYPE_CHECKING, Any, TypeVar, cast

from provisa.federation.execution_auth import plan_authorization

import pyarrow as pa
import pyarrow.flight as flight

from provisa.auth import bearer
from provisa.auth.models import DIRECTORY_NOT_ASKED, DirectoryUnreachable
from provisa.api.flight import flightsql, flightsql_catalog, sessions
from provisa.api.flight.compression import generator_stream, record_batch_stream
from provisa.api.flight.catalog import (
    CatalogTable,
    build_catalog_tables,
    role_sees_metric,
    catalog_table_to_arrow_schema,
    catalog_table_to_flight_info,
    command_to_flight_info,
)
from provisa.compiler.directives import cache_hint_for, extract_directives_from_cypher_comments
from provisa.core import request_deadline
from provisa.core.connection_loop import current_connection_loop, run_on_connection_loop
from provisa.core.limits import request_timeout_for  # REQ-1905: Flight's own request timeout
from provisa.core.rpc_loop import hold_loop_for_stream as _hold_loop_for_stream
from provisa.core.rpc_loop import run_rpc as _run_rpc
from provisa.executor.formats.arrow import rows_to_arrow_table
from provisa.otel_compat import get_tracer as _get_tracer
from provisa.otel_compat import in_request_span as _in_request_span
from provisa.otel_compat import request_span as _request_span
from provisa.security.high_security import high_security_wire_reject
from provisa.cypher.detect import with_language
from provisa.sparql_query.detect import is_sparql
from provisa.transpiler.router import Route
from provisa.audit.context import current_answer
from provisa.usage.delivery import Answer, answering

_tracer = _get_tracer(__name__)

if TYPE_CHECKING:
    from graphql import GraphQLSchema

    from provisa.api.app import AppState
    from provisa.api.rate_limit import RateLimiter
    from provisa.compiler.sql_gen import CompiledQuery
    from provisa.proto import Flight_pb2

log = logging.getLogger(__name__)

T = TypeVar("T")

# REQ-2070: the identity a ticket's caller was authenticated as (None on a deployment that
# authenticates nobody), bound by _as_ticket_caller for the ticket's body: a SPARQL read runs in
# that principal's graph session. A minted call's body (_as_minted_caller) binds none.
_ticket_identity: contextvars.ContextVar[Any] = contextvars.ContextVar("flight_ticket_identity")

# REQ-1882 (amended 2026-09-29): the entire request runs on its handler thread. pyarrow.flight
# serves each RPC on a gRPC handler thread (recycled between calls — thread-local state does not
# survive from one call to the next), so each RPC checks a ConnectionLoop out for its duration and
# runs every coroutine — auth, org resolution, rate limiting, governance, residency, audit — on it
# via ``loop.run_until_complete`` on that same thread. A do_get whose result streams from the
# loop after the handler returns (a DIRECT server-side cursor) keeps the loop until the stream
# ends; the stream is drained on the same handler thread.


# A statement that opens with WITH is in either language: provisa.cypher.detect tells which.
_SQL_PREFIX = re.compile(r"\s*SELECT\b", re.IGNORECASE)
_CYPHER_PREFIX = re.compile(
    r"\s*(MATCH|OPTIONAL\s+MATCH|CALL|MERGE|CREATE|RETURN)\b", re.IGNORECASE
)
# A ticket's text is a GraphQL document, or a data write (a Flight SQL update carries those, REQ-2175)
# when it opens as one; what opens as no language here is answered by the SQL pipeline, whose refusal
# is then the one every surface gives (provisa/compiler/served_statements.py).
_NOT_SQL_PREFIX = re.compile(
    r"(?:[\s,\ufeff]|#[^\n]*(?:\n|$))*"
    r"(?:\{|\"|(?:query|mutation|subscription|fragment|INSERT|UPDATE|DELETE|TRUNCATE)\b|$)",
    re.IGNORECASE,
)
# Leading comments a statement may carry before its first keyword — e.g. the REQ-544 response-cache
# opt-in `-- @provisa cache=true` (SQL) or a `// @provisa ...` hint (Cypher) — skipped when the
# statement's language is detected.
_SQL_LEADING_COMMENTS = re.compile(r"(?:\s*(?:--[^\n]*(?:\n|$)|/\*.*?\*/))*", re.DOTALL)
_CYPHER_LEADING_COMMENTS = re.compile(r"(?:\s*(?://[^\n]*(?:\n|$)|/\*.*?\*/))*", re.DOTALL)


async def _prepare_engine_residency(state, plan) -> None:
    """Land ENGINE-route residency in ONE coroutine (REQ-1887).

    Thin wrapper around the shared ``provisa.federation.query_residency.prepare_engine_residency``
    (moved there so pgwire's own ENGINE-route dispatch can reuse the identical fold without a
    Flight<->pgwire cross-import — see that function's docstring)."""
    from provisa.federation.query_residency import prepare_engine_residency

    await prepare_engine_residency(state, plan)


async def _run_with_org(org_id: str | None, env: str | None, coro):
    """Bind ``current_org`` and ``current_env`` inside the RPC's connection-loop coroutine
    (REQ-1266, REQ-1503).

    The loop's task copies the handler thread's context, so this makes the org and environment the
    caller read off the thread explicit around the awaited work."""
    if org_id is None:
        return await coro
    from provisa.core.request_context import (
        reset_current_env,
        reset_current_org,
        set_current_env,
        set_current_org,
    )

    token, env_token = set_current_org(org_id), set_current_env(env)
    try:
        return await coro
    finally:
        reset_current_env(env_token)
        reset_current_org(token)


async def _validate_flight_credential(state, token: str):
    """Validate a Flight client's credential and return its identity (REQ-1263): the one bearer
    validation every credential-only transport uses (``auth.bearer``)."""
    from provisa.auth.bearer import validate_bearer_credential

    return await validate_bearer_credential(state, token, "a Flight client")


async def _resolve_identity_org(state, identity, request: dict[str, object]) -> str:
    """The org an authenticated Flight session binds (REQ-1266, REQ-1337).

    The same membership rule MCP and pgwire use: the principal's own memberships decide, and a
    ticket's ``org`` is a REQUEST honored only for a principal holding the cross-org right.
    """
    if not getattr(state, "multitenancy", False):
        # A single-tenant deployment has one org, and nothing names it (REQ-1235).
        return state.org_id
    from provisa.api.org_resolve import resolve_session_org
    from provisa.auth.held_assignments import may_act_cross_org

    requested = request.get("org")
    # REQ-802: the cross_org right of the roles the principal holds, not its credential's claims.
    return await resolve_session_org(
        state,
        user_id=identity.user_id,
        can_act_any_org=await may_act_cross_org(state, identity),
        requested_org=requested if isinstance(requested, str) else None,
        credential_org=identity.active_org_id,  # REQ-1235
        named_by='set "org" in the ticket',
    )


async def _resolve_identity_serving(state, identity, request: dict[str, object]) -> tuple[str, str]:
    """The org an authenticated Flight session binds and the environment of it it is served by,
    its runtime built (REQ-1266, REQ-1503, REQ-1596): the environment by HTTP's rule for a request
    naming none (:func:`provisa.api.env_routing.serve_session_env`)."""
    from provisa.api.env_routing import serve_session_env

    org_id = await _resolve_identity_org(state, identity, request)
    return org_id, await serve_session_env(state, org_id, identity)


def _after_leading_comments(comments: re.Pattern[str], query: str) -> int:
    m = comments.match(query)
    assert m is not None  # every part of the pattern is optional: it matches any string
    return m.end()


def _is_sql(query: str) -> bool:
    return with_language(query) == "sql" or bool(
        _SQL_PREFIX.match(query, _after_leading_comments(_SQL_LEADING_COMMENTS, query))
    )


def _is_cypher(query: str) -> bool:
    return with_language(query) == "cypher" or bool(
        _CYPHER_PREFIX.match(query, _after_leading_comments(_CYPHER_LEADING_COMMENTS, query))
    )


def _sparql_refusal(response: Any) -> Exception:  # REQ-2070
    """A SPARQL refusal (a graph surface's ApiError response) as Flight answers a refusal: a
    permission refusal as unauthorized, every other one as the server error naming it."""
    detail = str(json.loads(bytes(response.body))["detail"])
    if response.status_code == 403:
        return flight.FlightUnauthorizedError(detail)  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    return _flight_error(detail)


def _sparql_column(cells: list[Any]) -> "pa.Array":  # REQ-2070
    """One projected variable's cells (sparql_router.plain_value) as an Arrow column: boolean when
    every bound cell is a boolean, int64 when every one is an integer, float64 when every one is a
    number, null-typed when none is bound, and otherwise text -- a variable binding terms of more
    than one kind -- each cell its term's lexical form. An unbound cell is null."""
    bound = [c for c in cells if c is not None]
    if not bound:
        return pa.nulls(len(cells))
    if all(isinstance(c, bool) for c in bound):
        return pa.array(cells, type=pa.bool_())
    if not any(isinstance(c, bool) for c in bound):
        if all(isinstance(c, int) for c in bound):
            return pa.array(cells, type=pa.int64())
        if all(isinstance(c, (int, float)) for c in bound):
            return pa.array(cells, type=pa.float64())
    return pa.array(
        [
            None if c is None else ("true" if c else "false") if isinstance(c, bool) else str(c)
            for c in cells
        ],
        type=pa.string(),
    )


def _sparql_table(columns: list[str], rows: list[list[Any]]) -> "pa.Table":  # REQ-2070
    """A SPARQL SELECT's table (sparql_router.select_table) as Arrow: one column per projected
    variable, in projection order (:func:`_sparql_column`)."""
    return pa.Table.from_arrays(
        [_sparql_column([row[i] for row in rows]) for i in range(len(columns))], names=columns
    )


def _report_table(table: "pa.Table") -> None:
    """Meter a materialized Flight result as egress (REQ-1452).

    ``nbytes`` is the Arrow buffer size, not the IPC frame size: pyarrow's writer exposes no Python
    byte seam, so this is an approximation missing framing metadata.
    """
    from provisa.core.request_context import current_org
    from provisa.core.egress import report

    report(current_org.get(), table.nbytes)
    answer = current_answer()
    if answer is not None:
        answer.sent(table.nbytes)


def _metered_batches(batches):
    """Meter a lazy Flight result batch by batch (REQ-1452).

    The org is captured eagerly because pyarrow drains this generator after ``do_get`` returned and
    reset the ticket's org.
    """
    from provisa.core.request_context import current_org
    from provisa.core.egress import report

    org_id = current_org.get()

    def _metered() -> Iterator[Any]:
        for batch in batches:
            report(org_id, batch.nbytes)
            yield batch

    answer = current_answer()
    return _metered() if answer is None else answer.streaming(_metered(), _nbytes)


def _nbytes(batch: Any) -> int:
    return batch.nbytes


_WHERE_PRED_RE = re.compile(
    r"(\w+)\s*=\s*(?:'([^']*)'|([-]?\d+\.\d+)|([-]?\d+))",
    re.IGNORECASE,
)


def _parse_where_variables(sql: str) -> dict[str, int | float | str]:
    """Extract col=val predicates from a WHERE clause (REQ-302)."""
    where_match = re.search(r"\bWHERE\b(.+?)(?:\bLIMIT\b|$)", sql, re.IGNORECASE | re.DOTALL)
    if not where_match:
        return {}
    clause = where_match.group(1)
    result: dict[str, int | float | str] = {}
    for m in _WHERE_PRED_RE.finditer(clause):
        col = m.group(1)
        if m.group(2) is not None:
            result[col] = m.group(2)
        elif m.group(3) is not None:
            result[col] = float(m.group(3))
        else:
            result[col] = int(m.group(4))
    return result


# gRPC refuses a response whose metadata passes its soft limit, 8 KiB, with RESOURCE_EXHAUSTED in
# place of the answer. grpc-message is percent-encoded, up to three bytes a character, so a message
# of 2,000 characters stays under the limit with the other headers beside it.
_FLIGHT_ERROR_MAX_LEN = 2000


def _audited_arrow(plan: Any, batch_gen: Any) -> Any:
    """A streamed result's record batches, with the statement's audit row written when the drain
    ends (REQ-074: ``finalize_audit(defer_to_drain=True)`` + ``audit_on_drain``) — pyarrow pulls
    them after do_get returns, so only then is the row count known."""
    from provisa.pgwire._pipeline import audit_on_drain

    return audit_on_drain(plan, batch_gen, rows_in=lambda batch: batch.num_rows)


def _capped(msg: str) -> str:
    """*msg* cut to _FLIGHT_ERROR_MAX_LEN characters, marked where it was cut."""
    if len(msg) > _FLIGHT_ERROR_MAX_LEN:
        return msg[:_FLIGHT_ERROR_MAX_LEN] + "...(truncated)"
    return msg


def _flight_error(msg: str, cause: Exception | None = None) -> flight.FlightServerError:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Wrap *msg* as a FlightServerError, capped well under gRPC's 8 KiB metadata soft limit.

    pyarrow propagates a FlightServerError's message as gRPC trailing metadata; an uncapped
    message (e.g. a validation error embedding a large SQL statement) exceeds grpc's
    max_metadata_size and surfaces to the client as an opaque RESOURCE_EXHAUSTED error
    instead of the real message.
    """
    err = flight.FlightServerError(_capped(msg))  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    if cause is not None:
        err.__cause__ = cause
    return err


class _NotFound(KeyError):
    """A name the RPC was asked for that is not there: pyarrow answers a KeyError NOT_FOUND, which
    pyarrow's Flight errors cannot (REQ-2175)."""


class _Invalid(ValueError):
    """A request the RPC refuses as given: pyarrow answers a ValueError INVALID_ARGUMENT, the
    nearest it has to ALREADY_EXISTS, which no pyarrow error answers (REQ-2175)."""


def _answer_unexpected(exc: Exception) -> Exception:
    """The client's answer to a failure that is not a Flight error: its message alone, capped
    (_flight_error), under the status pyarrow gives the exception's kind -- a ValueError
    INVALID_ARGUMENT, a KeyError NOT_FOUND, anything else UNKNOWN. pyarrow answers a raw Python
    exception with its whole traceback, chained causes included, in both grpc-message and
    x-arrow-status-detail-bin: a failure deep in the query pipeline sent 14 KB of metadata, which
    gRPC refused as RESOURCE_EXHAUSTED in place of the message (demo-bundles run 46449017574,
    provisioning). The traceback is the server log's (_logs_unexpected), not the client's."""
    if isinstance(exc, KeyError):
        # A KeyError's message is its key's repr: a key that is text is capped, so the message
        # reads as before.
        return _NotFound(*(_capped(arg) if isinstance(arg, str) else arg for arg in exc.args))
    if isinstance(exc, ValueError):
        return _Invalid(_capped(str(exc)))
    return _flight_error(str(exc))


# What a Flight RPC answers as itself: a Flight error (not found, refused, unavailable),
# NotImplementedError (a Flight SQL request Provisa does not serve, answered NOT_IMPLEMENTED), and
# the answers _answer_unexpected makes. None is a defect, so none is logged.
_ANSWERS = (flight.FlightError, NotImplementedError, _NotFound, _Invalid)  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__


def _defect_answered(name: str, exc: Exception) -> Exception:
    """Log *exc*, a failure of Flight RPC *name* that is not one of its _ANSWERS, with its
    traceback, and return the client's answer to it: its message alone (_answer_unexpected)."""
    log.error("Flight %s failed: %s", name, exc, exc_info=exc)
    return _answer_unexpected(exc)


def _logs_unexpected(rpc: Callable[..., Any]) -> Callable[..., Any]:  # REQ-2167
    """A Flight RPC's failure that is not one of its _ANSWERS is a defect: log it with its
    traceback, then answer the client its message without the traceback (_defect_answered). A
    streaming RPC (a generator) is followed to its end, as its body runs while the client reads;
    a stream an RPC returns is followed by _answered_stream."""

    if inspect.isgeneratorfunction(rpc):

        @functools.wraps(rpc)
        def _stream(*args: Any, **kwargs: Any) -> Any:
            try:
                yield from rpc(*args, **kwargs)
            except _ANSWERS:
                raise
            except Exception as exc:
                raise _defect_answered(rpc.__name__, exc) from None

        return _stream

    @functools.wraps(rpc)
    def _call(*args: Any, **kwargs: Any) -> Any:
        try:
            return rpc(*args, **kwargs)
        except _ANSWERS:
            raise
        except Exception as exc:
            raise _defect_answered(rpc.__name__, exc) from None

    return _call


def _answering(batches: Iterable[Any]) -> Iterator[Any]:  # REQ-2167
    """``batches``, each failure while pulling them answered as do_get's own are (_logs_unexpected).
    pyarrow pulls a lazy stream after do_get has returned, outside its decorator: a failure then
    was answered with its whole traceback, which passed gRPC's metadata limit and reached the
    client as RESOURCE_EXHAUSTED in place of its message."""
    try:
        yield from batches
    except _ANSWERS:
        raise
    except Exception as exc:
        raise _defect_answered("do_get stream", exc) from None


def _answered_stream(
    schema: "pa.Schema", batches: Iterable[Any], warnings: Any = ()
) -> flight.GeneratorStream:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """generator_stream over ``batches``, each failure while the client reads them answered its
    message alone (_answering)."""
    return generator_stream(schema, _answering(batches), warnings)


def _pulled_in_temp_session(batches: Any) -> Any:  # REQ-615
    """``batches``, pulled in the caller's Flight session: pyarrow pulls a lazy stream after the
    RPC has returned, so the session's temporary tables are bound again around each batch, as
    the request's deadline is (provisa.api.flight.deadline). Outside a session, ``batches``."""
    from provisa.compiler import temp_tables

    session = temp_tables.current()
    if session is None:
        return batches
    return _pull_in(session, iter(batches))


def _pull_in(session: Any, batches: Any) -> Any:
    from provisa.compiler import temp_tables

    try:
        while True:
            # Bound only for the pull: the RPC's thread serves the next call in another session.
            token = temp_tables.bind(session)
            try:
                batch = next(batches)
            except StopIteration:
                return
            finally:
                temp_tables.unbind(token)
            yield batch
    finally:
        close = getattr(batches, "close", None)
        if close is not None:
            close()


async def _in_temp_session(session: Any, coro: Any) -> Any:  # REQ-615
    """Await ``coro`` with ``session`` the temporary-table session its statements belong to."""
    from provisa.compiler import temp_tables

    token = temp_tables.bind(session)
    try:
        return await coro
    finally:
        temp_tables.unbind(token)


async def _affected(sql: str, role_id: str, state: Any) -> int:  # REQ-2175
    """``sql`` governed as ``role_id`` and run through the one pipeline: the count it affected, as
    pgwire's command tag reads it (``server._write_tag``)."""
    from provisa.executor.result import QueryResult
    from provisa.pgwire import _pipeline
    from provisa.pgwire.client_statement import ClientStatement

    # REQ-913: the statement read once where it arrives, handed on as read
    result = await _pipeline.govern_batch_final_plan_with_fn(
        ClientStatement(sql), role_id, state, deliver=None
    )
    if not isinstance(result, QueryResult):
        _pipeline.require_governed_plan(result)  # REQ-1176: verified before the engine executes
        result = await _pipeline._execute_plan(result, state)
    return result.rowcount if result.rowcount is not None else len(result.rows)


def _command_name(command: Any, raw: bytes) -> str:  # REQ-2175
    """What a Flight SQL request Provisa does not serve is called, for its NOT_IMPLEMENTED."""
    if command is not None:
        return f"{type(command).__name__} is not served"
    return f"request of {len(raw)} bytes is not a Flight SQL command"


def _ticket_budget(query: str, role_id: str, role: dict[str, Any]) -> tuple[float, str | None]:
    """The seconds a ticket may take, its stream included, and what sets them when it is not
    Flight's own request timeout (REQ-1905): for a Cypher ticket, its role's
    ``max_query_time_ms`` where that is the tighter (REQ-1174), as at the pipeline terminal."""
    from provisa.compiler.limits import role_max_query_time_ms

    timeout = request_timeout_for("flight")
    own = role_max_query_time_ms(role) if _is_cypher(query) and not is_sparql(query) else None
    if own is None or own / 1000.0 >= timeout:
        return timeout, None
    return own / 1000.0, f"role {role_id!r} max_query_time_ms"


def _ticket_variables(request: dict[str, object]) -> dict[str, object]:  # REQ-352
    """The values of a Cypher query's parameters: the ticket's ``variables``, the option every
    client sends a query's values in, whatever its language. One that is not an object is
    refused by name."""
    variables = request.get("variables")
    if variables is None:  # the query was sent without values
        return {}
    if not isinstance(variables, dict):
        raise _flight_error(f"ticket option variables must be a JSON object, not {variables!r}")
    return variables


def _ticket_as_of(request: dict[str, object]) -> str | None:  # REQ-1163
    """The time travel a ticket reads bitemporal materialized views with: its ``as_of`` option,
    an ISO 8601 time or range on the view's clock, and its ``as_recorded`` option, an ISO 8601
    time (the defaults for references that say no time of their own, REQ-1163), validated to safe SQL timestamp literals; None for a ticket that names neither. One that
    cannot be read is refused by name."""
    from provisa.mv.bitemporal import parse_as_of, parse_as_recorded, request_as_of

    values: dict[str, str | None] = {}
    for option, parse in (("as_of", parse_as_of), ("as_recorded", parse_as_recorded)):
        value = request.get(option)
        if value is not None and not isinstance(value, str):
            raise _flight_error(f"ticket option {option} must be an ISO 8601 time, not {value!r}")
        if value is not None:
            try:
                parse(value)
            except ValueError as exc:
                raise _flight_error(f"invalid ticket option {option}: {exc}", exc) from exc
        values[option] = value
    return request_as_of(values["as_of"], values["as_recorded"])


def _ticket_delivery(request: dict[str, object], role_id: str):  # REQ-1194
    """The forced redirect a ticket asks for with its ``redirect`` / ``redirect_format`` options,
    or None. Flight is a streaming transport: it is never delivered automatically (REQ-1224
    amended 2026-10-04). An option that cannot be read is refused by name."""
    from provisa.executor.redirect import (
        RedirectFormatUnknown,
        delivery_from_request,
        parse_redirect_format,
    )

    redirect = request.get("redirect", False)  # an absent option asks for no redirect
    if not isinstance(redirect, bool):
        raise _flight_error(f"ticket option redirect must be true or false, not {redirect!r}")
    fmt = request.get("redirect_format")
    if fmt is not None and not isinstance(fmt, str):
        raise _flight_error(f"ticket option redirect_format must be a format name, not {fmt!r}")
    try:
        redirect_format = parse_redirect_format(fmt) if fmt else None
    except RedirectFormatUnknown as exc:
        raise _flight_error(str(exc), exc) from exc
    return delivery_from_request(
        force_redirect=redirect, redirect_format=redirect_format, threshold=None, role=role_id
    )


def _redirect_table(handle: dict | None, delivery: Any) -> "pa.Table":  # REQ-1194
    """The one-row table a delivered ticket answers: url, format, row_count, expires_at."""
    from provisa.executor.redirect import redirect_row

    if handle is None:
        raise _flight_error("the materialize terminal answered rows instead of a delivery handle")
    url, fmt, row_count, expires_at = redirect_row(handle, delivery)
    return pa.table(
        {
            "url": pa.array([url], pa.string()),
            "format": pa.array([fmt], pa.string()),
            "row_count": pa.array([row_count], pa.int64()),
            "expires_at": pa.array([expires_at], pa.timestamp("us", tz="UTC")),
        }
    )


def _parse_limit_value(value: int | bool | None) -> int | None:
    """Validate and return a row-limit integer, or None for unlimited."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise _flight_error("limit must be a non-negative integer")
    return value


# The do_action type that answers the worker's health report.
_HEALTHCHECK_ACTION = "healthcheck"

# The Flight SQL actions the endpoint serves (REQ-2175).
_FLIGHT_SQL_ACTIONS = frozenset(
    {"CreatePreparedStatement", "ClosePreparedStatement", "BeginTransaction", "EndTransaction"}
)
# Flight's session options action (Flight.proto), which a Flight SQL client reads its current
# catalog and schema by (REQ-2175).
_GET_SESSION_OPTIONS = "GetSessionOptions"
_SET_SESSION_OPTIONS = "SetSessionOptions"
_CLOSE_SESSION = "CloseSession"


# The middleware key the call's headers are kept under.
_HEADERS = "headers"


class _CallHeaders(flight.ServerMiddleware):  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """The headers a call arrived with, and the Flight session it is in (REQ-2175): the one its
    cookie names (``presented``), or for a call that names none a new session id, set as its
    cookie. pyarrow sends a call's headers before its handler runs, so the id is chosen here;
    nothing is held for it until the session sets an option or creates a temporary table
    (provisa.api.flight.sessions)."""

    def __init__(self, headers: dict[str, list[str]]) -> None:
        self.headers = headers
        presented = _session_cookie(headers)
        self.presented = presented is not None
        self._minted = presented is None
        self.session_id = presented if presented is not None else sessions.new_session_id()

    def sending_headers(self) -> dict[str, str]:
        if not self._minted:
            return {}
        return {"set-cookie": f"{sessions.COOKIE}={self.session_id}"}


class _CallHeadersFactory(flight.ServerMiddlewareFactory):  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    def start_call(self, info: flight.CallInfo, headers: dict[str, list[str]]) -> _CallHeaders:  # noqa: ARG002  # required by the override signature
        return _CallHeaders(headers)


#: REQ-2226: the RPCs a listener minted for one call answers: a statement's FlightInfo and its
#: ticket's rows.
_ONE_CALL_METHODS = frozenset({flight.FlightMethod.GET_FLIGHT_INFO, flight.FlightMethod.DO_GET})  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__


class _OneCallHeadersFactory(_CallHeadersFactory):
    """REQ-2226: the headers middleware of a listener minted for one code call. Before any handler
    runs it refuses every call that does not present that call's token under its id, and every RPC
    but a statement's read; what the token may read is checked as on the main server
    (:meth:`ProvisaFlightServer._as_minted_caller`)."""

    def __init__(self, call_id: str, token: str) -> None:
        super().__init__()
        self._call_id = call_id
        self._token = token

    def start_call(self, info: flight.CallInfo, headers: dict[str, list[str]]) -> _CallHeaders:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        import hmac

        token = _bearer(headers)
        if (
            info.method not in _ONE_CALL_METHODS
            or token is None
            or not hmac.compare_digest(token.encode(), self._token.encode())
            or _header(headers, "x-provisa-call") != self._call_id
        ):
            raise flight.FlightUnauthenticatedError(  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
                f'minted token refused for call "{self._call_id}"'
            )
        return super().start_call(info, headers)


def _header(headers: dict[str, list[str]], name: str) -> str | None:
    """The first value of call header ``name`` (gRPC lowercases header names), if it was sent."""
    values = headers.get(name)
    return values[0] if values else None


def _session_cookie(headers: dict[str, list[str]]) -> str | None:
    """The Flight session the call's cookie names, if it names one (REQ-2175)."""
    from http.cookies import SimpleCookie

    for raw in headers.get("cookie", []):
        jar = SimpleCookie()
        jar.load(raw)
        if sessions.COOKIE in jar:
            return jar[sessions.COOKIE].value
    return None


def _minted(headers: dict[str, list[str]]) -> bool:
    """REQ-2270: whether the call's bearer credential is a token minted for one code call."""
    from provisa.pgwire.minted import TOKEN_PREFIX

    token = _bearer(headers)
    return token is not None and token.startswith(TOKEN_PREFIX)


def _bearer(headers: dict[str, list[str]]) -> str | None:
    """The bearer credential in the call's ``authorization`` header, if it carries one."""
    raw = _header(headers, "authorization")
    if raw is None:
        return None
    scheme, _, token = raw.partition(" ")
    return token if scheme.lower() == "bearer" and token else None


@_redact_errors  # REQ-2087
class ProvisaFlightServer(
    flight.FlightServerBase
):  # REQ-045, REQ-051, REQ-143, REQ-369  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Arrow Flight server that executes GraphQL queries and streams Arrow data."""

    def __init__(
        self,
        state: AppState,
        location: str = "grpc://0.0.0.0:8815",
        *,
        one_call: tuple[str, str] | None = None,
        **kwargs: object,  # object-ok: forwarded verbatim to FlightServerBase.__init__ which accepts arbitrary keyword args  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    ) -> None:
        # The call's headers, for the RPCs that carry no ticket (list_flights, get_flight_info,
        # get_schema): their credential and requested role arrive there (_catalog_role).
        # REQ-2226: ``one_call`` (a call's id and its minted token) makes it the listener minted
        # for that call, which answers that call's reads and nothing else (_OneCallHeadersFactory).
        headers = _CallHeadersFactory() if one_call is None else _OneCallHeadersFactory(*one_call)
        super().__init__(location, middleware={_HEADERS: headers}, **kwargs)  # type: ignore[arg-type]
        self._state = state
        #: REQ-2270: whether clients reach it over TLS -- a remote host is given a minted token for
        #: it only then (provisa/codesource/table_reads.py).
        self.tls = bool(kwargs.get("tls_certificates"))
        # REQ-2175: Flight SQL sessions, this worker's; a session's temporary tables end with it.
        self._sessions = sessions.SessionStore(ended=self._session_ended)

    # ------------------------------------------------------------------
    # Per-org routing (REQ-1266)
    # ------------------------------------------------------------------

    def _run_on_loop(self, coro, *, timeout: float | None = None):
        """Run *coro* on this RPC's connection loop, on this handler thread (REQ-1882).

        Reads ``current_org`` and the audit identity on this thread — where the caller bound them —
        and binds them explicitly inside the coroutine (``_run_with_org`` /
        ``with_audit_identity``)."""
        from provisa.core.request_context import current_env, current_org
        from provisa.audit.context import current_audit_identity, with_audit_identity

        org_id, env = current_org.get(None), current_env.get(None)
        # REQ-074/REQ-1386: the acting principal crosses the same thread boundary as the org, and
        # for the same reason — the pipeline's audit write runs inside this loop coroutine.
        ident = current_audit_identity()
        inner = (
            coro
            if ident is None
            else with_audit_identity(ident.user_id, ident.surface, coro, answer=ident.answer)
        )
        # REQ-615: the caller's Flight session's temporary tables cross the same boundary.
        from provisa.compiler import temp_tables

        held = temp_tables.current()
        if held is not None:
            inner = _in_temp_session(held, inner)
        return run_on_connection_loop(_run_with_org(org_id, env, inner), timeout=timeout)

    def _finalize_audit(self, plan, status_code: int, *, defer_to_drain: bool = False) -> None:
        """Write the governed plan's audit row (REQ-074/REQ-1386).

        Flight governs on its connection loop and then drains the engine's terminal on this handler
        thread, so the plan never reaches ``_execute_plan`` and the row is written here.
        ``finalize_audit`` is idempotent per plan, so a later failure cannot double-write."""
        from provisa.pgwire._pipeline import finalize_audit

        self._run_on_loop(
            finalize_audit(plan, status_code, self._state, defer_to_drain=defer_to_drain)
        )

    def _in_catalog_org(self, identity, fn: Callable[[], Any]) -> Any:
        """Run a metadata RPC's ``fn`` in the org whose catalog it describes, in the environment
        of it ``identity`` is served by (REQ-1266, REQ-1503, REQ-1596).

        list_flights, get_flight_info and get_schema carry no ticket, so they name no org. A
        single-org deployment answers them from its one org; under multitenancy they are refused
        by name -- the catalog is an org's, and no org's catalog is everyone's. A do_get catalog
        ticket names its org and answers the same question. The environment is the one a ticket
        presenting the same credential is served (:meth:`_resolve_and_bind_org`): a credential
        issued for dev lists dev's catalog. Who may ask, and what they are shown, is
        :meth:`_catalog_role`'s."""
        from provisa.core.request_context import reset_serving

        if getattr(self._state, "multitenancy", False):
            raise _flight_error(
                "catalog metadata names no org under multitenancy; fetch it with a do_get "
                "catalog ticket that names the org"
            )
        token = self._resolve_and_bind_org({}, identity)
        try:
            return fn()
        finally:
            reset_serving(token)

    def _resolve_and_bind_org(self, request: dict[str, object], identity=None):
        """Resolve the org for this ticket and bind it on this worker thread; return the reset token.

        When the connection is authenticated the org comes from the validated principal's
        membership (the same rule MCP and pgwire use), so a ticket cannot name someone else's org.
        Unsecured deployments have no principal to resolve, so the org is taken from an explicit
        ``org`` in the ticket; under multitenancy it is REQUIRED — a missing org raises rather than
        silently binding the default (no cross-tenant default). A single-org deployment binds its
        one org."""
        from provisa.api.env_routing import EnvironmentRefused
        from provisa.core.environments import PROD
        from provisa.core.request_context import set_serving

        if identity is not None:
            # REQ-1503, REQ-1596: the org and the environment of it the principal is served by,
            # its runtime built on this RPC's connection loop, on this thread.
            try:
                org_id, env = self._run_on_loop(
                    _resolve_identity_serving(self._state, identity, request)
                )
            except EnvironmentRefused as exc:
                raise flight.FlightUnauthorizedError(str(exc)) from exc  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            return set_serving(org_id, env)
        # Unsecured: no principal, so no credential names an environment and no membership pins
        # one -- served prod, as unsecured HTTP is.
        if not getattr(self._state, "multitenancy", False):
            return set_serving(self._state.org_id, PROD)
        org_id = request.get("org")
        if not org_id or not isinstance(org_id, str):
            raise _flight_error("org is required under multitenancy")
        from provisa.api.app import ensure_serving_runtime

        # Build the org runtime (idempotent) on this RPC's connection loop, on this thread.
        run_on_connection_loop(ensure_serving_runtime(org_id, PROD))
        return set_serving(org_id, PROD)

    # ------------------------------------------------------------------
    # Authentication (REQ-1263)
    # ------------------------------------------------------------------

    def _auth_active(self) -> bool:
        """Whether this deployment authenticates Flight clients.

        Mirrors pgwire's fail-closed reading of the same state: a live auth middleware with no
        resolved ``auth_config`` is a misconfiguration, and a secured server must never degrade
        to trust mode because its config went missing."""
        from provisa.auth.access_watch import Unconfirmed
        from provisa.auth.bearer import auth_active

        try:
            return auth_active(self._state, "flight")
        except Unconfirmed as exc:
            raise flight.FlightUnavailableError(str(exc)) from exc  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        except RuntimeError as exc:
            raise _flight_error(str(exc)) from exc

    def _authenticate(self, credential: str | None):
        """Validate a bearer credential and return its identity, or None when auth is off.

        The credential is a provider token or a personal access token; both resolve through the
        one bearer validator, so Flight needs no knowledge of which was presented."""
        if not self._auth_active():
            return None
        if not credential:
            raise flight.FlightUnauthenticatedError(  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
                "a bearer credential is required"
            )
        try:
            return self._run_on_loop(_validate_flight_credential(self._state, credential))
        except bearer.CREDENTIAL_ERRORS as e:
            raise flight.FlightUnauthenticatedError(  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
                bearer.credential_refusal(e)
            ) from e
        except DirectoryUnreachable as e:  # REQ-2440: what the caller holds is unknown
            raise flight.FlightUnavailableError(  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
                DIRECTORY_NOT_ASKED
            ) from e

    def _as_catalog_role(
        self, context: flight.ServerCallContext, body: Callable[[str | None], Any]
    ) -> Any:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Run a ticketless metadata RPC's ``body(role)`` in the catalog's org and environment, as
        the role the call is authorized for.

        The org and environment are bound BEFORE the role is authorized: the roles are held, and
        a set of held roles is made into its meta-role, in the runtime the catalog is read from,
        and that -- like the catalog read itself -- is a tenant-data path."""
        caller = self._catalog_caller(context)
        identity = None if caller is None else caller[0]
        return self._in_catalog_org(
            identity, lambda: body(None if caller is None else self._catalog_role(*caller))
        )

    def _catalog_caller(
        self,
        context: flight.ServerCallContext,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    ) -> tuple[Any, dict[str, object]] | None:
        """The validated identity of a ticketless metadata RPC and the role it asks for, or None
        when this deployment authenticates nobody.

        list_flights, get_flight_info and get_schema carry no ticket, so their credential is the
        call's ``authorization: Bearer <token>`` header and the role they ask for its
        ``x-provisa-role`` header (one held role, or a comma-separated set acting as its
        meta-role) — the headers the native gRPC transport reads. With authentication on a call
        without a valid credential is refused, as a ticket without one is."""
        if not self._auth_active():
            return None
        middleware = context.get_middleware(_HEADERS)
        headers = middleware.headers if middleware is not None else {}
        identity = self._authenticate(_bearer(headers))
        assert identity is not None  # auth is active: _authenticate returned or raised
        return identity, {"role": _header(headers, "x-provisa-role")}

    def _catalog_role(self, identity, request: dict[str, object]) -> str:
        """The role a ticketless metadata RPC lists the catalog as (REQ-1263): the authorized
        role's own catalog, the tables, columns and commands that role is served on every other
        surface."""
        return self._authorize_role(identity, request)

    def _authorize_role(self, identity, request: dict[str, object]) -> str:
        """The role this ticket executes as — derived from the validated identity, never asserted.

        A ticket may REQUEST a role, and it is honored only when the identity's own assignments
        carry it; anything else is a privilege claim by the client and is refused. With no request,
        the identity's claims map to a role through the same rules every other surface uses."""
        from provisa.auth.bearer import authorize_role_or_probe

        requested = request.get("role")
        try:
            return authorize_role_or_probe(
                self._state,
                identity,
                str(requested) if requested else None,
                transport="flight",
                endpoint=str(request.get("type") or request.get("command") or "flight"),
                run=self._run_on_loop,
            )
        except PermissionError as exc:
            # The caller is authenticated; what it asked to act as is refused: permission denied.
            raise flight.FlightUnauthorizedError(str(exc)) from exc  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__

    # ------------------------------------------------------------------
    # Flight SQL handshake
    # ------------------------------------------------------------------

    def do_handshake(  # REQ-608
        self,
        context: flight.ServerCallContext,  # noqa: ARG002  # required by Flight override signature  # pyright: ignore[reportPrivateImportUsage, reportUnusedParameter]  # lib omits __all__
        payload: Iterable[bytes],
    ) -> tuple[bytes, list[object]]:
        """Validate the handshake credential and return the session's authenticated role (REQ-1263).

        The handshake carries a bearer token — a provider token or a personal access token. The
        role it comes back with is derived from the validated identity, so a client learns what it
        is allowed to be rather than declaring it; a ``role`` in the payload is a request, honored
        only when the identity's assignments carry it. On an unsecured deployment there is no
        credential to validate and the requested role passes through, matching the ticket path.
        """
        buf = b""
        for chunk in payload:
            buf += chunk
        try:
            data = json.loads(buf.decode("utf-8")) if buf else {}
        except (json.JSONDecodeError, UnicodeDecodeError):
            data = {}

        def _body() -> tuple[bytes, list[object]]:
            credential = data.get("token")
            identity = self._authenticate(credential if isinstance(credential, str) else None)
            if identity is None:
                return json.dumps({"role": data.get("role", "")}).encode("utf-8"), []
            # Authorized with the session's org bound, as a ticket is (_do_get_on_loop): a set
            # of held roles is made into its meta-role in the org's runtime.
            from provisa.core.request_context import reset_serving

            org_token = self._resolve_and_bind_org(data, identity)
            try:
                role_id = self._authorize_role(identity, data)
            finally:
                reset_serving(org_token)
            return json.dumps({"role": role_id}).encode("utf-8"), []

        return _run_rpc(_body)

    # ------------------------------------------------------------------
    # list_flights — enumerate available data
    # ------------------------------------------------------------------

    @_logs_unexpected
    def list_flights(  # REQ-126, REQ-127
        self,
        context: flight.ServerCallContext,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        criteria: bytes,  # noqa: ARG002  # required by Flight override signature  # pyright: ignore[reportUnusedParameter]
    ) -> Iterator[flight.FlightInfo]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """List available flights: catalog tables, then registered commands (REQ-1156).

        Commands are listed alongside tables (descriptor path ``["commands", domain, name]``) so a
        Flight client discovers a registered command instead of it being invocable-but-invisible.
        With authentication on the call carries a credential and lists what its role is served
        (:meth:`_catalog_role`); with none the listing is the whole catalog."""
        from provisa.api.data.action_exec import list_visible_commands

        def _infos(role: str | None) -> list[flight.FlightInfo]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            return [
                *(catalog_table_to_flight_info(t) for t in build_catalog_tables(self._state, role)),
                *(
                    command_to_flight_info(c)
                    for c in list_visible_commands(self._state, role, "sql")
                ),
            ]

        yield from _run_rpc(lambda: self._as_catalog_role(context, _infos))

    # ------------------------------------------------------------------
    # get_flight_info — metadata for a specific flight
    # ------------------------------------------------------------------

    @_logs_unexpected
    def get_flight_info(  # REQ-608
        self,
        context: flight.ServerCallContext,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        descriptor: flight.FlightDescriptor,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    ) -> flight.FlightInfo:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Return FlightInfo for a catalog table descriptor.  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__

        Descriptor path: [domain_id, table_name]. What the caller's role is not served is not
        found (:meth:`_catalog_role`).
        """

        def answer() -> flight.FlightInfo:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            middleware = context.get_middleware(_HEADERS)
            if middleware is not None and _minted(middleware.headers):
                return self._minted_flight_info(context, descriptor)
            return self._as_catalog_role(context, lambda role: self._flight_info(descriptor, role))

        return _run_rpc(answer)

    def _minted_flight_info(
        self,
        context: flight.ServerCallContext,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        descriptor: flight.FlightDescriptor,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    ) -> flight.FlightInfo:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """REQ-2270: a statement's FlightInfo for a minted token's call. Its statement is checked
        as its ticket's is (:meth:`_as_minted_caller`); nothing but a statement is answered."""
        command = (
            flightsql.unpack(descriptor.command)
            if descriptor.descriptor_type == flight.DescriptorType.CMD  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            else None
        )
        if not isinstance(command, flightsql.pb.CommandStatementQuery):
            raise flight.FlightUnauthorizedError(  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
                "a minted session only runs statements that read its tables"
            )
        request = self._caller_request(context, command.query)
        return self._as_minted_caller(
            request, lambda: flightsql.statement_info(descriptor, command.query)
        )

    def _flight_info(
        self,
        descriptor: flight.FlightDescriptor,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        role: str | None,
    ) -> flight.FlightInfo:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        if descriptor.descriptor_type == flight.DescriptorType.CMD:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            return self._flightsql_info(descriptor)
        path = [p.decode("utf-8") if isinstance(p, bytes) else p for p in descriptor.path]

        # REQ-1156: a command descriptor is ["commands", domain, name] — resolve it to the command
        # FlightInfo so a client can fetch a registered command's shape, not only a table's.
        if len(path) == 3 and path[0] == "commands":
            from provisa.api.data.action_exec import list_visible_commands

            for cmd in list_visible_commands(self._state, role, "sql"):
                if cmd["domain"] == path[1] and cmd["name"] == path[2]:
                    return command_to_flight_info(cmd)
            raise _flight_error(f"Command not found: {path[1]}.{path[2]}")

        # REQ-1319: a metric descriptor is ["metrics", <name>, <dim>...] — the metric shape
        # at the requested grain, discoverable alongside tables and commands. Execution rides
        # the governed SQL-ticket path via the semantic metrics.<name> form.
        if len(path) >= 2 and path[0] == "metrics":
            from provisa.api.flight.catalog import metric_to_flight_info

            name, dims = path[1], list(path[2:])
            registry = getattr(self._state, "metrics", {})
            m = registry.get(name)
            if m is None or (role is not None and not role_sees_metric(self._state, role, m)):
                raise _flight_error(f"Metric not found: {name}")
            return metric_to_flight_info(name, dims, description=m.description or m.ai_context)

        if len(path) == 2:
            domain_id, table_name = path[0], path[1]
            tables = build_catalog_tables(self._state, role)
            for t in tables:
                if t.domain_id == domain_id and t.table_name == table_name:
                    return catalog_table_to_flight_info(t)
            raise _flight_error(f"Table not found: {domain_id}.{table_name}")

        raise _flight_error(f"Invalid descriptor path: {path}")

    @staticmethod
    def _flightsql_info(
        descriptor: flight.FlightDescriptor,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    ) -> flight.FlightInfo:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """A Flight SQL command's FlightInfo (REQ-2175): where its answer is fetched."""
        command = flightsql.unpack(descriptor.command)
        if isinstance(command, flightsql.pb.CommandStatementQuery):
            return flightsql.statement_info(descriptor, command.query)
        if isinstance(command, flightsql.pb.CommandPreparedStatementQuery):
            return flightsql.prepared_info(descriptor, command.prepared_statement_handle)
        if isinstance(command, flightsql.pb.CommandGetSqlInfo):
            return flightsql.sql_info_info(descriptor)
        if isinstance(command, flightsql_catalog.CATALOG_COMMANDS):
            endpoint = flight.FlightEndpoint(descriptor.command, [])  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            schema = flightsql_catalog.answer_schema(command)
            return flight.FlightInfo(schema, descriptor, [endpoint], -1, -1)  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        raise NotImplementedError(f"Flight SQL {_command_name(command, descriptor.command)}")

    def _flightsql_get(
        self,
        context: flight.ServerCallContext,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        ticket: flight.Ticket,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        command: Any,
    ) -> flight.RecordBatchStream | flight.GeneratorStream:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """A Flight SQL ticket's answer (REQ-2175): a statement's or a prepared statement's rows
        (:meth:`_run_statement`), or SqlInfo."""
        if isinstance(command, flightsql.pb.TicketStatementQuery):
            return self._run_statement(context, ticket, flightsql.statement_query(command))
        if isinstance(command, flightsql.pb.CommandPreparedStatementQuery):
            query, parameters = flightsql.read_prepared_handle(command.prepared_statement_handle)
            return self._run_statement(
                context, ticket, flightsql.bound_statement(query, parameters)
            )
        if isinstance(command, flightsql.pb.CommandGetSqlInfo):
            return record_batch_stream(flightsql.sql_info_table(command))
        if isinstance(command, flightsql_catalog.CATALOG_COMMANDS):
            return record_batch_stream(self._catalog_answer(context, command))
        raise NotImplementedError(f"Flight SQL {_command_name(command, ticket.ticket)}")

    def _catalog_answer(
        self,
        context: flight.ServerCallContext,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        command: Any,
    ) -> pa.Table:
        """A Flight SQL catalog command's answer (REQ-2175): the catalog pgwire lists to the role
        the call's statements run as (:meth:`_caller_request`'s caller), so what it lists is what
        that role is served."""
        from provisa.compiler import temp_tables

        request = self._caller_headers(context)

        def _answer() -> pa.Table:
            if not request.get("role"):
                raise _flight_error("role is required")
            catalog = flightsql_catalog.role_catalog(self._state, str(request["role"]))
            # REQ-615: the temporary tables of the caller's Flight session, listed to it alone.
            catalog = flightsql_catalog.with_temporary(catalog, temp_tables.current())
            return flightsql_catalog.answer(catalog, command)

        return _run_rpc(lambda: self._as_ticket_caller(request, _answer))

    @staticmethod
    def _caller_request(
        context: flight.ServerCallContext,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        query: str,
    ) -> dict[str, object]:
        """The native ticket's request for ``query``, as the caller a Flight SQL call's headers
        name: the credential of ``authorization: Bearer`` and the role of ``x-provisa-role``, as
        the ticketless RPCs read them (:meth:`_catalog_role`)."""
        if not query.strip():
            # The native ticket reads a ticket without a query as a catalog fetch; a statement
            # always has one.
            raise _flight_error("a Flight SQL statement query needs a statement")
        return {"query": query, **ProvisaFlightServer._caller_headers(context)}

    @staticmethod
    def _caller_headers(
        context: flight.ServerCallContext,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    ) -> dict[str, object]:
        """The caller a Flight SQL call's headers name, as a native ticket's ``token`` and
        ``role``: the credential of ``authorization: Bearer`` and the role of
        ``x-provisa-role``."""
        middleware = context.get_middleware(_HEADERS)
        headers = middleware.headers if middleware is not None else {}
        request: dict[str, object] = {}
        token = _bearer(headers)
        if token is not None:
            request["token"] = token
        role = _header(headers, "x-provisa-role")
        if role is not None:
            request["role"] = role
        call = _header(headers, "x-provisa-call")
        if call is not None:
            # REQ-2270: the code call a minted token was given for (_as_minted_caller).
            request["call"] = call
        if middleware is not None and middleware.presented:
            # REQ-2175: the Flight session the call presents, which the caller's statements run
            # in (_in_flight_session) -- its temporary tables among them.
            request["flight_session"] = middleware.session_id
        return request

    def _run_statement(
        self,
        context: flight.ServerCallContext,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        ticket: flight.Ticket,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        query: str,
    ) -> flight.RecordBatchStream | flight.GeneratorStream:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """``query``'s rows, through the native ticket's governed pipeline
        (:meth:`_do_get_on_loop`) as the caller the call's headers name."""
        request = self._caller_request(context, query)
        return _run_rpc(lambda: self._do_get_on_loop(request, ticket))

    def _described_schema(
        self,
        context: flight.ServerCallContext,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        query: str,
    ) -> pa.Schema | None:
        """``query``'s result schema, as the caller would be answered it: the statement is
        governed as that caller and its columns typed from registered metadata, as pgwire's
        Describe does; nothing runs. None when a column's type is not one Provisa derives or
        names in Arrow (the protocol's dataset schema is a best guess, and may be absent)."""
        from provisa.compiler.result_shape import UnderivableColumn
        from provisa.pgwire._pipeline import describe_pgwire_statement
        from provisa.pgwire.client_statement import ClientStatement

        request = self._caller_request(context, query)

        def _describe() -> list[tuple[str, str]] | None:
            if not request.get("role"):
                raise _flight_error("role is required")
            # REQ-913: the statement read once where it arrived; the pipeline is handed the
            # reading of its tree as written, not the text to parse again, and asks it only where
            # it keeps the statement governed no longer.
            arrived = ClientStatement(query)
            try:
                described = self._run_on_loop(
                    describe_pgwire_statement(arrived, str(request["role"]))
                )
            except UnderivableColumn:
                return None
            except PermissionError as exc:
                raise flight.FlightUnauthorizedError(str(exc)) from exc  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            return described.shape

        shape = _run_rpc(lambda: self._as_ticket_caller(request, _describe))
        return None if shape is None else flightsql.described_schema(shape)

    def _flightsql_schema(
        self,
        context: flight.ServerCallContext,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        descriptor: flight.FlightDescriptor,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    ) -> pa.Schema:
        """GetSchema of a statement or a prepared statement (REQ-2175): its described schema, with
        any bound parameters written in."""
        command = flightsql.unpack(descriptor.command)
        if isinstance(command, flightsql.pb.CommandStatementQuery):
            query = command.query
        elif isinstance(command, flightsql.pb.CommandPreparedStatementQuery):
            query = flightsql.bound_statement(
                *flightsql.read_prepared_handle(command.prepared_statement_handle)
            )
        else:
            raise NotImplementedError(f"Flight SQL {_command_name(command, descriptor.command)}")
        schema = self._described_schema(context, query)
        if schema is None:
            raise _flight_error(
                "the statement's result columns cannot all be typed before it runs; run it to "
                "read the schema its rows arrive with"
            )
        return schema

    def _flightsql_put(
        self,
        context: flight.ServerCallContext,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        descriptor: flight.FlightDescriptor,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        reader: flight.MetadataRecordBatchReader,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        writer: flight.FlightMetadataWriter,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    ) -> None:
        """DoPut of a Flight SQL command (REQ-2175). A statement update, or a prepared one with
        its parameter rows (one execution each), is run as the caller (:meth:`_run_update`) and
        answered its affected count. A prepared query's parameter rows are answered the handle
        with them bound, which the client uses from then on (the statement holds no server
        state)."""
        command = flightsql.unpack(descriptor.command)
        if isinstance(command, flightsql.pb.CommandStatementUpdate):
            count = self._run_update(context, [command.query])
            writer.write(pa.py_buffer(flightsql.update_result(count)))
            return
        if isinstance(command, flightsql.pb.CommandStatementIngest):
            count = self._ingest(context, command, reader.read_all())
            writer.write(pa.py_buffer(flightsql.update_result(count)))
            return
        if isinstance(command, flightsql.pb.CommandPreparedStatementUpdate):
            query, bound = flightsql.read_prepared_handle(command.prepared_statement_handle)
            rows = reader.read_all()
            parameters = rows if rows.num_columns else bound
            count = self._run_update(context, flightsql.bound_statements(query, parameters))
            writer.write(pa.py_buffer(flightsql.update_result(count)))
            return
        if not isinstance(command, flightsql.pb.CommandPreparedStatementQuery):
            raise NotImplementedError(f"Flight SQL {_command_name(command, descriptor.command)}")
        query, _ = flightsql.read_prepared_handle(command.prepared_statement_handle)
        handle = flightsql.prepared_handle(query, reader.read_all())
        result = flightsql.pb.DoPutPreparedStatementResult(prepared_statement_handle=handle)
        writer.write(pa.py_buffer(result.SerializeToString()))

    def _run_update(
        self,
        context: flight.ServerCallContext,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        statements: list[str],
    ) -> int:
        """The affected count of ``statements``, each governed as the caller the call's headers
        name and run through the one pipeline (:func:`_affected`), as pgwire runs a write."""
        request = self._caller_request(context, statements[0])

        def _update() -> int:
            if not request.get("role"):
                raise _flight_error("role is required")
            role_id = str(request["role"])
            try:
                return sum(
                    self._run_on_loop(_affected(statement, role_id, self._state))
                    for statement in statements
                )
            except (PermissionError, ValueError) as exc:
                raise _flight_error(str(exc), exc) from exc

        return _run_rpc(lambda: self._as_ticket_caller(request, _update))

    def _ingest(
        self,
        context: flight.ServerCallContext,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        command: Any,
        rows: pa.Table,
    ) -> int:
        """Bulk ingest (REQ-2175): ``rows`` written into a table the model declares, as the
        caller, through the one pipeline (:meth:`_run_update`), a batch of INSERT ... VALUES at a
        time; their count. Nothing is defined through a query protocol (REQ-1926): a table the
        model does not declare is not created, and one it declares is not created again or
        replaced."""
        if command.temporary:
            return self._ingest_temporary(context, command, rows)
        options = flightsql.pb.CommandStatementIngest.TableDefinitionOptions
        request = self._caller_headers(context)
        name = command.table
        schema = command.schema if command.HasField("schema") else None
        catalog_name = command.catalog if command.HasField("catalog") else None

        def _declared() -> tuple[str, list[str]] | None:
            """The declared table's schema and columns, or None when the model declares none."""
            if not request.get("role"):
                raise _flight_error("role is required")
            catalog = flightsql_catalog.role_catalog(self._state, str(request["role"]))
            if catalog_name is not None and catalog_name != catalog.database:
                raise _NotFound(f"no catalog {catalog_name!r}: the connection is served one")
            found = [t for t in catalog.tables if t.name == name and schema in (None, t.schema)]
            if not found:
                return None
            if len(found) > 1:
                raise _Invalid(f"table {name!r} is in several schemas: name the one to write")
            (table,) = found
            return table.schema, [c for c, *_ in catalog.columns.get(table.toid, [])]

        declared = _run_rpc(lambda: self._as_ticket_caller(request, _declared))
        columns = None if declared is None else declared[1]
        how = command.table_definition_options
        undefined = "nothing is defined through a query protocol: a table is defined in the model"
        if columns is None:
            if how.if_not_exist == options.TABLE_NOT_EXIST_OPTION_CREATE:
                raise NotImplementedError(f"creating table {name!r}: {undefined}")
            raise _NotFound(f"table {name!r} does not exist")
        if how.if_exists == options.TABLE_EXISTS_OPTION_REPLACE:
            raise NotImplementedError(f"replacing table {name!r}: {undefined}")
        if how.if_exists != options.TABLE_EXISTS_OPTION_APPEND:
            raise _Invalid(f"table {name!r} already exists")
        unknown = [c for c in rows.column_names if c not in columns]
        if unknown:
            raise _Invalid(f"{name} has no column {unknown[0]!r}")
        # Named by its schema: a temporary table of the session named as it is would be the one
        # a bare name reaches (REQ-615).
        assert declared is not None  # columns is not None
        statements = flightsql.ingest_statements(name, declared[0], rows)
        return self._run_update(context, statements) if statements else 0

    def _ingest_temporary(
        self,
        context: flight.ServerCallContext,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        command: Any,
        rows: pa.Table,
    ) -> int:
        """A temporary ingest (REQ-615): ``rows`` landed in a temporary table of the caller's
        Flight session, the one object a session may create -- created, appended to or replaced
        as the command says -- through the temporary tables' own write face
        (provisa.pgwire.temp_exec). The session is the one the call presents; a client that
        keeps no session cookie has none to hold the table."""
        from provisa.compiler import temp_tables
        from provisa.pgwire import temp_exec

        options = flightsql.pb.CommandStatementIngest.TableDefinitionOptions
        middleware = context.get_middleware(_HEADERS)
        if middleware is None or not middleware.presented:
            raise _Invalid(
                "a temporary table belongs to a session: the client presented no session cookie"
            )
        if command.HasField("schema") or command.HasField("catalog"):
            raise _Invalid("a temporary table is named by its own name, with no schema")
        request = self._caller_headers(context)
        name = command.table
        how = command.table_definition_options

        def _land() -> int:
            session = self._sessions.begin(str(request["flight_session"]), self._session_owner())
            token = temp_tables.bind(session.temp)
            try:
                held = session.temp.tables.get(name)
                if held is None and how.if_not_exist != options.TABLE_NOT_EXIST_OPTION_CREATE:
                    raise _NotFound(f"temporary table {name!r} does not exist")
                if held is not None and how.if_exists == options.TABLE_EXISTS_OPTION_FAIL:
                    raise _Invalid(f"temporary table {name!r} already exists")
                if held is None or how.if_exists == options.TABLE_EXISTS_OPTION_REPLACE:
                    columns = flightsql.temporary_columns(rows.schema)
                    kept: list[tuple] = []
                else:
                    columns = held.columns
                    kept = self._run_on_loop(temp_exec.held_rows(self._state, session.temp, name))
                named = [c for c, _ in columns]
                unknown = [c for c in rows.column_names if c not in named]
                if unknown:
                    raise _Invalid(f"{name} has no column {unknown[0]!r}")
                added = [tuple(r.get(c) for c in named) for r in rows.to_pylist()]
                self._run_on_loop(
                    temp_exec.reland(self._state, session.temp, name, columns, [*kept, *added])
                )
                return len(added)
            finally:
                temp_tables.unbind(token)

        from provisa.auth.standing import EnvironmentEnded

        try:
            return _run_rpc(lambda: self._as_ticket_caller(request, _land))
        except (sessions.ForeignSession, EnvironmentEnded) as exc:
            raise flight.FlightUnauthorizedError(str(exc)) from exc  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__

    def _flightsql_action(
        self,
        context: flight.ServerCallContext,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        action: flight.Action,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    ) -> list[flight.Result]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """A Flight SQL action (REQ-2175): create a prepared statement, answered its stateless
        handle and its described schema; close one, which holds nothing to release; begin and
        end a transaction, which holds nothing (REQ-883)."""
        body = action.body.to_pybytes() if action.body else b""
        request = flightsql.unpack(body)
        if isinstance(request, flightsql.pb.ActionCreatePreparedStatementRequest):
            schema = self._described_schema(context, request.query)
            handle = flightsql.prepared_handle(request.query)
            result = flightsql.prepared_result(handle, request.query, schema)
            return [flight.Result(result)]  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        if isinstance(request, flightsql.pb.ActionClosePreparedStatementRequest):
            flightsql.read_prepared_handle(request.prepared_statement_handle)
            return []
        # REQ-883 (amended 2026-10-27): transaction control is a no-op on every surface. A
        # transaction is acknowledged and holds nothing; each write is applied as it runs.
        if isinstance(request, flightsql.pb.ActionBeginTransactionRequest):
            return [flight.Result(flightsql.transaction_begun())]  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        if isinstance(request, flightsql.pb.ActionEndTransactionRequest):
            if request.transaction_id != flightsql.NO_OP_TRANSACTION:
                raise _flight_error(
                    f"no transaction {request.transaction_id.decode('utf-8', 'replace')!r}"
                )
            return []
        raise NotImplementedError(f"Flight SQL action {action.type}")

    @staticmethod
    def _session_owner() -> sessions.Owner:
        """Who the caller is, as a session is bound to: their identity and org, and the
        environment the call is served (REQ-1596)."""
        from provisa.audit.context import current_audit_identity
        from provisa.core.request_context import active_env, current_org

        identity = current_audit_identity()
        return (identity.user_id if identity is not None else None, current_org.get(), active_env())

    def _in_flight_session(self, request: dict[str, object], body: Callable[[], T]) -> T:
        """Run ``body`` in the Flight session ``request`` presents, when the store holds it: its
        temporary tables are the ones the caller's statements read and write (REQ-615), as a
        pgwire session's are. A session begun by another caller is refused; one served another
        environment than this call's ends, its temporary tables dropped, and the call is refused
        (REQ-1596), as a pgwire connection ends."""
        from provisa.auth.standing import EnvironmentEnded
        from provisa.compiler import temp_tables

        presented = request.get("flight_session")
        if presented is None:
            return body()
        try:
            session = self._sessions.held(str(presented), self._session_owner())
        except (sessions.ForeignSession, EnvironmentEnded) as exc:
            raise flight.FlightUnauthorizedError(str(exc)) from exc  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        if session is None:
            return body()
        token = temp_tables.bind(session.temp)
        try:
            return body()
        finally:
            temp_tables.unbind(token)

    def _session_ended(self, session: sessions.Session) -> None:
        """A session is over (closed, or pushed out of the store): its temporary tables go with
        it (REQ-615)."""
        if session.temp.tables or session.temp.stored:
            from provisa.pgwire import temp_exec

            self._run_on_loop(temp_exec.end(session.temp, self._state))

    def _session_action(
        self,
        context: flight.ServerCallContext,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        action: flight.Action,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    ) -> list[flight.Result]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Flight's session actions (REQ-2175), as the caller the call's headers name, on the
        session its cookie names (provisa.api.flight.sessions): GetSessionOptions answers the
        session's current catalog and schema -- as pgwire answers current_database() and
        current_schema() until the session sets them -- SetSessionOptions sets them, and
        CloseSession ends the session."""
        from provisa.auth.standing import EnvironmentEnded
        from provisa.proto import Flight_pb2

        body = action.body.to_pybytes() if action.body else b""
        middleware = context.get_middleware(_HEADERS)
        session_id = middleware.session_id if middleware is not None else None
        request = self._caller_headers(context)

        def _act() -> bytes:
            owner = self._session_owner()
            try:
                if action.type == _GET_SESSION_OPTIONS:
                    Flight_pb2.GetSessionOptionsRequest.FromString(body)
                    held = self._sessions.options(session_id, owner)
                    return flightsql.session_options({**self._session_defaults(), **(held or {})})
                if action.type == _SET_SESSION_OPTIONS:
                    asked = Flight_pb2.SetSessionOptionsRequest.FromString(body).session_options
                    chosen, refused = self._chosen_options(request, asked)
                    if chosen:
                        if session_id is None:
                            raise _flight_error("a session option is set in a session")
                        self._sessions.update(session_id, owner, chosen)
                    return flightsql.session_options_set(refused)
                Flight_pb2.CloseSessionRequest.FromString(body)
                if not self._sessions.close(session_id, owner):
                    raise _NotFound("no session to close")
                return flightsql.session_closed()
            except (sessions.ForeignSession, EnvironmentEnded) as exc:
                raise flight.FlightUnauthorizedError(str(exc)) from exc  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__

        return [flight.Result(_run_rpc(lambda: self._as_ticket_caller(request, _act)))]  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__

    def _session_defaults(self) -> dict[str, str]:
        """A session's options until it sets them: as pgwire answers current_database() and
        current_schema()."""
        from provisa.pgwire.catalog import CURRENT_SCHEMA
        from provisa.pgwire.catalog_data import served_database_name

        return {"catalog": served_database_name(self._state), "schema": CURRENT_SCHEMA}

    def _chosen_options(
        self, request: dict[str, object], asked: Any
    ) -> tuple[dict[str, str], dict[str, "Flight_pb2.SetSessionOptionsResult.ErrorValue"]]:
        """The options of a SetSessionOptions the session takes, and the rest refused by name: an
        option Provisa does not have (INVALID_NAME), or a value that is not a name
        (INVALID_VALUE). A catalog or schema the caller is not served is not found."""
        from provisa.proto import Flight_pb2

        errors = Flight_pb2.SetSessionOptionsResult
        chosen: dict[str, str] = {}
        refused: dict[str, Flight_pb2.SetSessionOptionsResult.ErrorValue] = {}
        for name, value in asked.items():
            if name not in flightsql.SESSION_OPTIONS:
                refused[name] = errors.INVALID_NAME
            elif value.WhichOneof("option_value") != "string_value":
                refused[name] = errors.INVALID_VALUE
            else:
                chosen[name] = value.string_value
        if "catalog" in chosen and chosen["catalog"] != self._session_defaults()["catalog"]:
            raise _NotFound(f"no catalog {chosen['catalog']!r}: the connection is served one")
        if "schema" in chosen:
            if not request.get("role"):
                raise _flight_error("role is required")
            catalog = flightsql_catalog.role_catalog(self._state, str(request["role"]))
            served = {t.schema for t in catalog.tables} | {self._session_defaults()["schema"]}
            if chosen["schema"] not in served:
                raise _NotFound(f"no schema {chosen['schema']!r} the role is served")
        return chosen, refused

    # ------------------------------------------------------------------
    # get_schema — Arrow schema for a catalog table
    # ------------------------------------------------------------------

    @_logs_unexpected
    def get_schema(  # REQ-608
        self,
        context: flight.ServerCallContext,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        descriptor: flight.FlightDescriptor,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    ) -> flight.SchemaResult:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Return the Arrow schema for a catalog table: the columns the caller's role is served
        (:meth:`_catalog_role`).

        Descriptor path: [domain_id, table_name]. A Flight SQL statement's or prepared
        statement's command descriptor is answered the statement's described schema (REQ-2175).
        """
        if descriptor.descriptor_type == flight.DescriptorType.CMD:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            return flight.SchemaResult(self._flightsql_schema(context, descriptor))  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        path = list(descriptor.path)
        if len(path) != 2:
            raise _flight_error(f"get_schema requires path [domain, table], got {path}")

        domain_id = path[0].decode("utf-8") if isinstance(path[0], bytes) else path[0]
        table_name = path[1].decode("utf-8") if isinstance(path[1], bytes) else path[1]

        tables = _run_rpc(
            lambda: self._as_catalog_role(
                context, lambda role: build_catalog_tables(self._state, role)
            )
        )
        for t in tables:
            if t.domain_id == domain_id and t.table_name == table_name:
                schema = catalog_table_to_arrow_schema(t)
                return flight.SchemaResult(schema)  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__

        raise _flight_error(f"Table not found: {domain_id}.{table_name}")

    # ------------------------------------------------------------------
    # do_get — execute query or return catalog data
    # ------------------------------------------------------------------

    @_logs_unexpected
    @_in_request_span(_tracer, "flight.do_get", transport="flight")  # REQ-1910
    def do_get(  # REQ-051, REQ-143, REQ-145, REQ-267, REQ-345, REQ-369
        self,
        context: flight.ServerCallContext,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        ticket: flight.Ticket,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    ) -> flight.RecordBatchStream | flight.GeneratorStream:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Execute a query from the ticket and return Arrow record batches.

        Dispatch logic:
          1. If ticket contains 'query' → execute it through the governed pipeline.
          2. No 'query' → catalog metadata fetch (table/column listing).
        """
        command = flightsql.unpack(ticket.ticket)  # REQ-2175: a Flight SQL ticket
        if command is not None:
            return self._flightsql_get(context, ticket, command)
        try:
            request = json.loads(ticket.ticket.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            raise _flight_error(f"Invalid ticket: {e}", e) from e
        # REQ-1882: the whole RPC — and any stream it returns — runs on this handler thread's loop.
        return _run_rpc(lambda: self._do_get_on_loop(request, ticket))

    def _do_get_on_loop(
        self,
        request: dict[str, object],
        ticket: flight.Ticket,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    ) -> flight.RecordBatchStream | flight.GeneratorStream:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        return self._as_ticket_caller(request, lambda: self._do_get_inner(request, ticket))

    def _as_ticket_caller(self, request: dict[str, object], body: Callable[[], T]) -> T:
        """Run ``body`` as the caller ``request`` names (its ``token`` and requested ``role``):
        authenticated, in its org, as its authorized role, audited as its principal. On return
        ``request["role"]`` is the role ``body`` ran as."""
        # REQ-1263: authenticate before anything reads the ticket. The role the rest of this call
        # runs under is the one the validated identity permits — the client's `role` string is a
        # request, never the identity — so it is substituted into the request here and every
        # downstream reader sees the authorized value.
        credential = request.get("token")
        from provisa.pgwire.minted import TOKEN_PREFIX

        if isinstance(credential, str) and credential.startswith(TOKEN_PREFIX):
            return self._as_minted_caller(request, body)  # REQ-2270
        identity = self._authenticate(credential if isinstance(credential, str) else None)

        # REQ-1266: bind the ticket's org on this worker thread so every self._state.X read (here and
        # in the nested helpers) resolves the org's runtime; _run_on_loop re-binds it inside each
        # dispatched loop coroutine. reset in finally below.
        _org_token = self._resolve_and_bind_org(request, identity)
        _shield = request_deadline.shielded()
        try:
            from provisa.audit.context import ANONYMOUS_USER, audit_identity_scope

            import contextlib

            from provisa.auth.derived_roles import (
                principal_scope,
                session_vars_scope,
                unsecured_principal,
            )

            # The role is authorized with the org bound: a set of held roles is made into its
            # meta-role in the org's runtime, which is a tenant-data path like any other.
            # REQ-1682/REQ-1382: what a row filter reads for this caller, as on every transport.
            principal: contextlib.AbstractContextManager[None] = contextlib.nullcontext()
            if identity is not None:
                acting = self._authorize_role(identity, request)
                request["role"] = acting
                principal = principal_scope(self._state, identity, acting)
            elif request.get("role"):
                # REQ-1952: unsecured, a set of roles (or a declared derived role) acts as its
                # meta-role and binds a named derived role's attribute, as the HTTP middleware
                # resolves and binds X-Provisa-Role.
                try:
                    role, session_vars = unsecured_principal(self._state, str(request["role"]))
                except PermissionError as exc:
                    raise flight.FlightUnauthorizedError(str(exc)) from exc  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
                request["role"] = role
                principal = session_vars_scope(session_vars)

            # REQ-074/REQ-1386: the validated principal, or — on a deployment that authenticates
            # nobody — the anonymous one: the request is audited either way.
            user_id = identity.user_id if identity is not None else ANONYMOUS_USER
            with principal:
                with audit_identity_scope(user_id, "flight"), answering(Answer()):
                    held_identity = _ticket_identity.set(identity)
                    try:
                        return self._in_flight_session(request, body)
                    finally:
                        _ticket_identity.reset(held_identity)
        finally:
            # REQ-1905: do_get is over on this handler thread; a stream it returned binds the
            # deadline again around each batch it pulls (provisa/api/flight/deadline.py).
            with _shield.lock:
                _shield.settle()
                _shield.quiesce()
            if _org_token is not None:
                from provisa.core.request_context import reset_serving

                reset_serving(_org_token)

    def _as_minted_caller(self, request: dict[str, object], body: Callable[[], T]) -> T:
        """Run ``body`` as the code call ``request``'s minted token was given for (REQ-2226,
        REQ-2270): the call's role and no other, whatever the deployment's authentication is, in
        the call's org, with its caller's session variables and entitlements, audited as its caller
        under the call's correlation id -- as the minted-token pgwire listener admits it
        (provisa/pgwire/minted_server.py). Only a statement that reads the call's tables runs, and
        only while the call is live. On return ``request["role"]`` is the role ``body`` ran as."""
        from provisa.audit.context import audit_identity_scope
        from provisa.core.environments import PROD
        from provisa.core.request_context import reset_serving, set_serving
        from provisa.pgwire.client_statement import ClientStatement
        from provisa.pgwire.minted import CallTokenRefused

        call_id = request.get("call")
        scope = self._minted_scope(
            str(request["token"]), call_id if isinstance(call_id, str) else None
        )
        call = scope.call
        query = request.get("query")
        if not query:
            raise flight.FlightUnauthorizedError(  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
                "a minted session only runs statements that read its tables"
            )
        org_id = call.org_id
        if org_id is None:  # a call is minted in its org (table_reads); a token without one is void
            raise flight.FlightUnauthenticatedError(  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
                f'minted token refused for call "{call.call_id}"'
            )
        # REQ-1523: only while that environment still serves -- not deleted, not expired -- as HTTP
        # admits a request served it; being used, its idle expiry is renewed (REQ-1600).
        from provisa.api.env_routing import EnvironmentRefused, admit_served_env

        try:
            run_on_connection_loop(admit_served_env(self._state.admin_db, org_id, call.env))
        except EnvironmentRefused as exc:
            raise flight.FlightUnauthorizedError(str(exc)) from exc  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        # REQ-1503, REQ-1596: served the environment its caller is served by, its runtime built
        # (a single-tenant deployment's prod is the one its boot built).
        if getattr(self._state, "multitenancy", False) or call.env != PROD:
            from provisa.api.app import ensure_serving_runtime

            run_on_connection_loop(ensure_serving_runtime(org_id, call.env))
        org_token = set_serving(org_id, call.env)
        _shield = request_deadline.shielded()
        try:
            request["role"] = self._minted_role(call)
            try:
                # REQ-913: the ticket's statement, read where it arrives
                scope.check(ClientStatement(str(query)))
            except CallTokenRefused as exc:
                raise flight.FlightUnauthorizedError(str(exc)) from exc  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            with (
                scope.bound(),
                audit_identity_scope(call.user_id, "flight"),
                answering(Answer()),
            ):
                return body()
        finally:
            with _shield.lock:
                _shield.settle()
                _shield.quiesce()
            reset_serving(org_token)

    def _minted_scope(self, token: str, call_id: str | None) -> Any:  # a pgwire.minted.CallScope
        """The call ``token`` was minted for, named by ``call_id`` (the ``x-provisa-call``
        header). One answer for a wrong, an expired and another call's token."""
        from provisa.pgwire.minted import CallScope, MintedTokenStore, hash_token

        store = MintedTokenStore(self._state.admin_db)
        call = (
            run_on_connection_loop(store.resolve(token, call_id), timeout=60) if call_id else None
        )
        if call is None:
            raise flight.FlightUnauthenticatedError(  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
                f'minted token refused for call "{call_id or ""}"'
            )
        return CallScope(call, hash_token(token), store, self._state)

    def _minted_role(self, call: Any) -> str:  # a pgwire.minted.MintedCall
        """The role a minted call reads as: its own, or the meta-role of the held roles it acts as
        (REQ-2057), made in the call's org as a pgwire session makes it."""
        if len(call.members) <= 1 and not call.qualifiers:
            return call.role_id
        from provisa.security.meta_role import ensure_meta_role

        return ensure_meta_role(self._state, list(call.members), tuple(call.qualifiers))

    def _do_get_inner(
        self,
        request: dict[str, object],
        ticket: flight.Ticket,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    ) -> flight.RecordBatchStream | flight.GeneratorStream:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        query_text = request.get("query", "")
        # REQ-693: Flight stays open in high-security mode — it is one of the two transports an
        # encrypting client actually uses — but a ticket that returns row data must carry the same
        # client-side decryption key the HTTP data endpoints demand. The catalog branch below
        # returns table/column names only, so it stays reachable exactly as /data/sdl does.
        if query_text:
            kms_key = request.get("kms_key")
            refusal = high_security_wire_reject(
                self._state, str(kms_key) if isinstance(kms_key, str) else None
            )
            if refusal is not None:
                raise _flight_error(refusal)
        ticket_type = "sql" if _is_sql(str(query_text)) else "graphql"
        with _request_span(_tracer, "flight.do_get", transport="flight") as span:
            span.set_attribute("flight.ticket_type", ticket_type)
            if ticket_type == "sql":
                span.set_attribute("flight.sql", str(query_text)[:200])
            else:
                span.set_attribute("flight.gql_query", str(query_text)[:200])

        if request.get("query"):
            # REQ-369: cap concurrent Arrow Flight query streams per role. The slot is
            # held for the execution window (results are materialized in _execute_query).
            limiter = getattr(self._state, "rate_limiter", None)
            # role scopes the rate-limit bucket; defaulting to admin would bypass authz.
            if not request.get("role"):
                raise _flight_error("role is required")
            role_id = str(request["role"])
            role = self._state.roles.get(role_id) or {}
            cap = (role.get("rate_limit") or {}).get("max_flight_streams")

            # REQ-1905: ONE deadline covers the whole ticket — the wait for a stream slot, the
            # execution and the stream that pyarrow pulls after this returns
            # (provisa/api/flight/deadline.py): the server's request_timeout, as on every other
            # transport. The server-wide stream slot itself is taken further in, where the engine
            # or a source is actually reached (see _acquire_stream_slot): after the response-cache
            # check, and held until the stream is drained.
            from provisa.api.flight.deadline import FlightDeadlineExceeded, request_budget

            from provisa.core.read_refusal import ReadRefused

            try:
                with request_budget(*_ticket_budget(str(query_text), role_id, role)):
                    result = self._execute_with_role_cap(request, limiter, role_id, cap)
            except FlightDeadlineExceeded as exc:
                raise _flight_error(str(exc), exc) from exc
            except ReadRefused as exc:
                # The family's one answer on this transport (core.read_refusal): gRPC UNAVAILABLE
                # with the refusal's message. Raised as anything but a Flight error, pyarrow sends
                # it as an untyped "Unknown error".
                refused = flight.FlightUnavailableError(str(exc)[:_FLIGHT_ERROR_MAX_LEN])  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
                raise refused from exc
            # REQ-1910: the statement text is a debug-detail fact, and the request's detail is
            # known only once the pipeline has resolved its trace scope (a window, or the ticket's
            # own hint): recorded here, after that, rather than only at the ticket's arrival.
            from provisa.otel_compat import annotate_request

            text_attr = "flight__sql" if ticket_type == "sql" else "flight__gql_query"
            annotate_request(**{text_attr: str(query_text)[:200]})
            return result

        # With authentication on, request["role"] is the authorized role (_do_get_on_loop) and the
        # catalog is that role's; with none there is no role to narrow it by.
        return self._do_get_catalog(ticket, str(request["role"]) if self._auth_active() else None)

    def _result_shape_of(self, plan) -> list[tuple[str, str]] | None:  # REQ-1961
        """The governed statement's result columns and their registered types, kept with the
        statement (the plan's ``result_shape``); None for a plan that carries none or a
        statement whose columns cannot be typed from registered metadata."""
        kept = plan.result_shape
        # Read here, on this handler's own thread: the derivation needs nothing of the loop,
        # and a crossing for it would be one more than the read is held to (REQ-1887).
        return None if kept is None else kept.now()

    def _acquire_stream_slot(self) -> Callable[[], None]:  # REQ-1905
        """Take one of this worker's Flight stream slots, waiting for it within the request's
        deadline, and return what gives it back. Called at every point a ticket reaches the engine
        or a source — never for a response-cache HIT — so the server-wide limit bounds what it is
        there to protect: the engine and sources the other transports share with Flight. Refused,
        with an error naming the limit, only when no slot frees within the deadline."""
        global_cap = getattr(self._state, "flight_global_cap", None)
        if not global_cap:
            return lambda: None
        from provisa.api.flight.stream_slots import StreamLimitTimeout, slots_for

        try:
            return slots_for(global_cap).acquire(request_timeout_for("flight"))
        except StreamLimitTimeout as exc:
            raise _flight_error(str(exc), exc) from exc

    def _execute_with_role_cap(  # REQ-369
        self, request: dict[str, object], limiter: RateLimiter | None, role_id: str, cap: int | None
    ) -> flight.RecordBatchStream | flight.GeneratorStream:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Execute the query ticket under the role's own ``max_flight_streams`` gate, if any."""
        if limiter and cap:
            key = f"rl:flight:{role_id}"
            # REQ-1905: counted and uncounted where the request's deadline does not interrupt.
            with request_deadline.holding(
                lambda: run_on_connection_loop(limiter.acquire(key, cap)),
                lambda: run_on_connection_loop(limiter.release(key)),
            ) as ok:
                if not ok:
                    raise _flight_error("max concurrent Arrow Flight streams reached")
                return self._execute_query(request)
        return self._execute_query(request)

    def list_actions(
        self,
        context: flight.ServerCallContext,  # noqa: ARG002  # required by Flight override signature  # pyright: ignore[reportPrivateImportUsage, reportUnusedParameter]  # lib omits __all__
    ) -> list[tuple[str, str]]:
        """The actions this server answers by name."""
        return [
            (
                _HEALTHCHECK_ACTION,
                "The health of the worker answering, as GET /health reports it (JSON).",
            )
        ]

    @_logs_unexpected
    def do_put(  # REQ-2175
        self,
        context: flight.ServerCallContext,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        descriptor: flight.FlightDescriptor,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        reader: flight.MetadataRecordBatchReader,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        writer: flight.FlightMetadataWriter,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    ) -> None:
        """DoPut: a Flight SQL command's (:meth:`_flightsql_put`). The native protocol puts
        nothing."""
        if descriptor.descriptor_type != flight.DescriptorType.CMD:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            raise NotImplementedError("DoPut takes a Flight SQL command")
        self._flightsql_put(context, descriptor, reader, writer)

    @_logs_unexpected
    def do_action(  # REQ-608
        self,
        context: flight.ServerCallContext,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        action: flight.Action,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    ) -> list[flight.Result]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Handle a Flight action request.

        ``healthcheck``: one result, the JSON report ``GET /health`` answers with
        (``provisa.api.health_report``) — for a client or a load balancer that reaches this
        server over Flight only. It needs no credential, as ``/health`` needs none.

        A Flight SQL action (REQ-2175) is :meth:`_flightsql_action`'s; GetSessionOptions is
        :meth:`_session_options`'s."""
        if action.type in _FLIGHT_SQL_ACTIONS:
            return self._flightsql_action(context, action)
        if action.type in (_GET_SESSION_OPTIONS, _SET_SESSION_OPTIONS, _CLOSE_SESSION):
            return self._session_action(context, action)
        if action.type == _HEALTHCHECK_ACTION:
            from provisa.api.health_report import health_report

            report = _run_rpc(lambda: run_on_connection_loop(health_report(self._state)))
            return [flight.Result(json.dumps(report).encode("utf-8"))]  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        try:
            body = json.loads(action.body.to_pybytes().decode("utf-8")) if action.body else {}
        except (json.JSONDecodeError, UnicodeDecodeError):
            body = {}
        query_text = body.get("query", "")
        ticket_type = "sql" if _is_sql(str(query_text)) else "graphql"
        with _request_span(_tracer, "flight.do_action", transport="flight") as span:
            span.set_attribute("flight.ticket_type", ticket_type)
            if ticket_type == "sql":
                span.set_attribute("flight.sql", str(query_text)[:200])
            else:
                span.set_attribute("flight.gql_query", str(query_text)[:200])
        return []

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _do_get_catalog(
        self,
        ticket: flight.Ticket,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        role: str | None,
    ) -> flight.RecordBatchStream:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Return catalog metadata as Arrow record batches: ``role``'s catalog, or the whole one
        when the deployment authenticates nobody (None)."""
        request = json.loads(ticket.ticket.decode("utf-8"))
        domain = request.get("domain")
        table_name = request.get("table")

        tables = build_catalog_tables(self._state, role)

        if domain and table_name:
            # Return schema info for a specific table as rows
            for t in tables:
                if t.domain_id == domain and t.table_name == table_name:
                    _catalog = self._build_columns_table(t)
                    _report_table(_catalog)
                    return record_batch_stream(_catalog)  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            raise _flight_error(f"Table not found: {domain}.{table_name}")

        # Return all tables as rows
        _catalog = self._build_catalog_table(tables, domain)
        _report_table(_catalog)
        return record_batch_stream(_catalog)  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__

    @staticmethod
    def _build_catalog_table(
        tables: list[CatalogTable],
        domain_filter: str | None = None,
    ) -> pa.Table:
        """Build Arrow table listing catalog tables."""
        domains = []
        names = []
        descriptions = []
        for t in tables:
            if domain_filter and t.domain_id != domain_filter:
                continue
            domains.append(t.domain_id)
            names.append(t.table_name)
            descriptions.append(t.description)
        return pa.table(
            {
                "schema_name": pa.array(domains, type=pa.utf8()),
                "table_name": pa.array(names, type=pa.utf8()),
                "description": pa.array(descriptions, type=pa.utf8()),
            }
        )

    @staticmethod
    def _build_columns_table(cat_table: CatalogTable) -> pa.Table:
        """Build Arrow table of column metadata for a catalog table."""
        col_names = []
        col_types = []
        col_nullable = []
        col_descs = []
        for col in cat_table.columns:
            col_names.append(col.name)
            col_types.append(col.data_type)
            col_nullable.append(col.is_nullable)
            col_descs.append(col.description)
        return pa.table(
            {
                "column_name": pa.array(col_names, type=pa.utf8()),
                "data_type": pa.array(col_types, type=pa.utf8()),
                "is_nullable": pa.array(col_nullable, type=pa.bool_()),
                "description": pa.array(col_descs, type=pa.utf8()),
            }
        )

    def _compile_query(self, ticket_bytes: bytes) -> CompiledQuery:
        """The ticket's GraphQL compiled to its semantic statement, once per shape (REQ-1877)."""
        from provisa.api.generated_plan import compile_generated_graphql

        try:
            request = json.loads(ticket_bytes.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            raise _flight_error(f"Invalid ticket: {e}", e) from e

        query_text = request.get("query")
        role_id = request.get("role", "org_admin")

        if not query_text:
            raise _flight_error("Ticket must include 'query'")

        surface = role_surface(self._state, role_id)  # one snapshot: parts of one build
        if surface is None:
            raise _flight_error(f"No schema for role {role_id!r}")

        # Flight answers the statement's rows, not objects built of them (REQ-2405), and Arrow, not
        # JSON: a relationship's JSON text holds a decimal's exact digits (REQ-2171).
        compiled_queries = compile_generated_graphql(
            self._state,
            role_id,
            cast("GraphQLSchema", surface.schema),
            surface.context.with_exact_decimals(),
            query_text,
            request.get("variables"),
            row_ids=False,
        )
        if not compiled_queries:
            raise _flight_error("No query fields found")
        return compiled_queries[0]

    def _do_get_cypher(
        self, request: dict[str, object]
    ) -> flight.RecordBatchStream:  # REQ-345, REQ-347, REQ-352  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Execute a Cypher query ticket and return Arrow record batches."""
        from provisa.gql.graph_rewriter import apply_graph_rewrites
        from provisa.gql.label_map import CypherLabelMap
        from provisa.gql.mistakes import UnservedHopRefused
        from provisa.cypher.params import (
            CypherParamError,
            bind_params,
            collect_param_names,
        )
        from provisa.cypher.parser import CypherParseError, parse_cypher
        from provisa.gql.translator import (
            CypherCrossSourceError,
            CypherTranslateError,
            translate_cypher,
        )
        from provisa.pgwire._pipeline import _govern_and_route_compiled, require_governed_plan

        query_text = str(request.get("query", ""))
        # role drives governance/RLS routing; defaulting to admin would bypass authz.
        if not request.get("role"):
            raise _flight_error("role is required")
        role_id = str(request["role"])
        params = _ticket_variables(request)

        ctx = self._state.contexts.get(role_id)
        if ctx is None:
            raise _flight_error(f"No schema for role {role_id!r}")

        # REQ-1877: a statement this role already translated under this schema generation is not
        # parsed or translated again — only its values are bound.
        from provisa.api.rest.cypher_plan import (
            CypherTranslation,
            GraphModel,
            TranslationRequest,
            kept_label_map,
            record_unserved_hop,
        )

        from provisa.graph_analytics import node_numbers

        delivery = _ticket_delivery(request, role_id)
        # REQ-394: a file's node ids are the engine's own column, never numbered as an answer's.
        landed = delivery is not None and not delivery.over_threshold
        kept = TranslationRequest(
            self._state,
            role_id,
            context=ctx,
            surface="flight-landed" if landed else "flight",
            domain_access=None,
            cypher=query_text,
            params=params,
        )

        sent = query_text

        def translate(query_text: str, params: dict[str, object]) -> tuple[CypherTranslation, bool]:
            # The role is read with the model: one removed by now is refused here (REQ-1386).
            model = GraphModel(self._state, role_id, ctx, sent)
            # The acting role's own list: it decides whether the catalog is a MATCH root.
            _role_domain_access = model.role["domain_access"]
            label_map = kept_label_map(
                model,
                domain_access=_role_domain_access,
                cross_domain=False,
                business_view=False,
                build=lambda: CypherLabelMap.from_schema(ctx, domain_access=_role_domain_access),
            )
            try:
                ast = parse_cypher(query_text, label_map)
            except CypherParseError as exc:
                raise _flight_error(f"Cypher parse error: {exc}", exc) from exc

            param_names = collect_param_names(query_text)
            try:
                bind_params(param_names, params)
            except CypherParamError as exc:
                raise _flight_error(f"Cypher param error: {exc}", exc) from exc

            try:
                sql_ast, ordered_params, graph_vars, left_out = translate_cypher(
                    ast, label_map, params
                )
            except UnservedHopRefused as exc:
                self._run_on_loop(record_unserved_hop(exc, query_text, role_id, self._state))
                raise _flight_error(str(exc), exc) from exc
            except (CypherCrossSourceError, CypherTranslateError) as exc:
                raise _flight_error(f"Cypher translate error: {exc}", exc) from exc

            sql_ast = apply_graph_rewrites(sql_ast, graph_vars, label_map)

            from provisa.compiler.sql_rewrite import make_semantic_sql

            # REQ-394: id(n), the number every graph client knows the node by.
            put = self._run_on_loop(
                node_numbers.put(
                    make_semantic_sql(sql_ast, ctx),
                    self._state,
                    role_id,
                    label_map,
                    ordered_params,
                    params,
                    landed=landed,
                )
            )
            made = CypherTranslation(
                # REQ-913: the translator's tree, which the pipeline governs as it is.
                semantic=put.tree,
                ordered_params=put.ordered_params,
                param_names=tuple(param_names),
                graph_vars=graph_vars,
                left_out=left_out,  # REQ-2426
                node_ids=put.columns,
            )
            return made, put.kept

        translation = kept.planned_now(translate)

        def numbered(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:  # REQ-394
            if not translation.node_ids:
                return rows
            return self._run_on_loop(node_numbers.numbered(rows, translation.node_ids, self._state))

        try:
            resolved_params = translation.bind(params)
        except CypherParamError as exc:
            raise _flight_error(f"Cypher param error: {exc}", exc) from exc

        try:
            plan = self._run_on_loop(
                _govern_and_route_compiled(
                    translation.statement(resolved_params),
                    role_id,
                    state=self._state,
                    # REQ-544: the Cypher request's own `// @provisa cache` opt-in.
                    cache_hint=cache_hint_for("cypher", query_text),
                    # REQ-030: the statement's own `// @provisa route=...` comment.
                    steward_hint=extract_directives_from_cypher_comments(query_text).steward_hint,
                    # REQ-1897: an opted-in read is looked up in the response cache before it
                    # is routed; a Route.CACHE plan has no engine SQL and is served below.
                    serve_cached=True,
                    sdl_joins=False,
                    # A read whose node ids are numbered as it is answered is answered inline.
                    deliver=delivery if landed or not translation.node_ids else None,
                    as_of=_ticket_as_of(request),  # REQ-1163
                )
            )
        except PermissionError as exc:
            raise _flight_error(str(exc), exc) from exc
        except ValueError as exc:
            raise _flight_error(str(exc), exc) from exc

        if getattr(self._state, "federation_engine", None) is None:
            raise _flight_error("Federation engine not connected")

        require_governed_plan(
            plan
        )  # REQ-1176: verify at the last moment, before the engine executes
        if plan.materialize is not None:
            return self._delivered_stream(plan)
        # REQ-074/REQ-1386: the audit row of a read streamed from its cursor is written here, when
        # the stream ends or on the way out; a read answered whole has written its own.
        try:
            result, end = self._cypher_rows(plan)
            return self._cypher_stream(plan, result, end, translation, numbered)
        except Exception as exc:
            from provisa.audit.pipeline import failed_status

            self._finalize_audit(plan, failed_status(exc))
            raise

    def _cypher_rows(self, plan) -> tuple[Any, Callable[[], None] | None]:  # REQ-1204
        """A governed Cypher read's rows, and what gives back all the read holds (its cursor, its
        permits, its stream slot) however it ends: streamed from the engine, or from the source's
        own cursor. None with rows that are held whole already, and audited: a response-cache hit
        (REQ-1897), and what only the pipeline terminal answers (an API table, a driver without a
        cursor, a plan with work left to do on its rows)."""
        from provisa.pgwire._pipeline import (
            _execute_plan,
            prepare_residency_and_check_cache,
            streams_from_terminal,
        )

        streams = (
            streams_from_terminal(plan, applies_columns=True)
            and plan.temp is None
            and plan.kept is None
        )
        if streams and plan.physical_sql is not None:
            # REQ-1661, REQ-1887, REQ-1897: the cache is looked in first, and a table the read
            # needs landed is landed only for a miss, in one run of the loop.
            hit = self._run_on_loop(prepare_residency_and_check_cache(plan, self._state))
            if hit is not None:
                return hit, None
            stream, end, _kept = self._engine_stream(
                plan,
                plan.exec_params or [],
                lambda engine, statement, _kept: engine.execute_engine_sync(
                    statement, authorization=plan_authorization(plan)
                ),
            )
            return stream, end
        if streams and not plan.writes_tables and self._reads_source_cursor(plan):
            stream, end = self._source_stream(plan)
            if getattr(stream, "cache_entry", None) is not None:
                end()
                return stream, None
            return stream, end
        # REQ-1905: the pipeline terminal checks the response cache inside itself, so the slot is
        # taken around the whole call here (a HIT holds one for the lookup only).
        release = self._acquire_stream_slot()
        try:
            return self._run_on_loop(_execute_plan(plan, self._state)), None
        finally:
            release()

    def _cypher_stream(
        self,
        plan,
        result: Any,
        end: Callable[[], None] | None,
        translation: Any,
        numbered: Callable[[list[dict[str, Any]]], list[dict[str, Any]]],
    ) -> (
        flight.GeneratorStream
    ):  # REQ-1204  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """``result``, a Cypher read's rows (:meth:`_cypher_rows`), as an Arrow stream sent as
        they are read (:class:`provisa.api.flight.cypher_stream.CypherStream`)."""
        from provisa.api.flight.cypher_stream import CypherStream
        from provisa.api.flight.deadline import stream_within_deadline
        from provisa.api.flight.stream_slots import SlotHeldBatches
        from provisa.graph_analytics.node_numbers import whole_numbers

        def _settle(read: int) -> None:
            # REQ-1949: whether the row limit cut the answer, by the rows read (the rows of one
            # path are one row sent). What only the pipeline terminal answers settled its own.
            if end is not None and plan.row_limit is not None:
                from provisa.pgwire._pipeline import _stream_answer_whole

                _stream_answer_whole(plan, read)

        ids = translation.node_ids
        try:
            rows = CypherStream(
                result,
                translation.graph_vars,
                number=numbered,
                whole_numbers=whole_numbers(translation.semantic, ids) if ids else frozenset(),
                at_end=_settle,
            )
        except BaseException:
            if end is not None:
                end()
            raise
        batches: Any = rows
        if end is not None:
            batches = SlotHeldBatches(end, batches)
            self._finalize_audit(plan, 200, defer_to_drain=True)
            batches = _audited_arrow(plan, batches)
        if end is not None or ids:
            # REQ-1882: the cursor, and the lookup of node numbers, run on this RPC's loop as
            # pyarrow pulls the stream after do_get returns.
            batches = _hold_loop_for_stream(batches)
        # REQ-1905: pulled after do_get returns; the stream stays under its deadline.
        batches = stream_within_deadline(_pulled_in_temp_session(batches))
        return _answered_stream(rows.schema, _metered_batches(batches), plan.warnings)

    def _execute_query(
        self, request: dict[str, object]
    ) -> flight.RecordBatchStream | flight.GeneratorStream:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Dispatch a query to the correct handler based on language."""
        query_text = str(request.get("query", ""))
        # Before the text's language is guessed: a definition statement (CREATE VIEW, DROP TABLE,
        # a Cypher CREATE INDEX …) is answered with the pipeline's one refusal — CREATE would
        # otherwise read as Cypher and DROP / ALTER as GraphQL, each with an error of its own.
        from provisa.compiler.definitions import (
            CARRIED_OUT,
            DefinitionNotAvailable,
            refuse_definition_text,
        )

        try:
            refuse_definition_text(query_text)
        except DefinitionNotAvailable as exc:
            if exc.kind in CARRIED_OUT:  # REQ-2515: SQL's own statement, in no other language
                return self._do_get_sql_governed(request)
            raise _flight_error(str(exc), exc) from exc
        # REQ-2070: before Cypher and SQL -- a SPARQL SELECT opens as a SQL statement does.
        if is_sparql(query_text):
            return self._do_get_sparql(request)
        if _is_cypher(query_text):
            return self._do_get_cypher(request)
        if _is_sql(query_text) or not _NOT_SQL_PREFIX.match(
            query_text, _after_leading_comments(_SQL_LEADING_COMMENTS, query_text)
        ):
            return self._do_get_sql_governed(request)
        return self._do_get_graphql(request)

    def _do_get_sparql(
        self, request: dict[str, object]
    ) -> (
        flight.RecordBatchStream | flight.GeneratorStream
    ):  # REQ-2070  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """A SPARQL SELECT's solutions as Arrow, the table /data/query answers it with
        (sparql_router.select_table): read in the caller's graph session under its role through the
        one pipeline, one column per projected variable (:func:`_sparql_table`). ASK and CONSTRUCT
        are refused by name, as on /data/query."""
        from fastapi.responses import Response

        from provisa.api import graph_session
        from provisa.api.rest.sparql_router import _surface_of, select_table

        if not request.get("role"):
            raise _flight_error("role is required")
        role_id = str(request["role"])
        try:
            identity = _ticket_identity.get()
        except LookupError as exc:
            raise flight.FlightUnauthorizedError(  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
                "a minted session only runs statements that read its tables"
            ) from exc
        # REQ-2176: an unsecured caller's graph session is the anonymous principal's, as Bolt's is.
        principal = (
            (graph_session.ANONYMOUS, [])
            if identity is None
            else graph_session.principal(self._state, identity)
        )
        surface = _surface_of(self._state, role_id)
        if isinstance(surface, Response):
            raise _sparql_refusal(surface)
        # A ticket carries no HTTP headers: the query's own `# @provisa cache` comment is its
        # response-cache opt-in (REQ-544), as a SQL ticket's comment is.
        answered = self._run_on_loop(
            select_table(str(request["query"]), {}, principal, surface, role_id, self._state)
        )
        if isinstance(answered, Response):
            raise _sparql_refusal(answered)
        columns, rows = answered
        return self._license_stream(_sparql_table(columns, rows), role_id)  # REQ-1137

    def _license_stream(self, table: "pa.Table", role_id: str, warnings: Any = ()):  # REQ-1137
        """Return a Flight stream for ``table``, attaching the license nag as app_metadata on the
        first batch when nagging (out-of-band — the row data is untouched). Once per role/session."""
        _report_table(table)
        try:
            from provisa.licensing import emit as _lic_emit

            text = _lic_emit.nag_for_connection(f"flight:{role_id}")
        except Exception:
            text = None
        if not text:
            return record_batch_stream(table, warnings)  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        meta = pa.py_buffer(text.replace("\n", " ").encode("utf-8"))

        def _gen():
            first = True
            for batch in table.to_batches():
                if first:
                    first = False
                    yield (batch, meta)  # app_metadata rides the first chunk
                else:
                    yield batch

        return _answered_stream(table.schema, _gen(), warnings)  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__

    def _license_stream_gen(
        self, schema, batch_gen, role_id: str, warnings: Any = ()
    ):  # REQ-1137, REQ-1214
        """Return a Flight GeneratorStream over a LAZY record-batch generator, attaching the license
        nag as app_metadata on the first batch when nagging (out-of-band — row data untouched). The
        streaming counterpart of :meth:`_license_stream`: the result never materializes as a Table."""
        try:
            from provisa.licensing import emit as _lic_emit

            text = _lic_emit.nag_for_connection(f"flight:{role_id}")
        except Exception:
            text = None
        meta = pa.py_buffer(text.replace("\n", " ").encode("utf-8")) if text else None
        # REQ-1905: the batches are pulled after do_get returns; they stay under its deadline.
        from provisa.api.flight.deadline import stream_within_deadline

        counted = _metered_batches(stream_within_deadline(_pulled_in_temp_session(batch_gen)))

        def _gen():
            first = True
            for batch in counted:
                if first and meta is not None:
                    first = False
                    yield (batch, meta)  # app_metadata rides the first chunk
                else:
                    yield batch

        return _answered_stream(schema, _gen(), warnings)  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__

    def _delivered_stream(self, plan) -> flight.RecordBatchStream:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """REQ-1194: run a plan that asked for delivery through the one materialize terminal and
        answer the one row naming where its result was landed."""
        from provisa.executor.redirect import DeliveryFailed
        from provisa.pgwire._pipeline import _execute_plan

        _release_slot = self._acquire_stream_slot()  # REQ-1905: the engine is reached
        try:
            result = self._run_on_loop(_execute_plan(plan, self._state))
        except DeliveryFailed as exc:
            raise _flight_error(f"redirect delivery failed: {exc}", exc) from exc
        finally:
            _release_slot()
        return record_batch_stream(
            _redirect_table(result.redirect, plan.materialize), plan.warnings
        )  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__

    def _do_get_sql_governed(
        self, request: dict[str, object]
    ) -> (
        flight.RecordBatchStream | flight.GeneratorStream
    ):  # REQ-267, REQ-266  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Execute SQL through the shared governance pipeline and return Arrow record batches."""
        from provisa.compiler.result_shape import RegisteredType
        from provisa.compiler.sql_gen import ColumnRef
        from provisa.executor.result import QueryResult
        from provisa.pgwire._pipeline import (
            govern_batch_final_plan_with_fn,
            require_governed_plan,
            streams_from_terminal,
        )
        from provisa.pgwire.client_statement import ClientStatement

        sql = str(request.get("query", ""))
        role_id = str(request.get("role", "org_admin"))
        delivery = _ticket_delivery(request, role_id)
        # REQ-913: the statement read once where it arrived; the pipeline is handed the reading
        # of its tree as written, not the text to parse again, and asks it only where it keeps
        # the statement governed no longer (read off the loop, prepared.prepare_front_end).
        arrived = ClientStatement(sql)

        # REQ-1156: a `SELECT fn(...)` naming a registered command invokes it through the single
        # governed executor, matching pgwire/MCP — otherwise commands are dark over Flight SQL.
        # REQ-1887: the function-invocation check and governance now run in ONE coroutine
        # (govern_batch_final_plan_with_fn, matching pgwire's govern_pgwire_plan pattern), cutting
        # this from two _run_on_loop dispatches to one.
        try:
            # REQ-1897: this terminal serves a Route.CACHE plan (below), so an opted-in read is
            # looked up in the response cache before it is routed.
            result = self._run_on_loop(
                govern_batch_final_plan_with_fn(
                    arrived,
                    role_id,
                    self._state,
                    serve_cached=True,
                    deliver=delivery,
                    as_of=_ticket_as_of(request),  # REQ-1163
                )
            )
        except PermissionError as exc:
            raise _flight_error(str(exc), exc) from exc
        except ValueError as exc:
            raise _flight_error(str(exc), exc) from exc

        if isinstance(result, QueryResult):
            columns = [
                ColumnRef(field_name=c, column=c, alias=None, nested_in=None)
                for c in result.column_names
            ]
            # REQ-1159, REQ-1961: a column the command declares is read as its declared type, with
            # or without rows, so the rows arrive with the schema the call is described by.
            table = rows_to_arrow_table(
                result.rows,
                columns,
                shape=None
                if result.contract is None
                else [(name, RegisteredType(declared)) for name, declared in result.contract],
                result_types=result.column_types,
            )
            return self._license_stream(table, role_id)  # REQ-1137

        plan = result
        require_governed_plan(
            plan
        )  # REQ-1176: verify at the last moment, before the engine executes
        if plan.materialize is not None:
            return self._delivered_stream(plan)
        # REQ-2131: column transforms are applied as the rows stream on the ENGINE stream
        # (_engine_arrow_through_cache) and the DIRECT stream (serve_stream_through_cache) below.
        direct_stream = self._reads_source_cursor(plan)
        applies = plan.route == Route.ENGINE or direct_stream
        if not streams_from_terminal(plan, applies_columns=applies):
            # REQ-2002: the rows are embedded once read, in the pipeline terminal (its audit too).
            from provisa.pgwire._pipeline import _execute_plan

            done = self._run_on_loop(_execute_plan(plan, self._state))
            columns = [
                ColumnRef(field_name=c, column=c, alias=None, nested_in=None)
                for c in done.column_names
            ]
            table = rows_to_arrow_table(done.rows, columns)
            return self._license_stream(table, role_id, plan.warnings)  # REQ-1137
        # REQ-074/REQ-1386: this govern-then-stream terminal never reaches _execute_plan, so the
        # audit row is written here — once the terminal is established, or on the way out.
        try:
            if plan.route == Route.CACHE:
                # REQ-1897: answered from the response cache before routing — nothing was lowered,
                # routed or landed. Served as the Arrow table Flight streams (an arrow_ipc entry
                # verbatim, a rows entry converted losslessly); the hit is audited in the read.
                from provisa.pgwire._pipeline import check_response_cache_arrow

                table = self._run_on_loop(check_response_cache_arrow(plan, self._state))
                return self._license_stream(table, role_id, plan.warnings)  # REQ-1137
            if plan.route == Route.ENGINE:
                assert plan.physical_sql is not None
                # REQ-1661: this govern-then-stream terminal never reaches _execute_plan (see the
                # comment above), so its own ensure_resident call is the ONLY place a MATERIALIZED
                # source this plan reads gets landed before the engine executes — mirrors pgwire's
                # identical ENGINE-route bypass (provisa/pgwire/server.py). Confirmed live: a
                # cross-engine federated_join touching a never-yet-landed ClickHouse table failed
                # "Binder Error: Catalog ... does not exist" on both transports on a fresh boot.
                # REQ-1887/REQ-1897: see _engine_arrow_through_cache.
                cached_table, arrow_schema, batch_gen = self._engine_arrow_through_cache(
                    plan, plan.exec_params or []
                )
                if cached_table is not None:
                    return self._license_stream(cached_table, role_id, plan.warnings)  # REQ-1137
                # The stream is drained after do_get returns: the row is written when it ends.
                self._finalize_audit(plan, 200, defer_to_drain=True)
                batch_gen = _audited_arrow(plan, batch_gen)
                return self._license_stream_gen(
                    arrow_schema, batch_gen, role_id, plan.warnings
                )  # REQ-1137
            elif plan.route == Route.DIRECT:
                if direct_stream:
                    # REQ-1190: a single-reachable-source scan streams via the source's server-side cursor,
                    # adapted to a lazy Arrow record-batch generator — never materialized on this transport
                    # (streaming-uniformity Defect 1). Mirrors the ENGINE streaming terminal above.
                    from provisa.api.flight.stream_slots import SlotHeldBatches

                    stream, _release_slot = self._source_stream(plan)
                    try:
                        arrow_schema, batch_gen = self._as_declared_arrow(plan, stream)
                    except BaseException:
                        _release_slot()
                        raise
                    batch_gen = SlotHeldBatches(_release_slot, batch_gen)
                    self._finalize_audit(plan, 200, defer_to_drain=True)
                    batch_gen = _audited_arrow(plan, batch_gen)
                    # REQ-1882: the cursor is pumped on this RPC's loop as pyarrow drains the
                    # stream after do_get returns, so the stream holds the loop until it ends.
                    return self._license_stream_gen(
                        arrow_schema, _hold_loop_for_stream(batch_gen), role_id, plan.warnings
                    )  # REQ-1137
                from provisa.pgwire._pipeline import serve_buffered_through_cache

                # REQ-1897: a decoded HIT, or the buffered read stored in the raw-SQL cache — in
                # the same single loop dispatch the read always took (REQ-1887).
                result = self._run_on_loop(
                    serve_buffered_through_cache(
                        plan,
                        self._state,
                        lambda: self._native_read_in_slot(plan, plan.exec_params or []),
                    )
                )
                columns = [
                    ColumnRef(field_name=c, column=c, alias=None, nested_in=None)
                    for c in result.column_names
                ]
                # REQ-1961: registered columns are read as the model declares them.
                table = rows_to_arrow_table(
                    result.rows,
                    columns,
                    shape=self._result_shape_of(plan),
                    result_types=result.column_types,
                )
                plan.row_count = len(result.rows)
                self._finalize_audit(plan, 200)
                return self._license_stream(table, role_id, plan.warnings)  # REQ-1137
            else:
                raise _flight_error(f"Route {plan.route!r} is not supported for SQL via Flight")
        except Exception as exc:
            from provisa.audit.pipeline import failed_status

            self._finalize_audit(plan, failed_status(exc))  # REQ-1386: a refusal is a 403
            raise

    def _reads_source_cursor(self, plan) -> bool:  # REQ-1190
        """Whether ``plan`` reads one source whose driver has a cursor to stream from."""
        return (
            plan.route == Route.DIRECT
            and self._state.source_pools.has(plan.source_id)
            and self._state.source_pools.supports_stream(plan.source_id)
        )

    def _source_stream(self, plan) -> tuple[Any, Callable[[], None]]:  # REQ-1190
        """A DIRECT read's rows from its source's server-side cursor, and what gives its stream
        slot back. REQ-1897: a decoded HIT is answered in the shape its miss is; a MISS is teed
        into the raw-SQL cache, stored on this RPC's held loop when the drain ends. REQ-1905:
        opening the cursor (a MISS) takes the slot, held until the stream ends."""
        from provisa.pgwire._pipeline import serve_stream_through_cache

        releases: list[Callable[[], None]] = []

        def _open_rows():
            releases.append(self._acquire_stream_slot())
            return self._state.federation_engine.execute_native_stream(
                plan.handles(self._state),
                plan.source_id,
                plan.bound_statement(self._state.source_pools),
                run=current_connection_loop().run,
            )

        def _release_slot() -> None:
            for release in releases:
                release()

        try:
            stream = serve_stream_through_cache(
                plan,
                self._state,
                run=self._run_on_loop,
                check_rows=True,
                passthrough=None,
                open_rows=_open_rows,
            )
        except BaseException:
            _release_slot()
            raise
        return stream, _release_slot

    async def _native_read_in_slot(self, plan, params: list):  # REQ-1905
        """A buffered read of the plan's own source with ``params``, holding a stream slot for the
        read. Called by the response cache only on a MISS, so a HIT takes no slot."""
        release = self._acquire_stream_slot()
        try:
            pools = self._state.source_pools
            return await self._state.federation_engine.execute_native(
                plan.handles(self._state), plan.source_id, plan.bound_statement(pools, params)
            )
        finally:
            release()

    def _as_declared_arrow(self, plan, stream) -> tuple[Any, Any]:  # REQ-1961
        """A governed read's answer as ``(schema, record batches)``, each registered column as the
        type the model declares for it (the statement's result shape, kept with the plan)."""
        from provisa.cache.raw_sql import arrow_client_stream, decimal_text_as_doubles
        from provisa.codesource.columns import BATCH
        from provisa.executor.result import is_arrow
        from provisa.federation.runtime_support import (
            arrow_batches_from_rows,
            declared_arrow_stream,
        )

        shape = self._result_shape_of(plan)
        if is_arrow(stream):
            # REQ-2194: the driver's or engine's own record batches, each registered column cast
            # to its registered type and a lossy cast refused naming the column -- never rebuilt
            # from rows.
            schema, batches = arrow_client_stream(stream)
            schema, batches = declared_arrow_stream(schema, batches, shape)
            return decimal_text_as_doubles(schema, batches, stream.column_types)
        # REQ-2131: a column transform's answered batches are passed on as each is answered, not
        # gathered into larger record batches.
        sized = {"batch_rows": BATCH} if plan.columns is not None else {}
        return arrow_batches_from_rows(stream, shape=shape, **sized)

    def _engine_arrow_through_cache(self, plan, params: list):
        """The ENGINE route's Arrow terminal through the raw-SQL response cache (REQ-1897):
        ``(cached_table, None, None)`` on a HIT, else ``(None, schema, batches)`` teed into the
        cache. The HIT is checked FIRST in the same loop dispatch as residency prep (REQ-1887) —
        a HIT (accounted inside check_response_cache_arrow) never dials the engine, so residency
        prep is skipped entirely. REQ-1661: this govern-then-stream terminal never reaches
        _execute_plan, so its own residency call is the ONLY place a MATERIALIZED source this plan
        reads gets landed before the engine executes. Streamed Arrow Flight (REQ-825, REQ-145,
        REQ-1214) drains the engine's LAZY record-batch terminal; each batch is forwarded as it
        arrives and the Arrow IPC entry is stored only when the stream drains within the bound —
        pyarrow pulls the batches after do_get returns, so a teed stream holds this RPC's loop
        (REQ-1882) for the store the drain's end runs on it. The entry is the engine's read as it
        came, not the form streamed here, whose types hold less of it: every protocol's hit then
        answers what its own miss would (REQ-1867)."""
        from provisa.pgwire._pipeline import check_response_cache_arrow

        async def _hit_or_prepare():
            table = await check_response_cache_arrow(plan, self._state)
            if table is None:
                await _prepare_engine_residency(self._state, plan)
            return table

        cached_table = self._run_on_loop(_hit_or_prepare())
        if cached_table is not None:
            return cached_table, None, None
        # REQ-1905: a MISS reaches the engine: its stream slot is held until the lazy stream below
        # is drained (pyarrow pulls it after do_get has returned).
        from provisa.api.flight.stream_slots import SlotHeldBatches

        try:
            stream, end, kept = self._engine_stream(
                plan,
                params,
                lambda engine, statement, kept: engine.execute_engine_read(
                    statement, kept=kept, authorization=plan_authorization(plan)
                ),
            )
            try:
                arrow_schema, batch_gen = self._as_declared_arrow(plan, stream)
            except BaseException:
                end()
                raise
        except RuntimeError as exc:
            raise _flight_error(str(exc), exc) from exc
        batch_gen = SlotHeldBatches(end, batch_gen)
        if kept:
            batch_gen = _hold_loop_for_stream(batch_gen)
        return None, arrow_schema, batch_gen

    def _engine_stream(
        self, plan, params: list, read: Callable[[Any, Any, bool], Any]
    ) -> tuple[Any, Callable[[], None], bool]:  # REQ-1905, REQ-1909
        """An ENGINE read's rows as ``read(engine, statement, kept)`` opens them, holding a stream
        slot and the plan's live-read permits; what ends the read; and whether its answer is
        ``kept`` in the response cache (REQ-1897)."""
        from provisa.codesource.columns_fold import apply as apply_columns
        from provisa.executor.result import StreamingQueryResult
        from provisa.federation.live_concurrency import acquire_plan_permits
        from provisa.pgwire._pipeline import engine_statement, response_cache_tee

        release = self._acquire_stream_slot()
        try:
            # REQ-1909: the permits ride the batch generator until pyarrow finishes pulling it.
            permits = acquire_plan_permits(self._state, plan)
        except BaseException:
            release()
            raise
        closing: list[Callable[[], None]] = []

        def _end() -> None:
            """The read is over, at its last batch or before it: the engine's stream is closed
            (nothing, once it has drained) and the permits and the slot are given back."""
            try:
                for close in closing:
                    close()
            finally:
                permits.release()
                release()

        try:
            engine = self._state.federation_engine
            tee = response_cache_tee(plan, self._state, run=run_on_connection_loop)
            stream = read(engine, engine_statement(plan, engine, params), tee is not None)
            if isinstance(stream, StreamingQueryResult):
                closing.append(stream.close)
            if plan.columns is not None:
                # REQ-2131: the engine reads the calls' input columns; each batch of 1000 rows goes
                # through the source's workers as it arrives, and the answered rows stream on as
                # Arrow typed as the statement's result (its outputs where the inputs were).
                stream = self._run_on_loop(apply_columns(stream, plan.columns.calls, self._state))
            if tee is not None:
                stream = tee.rows(stream)
            return permits.wrap_stream(stream), _end, tee is not None
        except BaseException:
            _end()
            raise

    def _do_get_graphql(  # REQ-143, REQ-144, REQ-145, REQ-146
        self, request: dict[str, object]
    ) -> flight.RecordBatchStream | flight.GeneratorStream:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """Execute a GraphQL query ticket and return Arrow record batches."""
        from provisa.pgwire._pipeline import _govern_and_route_compiled, require_governed_plan

        role_id = str(request.get("role", ""))
        ticket_bytes = json.dumps(request).encode("utf-8")
        compiled = self._compile_query(ticket_bytes)
        try:
            plan = self._run_on_loop(
                _govern_and_route_compiled(
                    # The bound values ride on the statement: part of the plan (and so of its
                    # cache key, REQ-1897).
                    compiled.pipeline_statement(),
                    role_id,
                    state=self._state,
                    # REQ-544: the GraphQL request's own @cached opt-in.
                    cache_hint=cache_hint_for("graphql", str(request.get("query", ""))),
                    sdl_joins=True,
                    deliver=_ticket_delivery(request, role_id),
                    as_of=_ticket_as_of(request),  # REQ-1163
                )
            )
        except PermissionError as exc:
            raise _flight_error(str(exc), exc) from exc
        except ValueError as exc:
            raise _flight_error(str(exc), exc) from exc

        require_governed_plan(
            plan
        )  # REQ-1176: verify at the last moment, before the engine executes
        if plan.materialize is not None:
            return self._delivered_stream(plan)
        # REQ-074/REQ-1386: govern-then-stream terminal — the audit row is written here.
        try:
            if plan.route == Route.DIRECT:
                from provisa.pgwire._pipeline import serve_buffered_through_cache

                # REQ-1897: a decoded HIT, or the buffered read stored — one loop dispatch.
                result = self._run_on_loop(
                    serve_buffered_through_cache(
                        plan,
                        self._state,
                        lambda: self._native_read_in_slot(
                            plan, plan.exec_params or compiled.params
                        ),
                    )
                )
                # REQ-1961: registered columns are read as the model declares them; the
                # result's own column names are what the statement's shape names.
                table = rows_to_arrow_table(
                    result.rows,
                    compiled.columns,
                    shape=self._result_shape_of(plan),
                    result_names=list(result.column_names),
                    result_types=result.column_types,
                )
                plan.row_count = len(result.rows)
                self._finalize_audit(plan, 200)
                return record_batch_stream(table, plan.warnings)  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__

            assert plan.physical_sql is not None
            # REQ-1661/REQ-1887/REQ-1897: see _engine_arrow_through_cache.
            cached_table, arrow_schema, batch_gen = self._engine_arrow_through_cache(
                plan, compiled.params
            )
            if cached_table is not None:
                return record_batch_stream(cached_table, plan.warnings)  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            self._finalize_audit(plan, 200, defer_to_drain=True)
            batch_gen = _audited_arrow(plan, batch_gen)
            # REQ-1905: pulled after do_get returns; the stream stays under its deadline.
            from provisa.api.flight.deadline import stream_within_deadline

            return _answered_stream(
                arrow_schema,
                stream_within_deadline(_pulled_in_temp_session(batch_gen)),
                plan.warnings,
            )  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        except Exception as exc:
            from provisa.audit.pipeline import failed_status

            self._finalize_audit(plan, failed_status(exc))  # REQ-1386: a refusal is a 403
            raise
