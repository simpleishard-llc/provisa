# Copyright (c) 2026 Kenneth Stott
# Canary: d4e5f6a7-b8c9-0123-def0-345678901234
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""PostgreSQL wire protocol server for Provisa.

Builds on buenavista's socketserver-based handler, adding:
- TLS via ssl.SSLContext wrap
- Cleartext password auth bridged to SimpleAuthProvider/bcrypt
- Catalog intercept (information_schema + pg_catalog via DuckDB)
- Full Provisa governance pipeline for user queries
- Multi-statement simple-query support
"""
# Requirements: REQ-001, REQ-002, REQ-120, REQ-124, REQ-125, REQ-266, REQ-273, REQ-1862
# complexity-gate: allow-ble=5 reason="wire-protocol request-handler boundary: an arbitrary user query / DDL / COPY / CTAS / describe can raise any exception type from the pluggable engine (DuckDB/buenavista/extensions) — each is caught and converted to a PostgreSQL SQLSTATE error response (send_error / _send_pg_error) so one bad statement returns a protocol error instead of crashing the connection handler; catching a narrower set would let an unmapped type kill the session"

from __future__ import annotations
from provisa.compiler.sql_literals import literal_expr, sql_literal

import json
import contextlib
import datetime
import decimal
import logging
import os
import re
import socket
import socketserver
import ssl
import struct
import threading
import time
from dataclasses import dataclass
from collections.abc import Sequence
from itertools import chain
from typing import TYPE_CHECKING, Any, Callable, Iterator, Optional, Tuple, cast

from provisa.federation.execution_auth import plan_authorization

import jwt

from buenavista.core import (
    BVType,
    Connection,
    QueryResult as BVQueryResult,
    ResultData,
    Session,
    wire_type_name,
)
from buenavista.postgres import (
    BVTYPE_TO_OID,
    PG_UNKNOWN_OID,
    BVBuffer,
    BVContext,
    BuenaVistaHandler,
    BuenaVistaServer,
    ServerResponse,
    TYPE_OIDS,
    UnknownStatement,
)

from provisa._encoders.token import role_names
from provisa.core import request_deadline
from provisa.core.egress import CountingWriter
from provisa.core.environments import PROD
from provisa.core.pg_error import (
    END,
    MARK,
    PostgresError,
    driver_sqlstate,
    from_engine,
    postgres_error,
)
from provisa.core.limits import request_timeout_for  # REQ-1905: pgwire's own request timeout
from provisa.core.session_time_zone import bind_zone, reset_zone
from provisa.pgwire.client_statement import ClientStatement, kept_per_text
from provisa.pgwire.parameters import placeholder_count
from provisa.pgwire.session_zone import (
    UNKNOWN_ZONE,
    SessionZone,
    in_session_zone,
    on_utc,
    raw_row_formats,
    refuse_other_zone,
)
from provisa.otel_compat import annotate_request as _annotate_request
from provisa.otel_compat import get_tracer as _get_tracer
from provisa.otel_compat import stage as _stage
from provisa.otel_compat import HeldRequestSpan
from provisa.executor.redirect import COMMAND_NOT_REDIRECTED as _COMMAND_NOT_REDIRECTED
from provisa.executor.redirect import REDIRECT_ROW_SHAPE as _REDIRECT_SHAPE
from provisa.executor.result import ResultStream, is_arrow
from provisa.usage.delivery import Answer, answering
from provisa.core.ir_types import HELD_AS_TEXT, SUBTYPES, CalendarText
from provisa.compiler import xml_mapping
from provisa.pgwire import advisory_locks
from provisa.federation.duckdb_pg_xml import xml_out
from provisa.pgwire.cast_types import XML_ARRAY
from provisa.pgwire.constant_arguments import evaluable_node, is_constant
from provisa.security.rights import capabilities_for_claims

log = logging.getLogger(__name__)
_tracer = _get_tracer(__name__)

# REQ-1882 (amended 2026-09-29): the entire request runs on its connection thread. Each TCP
# connection is served by its own socketserver thread (ThreadingTCPServer); ProvisaHandler.handle
# checks a ConnectionLoop out for the connection's lifetime and every coroutine the connection runs
# — authentication, org resolution, governance, execution, audit, streamed-cursor pumps — executes
# on that loop via ``loop.run_until_complete`` on this same thread (provisa.core.connection_loop).
# No second thread, no hop to a shared loop: two connections govern and execute in parallel.


def requested_role(params: dict) -> str | None:  # REQ-1620
    """The role, or comma-separated set of held roles, a connection names: ``provisa.role`` as a
    startup parameter, or set in ``options`` (``-c provisa.role=a,b``). Naming it both ways with
    different values is refused."""
    named = _startup_setting(params, "provisa.role")
    if len(named) > 1:
        raise PermissionError(f"the connection names two roles to act as: {sorted(named)}")
    return named.pop() if named else None


def startup_time_zone(params: dict) -> str | None:
    """The TimeZone a startup packet names, which pgjdbc always does and libpq does for PGTZ. A
    setting's name is read in any case, and the startup parameter is applied after ``options``."""
    keys = {key.lower(): value for key, value in params.items()}
    named = _startup_setting(keys, "timezone", any_case=True)
    if len(named) > 1 and not keys.get("timezone"):
        return UNKNOWN_ZONE  # two in options: a set of them has no last
    return keys.get("timezone") or next(iter(named), None)


def _startup_setting(params: dict, key_named: str, *, any_case: bool = False) -> set[str]:
    """The values a connection's startup packet gives ``key_named``: as a startup parameter of that
    name, or set in ``options`` (``-c key=value``)."""
    import shlex

    named: set[str] = set()
    if params.get(key_named):
        named.add(params[key_named])
    tokens = shlex.split(params.get("options") or "")
    for i, tok in enumerate(tokens):
        if tok == "-c" and i + 1 < len(tokens):
            setting = tokens[i + 1]
        elif tok.startswith("-c"):
            setting = tok[2:]
        elif tok.startswith("--"):
            setting = tok[2:]
        else:
            continue
        key, sep, value = setting.partition("=")
        said = key.strip().lower() if any_case else key.strip()
        if sep and said == key_named and value.strip():
            named.add(value.strip())
    return named


# REQ-1194/REQ-1224 (amended 2026-10-04): pgwire's forced redirect is a session setting. A
# connection turns it on with ``provisa.redirect`` (and names the file with
# ``provisa.redirect_format``) as a startup parameter, in ``options``, or with SET / RESET.
_REDIRECT_KEYS = ("provisa.redirect", "provisa.redirect_format")
_REDIRECT_SET_RE = re.compile(
    r"^\s*(?:SET\s+(?:SESSION\s+)?(?P<key>provisa\.redirect(?:_format)?)\s*(?:=|\s+TO\s+)\s*"
    r"(?P<value>.+?)|RESET\s+(?P<reset>provisa\.redirect(?:_format)?))\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)
# REQ-2110: a session's time travel, the default every statement it runs reads at where a
# reference says no time of its own (REQ-1163): SET provisa.as_of / provisa.as_recorded, RESET
# either, or SET either TO DEFAULT.
_TIME_TRAVEL_SET_RE = re.compile(
    r"^\s*(?:SET\s+(?:SESSION\s+)?(?P<key>provisa\.as_(?:of|recorded))\s*(?:=|\s+TO\s+)\s*"
    r"(?P<value>.+?)|RESET\s+(?P<reset>provisa\.as_(?:of|recorded)))\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_TRUE_WORDS = frozenset({"on", "true", "yes", "1"})
_FALSE_WORDS = frozenset({"off", "false", "no", "0"})


class TimeTravelSettingInvalid(ValueError):
    """A ``provisa.as_of`` / ``provisa.as_recorded`` value that cannot be read; refused by name."""


def _time_travel_setting(key: str, value: str | None) -> str | None:
    """The value ``key`` holds once set to ``value`` (None: reset; ``DEFAULT`` resets it too),
    validated as the matching request header is (REQ-2110)."""
    from provisa.mv.bitemporal import parse_as_of, parse_as_recorded

    if value is None:
        return None
    word = value.strip().strip("'\"").strip()
    if word.lower() == "default":
        return None
    parse = parse_as_of if key == "provisa.as_of" else parse_as_recorded
    try:
        parse(word)
    except ValueError as exc:
        raise TimeTravelSettingInvalid(f"invalid {key}: {exc}") from exc
    return word


def _redirect_row(handle: dict | None, delivery: Any):
    """The one row a delivered statement answers, in :data:`_REDIRECT_SHAPE`'s columns."""
    from provisa.executor.redirect import redirect_row
    from provisa.executor.result import QueryResult

    if handle is None:
        raise RuntimeError("the materialize terminal answered rows instead of a delivery handle")
    return QueryResult(
        rows=[redirect_row(handle, delivery)],
        column_names=[name for name, _ in _REDIRECT_SHAPE],
        column_types=[sql_type for _, sql_type in _REDIRECT_SHAPE],
    )


# An engine error's class → the SQLSTATE PostgreSQL reports for the same failure. Any other
# exception is XX000 (internal_error), as PostgreSQL reports an error it has no class for.
_SQLSTATE_BY_CLASS: dict[str, str] = {
    "ParserException": "42601",  # syntax_error
    "CatalogException": "42P01",  # undefined_table
    "BinderException": "42703",  # undefined_column
    "ConversionException": "22P02",  # invalid_text_representation
    "OutOfRangeException": "22003",  # numeric_value_out_of_range
    "PermissionError": "42501",  # insufficient_privilege
    "NotImplementedError": "0A000",  # feature_not_supported
    "ZeroDivisionError": "22012",  # division_by_zero
    "TimeoutError": "57014",  # query_canceled: a CancelRequest, or the request timeout
    "StatementSyntaxError": "42601",  # syntax_error
    "BindParameterCountError": "08P01",  # protocol_violation
}


def _coded(exc: BaseException) -> str | None:
    """REQ-1986: a parameter-binding refusal's stable code and params, for the ErrorResponse's
    Detail field -- the form a warning's are sent in. None for any other failure."""
    from provisa.core.parameter_binding import ParameterBindingRefused

    if not isinstance(exc, ParameterBindingRefused):
        return None
    return json.dumps({"code": exc.code, "params": exc.params}, ensure_ascii=True)


def _sqlstate_of(exception: BaseException) -> str:
    """The SQLSTATE an error is reported with: the one a source's driver reported (psycopg2,
    psycopg, asyncpg: pg_error.driver_sqlstate), else
    the one PostgreSQL's own error raised on the engine carries (pg_error.raising), else
    PostgreSQL's code for the engine error's class -- read through the chain of errors that
    carried it up (the pipeline re-raises a statement's failure from it) -- else XX000."""
    chain: list[BaseException] = []
    seen: BaseException | None = exception
    while seen is not None and seen not in chain:
        chain.append(seen)
        seen = seen.__cause__ or seen.__context__
    for err in chain:
        own = driver_sqlstate(err)
        if own is not None:
            return own
    for err in chain:
        raised = from_engine(err) if isinstance(err, Exception) else None  # REQ-2167
        if raised is not None:
            return raised.sqlstate
        for cls in type(err).__mro__:
            code = _SQLSTATE_BY_CLASS.get(cls.__name__)
            if code is not None:
                return code
    return "XX000"


_TXN_OPEN_RE = re.compile(r"^\s*(BEGIN|START\s+TRANSACTION)\b", re.IGNORECASE)
_TXN_CLOSE_RE = re.compile(
    r"^\s*(COMMIT|END|ABORT|ROLLBACK(?!\s+(WORK\s+|TRANSACTION\s+)?TO\b))\b", re.IGNORECASE
)


def _transaction_open(sql: str, open_now: bool) -> bool:
    """Whether a transaction block is open after ``sql``. The block is a no-op by design
    (statements are not grouped); it is tracked only for the ReadyForQuery status byte."""
    # REQ-913: client-utility -- transaction control, read once as a command: sqlglot misreads
    # START TRANSACTION and SAVEPOINT as aliases and ABORT as a column
    if _TXN_OPEN_RE.match(sql):
        return True
    # REQ-913: client-utility -- transaction control, read once as a command (as above)
    if _TXN_CLOSE_RE.match(sql):
        return False
    return open_now


class StatementSyntaxError(ValueError):
    """A statement that does not parse, refused at Parse as PostgreSQL refuses it (42601)."""


class BindParameterCountError(ValueError):
    """A Bind supplying a different number of values than its statement takes (08P01)."""


def _parse_message_sql(payload: bytes) -> str:
    stmt_end = payload.index(0)
    return payload[stmt_end + 1 : payload.index(0, stmt_end + 1)].decode("utf-8")


def _refuse_bad_syntax(statement: ClientStatement) -> None:
    """Refuse at Parse a statement the pipeline cannot parse. Only a statement it governs is
    checked: the catalog emulation answers its own statements (catalog.classify). DuckDB's parser
    (PostgreSQL's grammar, microseconds) answers first; the statement is refused only when the
    pipeline's own parser (sqlglot) refuses it too: the statement's one read (REQ-913)."""
    from sqlglot.errors import ParseError, TokenError

    from provisa.federation.duckdb_backend import parses
    from provisa.pgwire.catalog import classify

    sql = statement.text
    if not sql.strip() or classify(statement) != "PASS_THROUGH" or parses(sql):
        return
    error = statement.error()
    if isinstance(error, (ParseError, TokenError)):
        raise StatementSyntaxError(f"syntax error: {str(error).splitlines()[0]}") from error


def _arrived_statement(parsed: dict[str, ClientStatement], sql: str) -> ClientStatement:
    """The statement ``sql`` as it arrived (REQ-913): a prepared statement's, read at its Parse
    and held in ``parsed``; any other (a Query's, a DECLARE's) arrives here, and is read here."""
    held = parsed.get(sql)
    return ClientStatement(sql.strip()) if held is None else held


def _refuse_wrong_parameter_count(ctx: BVContext, payload: bytes) -> None:
    portal_end = payload.index(0)
    stmt_end = payload.index(0, portal_end + 1)
    stmt = payload[portal_end + 1 : stmt_end].decode("utf-8")
    if stmt not in ctx.stmts:
        raise UnknownStatement(stmt)
    sql, param_oids = ctx.stmts[stmt][0], ctx.stmts[stmt][1]
    (num_formats,) = struct.unpack("!h", payload[stmt_end + 1 : stmt_end + 3])
    at = stmt_end + 3 + 2 * num_formats
    (supplied,) = struct.unpack("!h", payload[at : at + 2])
    statement = _arrived_statement(cast(ProvisaSession, ctx.session).parsed, sql)
    required = max(len(param_oids), placeholder_count(statement))
    if supplied != required:
        raise BindParameterCountError(
            f"bind message supplies {supplied} parameters, but prepared statement "
            f'"{stmt}" requires {required}'
        )


class _Said:
    """An error's text, redacted (REQ-2087), as what the base handler writes with ``str()``."""

    def __init__(self, text: str, org_id: str | None) -> None:
        # What the client is told: redacted, in the model's names (REQ-2152).
        from provisa.api.engine_error_names import client_text

        self._text = client_text(text, org_id)

    def __str__(self) -> str:
        return self._text


class RedirectSettingInvalid(ValueError):
    """A ``provisa.redirect*`` value that cannot be read; refused by name, never defaulted."""


def _redirect_setting(key: str, value: str | None) -> bool | str | None:
    """The value ``key`` holds once set to ``value`` (None: reset). ``provisa.redirect`` is a
    boolean; ``provisa.redirect_format`` a format name or media type (``DEFAULT`` resets it)."""
    from provisa.executor.redirect import RedirectFormatUnknown, parse_redirect_format

    if value is None:
        return False if key == "provisa.redirect" else None
    word = value.strip().strip("'\"").strip()
    if key == "provisa.redirect":
        if word.lower() in _TRUE_WORDS:
            return True
        if word.lower() in _FALSE_WORDS:
            return False
        raise RedirectSettingInvalid(f"provisa.redirect must be on or off, not {word!r}")
    if word.lower() == "default":
        return None
    try:
        return parse_redirect_format(word)
    except RedirectFormatUnknown as exc:
        raise RedirectSettingInvalid(str(exc)) from exc


def startup_redirect_settings(params: dict) -> dict[str, bool | str | None]:
    """The ``provisa.redirect*`` settings a startup packet gives (only those it names). Naming one
    twice with different values, or a value that cannot be read, is refused."""
    settings: dict[str, bool | str | None] = {}
    for key in _REDIRECT_KEYS:
        named = _startup_setting(params, key)
        if len(named) > 1:
            raise RedirectSettingInvalid(f"the connection gives {key} two values: {sorted(named)}")
        if named:
            settings[key] = _redirect_setting(key, named.pop())
    return settings


async def _run_with_org(session: "ProvisaSession", coro):  # REQ-1266, REQ-1503
    """Await ``coro`` with the org and environment ``session`` is served by bound.

    The connection loop's task copies this thread's context when it starts, so an org bound on the
    thread is already visible; binding it here makes the coroutine's org explicit where the caller
    holds a session org rather than a thread binding (COPY, CTAS, audit finalization). A session not
    yet admitted (no org) awaits unbound, where every per-org read is refused."""
    serving = session.serving()
    if serving is None:
        return await coro
    from provisa.core.request_context import reset_serving, set_serving

    tokens = set_serving(*serving)
    try:
        return await coro
    finally:
        reset_serving(tokens)


async def _resolve_and_build_org(
    state_,
    identity,
    requested_org: str | None,
    database: str | None = None,
    standing: "Standing | None" = None,
) -> tuple[str, str]:
    """Resolve the org and environment for an authenticated pgwire identity and materialize its
    runtime (REQ-1266, REQ-1503, REQ-1596).

    Runs on the connection's own loop (REQ-1882). Returns the org and the environment to bind on
    the session: the environment by HTTP's rule for a request naming none
    (:func:`provisa.api.env_routing.serve_session_env`), so a credential issued for a
    non-production environment, or a member pinned to one, is served that environment.

    REQ-1234: ``requested_org`` is the org the TLS SNI hostname named, when the client dialed one.
    It is a request and nothing more — ``resolve_session_org`` refuses an org the principal is not
    a member of, so dialing acme.provisa.dev does not put anyone inside acme.

    REQ-1523: ``standing``, the session's, is given the environment's expiry, which no write
    announces: past it, the session's next statement resolves the environment again."""
    from provisa.api.org_resolve import org_named_by_host_or_database, resolve_session_org

    if not getattr(state_, "multitenancy", False):
        # A single-tenant deployment has one org, and nothing names it: neither the hostname nor
        # the database name is read (REQ-1235).
        return await _serve_env(state_, state_.org_id, identity, standing)
    # REQ-1235: the database name (psql -d acme, a BI tool's database field) names the org too.
    requested_org = org_named_by_host_or_database(requested_org, database)

    from provisa.auth.held_assignments import may_act_cross_org

    # REQ-1337, REQ-802: the cross_org RIGHT of the roles the principal holds — never the role
    # name, and never the role claims the credential carries.
    org_id = await resolve_session_org(
        state_,
        user_id=getattr(identity, "user_id", None),
        can_act_any_org=await may_act_cross_org(state_, identity),
        requested_org=requested_org,
        credential_org=getattr(identity, "active_org_id", None),  # REQ-1235
        named_by=(
            "connect with the org as the database name (psql -d <org>) or over TLS to the "
            "org's own hostname (<org>.<domain>)"
        ),
    )
    return await _serve_env(state_, org_id, identity, standing)


async def _serve_env(state_, org_id: str, identity, standing: "Standing | None") -> tuple[str, str]:
    """``org_id`` and the environment of it the session is served by (REQ-1503, REQ-1523)."""
    from provisa.api.env_routing import env_expiry, serve_session_env

    env = await serve_session_env(state_, org_id, identity)
    if standing is not None:
        standing.serves(await env_expiry(state_.admin_db, org_id, env))
    return org_id, env


#: PostgreSQL's cannot_connect_now: what a worker that cannot confirm a session's access answers.
_CANNOT_CONNECT_NOW = "57P03"


class _ResultEnded(Exception):
    """A portal or cursor whose rows were read as roles the connection no longer acts as, or under
    entitlement lists or attributes that are others now (REQ-2404, REQ-2219, REQ-1382): it is told
    so, and never starts again from its first row."""

    sqlstate = "55000"  # object_not_in_prerequisite_state

    def __init__(self, kind: str, name: str) -> None:
        super().__init__(
            f'{kind} "{name}" ended when the roles, lists or attributes this connection acts under '
            "changed; "
            "run its statement again"
        )


class _SignedOut(Exception):
    """The session's sign-in stands no more: the connection ends (REQ-2404)."""


def _acting(
    state_, serving: tuple[str, str] | None, identity, holds: "SignIn", named: str | None
) -> tuple[str, tuple[str, ...], tuple[str, ...]]:  # REQ-1620, REQ-2155
    """What a session whose startup named ``named`` acts as, holding ``holds``: the role, the held
    roles it stands for and the derived roles it is qualified by (``ProvisaSession.act_as``). The
    connection may name any role, or set of roles, its identity holds; a set acts as its
    meta-role, built in the session's org. Whether that is every role held is settled on
    ``identity`` (REQ-1528)."""
    from provisa.auth.derived_roles import principal_of
    from provisa.auth.held_assignments import default_request, settle_acting
    from provisa.core.request_context import reset_serving, set_serving
    from provisa.security.meta_role import acting_roles, resolve_requested_role

    # REQ-2155: naming no role acts as the union of the roles held. A set's meta-role is built in
    # the runtime the session is served by, its environment's (REQ-1503), as HTTP builds it.
    requested = named or default_request(state_, identity, holds.acts_as, holds.may_name)
    org_token = set_serving(*serving) if serving is not None else None
    try:
        # REQ-2057: a derived role the identity holds is named like any role.
        role = resolve_requested_role(
            state_, set(holds.may_name), requested, lambda: principal_of(state_, identity)[1]
        )
        settle_acting(state_, identity, role, named, holds.held)
        return role, acting_roles(state_, role), tuple(state_.meta_qualifiers.get(role, ()))
    finally:
        if org_token is not None:
            reset_serving(org_token)


_TXN_TAG_RE = re.compile(
    r"^\s*(SET|BEGIN|START\s+TRANSACTION|COMMIT|ROLLBACK|DISCARD|RESET|DEALLOCATE|SAVEPOINT|RELEASE)\b",
    re.IGNORECASE,
)

_COPY_RE = re.compile(r"^\s*COPY\b", re.IGNORECASE)
# REQ-1862: session-scoped SQL cursors (no BEGIN/COMMIT machinery exists in pgwire today, so
# every DECLAREd cursor behaves as if WITH HOLD — it lives until CLOSE or disconnect).
_DECLARE_CURSOR_RE = re.compile(
    r"^\s*DECLARE\s+(?P<name>\"[^\"]+\"|[A-Za-z_][\w$]*)\s+"
    r"(?:BINARY\s+|INSENSITIVE\s+|ASENSITIVE\s+|(?P<scroll>NO\s+SCROLL|SCROLL)\s+)*"
    # An empty body is still a DECLARE, answered as PostgreSQL answers it (_cursor_body_refusal).
    r"CURSOR\s*(?:(?:WITH|WITHOUT)\s+HOLD\s*)?FOR(?:\s+(?P<sql>.+?))?\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)

#: What PostgreSQL's grammar reads as a statement of its own that DECLARE takes no cursor over: a
#: data write or a definition. A statement Provisa serves nowhere (CALL, EXPLAIN) is refused as not
#: served, as on every surface (REQ-264).
_NO_CURSOR_KINDS = frozenset(
    {"INSERT", "UPDATE", "DELETE", "MERGE_INTO", "CREATE", "CREATE_FUNC", "ALTER", "DROP"}
)


def _near_first_word(body: str) -> str:
    """PostgreSQL's words for a cursor body that opens with no query: its error is at the first
    word, the one its DECLARE grammar does not take."""
    return f'syntax error at or near "{body.split()[0]}"'


def _cursor_body_refusal(body: str) -> str | None:
    """PostgreSQL's words when its DECLARE does not take ``body``, the one query a cursor is
    declared over, answered 42601 as PostgreSQL answers it, before anything runs: an empty body,
    several statements, or a data write or definition. None for any other body: it is run as
    any statement is, and refused as it is anywhere (a definition DuckDB's parser does not read,
    ``create table ssc ()``, is answered as one by the handler)."""
    from provisa.federation.duckdb_backend import statement_kinds

    kinds = statement_kinds(body)
    if kinds is None:
        # DuckDB's parser decides nothing here: PostgreSQL reads queries it does not
        # (``SELECT ... FOR UPDATE``), so the body goes to the pipeline like any statement.
        return None
    if not kinds:
        return "syntax error at end of input"
    if len(kinds) > 1:
        return "cannot insert multiple commands into a prepared statement"
    if kinds[0] in _NO_CURSOR_KINDS:
        return _near_first_word(body)
    return None


_FETCH_RE = re.compile(r"^\s*FETCH\b", re.IGNORECASE)
_MOVE_RE = re.compile(r"^\s*MOVE\b", re.IGNORECASE)
_CLOSE_CURSOR_RE = re.compile(
    r"^\s*CLOSE\s+(?P<name>ALL|\"[^\"]+\"|[A-Za-z_][\w$]*)\s*;?\s*$", re.IGNORECASE
)


state = None  # module-level reference; replaced by tests via patch()

# PostgreSQL startup-message protocol codes (the uint32 following the length prefix). Magic values
# fixed by the wire protocol — named here so handle_startup reads as protocol dispatch, not integers.
_SSL_REQUEST_CODE = 80877103  # SSLRequest (1234 << 16 | 5679)
_CANCEL_REQUEST_CODE = 80877102  # CancelRequest (1234 << 16 | 5678)
_PROTOCOL_VERSION_3 = 196608  # StartupMessage protocol 3.0 (3 << 16)

if TYPE_CHECKING:  # REQ-1394 — the exchange is imported lazily at runtime, named here for typing.
    from provisa.auth.held_assignments import SignIn
    from provisa.auth.scram import ScramExchange
    from provisa.auth.standing import Standing

# REQ-890: bearer/JWT provider names whose cleartext password payload is an OIDC access token.
_OIDC_PROVIDERS = frozenset({"oidc", "oauth", "keycloak", "firebase"})

# REQ-1394: the authentication-request subcodes the SASL exchange uses. 3 is the cleartext request
# this server sent before SCRAM existed and still sends when SCRAM is off.
_AUTH_SASL = 10
_AUTH_SASL_CONTINUE = 11
_AUTH_SASL_FINAL = 12

# REQ-1394: the seed behind mock authentication. Per process and never persisted, so a username
# with no verifier gets a stable-looking salt within a connection and an unguessable one across
# deployments — the point being that an unknown user is answered exactly like a known one.
_MOCK_SEED = os.urandom(32)


def _pg_literal(v) -> str:
    """Render a Python value as a safe PG literal string."""
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, (bytes, bytearray)):
        return "E'\\\\x" + v.hex() + "'"
    if isinstance(v, (list, tuple)):
        return "'{" + ",".join(str(x) for x in v) + "}'"
    return sql_literal(str(v), "postgres")


def _pg_literal_node(v) -> Any:
    """``_pg_literal`` of ``v``, as a node."""
    import sqlglot.expressions as exp

    if v is None:
        return exp.Null()
    if isinstance(v, bool):
        return exp.Boolean(this=v)
    if isinstance(v, (int, float)):
        return exp.Literal.number(str(v))
    if isinstance(v, (bytes, bytearray)):
        return exp.Literal.string("\\x" + v.hex())
    if isinstance(v, (list, tuple)):
        return exp.Literal.string("{" + ",".join(str(x) for x in v) + "}")
    return literal_expr(str(v))


def _bind_params(tree: Any, params: list | None) -> Any:
    """``tree`` with each $1, $2, ... the literal of its value (a ``$1`` in a string literal is its
    text); ``tree`` itself when no parameter is bound."""
    import sqlglot.expressions as exp

    if not params:
        return tree

    def bound(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Parameter) and node.this is not None and node.name.isdigit():
            index = int(node.name)
            if 1 <= index <= len(params):
                return _pg_literal_node(params[index - 1])
        return node

    return tree.transform(bound)


def _substitute_params(statement: ClientStatement, params: list | None) -> ClientStatement:
    """``statement`` with each $1, $2, ... the literal of its value, on its tree (REQ-2167): a
    ``$1`` in a string literal is its text."""
    if not params:
        return statement
    return statement.written(_bind_params(statement.required(), params))


def trust_mode(state: Any) -> bool:
    """Explicit unsecured mode (provider: none / no auth section): a sign-in's user names the
    roles it acts as, and there is no password to check."""
    if state.auth_config is None:
        from provisa.auth import sign_in_turned_on

        # REQ-120: another worker's setup may have turned it on.
        sign_in_turned_on.confirm_off(state)
    auth_config = state.auth_config
    if auth_config is None:
        if getattr(state, "auth_middleware_active", False):
            # A real provider is active but its config is absent — misconfiguration.
            # Fail closed: never silently degrade a secured server to no-auth/trust.
            raise RuntimeError("pgwire auth_config not configured")
        return True
    return auth_config["provider"] == "none" or not state.auth_middleware_active


def trusted_roles(state: Any, username: str) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    """What a trust-mode sign-in as ``username`` acts as: ``(acting role, member roles,
    derived-role qualifiers)``. Raises :class:`PermissionError` for a named meta-role."""
    from provisa.auth.derived_roles import declared_derived_roles, named_unsecured
    from provisa.core.request_context import reset_current_org, set_current_org
    from provisa.security.meta_role import meta_role_id, refuse_named_meta_role

    # REQ-1620: a comma-separated user names a set of roles, which acts as their meta-role —
    # the trust-mode counterpart of naming them in x-provisa-role.
    named = sorted(role_names(username))
    refuse_named_meta_role(named)
    # REQ-2057: a named declared derived role is held, as on the unsecured HTTP path
    # (auth/middleware.py, named_unsecured); it qualifies the roles it is named with.
    # REQ-1266: the declarations read are the deployment org's, the org this session serves.
    token = set_current_org(state.org_id)
    try:
        declared = declared_derived_roles(state)
    finally:
        reset_current_org(token)
    roles, held_derived, _attributes = named_unsecured(named, declared)
    qualifiers = tuple(sorted(held_derived))
    if qualifiers:
        acting = meta_role_id([*roles, *qualifiers])
    else:
        acting = roles[0] if len(roles) == 1 else meta_role_id(roles)
    return acting, tuple(roles), qualifiers


def credential_presentation(provider_name: str, username: str, password: str) -> tuple[str, str]:
    """``(scheme, token)``: how a sign-in's one secret is presented to the provider. A personal
    access token names itself by prefix and is a bearer credential (REQ-1263); a bearer/JWT
    provider expects a token in the password field (REQ-890); anything else is a password,
    presented as ``basic``."""
    import base64

    from provisa.auth.pat import is_personal_access_token

    if is_personal_access_token(password) or provider_name in _OIDC_PROVIDERS:
        return "bearer", password
    return "basic", base64.b64encode(f"{username}:{password}".encode()).decode()


def sign_in_validator(auth_provider, provider_name: str, username: str, password: str):
    """``(scheme, token, validator)`` for a pgwire sign-in: how the startup credential is presented
    and the provider's validator for that presentation, None when the provider takes none.

    The one place a pgwire credential's validator is chosen, for the connection handler and for
    anything that must answer "who would this stored pgwire user sign in as" (a checker's scans).
    """
    from provisa.auth.models import validator_for_scheme

    scheme, token = credential_presentation(provider_name, username, password)
    return scheme, token, validator_for_scheme(auth_provider, scheme)


def _write_tag(statement: ClientStatement, result: Any) -> str:
    """PostgreSQL's command tag for a data write: ``INSERT 0 n``, ``UPDATE n``, ``DELETE n``,
    ``MERGE n`` — the count the client reads as its rowcount."""
    import sqlglot.expressions as exp

    verbs = {exp.Insert: "INSERT 0", exp.Update: "UPDATE", exp.Delete: "DELETE", exp.Merge: "MERGE"}
    verb = verbs[type(statement.required())]
    count = result.rowcount if result.rowcount is not None else len(result.rows)
    return f"{verb} {count}"


# A session temporary table's statement (REQ-615) by its action: the tag PostgreSQL answers it with.
_TEMP_TAGS = {"create": "CREATE TABLE", "drop": "DROP TABLE"}


def _status_of(statement: ClientStatement, result: Any, plan: Any) -> str:
    """The command tag a statement is answered with: a data write's count (``INSERT 0 n``), a
    temporary table's create or drop, a transaction statement's verb."""
    if plan is not None and getattr(plan, "writes_tables", False):
        return _write_tag(statement, result)
    temp = getattr(plan, "temp", None) if plan is not None else None
    if temp is not None:
        return _TEMP_TAGS.get(temp.kind) or _write_tag(statement, result)
    from provisa.api import property_graphs
    from provisa.compiler.definitions import definition_kind

    graph = property_graphs.statement_of(statement)
    if graph is not None:  # REQ-2515
        return str(definition_kind(graph))
    return _tag_from_sql(statement.text)


def _tag_from_sql(sql: str) -> str:
    """The command tag of a session or transaction statement: its verb, as PostgreSQL tags it."""
    # REQ-913: client-utility -- SET, RESET, DISCARD, DEALLOCATE and transaction control, read
    # once as commands for their tag: sqlglot reads several only as commands, or misreads them
    m = _TXN_TAG_RE.match(sql)
    if m:
        return m.group(1).upper().split()[0]
    return ""


# An array's element type → the array type it is sent as (its array OID, and PostgreSQL's array
# text and binary forms). Any other array is sent as JSON.
_ARRAY_OF: dict[BVType, BVType] = {
    BVType.INTEGER: BVType.INTEGERARRAY,
    BVType.BIGINT: BVType.BIGINTARRAY,
    BVType.SMALLINT: BVType.SMALLINTARRAY,
    BVType.FLOAT: BVType.FLOATARRAY,
    BVType.REAL: BVType.REALARRAY,
    BVType.BOOL: BVType.BOOLARRAY,
    BVType.DECIMAL: BVType.DECIMALARRAY,
    BVType.TEXT: BVType.STRINGARRAY,
    BVType.OID: BVType.OIDARRAY,
    BVType.REGTYPE: BVType.REGTYPEARRAY,
    BVType.XML: XML_ARRAY,
    BVType.MONEY: BVType.MONEYARRAY,
    BVType.INTERVAL: BVType.INTERVALARRAY,
}

_TYPE_TO_BVTYPE: dict[str, BVType] = {
    "BOOLEAN": BVType.BOOL,
    # DuckDB's FLOAT is its 4-byte float (REAL is its alias): PostgreSQL's float4.
    "FLOAT": BVType.REAL,
    "DOUBLE": BVType.FLOAT,
    "DECIMAL": BVType.DECIMAL,
    "TIMESTAMP": BVType.TIMESTAMP,
    "DATE": BVType.DATE,
    "TIME": BVType.TIME,
    # PostgreSQL result-type names (DIRECT sources now report real column types, REQ-883) —
    # without these, an int/float column would fall through to TEXT and mistype the client.
    "BOOL": BVType.BOOL,
    "FLOAT4": BVType.REAL,
    "FLOAT8": BVType.FLOAT,
    "NUMERIC": BVType.DECIMAL,
    "TIMESTAMPTZ": BVType.TIMESTAMPTZ,
    "TIMETZ": BVType.TIMETZ,
    "INT2": BVType.SMALLINT,
    "SMALLINT": BVType.SMALLINT,
    "TINYINT": BVType.SMALLINT,
    "UUID": BVType.UUID,
    # Declared engine types reported for every column (REQ-589): the Describe and the Execute use
    # these, never first-batch inference, so each value type must land on its own encoder.
    "TIMESTAMP WITH TIME ZONE": BVType.TIMESTAMPTZ,
    "TIMESTAMP_S": BVType.TIMESTAMP,
    "TIMESTAMP_MS": BVType.TIMESTAMP,
    "TIMESTAMP_NS": BVType.TIMESTAMP,
    "TIME WITH TIME ZONE": BVType.TIMETZ,
    # PostgreSQL's own spelling, which a catalog answer declares its column with (REQ-2167).
    "TIME WITHOUT TIME ZONE": BVType.TIME,
    "TIMESTAMP WITHOUT TIME ZONE": BVType.TIMESTAMP,
    "REAL": BVType.REAL,
    "DOUBLE PRECISION": BVType.FLOAT,
    "JSON": BVType.JSON,
    "JSONB": BVType.JSONB,
    "STRUCT": BVType.JSON,
    "MAP": BVType.JSON,
    "BLOB": BVType.BYTES,
    "BYTEA": BVType.BYTES,
    # Trino's bytes: a send function's, byteain's and sha256's answer, which PostgreSQL types bytea.
    "VARBINARY": BVType.BYTES,
    "INTERVAL": BVType.INTERVAL,
    # PostgreSQL's unsigned 4-byte integers, and information_schema's domains over integer and
    # timestamp with time zone
    # (REQ-2167: a catalog column is described with the type PostgreSQL declares for it).
    "OID": BVType.OID,
    "XID": BVType.OID,
    "XID8": BVType.BIGINT,
    "TID": BVType.OID,
    "INFORMATION_SCHEMA.CARDINAL_NUMBER": BVType.INTEGER,
    "INFORMATION_SCHEMA.TIME_STAMP": BVType.TIMESTAMPTZ,
    "REGPROC": BVType.REGPROC,
    "REGTYPE": BVType.REGTYPE,
    "REGCLASS": BVType.REGCLASS,
    "REGNAMESPACE": BVType.REGNAMESPACE,
    "OIDVECTOR": BVType.OIDVECTOR,
    "INT2VECTOR": BVType.INT2VECTOR,
    "ACLITEM[]": BVType.ACLITEMARRAY,
    '"CHAR"[]': BVType.CHARARRAY,
    "NAME[]": BVType.NAMEARRAY,
    "_NAME": BVType.NAMEARRAY,
    "INET": BVType.INET,
    "PG_LSN": BVType.PG_LSN,
    # REQ-2171: a subtyped column, described as its subtype, is sent as its PostgreSQL type.
    **{name.upper(): BVType[name.upper().strip('"')] for name in SUBTYPES},
    "BIT VARYING": BVType.VARBIT,
}
_INT_TYPES = {
    "INTEGER",
    "BIGINT",
    "HUGEINT",
    "SMALLINT",
    "TINYINT",
    "UBIGINT",
    "UINTEGER",
    "USMALLINT",
    "UTINYINT",
    # PostgreSQL integer type names
    "INT2",
    "INT4",
    "INT8",
}


def _sql_type_to_bvtype(type_str: str) -> BVType:
    # Case-normalize before lookup: _TYPE_TO_BVTYPE/_INT_TYPES are keyed uppercase (REQ-883), but
    # not every DIRECT-route driver reports type names that way — asyncpg's Type.name is lowercase
    # ("int4", not "INT4"). Confirmed live: an unrecognized-case int4 column fell through to
    # BVType.TEXT, whose BINARY-format converter (`lambda r: r.encode("utf-8")`) then crashed with
    # AttributeError on the raw int value. psycopg2 masked this — it requests TEXT wire format by
    # default, and TEXT's own converter is just `str`, tolerant of any Python type — so this was
    # never visible until a binary-preferring client (asyncpg) exercised the DIRECT route.
    type_str = type_str.upper()
    if type_str.startswith("ARRAY("):
        # Trino's name of an array type, array(integer): PostgreSQL's array of its element.
        return _trino_array_bvtype(type_str)
    # A parameterized type name (DuckDB's "DECIMAL(18,2)", "NUMERIC(10,2)", "VARCHAR(20)",
    # "TIMESTAMP(3)") names the same wire type as its bare base: an exact lookup missed it and fell
    # to TEXT, whose binary converter then crashed on a Decimal. Array suffixes ("[]") are kept.
    # A struct's members have parameters of their own (STRUCT(a DECIMAL(18,2))): from within out.
    while (bare := re.sub(r"\s*\([^()]*\)", "", type_str)) != type_str:
        type_str = bare
    type_str = type_str.strip()
    if type_str in _TYPE_TO_BVTYPE:
        return _TYPE_TO_BVTYPE[type_str]
    # A 4-byte integer is advertised as int4 (OID 23), not widened to int8: a REQ-1863 passthrough
    # forwards the source's raw 4-byte int4 value, which a binary client would misread as int8.
    if type_str in ("INTEGER", "INT4", "INT"):
        return BVType.INTEGER
    if type_str in _INT_TYPES:
        return BVType.BIGINT
    if type_str.startswith("_"):
        # PostgreSQL's own name for an array type (_int4, _text), as a source driver reports it.
        type_str = f"{type_str[1:]}[]"
    if type_str.endswith("[]"):
        # PostgreSQL has one array type of an element, whatever its dimensions.
        array = _ARRAY_OF.get(_sql_type_to_bvtype(type_str.rstrip("[]")))
        return array or BVType.JSON  # any other list type: its Python list value encodes as JSON
    return BVType.TEXT


def _trino_array_bvtype(type_str: str) -> BVType:
    """The wire type of Trino's array type ``type_str`` (array(array(integer))): PostgreSQL has
    one array type of an element, whatever its dimensions, and any other list is sent as JSON."""
    import sqlglot.expressions as exp

    element = exp.DataType.build(type_str, dialect="trino")
    while element.is_type(exp.DataType.Type.ARRAY):
        element = element.expressions[0]
    array = _ARRAY_OF.get(_sql_type_to_bvtype(element.sql(dialect="postgres")))
    return array or BVType.JSON  # any other list type: its Python list value encodes as JSON


_WIRE_FAMILIES = (
    frozenset(
        {
            BVType.SMALLINT,
            BVType.INTEGER,
            BVType.BIGINT,
            BVType.OID,
            BVType.REGPROC,
            BVType.REGTYPE,
            # A catalog's transaction and tuple ids are served as their numbers.
            BVType.XID,
            BVType.CID,
            BVType.XID8,
            BVType.TID,
        }
    ),
    frozenset({BVType.REAL, BVType.FLOAT}),
    frozenset({BVType.REALARRAY, BVType.FLOATARRAY}),
    frozenset({BVType.DECIMAL, BVType.MONEY}),
    frozenset({BVType.DECIMALARRAY, BVType.MONEYARRAY}),
    # A regclass or regnamespace result column is served as its oid and name together, a
    # struct (catalog_regs).
    frozenset({BVType.REGCLASS, BVType.JSON}),
    frozenset({BVType.REGNAMESPACE, BVType.JSON}),
    frozenset(
        {
            BVType.TEXT,
            BVType.INET,
            BVType.PG_LSN,
            BVType.POINT,
            BVType.LSEG,
            BVType.TSVECTOR,
            BVType.MACADDR,
            BVType.MACADDR8,
            BVType.XML,
            # REQ-2171: every type held as its text, which the column is read as.
            *(BVType[name.upper().strip('"')] for name in HELD_AS_TEXT),
        }
    ),
    frozenset(
        {
            BVType.STRINGARRAY,
            BVType.ACLITEMARRAY,
            BVType.CHARARRAY,
            BVType.NAMEARRAY,
            XML_ARRAY,
        }
    ),
    frozenset(
        {
            BVType.SMALLINTARRAY,
            BVType.INTEGERARRAY,
            BVType.BIGINTARRAY,
            BVType.OIDARRAY,
            BVType.OIDVECTOR,
            BVType.INT2VECTOR,
            BVType.REGTYPEARRAY,
        }
    ),
)


# xml[]'s OID: a wire type the vendored BVType does not list (cast_types.XML_ARRAY).
BVTYPE_TO_OID[XML_ARRAY] = 143


def _register_catalog_names() -> None:  # REQ-2194
    """Hands the encoder's reg* writers the catalog's procedure and type names, once."""
    from provisa._encoders import pgwire as encoder
    from provisa.pgcatalog_core.pg17 import PROC_NAMES, TYPES

    encoder.register_catalog_names(
        list(PROC_NAMES.items()), [(oid, entry[-1]) for oid, entry in TYPES.items()]
    )


_register_catalog_names()


# REQ-2167 (PGWIRE'S CATALOG FUNCTIONS): the server functions Provisa answers on its own
# connections, for a statement that only calls one of them.
_SERVER_FUNCTIONS = frozenset(
    {
        "pg_backend_pid",
        "pg_cancel_backend",
        "pg_terminate_backend",
        "inet_client_addr",
        "inet_client_port",
        "inet_server_addr",
        "inet_server_port",
    }
)


@dataclass(frozen=True)
class _ServerFunctionCall:
    """A statement that is one server function's call, and nothing else (REQ-2167)."""

    name: str
    call: Any  # the call's node, read on the statement's tree
    column: str


def _plain_argument(node: Any) -> bool:
    """An argument a server function is answered here with: no call, subquery or parenthesis in
    it (a cast is kept, the pid a constant evaluates)."""
    import sqlglot.expressions as exp

    return not any(
        isinstance(n, (exp.Paren, exp.Query, exp.Subquery))
        or (isinstance(n, exp.Func) and not isinstance(n, exp.Cast))
        for n in node.walk()
    )


@kept_per_text
def _server_function_call(statement: ClientStatement) -> _ServerFunctionCall | None:
    """The server function ``statement`` only calls, read on its tree; None for any other
    statement. Kept per text: asked of every statement the session runs."""
    import sqlglot.expressions as exp

    if not any(name in statement.text.lower() for name in _SERVER_FUNCTIONS):
        return None  # REQ-913: walk-test, a statement naming none is not walked
    tree = statement.tree()
    if not isinstance(tree, exp.Select) or len(tree.selects) != 1:
        return None
    if any(tree.args.get(k) for k in tree.args if k != "expressions"):
        return None
    projection = tree.selects[0]
    call = projection.unalias()
    if isinstance(call, exp.Dot) and call.this.name.lower() == "pg_catalog":
        call = call.expression
    if not isinstance(call, exp.Anonymous) or call.name.lower() not in _SERVER_FUNCTIONS:
        return None
    if not all(_plain_argument(a) for a in call.expressions):
        return None
    name = call.name.lower()
    return _ServerFunctionCall(name, call, projection.alias or name)


#: The advisory lock functions: (mode, wait, transaction level); pg_advisory_unlock* by itself.
_ADVISORY_LOCKS = {
    "pg_advisory_lock": (advisory_locks.EXCLUSIVE, True, False),
    "pg_advisory_lock_shared": (advisory_locks.SHARED, True, False),
    "pg_advisory_xact_lock": (advisory_locks.EXCLUSIVE, True, True),
    "pg_advisory_xact_lock_shared": (advisory_locks.SHARED, True, True),
    "pg_try_advisory_lock": (advisory_locks.EXCLUSIVE, False, False),
    "pg_try_advisory_lock_shared": (advisory_locks.SHARED, False, False),
    "pg_try_advisory_xact_lock": (advisory_locks.EXCLUSIVE, False, True),
    "pg_try_advisory_xact_lock_shared": (advisory_locks.SHARED, False, True),
}
_ADVISORY_UNLOCKS = {
    "pg_advisory_unlock": advisory_locks.EXCLUSIVE,
    "pg_advisory_unlock_shared": advisory_locks.SHARED,
}
_ADVISORY_FUNCTIONS = frozenset({*_ADVISORY_LOCKS, *_ADVISORY_UNLOCKS, "pg_advisory_unlock_all"})
_ADVISORY_NAME = re.compile(r"\bpg_(?:try_)?advisory_", re.IGNORECASE)


@dataclass(frozen=True)
class _AdvisoryCall:
    """A statement that is one advisory lock function's call, and nothing else."""

    name: str
    args: tuple[Any, ...]  # its key arguments, as nodes
    column: str


@dataclass(frozen=True)
class _PostgresWarning:
    """A WARNING PostgreSQL sends ahead of a result."""

    message: str


def _advisory_function(call: Any) -> Any:
    """The call of an advisory lock function ``call`` is, under a pg_catalog qualifier; or None."""
    import sqlglot.expressions as exp

    if isinstance(call, exp.Dot):
        call = call.expression
    is_one = isinstance(call, exp.Anonymous) and call.name.lower() in _ADVISORY_FUNCTIONS
    return call if is_one else None


def _advisory_tree(statement: ClientStatement) -> Any:
    """``statement``'s tree if it names an advisory lock function; None if it names none, or
    cannot be read (the statement's own path reports what it cannot read)."""
    sql = statement.text
    if _ADVISORY_NAME.search(sql) is None:  # REQ-913: walk-test, decides only whether to walk
        return None
    return statement.tree()


def _advisory_call(statement: ClientStatement) -> _AdvisoryCall | None:  # REQ-2167
    """The advisory lock function ``statement`` only calls, with constant keys; None for any other
    statement. Its keys are evaluated outside governance, so anything else is not one."""
    import sqlglot.expressions as exp

    tree = _advisory_tree(statement)
    if not isinstance(tree, exp.Select) or tree.find(exp.From) is not None:
        return None
    if len(tree.selects) != 1:
        return None
    select = tree.selects[0]
    call = _advisory_function(select.unalias())
    if call is None or not all(_is_key(a) for a in call.expressions):
        return None
    name = call.name.lower()
    return _AdvisoryCall(name, tuple(call.expressions), select.alias or name)


def _is_key(arg: Any) -> bool:
    import sqlglot.expressions as exp

    bound = isinstance(arg, (exp.Parameter, exp.Placeholder))
    return bound or is_constant(arg)


def _advisory_functions(tree: Any) -> list[Any]:
    """Each advisory lock function call ``tree`` holds, in the order it is walked."""
    import sqlglot.expressions as exp

    return [fn for fn in tree.find_all(exp.Anonymous) if fn.name.lower() in _ADVISORY_FUNCTIONS]


def _embedded_advisory_calls(  # REQ-2167
    statement: ClientStatement,
) -> tuple[Any, list[Any]] | None:
    """``statement``'s tree and the advisory lock functions it calls among other things, each
    with constant keys; None where it calls none so, or is only such a call (``_advisory_call``)."""
    tree = _advisory_tree(statement)
    if tree is None or _advisory_call(statement) is not None:
        return None
    calls = _advisory_functions(tree)
    if not calls or not all(_is_key(a) for fn in calls for a in fn.expressions):
        return None
    return tree, calls


_NOTIFICATION_STATEMENT = re.compile(r"^\s*(LISTEN|UNLISTEN|NOTIFY)\b", re.IGNORECASE)


def refuse_notifications(sql: str) -> None:  # REQ-2167
    """Refuse LISTEN, UNLISTEN and NOTIFY by name (REQ-2167, amended 2026-11-03, Privileges,
    visibility and notifications): Provisa's pgwire has no notification channel. pg_notify is
    refused by name on every engine (pg_forms_enum.NOT_SUPPORTED)."""
    # REQ-913: client-utility -- LISTEN, UNLISTEN and NOTIFY, refused by name as commands
    said = _NOTIFICATION_STATEMENT.match(sql)
    if said is not None:
        from provisa.compiler.definitions import NotAvailableHere

        raise NotAvailableHere(
            f"{said[1].upper()} is refused by name: Provisa's pgwire has no notification channel"
        )


def refuse_server_function(statement: ClientStatement) -> None:  # REQ-2167
    """Refuse a statement that takes an advisory lock while it does anything else, or with a key
    that is not a constant, naming the function: a lock is taken by a statement that only calls
    it, and its key is evaluated outside governance."""
    import sqlglot.expressions as exp

    from provisa.compiler.definitions import NotAvailableHere

    tree = _advisory_tree(statement)
    if tree is None or _advisory_call(statement) is not None:
        return
    for fn in tree.find_all(exp.Anonymous):
        name = fn.name.lower()
        if name in _ADVISORY_FUNCTIONS:
            raise NotAvailableHere(
                f"{name} is not available through Provisa in a statement that does more than "
                "call it with constant keys"
            )


def _evaluated_pid(call: Any) -> int | None:
    """The pid a server function's call (its node) names: its first argument, a literal or a
    constant expression, evaluated; None when it is NULL."""
    import sqlglot.expressions as exp

    from provisa.core import engine_memory

    sql = exp.Select(expressions=[_as_bigint(call.expressions[0].copy())]).sql(dialect="duckdb")
    con = engine_memory.connect()
    try:
        ((pid,),) = con.execute(sql).fetchall()
    finally:
        con.close()
    return pid


def _as_bigint(value: Any) -> Any:
    import sqlglot.expressions as exp

    return exp.cast(exp.Paren(this=value), exp.DataType.build("BIGINT"))


def _evaluated_keys(args: tuple[Any, ...]) -> tuple[int | None, ...]:
    """A lock key's arguments (nodes), evaluated as constant expressions."""
    import sqlglot.expressions as exp

    from provisa.core import engine_memory

    selected = [_as_bigint(evaluable_node(a)) for a in args]
    sql = exp.Select(expressions=selected).sql(dialect="duckdb")
    con = engine_memory.connect()
    try:
        return tuple(con.execute(sql).fetchall()[0])
    finally:
        con.close()


def _undescribed_read_shape(plan: Any, shape: Any) -> list[tuple[str, str]] | None:  # REQ-2171
    """The read shape an undescribed statement's subtyped columns keep their PostgreSQL type by,
    and its sized numeric and character columns their typmod (REQ-1961): a row-returning read's. None for a described statement (sent by its description), for a
    statement on a session's temporary table, which answers its command, not the rows of the
    SELECT it is planned as, and for a write (a RETURNING write's rows keep the engine's typing)."""
    if shape is not None or plan is None or plan.result_shape is None:
        return None
    if plan.temp is not None or plan.writes_tables:
        return None
    return plan.result_shape.wire_typed()


def same_wire_form(declared: str, served: str) -> bool:  # REQ-2167
    """Whether a value served as type ``served`` is sent correctly as type ``declared``: the
    same wire type, or integers (or floats, integer lists, text, text lists) of another width or
    kind."""
    a, b = _sql_type_to_bvtype(declared), _sql_type_to_bvtype(served)
    return a == b or any(a in family and b in family for family in _WIRE_FAMILIES)


def _type_oid(type_str: str | None) -> int | None:  # REQ-2167
    """The OID of a PostgreSQL type sent in its base type's wire form (name as text, an
    information_schema domain as its base); None for a type described by its own BVType."""
    from provisa.pgwire.catalog_types import CATALOG_TYPE_OIDS

    return CATALOG_TYPE_OIDS.get(type_str.lower()) if type_str else None


def _type_typmod(type_str: str | None) -> int:  # REQ-2204
    """The typmod a column of a catalog type is described with: an information_schema domain's own
    (yes_or_no a 7, time_stamp a 2), as PostgreSQL's RowDescription sends it. A type not listed
    has no typmod of its own, which PostgreSQL sends as -1; a cast's typmod is set later
    (_describe_casts)."""
    from provisa.pgwire.catalog_types import CATALOG_TYPE_TYPMODS

    if not type_str:
        return -1
    return CATALOG_TYPE_TYPMODS.get(type_str.lower(), -1)


def _described_oid(type_str: str) -> int:
    oid = _type_oid(type_str)
    return BVTYPE_TO_OID[_sql_type_to_bvtype(type_str)] if oid is None else oid


def _infer_bvtype(batch: Any, col_idx: int) -> BVType:
    """The wire type of a column the engine gave no type for, from its Arrow type (REQ-2194:
    every result reaches pgwire as Arrow)."""
    import pyarrow as pa

    kind = batch.schema.field(col_idx).type
    if pa.types.is_boolean(kind):
        return BVType.BOOL
    if pa.types.is_integer(kind):
        return BVType.BIGINT
    if pa.types.is_floating(kind):
        return BVType.FLOAT
    if pa.types.is_decimal(kind):
        return BVType.DECIMAL
    if pa.types.is_timestamp(kind):
        return BVType.TIMESTAMP
    if pa.types.is_date(kind):
        return BVType.DATE
    if pa.types.is_time(kind):
        return BVType.TIME
    if pa.types.is_list(kind) or pa.types.is_large_list(kind):
        element = kind.value_type
        if pa.types.is_integer(element):
            return BVType.INTEGERARRAY
        if pa.types.is_string(element) or pa.types.is_large_string(element):
            return BVType.STRINGARRAY
        return BVType.JSON
    if pa.types.is_struct(kind) or pa.types.is_map(kind):
        return BVType.JSON
    return BVType.TEXT


def _inferred_bvtypes(head: Any, count: int, raw: bool, rows: bool = False) -> list[BVType]:
    """Each column's wire type as the first batch shows it; TEXT where there is none to look at."""
    if head is None or raw:
        return [BVType.TEXT] * count
    if rows:
        return [_infer_row_bvtype(head, i) for i in range(count)]
    return [_infer_bvtype(head, i) for i in range(count)]


def _infer_row_bvtype(rows: list[Any], col_idx: int) -> BVType:
    """The wire type of a row result's column the engine gave no type for (REQ-2195), from its
    first non-NULL value."""
    for row in rows:
        v = row[col_idx] if col_idx < len(row) else None
        if v is None:
            continue
        if isinstance(v, bool):
            return BVType.BOOL
        if isinstance(v, int):
            return BVType.BIGINT
        if isinstance(v, float):
            return BVType.FLOAT
        if isinstance(v, decimal.Decimal):
            return BVType.DECIMAL
        if isinstance(v, datetime.datetime):
            return BVType.TIMESTAMP
        if isinstance(v, datetime.date):
            return BVType.DATE
        if isinstance(v, datetime.time):
            return BVType.TIME
        if isinstance(v, CalendarText):  # a date or timestamp past Python's calendar (REQ-2171)
            return _sql_type_to_bvtype(v.ir_type)
        if isinstance(v, list):
            if v and isinstance(v[0], int):
                return BVType.INTEGERARRAY
            if v and isinstance(v[0], str):
                return BVType.STRINGARRAY
            return BVType.JSON
        if isinstance(v, dict):
            return BVType.JSON
        return BVType.TEXT
    return BVType.TEXT


def _valueless_columns(head: Any, count: int, rows: bool) -> list[bool]:  # REQ-2167
    """Which columns of a row result's first batch hold NULL alone: their inferred type is no
    type at all, so the statement's declared type describes them."""
    if not rows:
        return [False] * count
    batch = head or ()
    return [all(i >= len(row) or row[i] is None for row in batch) for i in range(count)]


def _batch_rows(batch: Any) -> int:
    return batch.num_rows


def _to_decimal(v: Any) -> decimal.Decimal:
    return v if isinstance(v, decimal.Decimal) else decimal.Decimal(str(v))


#: PostgreSQL's text of an array with its own lower bounds ("[0:2]={1,2,3}"), which no list holds.
_BOUNDED_ARRAY_TEXT = re.compile(r"(\[-?\d+:-?\d+\])+=\{")


def _to_list(v: Any) -> Any:
    """A JSON array's text read as its list; PostgreSQL's text of a bounded array is sent as it is
    (REQ-2167)."""
    if not isinstance(v, str) or _BOUNDED_ARRAY_TEXT.match(v):
        return v
    return json.loads(v)


def _to_date(v: Any) -> Any:
    return v.date() if isinstance(v, datetime.datetime) else v


def _to_timestamp(v: Any) -> Any:
    if isinstance(v, datetime.date) and not isinstance(v, datetime.datetime):
        return datetime.datetime(v.year, v.month, v.day)
    return v


# REQ-589: a prepared statement's rows are encoded as the types its Describe told the client. A
# source or engine may compute an expression in a wider or narrower type than the one described
# (Postgres averages an integer to numeric, DuckDB sums one to HUGEINT); these bring the value to
# the described type before its encoder runs. A type absent here encodes the value as it is.
_SHAPE_COERCERS: dict[BVType, Callable[[Any], Any]] = {
    BVType.INTEGER: int,
    BVType.BIGINT: int,
    BVType.SMALLINT: int,
    BVType.FLOAT: float,
    BVType.REAL: float,
    BVType.DECIMAL: _to_decimal,
    BVType.DATE: _to_date,
    BVType.TIMESTAMP: _to_timestamp,
    BVType.TIMESTAMPTZ: _to_timestamp,
    # A registered JSON column described as its array (REQ-1965) may arrive as its JSON text.
    **{array: _to_list for array in _ARRAY_OF.values()},
    BVType.XML: xml_out,  # REQ-2171: held as its text, sent as xml_out writes it
}


_CURRENT_QUERY = re.compile(r'"?\bcurrent_query"?\s*\(\s*\)', re.IGNORECASE)


def _current_query_said(statement: ClientStatement, client_sql: str) -> ClientStatement:  # REQ-2171
    """``statement`` with each current_query() the statement the client wrote: what an engine's own
    would answer is the statement as Provisa wrote it for that engine. Read on the tree (REQ-2167)."""
    sql = statement.text
    if _CURRENT_QUERY.search(sql) is None:  # REQ-913: walk-test, decides only whether to walk
        return statement
    import sqlglot.expressions as exp

    def called(node: exp.Expr) -> bool:
        return (
            isinstance(node, exp.Anonymous)
            and node.name.lower() == "current_query"
            and not node.expressions
        )

    def said(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Dot) and node.this.name.lower() == "pg_catalog":
            node = node.expression if called(node.expression) else node
        if called(node):
            return exp.cast(exp.Literal.string(client_sql), exp.DataType.Type.TEXT)
        return node

    return statement.written(statement.required().transform(said))


def _null_alone(value: Any) -> Any:  # REQ-2171
    """A column of no engine type holds NULL alone, which a coercer is not called with."""
    # REQ-2087: named by its type, never the value, as the encoder's own coercer says it
    raise TypeError(f"a value of no type the statement says: a {type(value).__name__}")


#: What an engine calls a column of a bare NULL, which has no type of its own to compare: Trino's
#: ``unknown``, which an Arrow null is named too (a ClickHouse Nothing from 26.11), and the binary
#: an older ClickHouse writes a Nothing to Arrow as.
_UNTYPED_RESULTS = frozenset({"UNKNOWN", "BLOB"})


def _describe_casts(
    statement: ClientStatement,
    types: list[BVType],
    oids: list[int | None],
    typmods: list[int],
    coerce: list[Tuple[int, Callable[[Any], Any]]],
    served: Sequence[str | None] = (),
    valueless: Sequence[bool] = (),
) -> None:  # REQ-2167
    """A result column that is a cast to a PostgreSQL type is described with the cast's OID and
    typmod where its value has that type's wire form (cast_types), its value brought to it. A
    column the engine could not type (``served``, its own type names) has none to differ. A
    column of a row result the engine gave no type and whose first rows hold NULL alone
    (``valueless``) was typed by no value: it is described as declared, and a later value is the
    engine's own. Read on the statement's one tree, kept per text (REQ-913)."""
    from provisa.pgwire.cast_types import declared_casts, statement_casts

    sql = statement.text
    if not sql:
        return
    casts = statement_casts(statement)
    if casts is None or len(casts) != len(types):
        return
    declared = declared_casts(statement) if any(valueless) else casts
    for i, cast_type in enumerate(casts):
        if i < len(valueless) and valueless[i]:
            described = declared[i] if declared is not None else None
            if described is None:
                continue
            types[i], oids[i], typmods[i] = described.bvtype, described.oid, described.typmod
            if described.coerce is not None:
                coerce.append((i, described.coerce))
            continue
        if cast_type is None:
            continue
        untyped = i < len(served) and str(served[i]).upper() in _UNTYPED_RESULTS
        if types[i] not in cast_type.served_as:
            if not untyped:
                continue
            coerce.append((i, _null_alone))
        if types[i] is BVType.TEXT and cast_type.of_text is not None:
            coerce.append((i, cast_type.of_text))
        types[i], oids[i], typmods[i] = cast_type.bvtype, cast_type.oid, cast_type.typmod
        if cast_type.coerce is not None:
            coerce.append((i, cast_type.coerce))


def _describe_registered(
    shape: list[Tuple[str, str]],
    types: list[BVType],
    oids: list[int | None],
    typmods: list[int],
    coerce: list[Tuple[int, Callable[[Any], Any]]],
) -> None:  # REQ-1961
    """A result column that is a registered column is described as the model registers it
    (PGWIRE SENDS NUMERIC(P,S); VARCHAR AND CHAR KEEP THEIR TYPE): a numeric(p,s) with its typmod,
    a text column whose native type is a character type as that type with its length typmod,
    where its value has that type's wire form (cast_types)."""
    from provisa.compiler.result_shape import RegisteredType
    from provisa.pgwire.cast_types import described_type, registered_spelling

    for i, (_name, declared) in enumerate(shape):
        if not isinstance(declared, RegisteredType):
            continue  # a computed column: the engine's type, or its cast's, describes it
        wire = described_type(registered_spelling(declared, declared.native))
        if wire is None or types[i] not in wire.served_as:
            continue
        types[i], oids[i], typmods[i] = wire.bvtype, wire.oid, wire.typmod
        if wire.coerce is not None:
            coerce.append((i, wire.coerce))


def _describe_typed_array(
    i: int,
    declared: str,
    types: list[BVType],
    oids: list[int | None],
    coerce: list[Tuple[int, Callable[[Any], Any]]],
) -> None:  # REQ-1965
    """A result column that is a registered typed array the wire sends as an array
    (``ir_arrays.sent_as_array``) is described as that PostgreSQL array type (TYPED ARRAYS ARE AN
    IR TYPE). An engine that holds it natively returned the array; one that holds it as JSON
    returned its JSON form, which is read as the array's values."""
    from provisa.compiler.result_shape import RegisteredType
    from provisa.core.ir_arrays import array_of, sent_as_array

    typed = array_of(declared) if isinstance(declared, RegisteredType) else None
    if typed is None or not sent_as_array(typed):
        return
    described = _sql_type_to_bvtype(declared)
    if types[i] != described:
        coerce.append((i, _to_list))
    types[i], oids[i] = described, None


def _registered_json(declared: str) -> bool:  # REQ-1965
    """Whether a result column is a registered column the wire describes as json: a JSON column
    that does not record the subtype jsonb (REQ-2171)."""
    from provisa.compiler.result_shape import RegisteredType

    return isinstance(declared, RegisteredType) and _sql_type_to_bvtype(declared) is BVType.JSON


def _describe_json(
    i: int, declared: str, types: list[BVType], oids: list[int | None]
) -> None:  # REQ-1965
    """A result column that is a registered JSON column is described as JSON, as Describe says it,
    whatever reads it: DuckDB returns a PostgreSQL source's jsonb as varchar, the source itself as
    jsonb, and a copy that holds it as JSON as that."""
    if types[i] in (BVType.TEXT, BVType.JSONB) and _registered_json(declared):
        types[i], oids[i] = BVType.JSON, None


def _json_sent_in_binary(formats: Sequence[int], read_shape: list[tuple[str, str]] | None) -> bool:
    """Whether a registered JSON column of an undescribed read is asked for in binary (REQ-1965).
    It is told to the client as json, and a source's jsonb has another binary form (a version byte
    first), so the source's own bytes are not forwarded."""
    if read_shape is None or not any(formats):
        return False
    each = formats if len(formats) > 1 else [formats[0]] * len(read_shape)
    return any(f and _registered_json(declared) for f, (_name, declared) in zip(each, read_shape))


def _duckdb_inet(value: Any) -> Any:  # REQ-2167
    """DuckDB's INET value (its ip_type, address and mask) as the address it is; an IPv6 address
    is held with its top bit flipped, so it orders as a signed integer."""
    import ipaddress

    if not isinstance(value, dict):
        return value
    if value["ip_type"] == 1:
        return ipaddress.IPv4Interface((value["address"], value["mask"]))
    return ipaddress.IPv6Interface((value["address"] + (1 << 127), value["mask"]))


#: An engine type whose Python value is not the one its encoder takes, by the engine's type name.
_ENGINE_VALUES: dict[str, Callable[[Any], Any]] = {"INET": _duckdb_inet}


def _coercer_names_by_function() -> dict[Any, str]:
    from provisa.core.pg_enum import array_text as enum_array_text
    from provisa.pgwire import cast_types
    from provisa.transpiler.pg_forms_json import jsonb_out

    return {
        int: "int",
        float: "float",
        _to_decimal: "decimal",
        _to_date: "date",
        _to_timestamp: "timestamp",
        _to_list: "list",
        _null_alone: "null_alone",
        _duckdb_inet: "duckdb_inet",
        xml_out: "xml_out",
        jsonb_out: "jsonb_out",
        cast_types._to_int: "int",
        cast_types._to_float: "float",
        cast_types._to_decimal: "decimal",
        cast_types._to_bool: "bool",
        cast_types.record_text: "record",
        cast_types._clock_of: "clock",
        cast_types._of_no_zone: "no_zone",
        cast_types.interval_of_text: "interval_text",
        cast_types.bytes_of_text: "text_bytes",
        cast_types.clock_of_text: "clock_text",
        enum_array_text: "enum_array",
    }


def _coercer_name(coercer: Any, names: dict[Any, str]) -> str:
    name = names.get(coercer)
    if name is not None:
        return name
    if getattr(coercer, "__qualname__", "") == "_padded.<locals>.pad":
        (length,) = (c.cell_contents for c in coercer.__closure__)
        return f"pad:{length}"
    raise ValueError(f"no encoder coercer for {coercer!r}")


def coercer_names(
    coerce: list[Tuple[int, Callable[[Any], Any]]], count: int
) -> list[list[str]]:  # REQ-2194
    """Each column's coercers, in the order they apply, by the name the Rust encoder knows each
    by: the encoder brings each value to the described type as it writes it."""
    names = _coercer_names_by_function()
    out: list[list[str]] = [[] for _ in range(count)]
    for i, coercer in coerce:
        out[i].append(_coercer_name(coercer, names))
    return out


class _StatementDescription(BVQueryResult):  # REQ-589
    """A Describe(Statement)'s answer: the statement's result columns, derived from registered
    metadata, with no rows — nothing ran. ``statement_shape`` is what every Execute of the statement
    is encoded to; ``prepared`` is the governed statement the next Execute continues from."""

    def __init__(
        self,
        shape: list[Tuple[str, str]],
        prepared: Any,
        statement: ClientStatement,
        parameters: dict[int, str] | None = None,
    ) -> None:
        super().__init__()
        self.statement_shape = shape
        self.prepared = prepared
        self.parameter_types = parameters or {}
        self._types = [_sql_type_to_bvtype(t) for _, t in shape]
        self._type_oids = [_type_oid(t) for _, t in shape]
        self._typmods = [_type_typmod(t) for _, t in shape]
        # REQ-1961: a registered column is described as its Execute sends it.
        _describe_registered(shape, self._types, self._type_oids, self._typmods, [])
        _describe_casts(statement, self._types, self._type_oids, self._typmods, [])
        self._status = _tag_from_sql(statement.text)

    def has_results(self) -> bool:
        return len(self.statement_shape) > 0

    def column_count(self) -> int:
        return len(self.statement_shape)

    def column(self, index: int) -> Tuple[str, BVType]:
        return (self.statement_shape[index][0], self._types[index])

    def column_type_oid(self, index: int) -> int | None:
        return self._type_oids[index]

    def column_typmod(self, index: int) -> int:
        return self._typmods[index]

    def data(self) -> ResultData:
        return ResultData(iter(()))

    def status(self) -> str:
        return self._status or "OK"


#: A result no statement of the client's answers (a catalog answer built in-process).
_NO_STATEMENT = ClientStatement("")


class ProvisaQueryResult(BVQueryResult):  # REQ-529, REQ-028
    """Adapts a :class:`ResultStream` (streaming ENGINE terminal, materialized DIRECT/admin
    result, or DuckDB catalog result) to the buenavista QueryResult ABC.

    The result reaches the encoder in the form it has (REQ-2194, REQ-2195): the engine's Arrow
    record batches (``ResultStream.arrow_batches``), a row result's batches of rows, never built
    into Arrow, or a PostgreSQL source's own DataRow messages (``datarow_batches``, the
    passthrough). Batches are pulled
    lazily: a streaming result is drained only as buenavista emits DataRow messages, so a large
    user result set never fully materializes. The wire protocol needs column types up front
    (RowDescription precedes DataRow); when the engine supplies no per-column types, exactly ONE
    batch is buffered to infer them -- a bounded peek, not the whole result."""

    #: REQ-1174: what the client is sent of it, which its statement's record is held for.
    answer: Answer | None = None

    def late_warnings(self) -> list[Any]:
        """The warnings the plan gained since the last were said (REQ-1949), each given once."""
        if self._plan_warnings is None:
            return []
        late = [w for w in self._plan_warnings if w not in self._said]
        self._said.extend(late)
        return late

    def __init__(
        self,
        engine_result: ResultStream,
        statement: ClientStatement = _NO_STATEMENT,
        shape: list[Tuple[str, str]] | None = None,
        plan: Any = None,
        read_shape: list[Tuple[str, str]] | None = None,
    ):
        super().__init__()
        # Held so close() can release it (server-side cursor / pooled source connection): when a
        # portal is dropped without ever being executed (Describe with no Execute), or when a
        # DECLARE CURSOR built on this result is closed, without draining the remaining rows.
        self._engine_result = engine_result
        # REQ-1350: what the statement's answer must say about itself (sent as notices).
        # A registered-function call has no plan, and nothing to say.
        self.warnings: tuple[Any, ...] = tuple(plan.warnings) if plan is not None else ()
        # REQ-1949: what is known only once the rows are read is added to the plan's own list
        # when the drain ends; what was said ahead of the rows is not said again.
        self._plan_warnings: list[Any] | None = plan.warnings if plan is not None else None
        self._said: list[Any] = list(self.warnings)
        self._cols = engine_result.column_names
        self._status = _status_of(statement, engine_result, plan)
        # REQ-2194, REQ-2195: a passthrough's DataRow messages are forwarded as they are, an
        # Arrow result's batches go to the encoder as Arrow, and a row result's rows as rows.
        self._raw = hasattr(engine_result, "datarow_batches")
        self._rows = False
        self._batch_iter: Iterator[Any]
        if self._raw:
            self._batch_iter = engine_result.datarow_batches()  # type: ignore[attr-defined]
        elif is_arrow(engine_result):
            self._batch_iter = engine_result.arrow_batches()
        else:
            self._rows = True
            self._batch_iter = engine_result.batches()
        if plan is not None:
            # REQ-074: the statement's audit row is written when this drain ends (audit_on_drain).
            from provisa.pgwire._pipeline import audit_on_drain

            self._batch_iter = audit_on_drain(
                plan, self._batch_iter, len if self._raw or self._rows else _batch_rows
            )
        # The batch peeked for column types, handed to the encoder first.
        self._head: Any = None
        # REQ-1863: one ResultData for the result's life, so each Execute of a portal read a
        # limit at a time resumes the batch the last one cut, at the row it stopped.
        self._data: ResultData | None = None
        ctypes = engine_result.column_types
        self._type_oids: list[int | None] = (
            [_type_oid(t) for t in ctypes] if ctypes else [None] * len(self._cols)
        )
        # (column index, coercer) for each column whose rows must be brought to the described type.
        self._coerce: list[Tuple[int, Callable[[Any], Any]]] = []
        if shape is not None:
            # REQ-589: this statement was DESCRIBED — the client decodes its rows by that shape, so
            # the names and types are the described ones, never re-derived from the result.
            if len(shape) != len(self._cols):
                closer = getattr(engine_result, "close", None)
                if closer is not None:
                    closer()
                raise RuntimeError(
                    f"the statement was described with {len(shape)} result column(s) "
                    f"{[n for n, _ in shape]} but its execution returned {len(self._cols)} "
                    f"{list(self._cols)}"
                )
            self._cols = [name for name, _ in shape]
            self._types = [_sql_type_to_bvtype(t) for _, t in shape]
            self._type_oids = [_type_oid(t) for _, t in shape]
            for i, described in enumerate(self._types):
                actual = ctypes[i] if ctypes and i < len(ctypes) else None
                if actual is not None and _sql_type_to_bvtype(actual) == described:
                    continue
                coercer = _SHAPE_COERCERS.get(described)
                if coercer is not None:
                    self._coerce.append((i, coercer))
            self._typmods = [_type_typmod(t) for _, t in shape]
            _describe_registered(shape, self._types, self._type_oids, self._typmods, self._coerce)
            _describe_casts(statement, self._types, self._type_oids, self._typmods, self._coerce)
            return
        # A None entry (or absent types) means the type must be inferred from data, which
        # requires the first batch on hand before RowDescription is sent.
        if not ctypes or any(t is None for t in ctypes):
            self._head = next(self._batch_iter, None)
        inferred = _inferred_bvtypes(self._head, len(self._cols), self._raw, self._rows)
        if ctypes:
            self._types = [
                _sql_type_to_bvtype(t) if t else inferred[i] for i, t in enumerate(ctypes)
            ]
        else:
            self._types = inferred
        self._typmods = [_type_typmod(t) for t in ctypes] if ctypes else [-1] * len(self._cols)
        if read_shape is not None:
            # REQ-2171: a column the read's shape types as a subtype is sent as its PostgreSQL type.
            if len(read_shape) != len(self._cols):
                raise RuntimeError(
                    f"the statement's shape has {len(read_shape)} result column(s) "
                    f"{[n for n, _ in read_shape]} but its execution returned {len(self._cols)} "
                    f"{list(self._cols)}"
                )
            for i, (_name, declared) in enumerate(read_shape):
                if declared in SUBTYPES:
                    self._types[i] = _sql_type_to_bvtype(declared)
                _describe_typed_array(i, declared, self._types, self._type_oids, self._coerce)
                if declared == "xml":  # REQ-2171: held as its text, sent as xml_out writes it
                    self._coerce.append((i, xml_out))
            _describe_registered(
                read_shape, self._types, self._type_oids, self._typmods, self._coerce
            )
        for i, served in enumerate(ctypes or ()):
            value_of = _ENGINE_VALUES.get(str(served).upper())
            if value_of is not None:
                self._coerce.append((i, value_of))
        valueless = _valueless_columns(self._head, len(self._cols), self._rows)
        if ctypes:
            valueless = [v and ctypes[i] is None for i, v in enumerate(valueless)]
        _describe_casts(
            statement,
            self._types,
            self._type_oids,
            self._typmods,
            self._coerce,
            ctypes or (),
            valueless,
        )
        # REQ-2190: a type PostgreSQL named that the wire has no form of its own for.
        for i, oid in enumerate(getattr(engine_result, "column_type_oids", None) or ()):
            if oid is not None:
                self._type_oids[i] = oid
        # After the OID the engine names: a PostgreSQL engine names the source's jsonb.
        for i, (_name, declared) in enumerate(read_shape or ()):
            _describe_json(i, declared, self._types, self._type_oids)

    def has_results(self) -> bool:
        return len(self._cols) > 0

    def column_count(self) -> int:
        return len(self._cols)

    def column(self, index: int) -> Tuple[str, BVType]:
        return (self._cols[index], self._types[index])

    def column_type_oid(self, index: int) -> int | None:
        return self._type_oids[index]

    def column_typmod(self, index: int) -> int:
        return self._typmods[index]

    def data(self) -> ResultData:
        if self._data is None:
            head, self._head = self._head, None
            batches = self._batch_iter if head is None else chain((head,), self._batch_iter)
            self._data = ResultData(batches, raw=self._raw, rows=self._rows)
        return self._data

    def coercers(self) -> list[list[str]] | None:
        if self._raw or not self._coerce:
            return None
        return coercer_names(self._coerce, len(self._cols))

    def kinds(self) -> list[str | None] | None:
        ctypes = self._engine_result.column_types
        if not self._rows or not ctypes:
            return None
        return [None if t is None else str(t) for t in ctypes]

    def status(self) -> str:
        return self._status or "OK"

    def close(self) -> None:
        """Release the underlying stream without draining remaining rows: used both for a
        cursor CLOSE and when a portal is dropped without ever being executed (Describe with
        no Execute).
        """
        # Materialized results (executor.result.QueryResult) have nothing to release; streaming
        # results (executor.result.StreamingQueryResult) do — duck-typed the same way
        # StreamingQueryResult.close() itself checks its source, rather than importing both
        # concrete result types here just to isinstance-check them.
        closer = getattr(self._engine_result, "close", None)
        if closer is not None:
            closer()
        # REQ-074: a result released before its drain ended is recorded with what it delivered.
        finish = getattr(self._batch_iter, "finish", None)
        if finish is not None:
            finish()
        if self.answer is not None:
            self.answer.done()


class _CursorRowsResult(BVQueryResult):  # REQ-1862
    """A FETCH's rows, as the batches the cursor's buffer holds them in (REQ-2194: Arrow, or a
    passthrough's DataRow messages), for sending its RowDescription/DataRow pair."""

    def __init__(self, cursor: "_CursorState", fetched: list[Any]):
        super().__init__()
        source = cursor.query_result
        self._columns = [source.column(i) for i in range(source.column_count())]
        self._coercers = source.coercers()
        self._kinds = source.kinds()
        self.answer = source.answer  # REQ-1174: over once its last row was read (_read_out)
        self._data = ResultData(iter(fetched), raw=cursor.buffer.raw, rows=cursor.buffer.row_form)

    def has_results(self) -> bool:
        return True

    def column_count(self) -> int:
        return len(self._columns)

    def column(self, index: int) -> Tuple[str, BVType]:
        return self._columns[index]

    def data(self) -> ResultData:
        return self._data

    def coercers(self) -> list[list[str]] | None:
        return self._coercers

    def kinds(self) -> list[str | None] | None:
        return self._kinds

    def status(self) -> str:
        return "OK"


class _CursorNotScrollableError(Exception):
    """Raised for PRIOR/BACKWARD/ABSOLUTE/LAST/negative-RELATIVE against a cursor that was not
    DECLAREd SCROLL — matches real PostgreSQL, which rejects backward navigation on a NO SCROLL
    cursor rather than silently returning wrong (or no) rows."""


class _RowBuffer:  # REQ-1862, REQ-2194
    """A cursor's rows pulled so far, held in the batches they came in (Arrow record batches, a
    row result's rows, or a passthrough's DataRow messages): rows are addressed by position and
    handed back as slices of those batches, in the form they came in."""

    def __init__(self, raw: bool, rows: bool = False) -> None:
        self.raw = raw
        self.row_form = rows
        self._chunks: list[Any] = []
        self._size = 0

    def __len__(self) -> int:
        return self._size

    def add(self, chunk: Any) -> None:
        size = ResultData._size(chunk)
        if size:
            self._chunks.append(chunk)
            self._size += size

    def rows(self, start: int, stop: int) -> list[Any]:
        """Rows ``start`` to ``stop`` (exclusive), as slices of the batches holding them."""
        out: list[Any] = []
        offset = 0
        for chunk in self._chunks:
            size = ResultData._size(chunk)
            lo, hi = max(start - offset, 0), min(stop - offset, size)
            if lo < hi:
                out.append(chunk if (lo, hi) == (0, size) else ResultData._cut(chunk, lo, hi - lo))
            offset += size
            if offset >= stop:
                break
        return out

    def reversed_rows(self, start: int, stop: int) -> list[Any]:
        """Rows ``stop - 1`` down to ``start``: a BACKWARD fetch's order."""
        import pyarrow as pa

        out = []
        for piece in reversed(self.rows(start, stop)):
            if self.raw or self.row_form:
                out.append(list(reversed(piece)))
            else:
                out.append(piece.take(pa.array(range(piece.num_rows - 1, -1, -1))))
        return out

    def drop(self, count: int) -> None:
        """Forget the first ``count`` rows (a NO SCROLL cursor never reads behind it)."""
        kept = self.rows(count, self._size)
        self._chunks, self._size = kept, self._size - count


def _fetched_rows(fetched: list[Any]) -> int:
    return sum(ResultData._size(chunk) for chunk in fetched)


@dataclass
class _CursorState:  # REQ-1862
    """A named SQL cursor's live state, owned by the pgwire session that DECLAREd it.

    ``source`` is the DECLARE SELECT's batches (``ProvisaQueryResult.data()``), drained
    forward-only and on demand into ``buffer``.

    ``scrollable`` reflects whether the cursor was DECLAREd ``SCROLL`` (PostgreSQL's default is
    ``NO SCROLL`` when neither keyword is given — REQ-1862 amendment). A ``SCROLL`` cursor
    accumulates every row pulled from ``source`` into ``buffer`` forever, so PRIOR/BACKWARD/
    ABSOLUTE/LAST can be served without a rewindable engine cursor; that unbounded memory is the
    accepted, correct cost of an explicitly-scrollable cursor. A ``NO SCROLL`` cursor only ever
    moves forward, so rows behind ``pos`` can never be needed again: ``_cursor_move`` trims them
    out of ``buffer`` as it advances, keeping memory bounded to the current FETCH batch instead of
    the full result (e.g. an 80M-row FETCH FORWARD scan) — see REQ-1862 amendment 2026-09-25.

    ``pos`` is the 0-indexed boundary *within the current buffer*: the last row returned to the
    client is row ``pos - 1`` of ``buffer``. For a NO SCROLL cursor, ``pos`` is reset to 0
    whenever consumed rows are trimmed from the front of ``buffer``, so it never grows with the
    amount already fetched.
    """

    name: str
    query_result: ProvisaQueryResult
    source: Iterator[Any]
    buffer: _RowBuffer
    scrollable: bool = False
    # What pg_cursors lists of it (REQ-2167): the DECLARE as written, WITH HOLD, BINARY, and when.
    statement: str = ""
    holdable: bool = False
    binary: bool = False
    created: datetime.datetime | None = None
    pos: int = 0
    source_exhausted: bool = False


def _cursor_fill(cs: _CursorState, upto) -> None:
    """Pull from ``cs.source`` until ``cs.buffer`` has ``upto`` rows or the source is exhausted.

    ``upto`` may be ``float("inf")`` to fully drain the cursor (FETCH/MOVE ALL, or an ABSOLUTE/
    LAST position counted from the end)."""
    while not cs.source_exhausted and len(cs.buffer) < upto:
        chunk = next(cs.source, None)
        if chunk is None:
            cs.source_exhausted = True
            break
        cs.buffer.add(chunk)


def _read_out(cs: _CursorState) -> None:
    """REQ-1174: a cursor whose every row was read has its statement answered, closed or not. What a
    SCROLL cursor sends again after that is not counted."""
    answer = cs.query_result.answer
    if cs.source_exhausted and answer is not None:
        answer.done()


def _cursor_move(cs: _CursorState, direction: str, count: int | None) -> list[Any]:
    """Advance ``cs`` per FETCH/MOVE semantics and return the rows the client should see, as
    batches (already in client-visible order — BACKWARD returns most-recent-first, like real PG).

    A NO SCROLL cursor (``cs.scrollable`` False) only permits forward movement — PRIOR, BACKWARD,
    ABSOLUTE, LAST, and RELATIVE with a negative count raise ``_CursorNotScrollableError``, same as
    real PostgreSQL rejecting those against a NO SCROLL cursor."""
    if not cs.scrollable and not (
        direction == "forward" or (direction == "relative" and (count or 0) >= 0)
    ):
        raise _CursorNotScrollableError(
            f'cursor "{cs.name}" can only scan forward — DECLARE it with SCROLL to fetch '
            f"{direction.upper()}"
        )
    if direction == "forward":
        if count is None:
            _cursor_fill(cs, float("inf"))
            end = len(cs.buffer)
        else:
            _cursor_fill(cs, cs.pos + count)
            end = min(cs.pos + count, len(cs.buffer))
        out = cs.buffer.rows(cs.pos, end)
        cs.pos = end
        if not cs.scrollable:
            # Forward-only cursor: rows behind pos can never be needed again (BACKWARD/ABSOLUTE
            # are rejected above), so drop them instead of retaining the entire result in memory.
            cs.buffer.drop(cs.pos)
            cs.pos = 0
        return out
    if direction == "backward":
        start = 0 if count is None else max(0, cs.pos - count)
        out = cs.buffer.reversed_rows(start, cs.pos)
        cs.pos = start
        return out
    if direction == "absolute":
        k = count or 0
        if k >= 1:
            _cursor_fill(cs, k)
            if k > len(cs.buffer):
                cs.pos = len(cs.buffer)
                return []
            cs.pos = k
            return cs.buffer.rows(k - 1, k)
        if k == 0:
            cs.pos = 0
            return []
        _cursor_fill(cs, float("inf"))  # negative k counts from the end — needs the full extent
        idx = len(cs.buffer) + k
        if idx < 0 or idx >= len(cs.buffer):
            cs.pos = 0 if idx < 0 else len(cs.buffer)
            return []
        cs.pos = idx + 1
        return cs.buffer.rows(idx, idx + 1)
    if direction == "relative":
        n = count or 0
        return _cursor_move(cs, "forward", n) if n >= 0 else _cursor_move(cs, "backward", -n)
    if direction == "first":
        return _cursor_move(cs, "absolute", 1)
    if direction == "last":
        return _cursor_move(cs, "absolute", -1)
    raise ValueError(f"unknown cursor direction: {direction!r}")


_CURSOR_FROM_IN_RE = re.compile(
    r"(?:\bFROM\b|\bIN\b)\s+(?P<name>\"[^\"]+\"|[A-Za-z_][\w$]*)\s*;?\s*$", re.IGNORECASE
)


def _parse_cursor_nav(stmt: str, keyword: str) -> tuple[str, str, int | None]:
    """Parse a FETCH/MOVE statement into (direction, raw cursor name, count).

    ``direction`` is one of forward/backward/absolute/relative/first/last. ``count`` is None for
    an unbounded ALL fetch, else the already sign-normalized row count.
    """
    # REQ-913: client-utility -- a cursor command (DECLARE, FETCH, MOVE, CLOSE) read once as text
    body = re.sub(rf"^\s*{keyword}\b", "", stmt, flags=re.IGNORECASE).strip()
    if body.endswith(";"):
        body = body[:-1].strip()
    # REQ-913: client-utility -- a cursor command (DECLARE, FETCH, MOVE, CLOSE) read once as text
    m = _CURSOR_FROM_IN_RE.search(body)
    if m:
        name = m.group("name")
        spec = body[: m.start()].strip()
    else:
        parts = body.rsplit(None, 1)
        if len(parts) == 2:
            spec, name = parts
        elif len(parts) == 1:
            spec, name = "", parts[0]
        else:
            raise ValueError(f"missing cursor name in {keyword}")
    su = spec.upper()
    if su in ("", "NEXT"):
        return "forward", name, 1
    if su == "PRIOR":
        return "backward", name, 1
    if su == "FIRST":
        return "first", name, None
    if su == "LAST":
        return "last", name, None
    if su in ("ALL", "FORWARD ALL"):
        return "forward", name, None
    if su == "BACKWARD ALL":
        return "backward", name, None
    # REQ-913: client-utility -- a cursor command (DECLARE, FETCH, MOVE, CLOSE) read once as text
    m2 = re.match(r"^(FORWARD|BACKWARD)\s+(\d+)$", su)
    if m2:
        direction = "forward" if m2.group(1) == "FORWARD" else "backward"
        return direction, name, int(m2.group(2))
    # REQ-913: client-utility -- a cursor command (DECLARE, FETCH, MOVE, CLOSE) read once as text
    m3 = re.match(r"^(ABSOLUTE|RELATIVE)\s+([-+]?\d+)$", su)
    if m3:
        return m3.group(1).lower(), name, int(m3.group(2))
    # REQ-913: client-utility -- a cursor command (DECLARE, FETCH, MOVE, CLOSE) read once as text
    m4 = re.match(r"^([-+]?\d+)$", su)
    if m4:
        n = int(m4.group(1))
        return ("backward", name, -n) if n < 0 else ("forward", name, n)
    raise ValueError(f"unsupported {keyword} specification: {spec!r}")


def _normalize_cursor_name(raw: str) -> str:
    """Fold an unquoted cursor identifier like PostgreSQL does; keep a quoted one verbatim."""
    raw = raw.strip()
    if len(raw) >= 2 and raw.startswith('"') and raw.endswith('"'):
        return raw[1:-1]
    return raw.lower()


def _columns_of(result: Any) -> list[xml_mapping.Column]:
    """A described or executed result's columns: their names, type OIDs and text writers."""
    columns = []
    kinds = result.kinds() or [None] * result.column_count()
    for index in range(result.column_count()):
        name, bvtype = result.column(index)
        oid = result.column_type_oid(index) or BVTYPE_TO_OID.get(bvtype, PG_UNKNOWN_OID)
        element = _text_writer(BVType.MONEY) if bvtype == BVType.MONEYARRAY else None
        columns.append(xml_mapping.Column(name, oid, _text_writer(bvtype, kinds[index]), element))
    return columns


def _text_writer(bvtype: Any, kind: str | None = None) -> Callable[[Any], str]:  # REQ-2194
    """A value's PostgreSQL text form as the wire's encoder writes it (REQ-2195: from the value
    as it is; ``kind`` the engine's type name of a row result's column, as the wire passes it)."""
    from provisa._encoders import pgwire as encoder

    types = [wire_type_name(bvtype)]
    kinds = [kind]

    def text(value: Any) -> str:
        message = encoder.encode_rows([(value,)], types, [0], None, kinds)
        (cell,) = _data_row_cells(message)
        if cell is None:
            raise ValueError(f"no text form of {value!r}")
        return cell.decode("utf-8")

    return text


def _data_row_cells(message: bytes) -> list[bytes | None]:
    """The cells of one DataRow message."""
    (count,) = struct.unpack_from("!h", message, 5)
    cells: list[bytes | None] = []
    at = 7
    for _ in range(count):
        (size,) = struct.unpack_from("!i", message, at)
        at += 4
        if size < 0:
            cells.append(None)
            continue
        cells.append(message[at : at + size])
        at += size
    return cells


def _python_rows(result: Any, chunks: Iterator[Any], raw: bool, row_form: bool) -> list[tuple]:
    """A result's batches as Python rows, each value brought to its described type: what
    query_to_xml and its kin write an XML document from (they are not the wire's DataRow path).
    ``raw`` and ``row_form`` say the form the batches have (``ResultData.raw``/``.rows``): a
    passthrough's DataRow messages, or a row result's rows (REQ-2195), else Arrow."""
    from provisa.core.ir_arrow import column_values

    if raw:
        raise ValueError("a passthrough's DataRow messages have no values to map to XML")
    rows: list[tuple] = []
    coerce = getattr(result, "_coerce", ())
    for chunk in chunks:
        if row_form:
            columns = [list(column) for column in zip(*chunk, strict=True)]
        else:
            columns = [column_values(column) for column in chunk.columns]
        for i, coercer in coerce:
            columns[i] = [None if v is None else coercer(v) for v in columns[i]]
        rows.extend(zip(*columns, strict=True))
    return rows


class _SessionReads:  # REQ-2167
    """What query_to_xml and its kin read, as the session reads it: a statement of the session
    through its governed path, and the catalog of its role."""

    def __init__(self, session: "ProvisaSession") -> None:
        self._session = session
        self.warnings: list[Any] = []

    @property
    def database(self) -> str:
        from provisa.api.app import state
        from provisa.pgwire.catalog_populate import served_database_name

        return served_database_name(state)

    def rows(self, sql: str) -> tuple[list[xml_mapping.Column], list[Any]]:
        # A statement the call makes arrives here, and is read here (REQ-913).
        result = self._session._execute_sql_bound(ClientStatement(sql.strip()), None, None)
        try:
            data = result.data()
            read = _columns_of(result), _python_rows(result, data.take(), data.raw, data.rows)
            self.warnings.extend((*result.warnings, *result.late_warnings()))
            return read
        finally:
            result.close()

    def shape(self, sql: str) -> list[xml_mapping.Column]:
        return _columns_of(self._session._describe_bound(ClientStatement(sql.strip()), None))

    def _cursor(self, name: str) -> "_CursorState":
        found = self._session.cursors.get(name)
        if found is None:
            raise ValueError(f'{MARK} 34000: cursor "{name}" does not exist{END}')
        return found

    def cursor_rows(self, name: str, count: int) -> tuple[list[xml_mapping.Column], list[Any]]:
        cursor = self._cursor(name)
        fetched = _cursor_move(cursor, "forward", count)
        rows = _python_rows(
            cursor.query_result, iter(fetched), cursor.buffer.raw, cursor.buffer.row_form
        )
        _read_out(cursor)  # its rows are sent in the document of the statement that reads them
        return _columns_of(cursor.query_result), rows

    def cursor_shape(self, name: str) -> list[xml_mapping.Column]:
        return _columns_of(self._cursor(name).query_result)

    def catalog(self, sql: str, parameters: list[Any]) -> list[tuple]:
        from provisa.api.app import state
        from provisa.pgwire.catalog_populate import catalog_db_for

        cursor = catalog_db_for(self._session.role_id or "", state).cursor()
        try:
            return [tuple(row) for row in cursor.execute(sql, parameters).fetchall()]
        finally:
            cursor.close()


class ProvisaSession(Session):  # REQ-001, REQ-002, REQ-266
    def __init__(self, peers: dict | None = None) -> None:
        super().__init__()
        # REQ-2167: the server's connections, by backend process id -- what pg_cancel_backend and
        # pg_terminate_backend name. A session made outside a server has none.
        self.peers: dict = {} if peers is None else peers
        # REQ-2167: what pg_stat_activity lists of this connection.
        self.backend_start = datetime.datetime.now(datetime.timezone.utc)
        self.application_name = ""
        # REQ-2167: what this session's set_config(name, value, false) set, by name, which its
        # current_setting reads back as PostgreSQL's does.
        self.client_settings: dict[str, str] = {}
        # REQ-2167: the protocol portal whose statement is running, which pg_cursors lists
        # beside the DECLAREd cursors: its name, statement, whether binary, and when bound.
        self.open_portal: tuple[str, str, bool, datetime.datetime] | None = None
        self.portal_bound: dict[str, datetime.datetime] = {}
        # REQ-2167: this connection's two ends, (host, port), set when it starts.
        self.client_end: tuple = ()
        # REQ-2167: the statements this connection has run, which pg_stat_database lists as its
        # commits.
        self.queries = 0
        self.server_end: tuple = ()
        self.role_id: str | None = None
        # REQ-1620: the held roles this session acts as when it named several; ``role_id`` is then
        # their meta-role, made again in this session's org before each statement (a model rebuild
        # drops it).
        self.role_set: tuple[str, ...] | None = None
        # REQ-2057: the derived roles the session named; its meta-role is made with them.
        self.role_quals: tuple[str, ...] = ()
        # The validated identity of a secured session (None in trust mode): the principal whose
        # attributes each statement binds as session variables (REQ-1682, REQ-1382).
        self.identity: Any = None
        # REQ-2404: what a secured session signed in under, compared with the control plane's
        # access stamps before each statement (None in trust mode, and for a minted call). The
        # roles its startup named (None: the union of those held), and what they came to.
        self.standing: "Standing | None" = None
        self.named_roles: str | None = None
        self.acting: tuple[str, tuple[str, ...], tuple[str, ...]] | None = None
        # REQ-074/REQ-1386: the authenticated principal this session acts as — the audit log's
        # user_id. Set wherever role_id is set (trust mode: the startup packet's user; secured
        # modes: the validated identity), so an authenticated session always has both.
        self.user_id: str | None = None
        # REQ-2171: what system_user answers, the method and the name the session authenticated
        # by; None in trust mode, as PostgreSQL's is.
        self.system_user: str | None = None
        # REQ-2171: the zone the session is on; startup replaces it with the one it names.
        self.zone = SessionZone()
        # REQ-1266: the org this session is bound to, set when it is admitted. None until then: a
        # session not yet admitted is served no org's runtime.
        self.org_id: str | None = None
        # REQ-1503, REQ-1596: the environment of that org the session is served by, set with it:
        # the credential's own, the membership's pin, else prod -- HTTP's rule for a request that
        # names none (provisa.api.env_routing.serve_session_env).
        self.env: str | None = None
        # REQ-2167: the roles the signed-in principal holds in that org, read at sign-in and again
        # with its standing (provisa.auth.held_assignments.sign_in): what its rights are judged by.
        # Empty for a session with no principal (trust mode, a minted call), which holds no right.
        self.held_roles: tuple[str, ...] = ()
        # REQ-1862: named SQL cursors DECLAREd on this connection, keyed by normalized name.
        self.cursors: dict[str, _CursorState] = {}
        # REQ-2219: the lists and attributes its person acted under at its last admitted message.
        from provisa.auth.standing import ReachInForce

        self.reach = ReachInForce()
        # REQ-2404: the portals bound, described or fetched from in the protocol cycle in flight,
        # whose rows are that one request's; and the portals and cursors whose result ended when
        # the roles or reach acted under changed, until their name is bound, declared or closed again.
        self.cycle_portals: set[str] = set()
        self.ended_portals: set[str] = set()
        self.ended_cursors: set[str] = set()
        # REQ-913: each prepared statement the connection holds, read where its Parse arrived, by
        # its text: its Describe and every Execute are handed that one read (ProvisaHandler.
        # handle_parse keeps it to the statements the connection holds).
        self.parsed: dict[str, ClientStatement] = {}
        # REQ-615: the connection's own temporary tables. One session for the whole connection:
        # bound around each of its statements (_with_org) and ended with it (close_owned).
        from provisa.compiler.temp_tables import TempSession

        self.temp_tables = TempSession()
        # REQ-1882: the connection thread that created this session and runs its loop.
        self._owner_thread: int | None = threading.get_ident()
        self._close_requested = False
        # REQ-2226: the minted call this session was admitted for (None: an ordinary session). Set
        # only by the minted-token listener; every statement then passes it.
        self.call_scope: Any = None
        # Between BEGIN and COMMIT/ROLLBACK: ReadyForQuery reports 'T' (see _transaction_open).
        self.transaction_open = False
        # The deadline of the statement cycle in flight, for a CancelRequest from another
        # connection to expire (ProvisaHandler._cancel); None between cycles.
        self.statement_deadline: request_deadline.Deadline | None = None
        # REQ-1194/REQ-1224 (amended 2026-10-04): the forced redirect this connection asked for
        # (startup parameter, ``options`` or SET); never automatic on this streaming transport.
        self.redirect: bool = False
        self.redirect_format: str | None = None
        # REQ-2110: the session's time travel (SET provisa.as_of / provisa.as_recorded).
        self.as_of_setting: str | None = None
        self.as_recorded_setting: str | None = None
        # REQ-2167: the last identity or serial value an INSERT of this session made its source
        # generate -- what lastval() answers. None until one has (lastval then raises 55000).
        self.last_generated: int | None = None

    def apply_redirect_settings(self, settings: dict[str, bool | str | None]) -> None:
        """Hold the ``provisa.redirect*`` settings read from the startup packet or a SET."""
        for key, value in settings.items():
            if key == "provisa.redirect":
                self.redirect = bool(value)
            else:
                self.redirect_format = value if isinstance(value, str) else None

    def forced_delivery(self):
        """The delivery every read this session runs is landed by, or None (rows are answered)."""
        from provisa.executor.redirect import delivery_from_request

        return delivery_from_request(
            force_redirect=self.redirect,
            redirect_format=self.redirect_format,
            threshold=None,
            role=self.role_id,
        )

    def time_travel(self) -> str | None:
        """The time travel every statement this session runs is governed under (REQ-2110)."""
        from provisa.mv.bitemporal import request_as_of

        return request_as_of(self.as_of_setting, self.as_recorded_setting)

    def _set_time_travel(self, sql: str) -> bool:
        """Apply ``SET provisa.as_of|as_recorded ...`` / ``RESET`` either; False when ``sql`` is
        not one of those (REQ-2110)."""
        # REQ-913: client-utility -- SET and RESET of a provisa setting, read once as a command
        m = _TIME_TRAVEL_SET_RE.match(sql)
        if m is None:
            return False
        key = (m.group("key") or m.group("reset")).lower()
        value = _time_travel_setting(key, m.group("value"))
        if key == "provisa.as_of":
            self.as_of_setting = value
        else:
            self.as_recorded_setting = value
        return True

    def _set_redirect(self, sql: str) -> bool:
        """Apply ``SET provisa.redirect* ...`` / ``RESET provisa.redirect*``; False when ``sql`` is
        not one of those."""
        # REQ-913: client-utility -- SET and RESET of a provisa setting, read once as a command
        m = _REDIRECT_SET_RE.match(sql)
        if m is None:
            return False
        key = (m.group("key") or m.group("reset")).lower()
        self.apply_redirect_settings({key: _redirect_setting(key, m.group("value"))})
        return True

    def cursor(self):
        return None

    def close(self):
        # REQ-1882: a cursor's stream is pumped on its connection's loop, which only the connection
        # thread may run. A CancelRequest arrives on ANOTHER connection and closes the session from
        # there; the owning thread releases the cursors when its handler exits (close_owned).
        owner = self._owner_thread
        if owner is not None and owner != threading.get_ident():
            self._close_requested = True
            return
        self.close_owned()

    def close_owned(self):
        """Release cursors on the owning connection thread (its loop is bound here)."""
        advisory_locks.LOCKS.end_session(self)  # REQ-2167: a session's locks end with it
        # REQ-1862: release every still-open cursor's underlying stream (server-side cursor /
        # pooled connection) — a client that disconnects mid-cursor must not leak it.
        for cs in self.cursors.values():
            try:
                cs.query_result.close()
            except Exception:
                log.debug("[PGWIRE] cursor cleanup failed for %r", cs.name, exc_info=True)
        self.cursors.clear()
        if self.temp_tables.stored:
            # REQ-615: the connection's temporary tables end with it; their schema is dropped
            # from the engine's store on the connection's own loop, in its org.
            from provisa.api.app import state
            from provisa.core.connection_loop import current_connection_loop
            from provisa.pgwire.temp_exec import end

            current_connection_loop().run(
                _run_with_org(self, end(self.temp_tables, state)),
                timeout=request_timeout_for("pgwire"),
            )

    def in_transaction(self) -> bool:
        return self.transaction_open

    def load_df_function(self, table: str):
        del table
        return None

    def execute_sql(
        self, sql: str, params=None, result_fmt=None, *, prepared=None, shape=None
    ) -> ProvisaQueryResult:
        """``prepared`` is the governed statement this statement's Describe produced (the Execute
        continues from it instead of governing again); ``shape`` is the result shape that Describe
        told the client, which the rows are encoded to. Both are None for a statement that was
        never described (the simple protocol, or a Bind with no Describe(Statement))."""
        statement = self._arrived(sql)
        if self.call_scope is not None:  # REQ-2226
            self.call_scope.admit(statement)
        self.queries += 1
        # REQ-2171: what runs the statement runs it in the session's zone. A SET in the statement
        # itself changes nothing an engine answers.
        zone = bind_zone(self.zone.statement_zone())
        try:
            return self._with_org(
                lambda: self._answered(
                    lambda: self._execute_sql_bound(
                        statement, params, result_fmt, prepared=prepared, shape=shape
                    )
                )
            )
        finally:
            reset_zone(zone)

    @staticmethod
    def _answered(execute: Callable[[], ProvisaQueryResult]) -> ProvisaQueryResult:
        """The result of ``execute``, with the answer its statement is recorded with (REQ-1174):
        over as its last row is sent or as it is closed, and at once when it has no rows."""
        from provisa.audit.context import answer_scope

        answer = Answer()
        with answer_scope(answer):
            result = execute()
        if result.has_results():
            result.answer = answer
        else:
            answer.done()
        return result

    def _arrived(self, sql: str) -> ClientStatement:
        """The statement ``sql`` as it arrived (REQ-913), read from this session's held reads."""
        return _arrived_statement(self.parsed, sql)

    def describe_sql(self, sql: str, params=None) -> BVQueryResult:
        """Describe(Statement) (REQ-589, amended 2026-10-01): the statement is governed through
        the one pipeline — so a column the role cannot see is absent here too — and its result
        columns are derived from registered metadata. Nothing is routed, executed, or sent to a
        source or an engine, and no source connection is held for the Bind that follows. The
        Execute continues from the governed statement held here and encodes its rows to this
        shape, so describe and execute agree by construction and the statement is governed once.

        A catalog statement (INTERCEPT) is answered in-process from the catalog emulation, as its
        Execute is."""
        statement = self._arrived(sql)
        if self.call_scope is not None:  # REQ-2226
            self.call_scope.admit(statement)
        return self._with_org(lambda: self._describe_bound(statement, params))

    def _with_source_enums(self, statement: ClientStatement) -> ClientStatement:
        """``statement`` with its enum functions written over what the source declares
        (REQ-2171): the statement itself where it names none."""
        from provisa.transpiler.pg_forms_enum import (
            marked_source_casts,
            names_source_enums,
            with_source_enums,
        )

        from provisa.api.app import state

        enums = state.pg_source_enums
        if not names_source_enums(statement.text, enums):
            return statement
        tree = statement.tree()
        if tree is None:
            return statement  # not PostgreSQL's grammar: nothing here reads it
        named = with_source_enums(statement.text, tree, enums, self._registered_native)
        written = marked_source_casts(named, enums)
        if written is tree:
            return statement
        # What reads the statement next is handed its text, and the tree it was written from.
        return statement.written(written)

    def _registered_native(self, table: Any, name: str) -> str | None:
        """The type the source gives a column of the table a statement names, read as governance
        reads that name: two tables may hold one name, and only its schema tells them apart."""
        from sqlglot.optimizer.normalize_identifiers import normalize_identifiers

        from provisa.api.app import state
        from provisa.compiler.naming import table_id_of
        from provisa.compiler.stage2 import context_table_map

        ctx = state.contexts.get(self.role_id) if self.role_id is not None else None
        if ctx is None:
            return None
        said = normalize_identifiers(table.copy(), dialect="postgres")
        names = context_table_map(ctx)
        if said.db:  # a schema no table of that name is in names none of them
            names = {name: held for name, held in names.items() if "." in name}
        table_id = table_id_of(said, names)
        for column in state.schema_build_cache["column_types"].get(table_id, ()):
            if column.column_name.lower() == name.lower():
                return column.native_type
        return None

    def _describe_bound(self, arrived: ClientStatement, params) -> BVQueryResult:
        from provisa.pgwire.catalog import classify

        # What the client sent: audit and logs record this, the engine reads what is written.
        said = arrived.text
        statement = self._with_source_enums(arrived)
        stripped = statement.text
        refuse_notifications(stripped)  # REQ-2167
        if _embedded_advisory_calls(statement) is not None and not placeholder_count(statement):
            # REQ-2167: answered as its Execute is, as a statement that only calls one is.
            return self._execute_sql_bound(statement, params, None, said=said)
        refuse_server_function(statement)  # REQ-2167
        if xml_mapping.calls_one(stripped):
            # REQ-2167: answered as its Execute is. With a parameter to come it is described with
            # no reads: the result is not held for that Execute.
            if placeholder_count(statement):
                undescribed = xml_mapping.undescribed(stripped)
                example = ClientStatement(undescribed, written_from=statement)
                return self._execute_sql_bound(example, None, None, said=said)
            return self._execute_sql_bound(statement, params, None, said=said)
        advisory = _advisory_call(statement)
        if advisory is not None and placeholder_count(statement):
            # Described with example values: the lock is taken by the Execute, with the Bind's.
            return ProvisaQueryResult(self._advisory_shape(advisory), statement)
        if advisory is not None or _server_function_call(statement) is not None:
            return self._execute_sql_bound(statement, params, None, said=said)
        if classify(statement) == "INTERCEPT":
            return self._execute_sql_bound(statement, params, None, said=said)
        if self.role_id is None:
            raise RuntimeError("Not authenticated")
        if self.user_id is None:
            raise RuntimeError("Authenticated session has no principal")

        from provisa.audit.context import with_audit_identity
        from provisa.core.connection_loop import current_connection_loop
        from provisa.pgwire._pipeline import describe_pgwire_statement

        try:
            # REQ-074/REQ-1386: a refusal at Describe is audited under the acting principal.
            described = current_connection_loop().run(
                _run_with_org(
                    self,
                    with_audit_identity(
                        self.user_id,
                        "pgwire",
                        describe_pgwire_statement(
                            # REQ-913: the statement read where it arrived, not parsed again,
                            # and read only where the pipeline keeps it governed no longer
                            statement,
                            self.role_id,
                            as_of=self.time_travel(),
                        ),
                        statement=said,
                    ),
                ),
                timeout=request_timeout_for("pgwire"),
            )
        except PermissionError as exc:
            raise PermissionError(str(exc)) from exc
        except Exception as exc:
            _log_statement_failure("DESCRIBE", said, exc)
            raise RuntimeError(str(exc)) from exc
        if self.redirect:
            # REQ-1194: a redirected statement answers where its result was delivered, not its
            # rows; that one row is the shape the client is told.
            if described.governed is None:
                raise RuntimeError(_COMMAND_NOT_REDIRECTED)
            shape = _REDIRECT_SHAPE
        else:
            shape = described.shape
        return _StatementDescription(shape, described.governed, statement, described.parameters)

    @staticmethod
    def _advisory_shape(call: _AdvisoryCall) -> Any:
        from provisa.executor.result import QueryResult

        returns_bool = "try" in call.name or "unlock" in call.name and call.args
        return QueryResult(
            rows=[],
            column_names=[call.column],
            column_types=["BOOLEAN" if returns_bool else "void"],
        )

    def _advisory_answer(
        self, call: _AdvisoryCall, statement: ClientStatement, params: Any
    ) -> ProvisaQueryResult:
        """An advisory lock function, on this server's locks. Strict: a NULL key takes no lock."""
        answer = self._advisory_shape(call)
        value, warnings = self._advisory_value(call.name, call.args, params)
        if call.name in _ADVISORY_LOCKS and _ADVISORY_LOCKS[call.name][2]:
            if not self.transaction_open:
                advisory_locks.LOCKS.end_transaction(self)  # the statement was its own transaction
        answer.rows.append((value,))
        result = ProvisaQueryResult(answer, statement)
        result.warnings = warnings
        return result

    def _advisory_value(
        self, name: str, args: tuple[Any, ...], params: Any
    ) -> tuple[Any, tuple[Any, ...]]:
        """What advisory lock function ``name`` of ``args`` answers, on this server's locks, and
        what it warns of. Strict: a NULL key takes no lock."""
        locks = advisory_locks.LOCKS
        keys = _evaluated_keys(tuple(_bind_params(a, params) for a in args)) if args else ()
        warnings: tuple[Any, ...] = ()
        if name == "pg_advisory_unlock_all":
            locks.release_all(self)
            value: Any = ""
        elif any(k is None for k in keys):
            value = None
        else:
            key = (self.org_id, *keys)  # a one-argument key is another space than a two-argument
            if name in _ADVISORY_UNLOCKS:
                mode = _ADVISORY_UNLOCKS[name]
                value = locks.release(key, mode, self)
                if not value:
                    warnings = (_PostgresWarning(f"you don't own a lock of type {mode}"),)
            else:
                mode, wait, transaction = _ADVISORY_LOCKS[name]
                if wait:
                    locks.acquire(key, mode, self, transaction=transaction)
                    value = ""
                else:
                    value = locks.try_acquire(key, mode, self, transaction=transaction)
        return value, warnings

    def _listed_cursors(self) -> tuple[dict[str, Any], ...]:
        """What pg_cursors lists of this session: each DECLAREd cursor, and the protocol portal
        whose statement is running, as PostgreSQL lists a portal a Bind created (REQ-2167)."""
        listed = [
            {
                "name": c.name,
                "statement": c.statement,
                "is_holdable": c.holdable,
                "is_binary": c.binary,
                "is_scrollable": c.scrollable,
                "creation_time": c.created.isoformat() if c.created else None,
            }
            for c in self.cursors.values()
        ]
        if self.open_portal is not None:
            name, statement, binary, bound = self.open_portal
            listed.append(
                {
                    "name": name,
                    "statement": statement,
                    "is_holdable": False,
                    "is_binary": binary,
                    "is_scrollable": False,
                    "creation_time": bound.isoformat(),
                }
            )
        return tuple(listed)

    def _with_advisory_answered(
        self, statement: ClientStatement, params: Any
    ) -> ClientStatement | None:
        """``statement`` with each advisory lock function it calls among other things answered,
        each lock taken (or released) in the order the statement names them; None where it calls
        none, or one with a key that is not a constant, which refuse_server_function refuses. The
        keys are constants: evaluating them reads nothing governance would govern. Written on a
        copy: the statement's own tree is every step's."""
        import sqlglot.expressions as exp

        embedded = _embedded_advisory_calls(statement)
        if embedded is None:
            return None
        tree = embedded[0].copy()
        for fn in _advisory_functions(tree):
            value, _ = self._advisory_value(fn.name.lower(), tuple(fn.expressions), params)
            written = (
                exp.null()
                if value is None
                else exp.Boolean(this=value)
                if isinstance(value, bool)
                else exp.Literal.string(value)
            )
            holder = fn.parent if isinstance(fn.parent, exp.Dot) else fn
            holder.replace(written)
        return statement.written(tree)

    def _server_function(self, function: _ServerFunctionCall) -> Any:  # REQ-2167
        """pg_backend_pid(), pg_cancel_backend(pid) or pg_terminate_backend(pid[, timeout]), on
        this server's pgwire connections: a pid this server has no connection of answers false,
        as PostgreSQL's does for a pid that is no backend of its."""
        from provisa.executor.result import QueryResult

        name = function.name
        column = function.column
        if name.startswith("inet_"):
            # This connection's own ends, as PostgreSQL answers them for a TCP connection.
            host, port = (self.client_end if "client" in name else self.server_end)[:2]
            answer = (host, "INET") if name.endswith("addr") else (port, "INTEGER")
            return QueryResult(rows=[(answer[0],)], column_names=[column], column_types=[answer[1]])
        if name == "pg_backend_pid":
            return QueryResult(
                rows=[(self.process_id,)], column_names=[column], column_types=["INTEGER"]
            )
        pid = _evaluated_pid(function.call)
        if pid is None:
            return QueryResult(rows=[(None,)], column_names=[column], column_types=["BOOLEAN"])
        target = self.peers.get(pid)
        if target is None:
            return QueryResult(rows=[(False,)], column_names=[column], column_types=["BOOLEAN"])
        peer = cast(ProvisaSession, target.session)
        if not self._may_end(peer):
            raise PermissionError(
                f"{name}: the connection with pid {pid} is another user's; ending it takes the "
                "user_management right in its org"
            )
        if name == "pg_cancel_backend":
            deadline = peer.statement_deadline
            if deadline is not None:
                deadline.expire("canceling statement due to user request")
        else:
            deadline = peer.statement_deadline
            if deadline is not None:
                deadline.expire("terminating connection due to administrator command")
            target.connection.shutdown(socket.SHUT_RDWR)
        return QueryResult(rows=[(True,)], column_names=[column], column_types=["BOOLEAN"])

    def serving(self) -> tuple[str, str] | None:
        """The org and environment this session is served by; None until it is admitted."""
        if self.org_id is None:
            return None
        if self.env is None:
            raise RuntimeError(
                f"pgwire session in org {self.org_id!r} was admitted with no environment"
            )
        return self.org_id, self.env

    def _may_end(self, peer: "ProvisaSession") -> bool:
        """Whether this session may cancel or end ``peer``'s statement: its own user's in its org,
        or any of its org's for a caller with the user_management right. Another org's session is
        never one (REQ-2167)."""
        if peer.org_id != self.org_id:
            return False
        if peer.user_id is not None and peer.user_id == self.user_id:
            return True
        from provisa.api.app import state
        from provisa.security.rights import Capability

        # The roles the principal holds in the org, never the role claims its credential carries:
        # a claim the org never granted, or one it has since taken away, is no right here.
        return Capability.USER_MANAGEMENT in capabilities_for_claims(
            list(self.held_roles), state.roles
        )

    def _with_org(self, fn: Callable[[], Any]) -> Any:
        # REQ-1266: bind this session's org on the connection thread so the sync state.X reads
        # below (answer/INTERCEPT, execute_engine_sync, source_pools) route to its runtime; the
        # governance/execute coroutines run on this thread's loop and are bound again explicitly via
        # _run_with_org. None (not yet admitted) runs unbound, where per-org reads are refused.
        from provisa.compiler import temp_tables

        # REQ-615: every statement of the connection belongs to its one temporary-table session.
        temp_token = temp_tables.bind(self.temp_tables)
        try:
            if self.org_id is None:
                self._ensure_acting_role()
                return self._as_principal(fn)
            from provisa.core.request_context import serving

            with serving(*cast("tuple[str, str]", self.serving())):
                self._ensure_acting_role()
                return self._as_principal(fn)
        finally:
            temp_tables.unbind(temp_token)

    def _as_principal(self, fn: Callable[[], Any]) -> Any:
        """Run ``fn`` with the session principal's session variables bound (REQ-1682, REQ-1382),
        as on every transport. A trust-mode session has no validated principal: none are. A
        minted session binds what its caller had bound (REQ-2226). Every read the statement makes,
        when it is planned and when it runs, is this principal's (REQ-203)."""
        from provisa.audit.context import AuditIdentity, reader_scope

        if self.user_id is None:
            return self._as_caller(fn)
        with reader_scope(AuditIdentity(self.user_id, "pgwire")):
            return self._as_caller(fn)

    def _as_caller(self, fn: Callable[[], Any]) -> Any:
        """``fn`` with the session variables and entitlements of the principal bound."""
        if self.call_scope is not None:
            with self.call_scope.bound():
                return fn()
        if self.identity is None:
            return fn()
        from provisa.api.app import state
        from provisa.auth.derived_roles import principal_scope

        with principal_scope(state, self.identity, self.role_id):
            return fn()

    def act_as(
        self, role_id: str, members: tuple[str, ...], qualifiers: tuple[str, ...] = ()
    ) -> None:
        """Act as ``role_id``; ``members`` are the held roles it stands for (one: itself), and
        ``qualifiers`` the derived roles it was named with (REQ-2057)."""
        self.role_id = role_id
        self.role_set = members if len(members) > 1 or qualifiers else None
        self.role_quals = qualifiers
        self.acting = (role_id, members, qualifiers)

    def bind_role(self) -> None:
        """Make this session's role current in its org before a statement that does not pass
        through execute_sql/describe_sql (COPY)."""
        self._with_org(lambda: None)

    def _ensure_acting_role(self) -> None:
        if self.role_set is None:
            return
        from provisa.api.app import state
        from provisa.security.meta_role import ensure_meta_role

        if self.role_quals:
            self.role_id = ensure_meta_role(state, list(self.role_set), self.role_quals)
        else:
            self.role_id = ensure_meta_role(state, list(self.role_set))

    def _catalog_read(self, read):
        """A catalog statement's read, as this connection: its org, its principal, its loop."""
        if self.user_id is None:
            raise RuntimeError("Authenticated session has no principal")
        from provisa.audit.context import with_audit_identity
        from provisa.core.connection_loop import current_connection_loop

        return current_connection_loop().run(
            _run_with_org(self, with_audit_identity(self.user_id, "pgwire", read)),
            timeout=request_timeout_for("pgwire"),
        )

    def _execute_sql_bound(
        self,
        arrived: ClientStatement,
        params=None,
        result_fmt=None,
        *,
        prepared=None,
        shape=None,
        said=None,
    ) -> ProvisaQueryResult:
        """``arrived`` is the statement, read where it arrived (REQ-913): every step below is
        handed it, or the statement a step wrote from it, and none parses its text again. ``said``
        is the statement as the client sent it, where ``arrived`` is one this session wrote from
        it: what audit, logs and current_query() record, whatever is written for the engine."""
        from provisa.pgwire.catalog import CatalogSession, answer, classify

        # REQ-589: the statement keeps its $N placeholders and the client's values stay BOUND all
        # the way to the engine/source (govern_pgwire_plan(params=...)) — never spliced in here, so
        # every value shares one SQL text (server-side prepares, SQL-text-keyed caches) and a value
        # can never change the governed shape. Only the INTERCEPT catalog emulation (not a governed
        # query) reads the values inline.
        said = said or arrived.text
        statement = self._with_source_enums(arrived)
        if self.last_generated is not None:
            from provisa.pgwire.generated_keys import answered_lastval

            # REQ-2167: lastval() is the session's own; a statement its Describe governed with
            # the call in it is governed again with the value held now.
            answered = answered_lastval(statement, self.last_generated)
            if answered is not None:
                statement, prepared = answered, None
        stripped = statement.text
        if xml_mapping.calls_one(stripped):
            # REQ-2167: each read the call makes is a statement of this session, governed here,
            # and what such a read warns of (rows cut at the limit) the statement warns of.
            reads = _SessionReads(self)
            folded = xml_mapping.fold(stripped, reads, params)
            result = self._execute_sql_bound(
                ClientStatement(folded.strip(), written_from=statement),
                None,
                result_fmt,
                said=said,
            )
            result.warnings = (*result.warnings, *reads.warnings)
            return result
        bound = list(params) if params else None
        refuse_notifications(stripped)  # REQ-2167
        answered_locks = self._with_advisory_answered(statement, params)  # REQ-2167
        if answered_locks is not None:
            try:
                return self._execute_sql_bound(answered_locks, params, result_fmt, said=said)
            finally:
                if not self.transaction_open:
                    advisory_locks.LOCKS.end_transaction(self)  # its own transaction ended
        refuse_server_function(statement)  # REQ-2167
        refuse_other_zone(statement, self.zone.current)  # REQ-2171
        advisory = _advisory_call(statement)
        if advisory is not None:
            return self._advisory_answer(advisory, statement, params)
        server_function = _server_function_call(statement)
        if server_function is not None:
            return ProvisaQueryResult(self._server_function(server_function), statement)
        statement = _current_query_said(statement, said)
        stripped = statement.text
        # REQ-1194: SET / RESET provisa.redirect*; REQ-2110: provisa.as_of / provisa.as_recorded
        if self._set_redirect(stripped) or self._set_time_travel(stripped):
            from provisa.executor.result import QueryResult

            return ProvisaQueryResult(QueryResult(rows=[], column_names=[]), statement)
        was_open = self.transaction_open
        self.transaction_open = _transaction_open(stripped, was_open)
        self.zone.note(statement, was_open, self.transaction_open, params)  # REQ-2171
        if was_open and not self.transaction_open:
            advisory_locks.LOCKS.end_transaction(self)  # REQ-2167
        disposition = classify(statement)
        if disposition == "INTERCEPT":
            from provisa.api.app import state

            statement = _substitute_params(statement, params)
            result = answer(
                statement,
                self.role_id or "",
                state,
                session=CatalogSession(
                    self.process_id,
                    self.application_name,
                    self.backend_start,
                    self.system_user,
                    self.zone.current,
                    self.zone,
                    self.org_id,
                    self.client_settings,
                    self._listed_cursors(),
                    self.client_end,
                    self.queries,
                ),
                run=self._catalog_read,
            )
            log.debug(
                "[RESULT] cols=%r rows=%r",
                result.column_names,
                result.rows[:3] if result.rows else [],
            )
            return ProvisaQueryResult(result, statement)

        if self.role_id is None:
            raise RuntimeError("Not authenticated")
        if self.user_id is None:
            # Both are set together at authentication; a role without a principal means the
            # session was admitted by a path that never identified its caller.
            raise RuntimeError("Authenticated session has no principal")

        from provisa.core.connection_loop import current_connection_loop

        cl = current_connection_loop()

        from provisa.api.app import state
        from provisa.pgwire._pipeline import (
            _execute_plan,
            _Plan,
            engine_statement,
            govern_pgwire_plan,
            governed_statement_is_current,
            plan_pgwire_statement,
            require_governed_plan,
            streams_from_terminal,
        )

        # REQ-589: a statement its Describe already governed is only ROUTED here, with the Bind's
        # values — governance does not run a second time. A held statement governed under a schema
        # generation that has since been rebuilt is stale and is governed again.
        # REQ-1897: the Bind's result format codes go to the planner, which looks an opted-in
        # read up in the response cache BEFORE routing; a hit comes back as a Route.CACHE plan and
        # is served by the _execute_plan branch below (decoded rows, or the raw DataRow replay
        # written for these codes).
        result_fmt = raw_row_formats(result_fmt, self.zone.current)  # REQ-2171
        _formats = list(result_fmt) if result_fmt else None
        # REQ-1194/REQ-1224 (amended 2026-10-04): a forced redirect is the session's setting; this
        # streaming transport is never delivered automatically.
        delivery = self.forced_delivery()
        # REQ-2110: a statement held from its Describe is routed under the time travel it was
        # governed under; one the session's SET has since changed is governed again.
        as_of = self.time_travel()
        from provisa.pgwire import served_plan

        _t_govern0 = time.perf_counter()
        with _stage(_tracer, "pgwire.govern", name="govern"):  # REQ-1910
            try:
                # REQ-2404: a repeat of a plain read is given its kept plan on this thread: no
                # governance, no routing and no run of the loop. Its audit record is its own.
                kept_at = (
                    served_plan.slot(state, self.role_id, statement.text, bound, _formats, as_of)
                    if delivery is None
                    else None
                )
                governed = served_plan.served(kept_at, self.user_id, said)
                if governed is None:
                    if prepared is not None and governed_statement_is_current(
                        prepared, state, as_of=as_of
                    ):
                        to_plan = plan_pgwire_statement(prepared, bound, _formats, deliver=delivery)
                    else:
                        to_plan = govern_pgwire_plan(
                            # REQ-913: the statement read where it arrived, not parsed again, and
                            # read only where the pipeline keeps it governed no longer
                            statement,
                            self.role_id,
                            bound,
                            _formats,
                            deliver=delivery,
                            as_of=as_of,
                        )
                    # Govern on this connection's loop, then — for the ENGINE route — drain the
                    # engine's SYNC streaming terminal on this same thread (REQ-028). Mirrors Flight
                    # SQL's govern-then-stream split: the private engine cursor is created and
                    # drained here, and rows flow lazily as buenavista emits DataRow. DIRECT/admin
                    # routes are async-native and materialize via the connection loop — all on
                    # this one thread (REQ-1882).
                    # REQ-074/REQ-1386: the acting principal is bound inside the coroutine, so the
                    # governor's audit/denial write records who ran the statement and that it
                    # arrived over pgwire.
                    from provisa.audit.context import with_audit_identity

                    governed = cl.run(
                        _run_with_org(
                            self,
                            with_audit_identity(self.user_id, "pgwire", to_plan, statement=said),
                        ),
                        timeout=request_timeout_for("pgwire"),
                    )
                    served_plan.keep(kept_at, governed, state)
            except PermissionError as exc:
                raise PermissionError(str(exc)) from exc
            except Exception as exc:
                _log_statement_failure("statement", said, exc)
                raise RuntimeError(str(exc)) from exc
        # Parse/govern/route timing, isolated from physical execution below, so the pure-Python
        # compile-path cost (parse → govern_pgwire_plan → routing decision) can be measured
        # separately from engine/source execution time — logged at DEBUG so it's zero-cost in
        # normal operation.
        _t_govern1 = time.perf_counter()

        from provisa.transpiler.router import Route

        # The type OIDs the client was told at Describe (None when the statement was not described)
        # — a raw-DataRow passthrough forwards the source's bytes only where they have that layout.
        described_oids = [_described_oid(t) for _, t in shape] if shape is not None else None
        if (
            result_fmt
            and isinstance(governed, _Plan)
            and _json_sent_in_binary(result_fmt, _undescribed_read_shape(governed, shape))
        ):
            result_fmt = None  # decoded, and encoded as json

        from provisa.pgwire._pipeline import serve_stream_through_cache

        def cache_run(coro):  # REQ-1897: cache reads/writes on this connection's loop and org
            return cl.run(_run_with_org(self, coro), timeout=30)

        # REQ-1910: no execute stage here. Each terminal below opens the read's one execute stage,
        # carrying db.system and its statement; one opened around them counted the read twice.
        try:
            if delivery is not None and not isinstance(governed, _Plan):
                raise RuntimeError(_COMMAND_NOT_REDIRECTED)
            if isinstance(governed, _Plan) and governed.materialize is not None:
                # REQ-1194: the result is landed in the results store by the one materialize
                # terminal; the statement answers one row naming where.
                delivered = cl.run(
                    _run_with_org(self, _execute_plan(governed)),
                    timeout=request_timeout_for("pgwire"),
                )
                result = _redirect_row(delivered.redirect, governed.materialize)
            elif isinstance(governed, _Plan) and (
                governed.writes_tables
                or governed.temp is not None
                # REQ-2002: rows embedded after read. REQ-2131: column transforms are applied as
                # the rows stream, by serve_stream_through_cache, which every stream below takes.
                or not streams_from_terminal(governed, applies_columns=True)
            ):
                # A data write executes once, through the one terminal every surface's write
                # passes (its after-write step and audit), and answers its count. It never
                # streams: a server-side cursor cannot be declared over a write. A statement
                # that writes a temporary table of the session (REQ-615) is done there too.
                result = cl.run(
                    _run_with_org(self, _execute_plan(governed)),
                    timeout=request_timeout_for("pgwire"),
                )
                if getattr(result, "generated_key", None) is not None:
                    self.last_generated = result.generated_key  # REQ-2167
            elif isinstance(governed, _Plan) and governed.route == Route.ENGINE:
                # REQ-1176: this streaming sink runs physical_sql on the engine directly (like
                # Flight SQL), so it MUST verify the governed-provenance stamp before the engine
                # executes — the single-chokepoint guarantee is not satisfied by _execute_plan alone.
                require_governed_plan(governed)
                if governed.physical_sql is None:
                    raise RuntimeError("ENGINE plan missing physical_sql")
                # REQ-1661: this streaming sink bypasses _execute_plan_in_org entirely (that's the
                # whole point — the pgwire worker thread drains the engine terminal itself so a
                # large result never materializes on the loop), so its own ensure_resident call is
                # the ONLY place a MATERIALIZED source this plan reads gets landed before the
                # engine executes. Confirmed live: a cross-engine federated_join touching a never-
                # yet-landed ClickHouse table failed "Binder Error: Catalog ... does not exist" on
                # its first run of a fresh boot — _attach_registered's own attach attempt for a LAND
                # source is caught and logged, never raised, so nothing else would have surfaced it.
                #
                # REQ-1865: this streaming sink also never called ensure_rows_resident (it bypasses
                # _execute_plan_in_org entirely, same reason ensure_resident is duplicated above) --
                # a row_materialize table this plan's predicate DIRECTLY binds (e.g.
                # bench_customer_node's own customer_id) was never keyed-fetched for this transport
                # at all. Must run BEFORE the key-pushdown probe below: a join where every table is
                # row_materialize needs the directly-bound ones populated first, or the probe's
                # LEFT-preserved "known" side is itself still empty and resolves zero keys.
                # REQ-1865 key pushdown: same reason this streaming sink needs its own
                # ensure_resident call applies to pushdown_row_materialize -- it must run here too,
                # not just in _execute_plan_in_org, or a JOIN-reached row_materialize table (e.g.
                # cypher_cross_engine's bench_contains_edge) never gets landed for this transport at
                # all (confirmed live: 0 rows, no [DIAG] trace, for every SQL-transport query here).
                # REQ-1887: folded into one connection-loop run — see
                # prepare_residency_and_check_cache (provisa/pgwire/_pipeline.py), shared with
                # Flight SQL's identical ENGINE-route fold.
                # REQ-1897: this streaming sink bypasses _execute_plan_in_org entirely, so it needs
                # its own cache-HIT check too — folded into this SAME dispatch (not a second hop)
                # via prepare_residency_and_check_cache, which checks the cache FIRST and skips
                # residency prep entirely on a HIT (nothing to land if the engine is never dialled).
                # A HIT is served as ordinary decoded rows -- the COPY-binary encoder downstream
                # consumes any QueryResult-shaped `result` identically whether it came from the
                # engine or the cache -- skipping BOTH the raw-wire-forwarding passthrough below
                # and execute_engine_sync. check_response_cache itself audits/egress-accounts a HIT.
                from provisa.pgwire._pipeline import prepare_residency_and_check_cache

                result = cl.run(
                    prepare_residency_and_check_cache(governed, state),
                    timeout=request_timeout_for("pgwire"),
                )
                if result is None:
                    engine_plan = governed
                    # REQ-1897: the one read/write-through for this streaming sink — a raw
                    # DataRow (pg_datarows) HIT when the passthrough applies, else the decoded
                    # stream teed into the raw-SQL cache (the decoded HIT was checked above).
                    result = serve_stream_through_cache(
                        engine_plan,
                        state,
                        run=cache_run,
                        check_rows=False,
                        # REQ-1863 counterpart: when the bound federation ENGINE is itself
                        # Postgres (PROVISA_ENGINE=pg), pgwire and the engine both speak real
                        # Postgres wire protocol end to end — raw DataRows are forwarded; a
                        # PassthroughError falls through to execute_engine_sync below.
                        passthrough=(
                            (
                                result_fmt,
                                lambda: state.federation_engine.execute_pg_engine_passthrough(
                                    engine_plan.physical_sql,
                                    engine_plan.exec_params,
                                    result_fmt,
                                    tree=engine_plan.physical_tree,
                                    described_oids=described_oids,
                                    authorization=plan_authorization(engine_plan),
                                ),
                            )
                            if result_fmt
                            and on_utc(self.zone.current)  # REQ-2171: its own zone's bytes
                            and state.federation_engine.dialect in ("postgres", "postgresql")
                            else None
                        ),
                        open_rows=lambda: state.federation_engine.execute_engine_sync(
                            engine_statement(engine_plan, state.federation_engine),
                            session_hints=engine_plan.session_hints,
                            authorization=plan_authorization(engine_plan),
                        ),
                    )
            elif (
                isinstance(governed, _Plan)
                and governed.route == Route.DIRECT
                and governed.source_id
                and state.source_pools.has(governed.source_id)
                and state.source_pools.supports_stream(governed.source_id)
                and result_fmt
                and on_utc(self.zone.current)  # REQ-2171: a c::text is the source's zone's
                and state.source_pools.dialect_for(governed.source_id) in ("postgres", "postgresql")
            ):
                # REQ-1863: the DIRECT source is itself Postgres and the downstream client's own
                # requested result_format is known (result_fmt is only populated for an
                # Execute/Bind dispatch, never a bare Describe) — forward its DataRow bytes
                # unmodified rather than decoding into asyncpg.Record and re-encoding. Masking/RLS
                # need no separate check here: already baked into governed.sql's text regardless
                # of route. Falls back to the decode/re-encode path below on ANY PassthroughError
                # (never a correctness risk, purely a fast path).
                require_governed_plan(governed)
                direct_plan = governed
                # REQ-1897: pg_datarows HIT replayed undecoded, else the passthrough teed; a
                # PassthroughError falls back to the decoded DIRECT stream (rows HIT / teed).
                result = serve_stream_through_cache(
                    direct_plan,
                    state,
                    run=cache_run,
                    check_rows=True,
                    passthrough=(
                        result_fmt,
                        lambda: state.federation_engine.execute_pg_passthrough(
                            direct_plan.handles(state),
                            direct_plan.source_id,
                            direct_plan.sql,
                            direct_plan.exec_params,
                            result_fmt,
                            described_oids=described_oids,
                        ),
                    ),
                    open_rows=lambda: state.federation_engine.execute_native_stream(
                        direct_plan.handles(state),
                        direct_plan.source_id,
                        direct_plan.bound_statement(state.source_pools),
                        run=cl.run,
                    ),
                )
            elif (
                isinstance(governed, _Plan)
                and governed.route == Route.DIRECT
                and governed.source_id
                and state.source_pools.has(governed.source_id)
                and state.source_pools.supports_stream(governed.source_id)
            ):
                # REQ-1190: a single-reachable-source scan STREAMS via the source's server-side cursor,
                # drained on this worker thread just like the ENGINE terminal — never materialized on the
                # loop (streaming-uniformity Defect 1). REQ-1176: verify the stamp before the source runs.
                require_governed_plan(governed)
                direct_plan = governed
                # REQ-1897: a decoded HIT served, else the source's stream teed into the cache.
                result = serve_stream_through_cache(
                    direct_plan,
                    state,
                    run=cache_run,
                    check_rows=True,
                    passthrough=None,
                    open_rows=lambda: state.federation_engine.execute_native_stream(
                        direct_plan.handles(state),
                        direct_plan.source_id,
                        direct_plan.bound_statement(state.source_pools),
                        run=cl.run,
                    ),
                )
            elif isinstance(governed, _Plan):
                result = cl.run(
                    _run_with_org(self, _execute_plan(governed)),
                    timeout=request_timeout_for("pgwire"),
                )
            else:
                result = governed  # registered-function call: bounded, already materialized
        except PermissionError as exc:
            self._finalize_audit(governed, 403)  # REQ-1386: refused while it ran
            raise PermissionError(str(exc)) from exc
        except Exception as exc:
            self._finalize_audit(governed, 500)
            _log_statement_failure("statement", said, exc)
            raise RuntimeError(str(exc)) from exc
        _t_execute1 = time.perf_counter()
        log.debug(
            "[PGWIRE TIMING] govern=%.1fms execute=%.1fms sql=%r",
            (_t_govern1 - _t_govern0) * 1000,
            (_t_execute1 - _t_govern1) * 1000,
            said[:80],
        )
        _annotate_request(db__statement=said[:1000])  # recorded in debug detail only

        # REQ-074/REQ-1386: the ENGINE/DIRECT streaming terminals above never reach _execute_plan,
        # so the audit row is written here. Idempotent — the _execute_plan branch already wrote it.
        # The row itself is written when the client has drained the result (or stops reading it),
        # so it carries the rows delivered; a plan already recorded (cache hit, buffered chokepoint)
        # is not recorded again.
        self._finalize_audit(governed, 200, defer_to_drain=True)
        try:
            plan = governed if isinstance(governed, _Plan) else None
            return ProvisaQueryResult(
                result,
                statement,
                shape,
                plan=plan,
                read_shape=_undescribed_read_shape(plan, shape),
            )
        except Exception:
            log.warning("[PGWIRE] EXCEPTION sql=%r", said[:300], exc_info=True)
            raise

    def _finalize_audit(self, governed, status_code: int, *, defer_to_drain: bool = False) -> None:
        """Write the governed plan's audit row on this connection's loop, under the session's org.
        ``defer_to_drain``: the result is a stream the client has not read yet — the row is
        written when its drain ends (see ``ProvisaQueryResult``), with the rows delivered."""
        from provisa.core.connection_loop import run_on_connection_loop
        from provisa.pgwire._pipeline import _Plan, finalize_audit, finalize_deferred_read

        if not isinstance(governed, _Plan):
            return  # a registered-function call carries no plan
        if defer_to_drain and status_code == 200 and not governed.writes_tables:  # noqa: PLR2004
            # A read's record is built here, on this thread under the session's org (_with_org):
            # it awaits nothing, so it takes no run of the loop (REQ-2403).
            finalize_deferred_read(governed)
            return
        run_on_connection_loop(
            _run_with_org(
                self, finalize_audit(governed, status_code, defer_to_drain=defer_to_drain)
            ),
            timeout=30,
        )


class ProvisaConnection(Connection):  # REQ-529
    def __init__(self) -> None:
        super().__init__()
        # The server's connections by backend process id (ProvisaServer.ctxts is this dict).
        self.peers: dict = {}

    def new_session(self) -> ProvisaSession:
        return ProvisaSession(self.peers)

    def parameters(self) -> dict[str, str]:
        # Startup ParameterStatus set. server_version declares PG 14, so we
        # report the full PG-14 hard-wired set (PG protocol §54.2), including
        # the PG-14 additions default_transaction_read_only and in_hot_standby.
        # Values are sourced from _KNOWN_SETTINGS so the handshake and
        # SHOW/current_setting stay consistent. Casing follows what PG sends.
        from provisa.pgwire.catalog_data import _KNOWN_SETTINGS as s

        return {
            "server_version": s["server_version"],
            "server_encoding": s["server_encoding"],
            "client_encoding": s["client_encoding"],
            "application_name": s["application_name"],
            "is_superuser": s["is_superuser"],
            "session_authorization": s["session_authorization"],
            "DateStyle": s["datestyle"],
            "IntervalStyle": s["intervalstyle"],
            "TimeZone": s["timezone"],
            "integer_datetimes": s["integer_datetimes"],
            "standard_conforming_strings": s["standard_conforming_strings"],
            "default_transaction_read_only": s["default_transaction_read_only"],
            "in_hot_standby": s["in_hot_standby"],
        }


class _SourceFailed(Exception):
    """The error (its cause) a result's source raised as its rows were read for the client --
    an engine error met past the statement's run, in a later batch -- as against one met writing
    them to the client's socket. The statement is answered with it; the connection goes on."""


#: The encoder's errors of a value past what it writes, as PostgreSQL raises each (REQ-2236): its
#: message -> the SQLSTATE and message. A year past 9999 is a timestamp's, which PostgreSQL holds
#: to 294276 and pgwire sends of years 1 to 9999 only: raised by name.
_UNSENDABLE = {
    "money out of range": ("22003", "money out of range"),
    "float too large to pack with f format": ("22003", "value out of range: overflow"),
    "year is out of range": (
        "22008",
        "timestamp out of range for pgwire: a timestamp of years 1 to 9999 is sent",
    ),
    "days is out of range": ("22008", "interval out of range"),
    # A date past PostgreSQL's (an engine's date32 holds more): date_in's error.
    "date out of range": ("22008", "date out of range"),
    "date value out of range": ("22008", "date out of range"),
}


def _unsendable(error: ValueError | OverflowError) -> PostgresError:
    """The statement's error of a value the encoder cannot write (REQ-2236, amended 2026-11-15,
    AN EDGE CASE RAISES): PostgreSQL's where it raises for the value; 22003 for any other overflow;
    XX000 with the encoder's message for anything else. The encoder writes a batch only once it
    is whole, so the client has every row before it and the connection goes on."""
    said = str(error)
    known = _UNSENDABLE.get(said)
    if known is not None:
        return PostgresError(*known)
    if isinstance(error, OverflowError):
        return PostgresError("22003", f"value out of range: {said}")
    return PostgresError("XX000", f"a value pgwire cannot send: {said}")


class _ReadData:
    """A result's ``ResultData``, each failure of its source as it is read a ``_SourceFailed``. A
    timeout is raised as it is: the request's deadline answers it (``ProvisaHandler._timed_out``)."""

    def __init__(self, data: Any) -> None:
        self._data = data
        self.raw = data.raw
        self.rows = data.rows

    def take(self, limit: int = 0) -> Iterator[Any]:
        batches = self._data.take(limit)
        while True:
            try:
                batch = next(batches)
            except StopIteration:
                return
            except TimeoutError:
                raise
            except Exception as error:
                raise _SourceFailed() from error
            yield batch


class _ReadResult:
    """``result``, its rows read through ``_ReadData``."""

    def __init__(self, result: Any) -> None:
        self._result = result

    def __getattr__(self, name: str) -> Any:
        return getattr(self._result, name)

    def data(self) -> _ReadData:
        return _ReadData(self._result.data())


class _FlushingReader:  # REQ-2203
    """The connection's reader over its unbuffered socket file, holding what it received: a read
    the held bytes answer is answered from them; a read that must wait on the client first sends
    what the server has buffered for it. So a reply leaves as PostgreSQL sends it, its messages
    together, when the server is out of input to act on (pq_flush before the backend waits),
    never one send per message, and never a wait on the client with an answer unsent. A driver
    waiting on the socket wakes once per send it receives."""

    #: The most one receive takes from the socket.
    CHUNK = 65536

    def __init__(self, raw: Any, flush: Callable[[], None]) -> None:
        self._raw = raw
        self._flush = flush
        self._held = bytearray()

    def read(self, size: int = -1, /) -> bytes:
        """``size`` bytes, fewer only at the end of the stream; every byte to its end when
        ``size`` is negative."""
        while size < 0 or len(self._held) < size:
            self._flush()
            chunk = self._raw.read(self.CHUNK)
            if not chunk:
                break
            self._held += chunk
        taken = len(self._held) if size < 0 else size
        out = bytes(self._held[:taken])
        del self._held[:taken]
        return out

    def close(self) -> None:
        self._raw.close()

    @property
    def closed(self) -> bool:
        return self._raw.closed


class ProvisaHandler(BuenaVistaHandler):  # REQ-120, REQ-124, REQ-125, REQ-273
    """Extends BuenaVistaHandler with TLS, cleartext auth, and catalog intercept."""

    # REQ-2203: the writer buffers (socketserver's default is a send per write, and the socket is
    # TCP_NODELAY); ``_FlushingReader``, reading the socket unbuffered and buffering itself, sends
    # what the writer holds when the server must wait on its client.
    wbufsize = -1
    rbufsize = 0

    # REQ-1452: the metering writer, held apart from ``wfile`` because socketserver declares that
    # attribute as the plain stream it hands out. ``setup`` installs one before the first byte is
    # written and the TLS upgrade installs the next, so this always names the writer currently
    # counting -- and the org binding after auth reaches the one in force.
    _meter: CountingWriter

    # REQ-1394: what was advertised in the authentication request, and the exchange in flight.
    # Class-level so the state exists from the first byte — a connection that never reached
    # send_auth_request has been offered nothing and must not be read as mid-SASL.
    _sasl_offered: bool = False
    _sasl: "ScramExchange | None" = None
    # The session this connection's startup created (REQ-1882: closed on this thread).
    _session: "ProvisaSession | None" = None
    # REQ-2171: the TimeZone the client was last told, so a change is reported once.
    _reported_zone: str | None = None
    # REQ-1910: the request span of the statement cycle in flight — one simple Query, or one
    # extended-protocol cycle from its first Parse/Bind/Describe/Execute to the Sync that ends it.
    # Held, not a block: the cycle's messages are dispatched one by one by the vendor's loop.
    # Opened by each message handler below, closed at ReadyForQuery (and when the connection ends).
    _request: HeldRequestSpan
    # REQ-1905: the request deadline of that same cycle — pgwire's own request timeout, ONE for
    # the cycle: describe, governance, execution, the fetch and the row send all draw on it. Held
    # as the span is, and bound in this connection thread's context while the cycle is open, so
    # every run on the connection loop (``cl.run(..., timeout=...)`` keeps the tighter deadline)
    # and every stream this thread drains sees it.
    _deadline: "request_deadline.Deadline | None" = None
    # This connection thread's shield (set in ``setup``, which runs on that thread).
    _shield: Any

    def _open_request(self) -> None:
        self._request.open()
        if self._deadline is None:
            self._deadline = request_deadline.open_request("pgwire")
            request_deadline.hold(self._deadline)
            if self._session is not None:
                self._session.statement_deadline = self._deadline  # what a CancelRequest ends

    def _admitted(self, ctx: BVContext) -> bool:
        """Open the request of a message that asks for work, and hold what the session signed in
        under against the control plane's access stamps, in memory (REQ-2404). False when the
        message is answered already, or discarded up to its Sync. :class:`_SignedOut` when the
        sign-in stands no more: the client is told and the connection ends."""
        self._open_request()
        if ctx.has_error:
            return False
        session = cast(ProvisaSession, ctx.session)
        if session.standing is None:
            return True
        from provisa.auth.access_watch import Unconfirmed
        from provisa.auth.standing import SignInEnded

        try:
            if not session.standing.holds():
                self._sign_in_again(ctx, session)
            self._hold_to_reach(ctx, session)
            self._admit_in_env(session)
        except (Unconfirmed, TimeoutError) as exc:
            # REQ-1905: a control plane slower than the request's timeout refuses it as one that
            # cannot be read does: the connection stays.
            timed_out = self._timed_out(exc)
            if timed_out is not None:
                self._send_request_timeout(timed_out)
            else:
                self._send_pg_error("ERROR", _CANNOT_CONNECT_NOW, str(Unconfirmed()))
            ctx.mark_error()
            return False
        except SignInEnded as exc:
            self._send_pg_error("FATAL", exc.sqlstate, str(exc))
            raise _SignedOut from exc
        return True

    def _hold_to_reach(self, ctx: BVContext, session: "ProvisaSession") -> None:
        """Let go of what the session holds open once a list its person acts under, or an attribute
        of theirs, is another (REQ-2219, REQ-1382): it was read under the one before."""
        from provisa.core.request_context import serving

        served = session.serving()
        if served is None or session.acting is None or session.identity is None:
            return  # not signed in yet, or a minted call's: no person's lists are read for it
        _role, members, qualifiers = session.acting
        with serving(*served):
            moved = session.reach.moved(
                self._app_state(), session.identity, (*members, *qualifiers)
            )
        if moved:
            self._let_go(ctx, session)

    @staticmethod
    def _let_go(ctx: BVContext, session: "ProvisaSession") -> None:
        """End what the session described and opened: a portal or cursor with rows still to send
        is refused by name from now on (:class:`_ResultEnded`)."""
        session.ended_portals.update(ctx.result_cache)
        session.ended_cursors.update(session.cursors)
        ctx.release_results()
        for cursor in session.cursors.values():
            cursor.query_result.close()
        session.cursors.clear()

    def _admit_in_env(self, session: "ProvisaSession") -> None:
        """Admit the statement in the environment the session is served by, as HTTP admits a
        request (REQ-1523, REQ-1600): refused once it is deleted or has expired, its idle expiry
        renewed. prod is neither deleted nor expires, so a session served it reads nothing."""
        from provisa.auth import standing
        from provisa.core.connection_loop import run_on_connection_loop
        from provisa.core.environments import PROD

        serving = session.serving()
        if serving is None or serving[1] == PROD:
            return
        assert session.standing is not None  # checked by _admitted
        run_on_connection_loop(
            _run_with_org(
                session,
                standing.admit_statement(self._app_state(), session.standing, *serving),
            )
        )

    def _sign_in_again(self, ctx: BVContext, session: "ProvisaSession") -> None:
        """Resolve what the session signed in with as it stands now. One that acts as other roles
        than it did lets go of what it described and opened as those: a portal or cursor with rows
        still to send ends (:class:`_ResultEnded`). What it prepared is kept, and runs as the new
        ones."""
        from provisa.auth import standing
        from provisa.core.connection_loop import run_on_connection_loop

        _state = self._app_state()
        # Read where the session is served: its org, in its environment (REQ-1602).
        now = run_on_connection_loop(
            _run_with_org(
                session,
                standing.again(
                    _state,
                    session.identity,
                    org_id=session.org_id,
                    roles_in=session.org_id,
                    transport="pgwire",
                    env=session.env,
                ),
            )
        )
        assert now.sign_in is not None  # a pgwire session has its org from the start
        try:
            acting = _acting(
                _state, session.serving(), now.identity, now.sign_in, session.named_roles
            )
        except PermissionError as gone:  # a role it named is not held, or is no more
            raise standing.SignInEnded from gone
        session.held_roles = tuple(now.sign_in.may_name)
        if acting != session.acting:
            self._let_go(ctx, session)
            session.act_as(*acting)
        session.identity = now.identity
        session.standing = now.standing

    def _close_request(self) -> None:
        # Ending the cycle's deadline scope is a release section: a raise that landed between
        # the cycle's last work and here would otherwise leave the deadline bound, and the
        # watchdog raising into this connection thread for as long as it lives.
        shield = self._shield
        with shield.lock:
            shield.settle()
            deadline, self._deadline = self._deadline, None
            if self._session is not None:
                self._session.statement_deadline = None
            if deadline is not None:
                request_deadline.release(deadline, shield)
            shield.quiesce()
        self._request.close()

    def _cancel(self, process_id: int, secret_key: int) -> None:
        """A CancelRequest: end the statement the named connection is running, as PostgreSQL
        does -- it fails with 57014 and the connection stays open. The request's deadline is
        expired (REQ-1905), which cancels the statement through its driver. A key that does not
        match, or a connection running nothing, is ignored, as PostgreSQL ignores it."""
        ctx = self.server.ctxts.get(process_id)  # type: ignore[attr-defined]
        if ctx is None or ctx.secret_key != secret_key:
            return
        deadline = ctx.session.statement_deadline
        if deadline is not None:
            deadline.expire("canceling statement due to user request")

    def _timed_out(self, exc: BaseException) -> "TimeoutError | None":
        """The cycle's timeout, when ``exc`` is it: the deadline's own error, or the watchdog's
        raise into this thread (which carries no detail). None for any other failure."""
        deadline = self._deadline
        request_deadline.let_go(exc)  # what the interrupted frames held is released now
        if isinstance(exc, request_deadline.RequestTimedOut):
            return exc
        if isinstance(exc, TimeoutError) and deadline is not None and deadline.fired:
            return deadline.expired_error()
        return None

    def send_error(self, exception, ctx: "BVContext | None" = None) -> None:
        """A statement's failure, as an ErrorResponse. A definition statement the pipeline
        refused is answered 0A000 (feature_not_supported) with the refusal's own message, on the
        simple and the extended protocol alike; anything else as the base class sends it."""
        if isinstance(exception, _SignedOut):
            return  # the client was told as the sign-in ended (_admitted)
        from provisa.compiler.definitions import definition_refusal
        from provisa.executor.drivers.row_load import RowsMayRemain

        deadline = self._deadline
        if deadline is not None and deadline.fired and not deadline.ended_early:
            # REQ-1905: a statement failing once its request timeout has passed failed by it --
            # its source's cancel (57014 "canceling statement due to user request") is how the
            # deadline ended it. Reported as the timeout, naming the transport and the setting,
            # as a request's own deadline scope reports any failure after its expiry.
            self._send_request_timeout(deadline.expired_error())
            if ctx:
                ctx.mark_error()
            return
        answered = from_engine(exception)  # REQ-2167: PostgreSQL's own error, from the engine
        if answered is not None:
            self._send_pg_error("ERROR", answered.sqlstate, str(answered))
            if ctx:
                ctx.mark_error()
            return
        refusal = definition_refusal(exception)
        if refusal is None:
            # REQ-2087: the text the client is given -- model names, redacted. The session's org
            # names its tables; an error before a session has none. Severity, code and message,
            # as PostgreSQL sends every error. A driver's error is told in the driver's own text
            # (REQ-2167): Exasol's under SQLAlchemy's empty websocket error, PostgreSQL's primary.
            org_id = cast(ProvisaSession, ctx.session).org_id if ctx is not None else None
            driver = postgres_error(exception)
            text = str(exception) if driver is None else str(driver)
            if driver is not None and isinstance(exception, RowsMayRemain):  # REQ-586
                text = f"{text} -- {exception.remains}"
            said = str(_Said(text, org_id))
            self._send_pg_error("ERROR", _sqlstate_of(exception), said, _coded(exception))
        else:
            self._send_pg_error("ERROR", "0A000", str(refusal))
        if ctx:
            ctx.mark_error()

    def _send_request_timeout(self, exc: BaseException) -> None:
        # 57014 query_canceled: what PostgreSQL itself reports for a statement its
        # statement_timeout ended. The message names the transport and the setting.
        self._send_pg_error("ERROR", "57014", str(exc))

    # After an error in an extended-query cycle, PostgreSQL discards every message up to the Sync
    # (the Execute already is, by the base class). An error in Parse or Bind is answered with an
    # ErrorResponse and the cycle goes on to its Sync; the connection stays usable.

    def handle_parse(self, ctx: BVContext, payload: bytes) -> None:
        if not self._admitted(ctx):
            return
        try:
            sql = _parse_message_sql(payload)
            # REQ-913: the statement is read once, here where its Parse arrives; its Describe and
            # every Execute are handed this read (ProvisaSession._arrived).
            statement = ClientStatement(sql.strip())
            _refuse_bad_syntax(statement)
            super().handle_parse(ctx, payload)
            self._hold_parsed(ctx, sql, statement)
        except Exception as exc:  # noqa: BLE001 -- answered as the statement's ErrorResponse
            self.send_error(exc, ctx)

    def _hold_parsed(self, ctx: BVContext, sql: str, statement: ClientStatement) -> None:
        """Keep ``statement`` on the session for the prepared statement of text ``sql``, and only
        the reads of the statements the connection still holds (a Parse replaces, a Close drops)."""
        session = cast(ProvisaSession, ctx.session)
        held = {text for text, _oids in ctx.stmts.values()}
        session.parsed = {text: s for text, s in session.parsed.items() if text in held}
        session.parsed[sql] = statement

    def handle_bind(self, ctx: BVContext, payload: bytes) -> None:
        if not self._admitted(ctx):
            return
        try:
            _refuse_wrong_parameter_count(ctx, payload)
            portal = bytes(payload[: payload.index(0)]).decode("utf-8")
            if self._session is not None:
                self._session.portal_bound[portal] = datetime.datetime.now(datetime.timezone.utc)
            super().handle_bind(ctx, payload)
            session = cast(ProvisaSession, ctx.session)
            session.cycle_portals.add(portal)
            session.ended_portals.discard(portal)
        except Exception as exc:  # noqa: BLE001 -- answered as the statement's ErrorResponse
            self.send_error(exc, ctx)

    def handle_close(self, ctx: BVContext, payload: bytes) -> None:
        if ctx.has_error:
            return
        super().handle_close(ctx, payload)
        if payload[0] == ord("P"):
            session = cast(ProvisaSession, ctx.session)
            session.ended_portals.discard(bytes(payload[1:-1]).decode("utf-8"))

    def send_parameter_status(self, params: dict[str, str]) -> None:
        # REQ-2171: the zone the session is on, never the server's. Where it cannot be told nothing
        # is reported of it.
        if "TimeZone" in params and self._session is not None:
            self._reported_zone = self._session.zone.shown()
            del params["TimeZone"]
            if self._reported_zone is not None:
                params["TimeZone"] = self._reported_zone
        super().send_parameter_status(params)

    def _report_zone(self) -> None:
        """As PostgreSQL's GUC_REPORT: a TimeZone that changed is reported ahead of ReadyForQuery."""
        session = self._session
        if session is None:
            return
        shown = session.zone.shown()
        if shown is not None and shown != self._reported_zone:
            self.send_parameter_status({"TimeZone": shown})

    def send_ready_for_query(self, ctx: Optional[BVContext]) -> None:
        # ReadyForQuery ends the cycle: the Sync of an extended-protocol cycle, or a Query's end.
        # So does the cycle's error: a Query sends no Sync, and one whose statement failed left
        # the next extended cycle's every message discarded, unanswered. A failed transaction is
        # not cleared with it: ReadyForQuery reports 'E' until ROLLBACK (BVContext.transaction_failed).
        if ctx is not None:
            ctx.sync()
            cast(ProvisaSession, ctx.session).cycle_portals.clear()
        try:
            self._report_zone()
            super().send_ready_for_query(ctx)
        finally:
            with self._shield.lock:  # entered without a Python frame: see _close_request
                self._shield.settle()
                self._close_request()

    def _send_warning(self, warning: Any) -> None:
        if isinstance(warning, _PostgresWarning):
            self._send_pg_notice(warning.message, severity="WARNING")
            return
        self._send_pg_notice(
            warning.message,
            json.dumps({"code": warning.code, "params": warning.params}, ensure_ascii=True),
        )

    def send_data_rows(self, query_result: BVQueryResult, limit: int = 0) -> int:
        # REQ-1905: the request's deadline covers the row send. A result that is ready only after
        # the deadline has passed is not sent; a stream is checked again at every batch it pulls
        # (provisa.executor.result). Either ends the statement with the timeout, raised to the
        # message handler below.
        request_deadline.check()
        # REQ-1350: what the answer says about itself goes ahead of its rows, as a NOTICE
        # (SQLSTATE 01000) per warning: the English text, and the code and params as JSON in
        # the Detail field.
        if isinstance(query_result, ProvisaQueryResult):
            for warning in query_result.warnings:
                self._send_warning(warning)
            query_result.warnings = ()  # a later Execute of the same portal says it once
        # REQ-1910: rows are pulled from the result and encoded onto the socket here.
        with _stage(_tracer, "pgwire.encode", name="encode"):
            session = self._session
            read = query_result if session is None else in_session_zone(query_result, session.zone)
            # An error the source raises as its rows are read is the statement's, answered to the
            # client by the message handler (_SourceFailed); one writing them is the connection's.
            # A value the encoder cannot write is the statement's error too (_unsendable): the
            # source's errors are _SourceFailed, so a ValueError here is the encoder's.
            answer = getattr(query_result, "answer", None)  # an extension's result has none
            before = self._meter.sent
            try:
                sent = super().send_data_rows(cast(BVQueryResult, _ReadResult(read)), limit)
            except (ValueError, OverflowError) as error:
                raise _unsendable(error) from error
            finally:
                if answer is not None:
                    answer.sent(self._meter.sent - before)
            _annotate_request(db__row_count=sent)
        # REQ-1949: what the rows themselves showed -- the answer was cut at a row limit -- is
        # known when the drain ends, and goes as a NOTICE after the last row, ahead of the
        # statement's completion.
        if isinstance(query_result, ProvisaQueryResult):
            for warning in query_result.late_warnings():
                self._send_warning(warning)
            if answer is not None and (not limit or sent < limit):
                answer.done()  # before its completion is said
        return sent

    def handle(self) -> None:
        """Serve the connection with a ConnectionLoop bound to this thread for its whole life.

        REQ-1882 (amended 2026-09-29): every coroutine this connection runs — auth, org resolution,
        governance, execution, audit, cursor pumps — executes on this loop, on this thread."""
        from provisa.core.connection_loop import connection_loop

        with connection_loop():
            try:
                super().handle()
            finally:
                with self._shield.lock:
                    self._shield.settle()
                    # a connection that died mid-cycle still ends its span and its deadline
                    self._close_request()
                # A CancelRequest from another connection may have asked this session to close;
                # its cursors are released here, on the thread that owns their loop.
                session = self._session
                if session is not None and session._close_requested:
                    session.close_owned()

    def setup(self) -> None:
        # REQ-1452/REQ-1455: meter what this connection writes to its client. Wrapping the socket
        # writer is the only truthful place to count a pgwire result set — the rows are streamed
        # DataRow by DataRow long after the query was finalized, so the audit seam never sees the
        # byte total. Starts unattributed and is bound to an org once auth resolves one; the bytes
        # of the startup and auth exchange belong to no org and are dropped rather than guessed.
        super().setup()
        self._request = HeldRequestSpan(_tracer, "pgwire.query", transport="pgwire")  # REQ-1910
        self._shield = request_deadline.shielded()  # this connection thread's (REQ-1905)
        self._meter = CountingWriter(self.wfile, None)
        self.wfile = self._meter
        # The reader flushes the writer itself, never through the handler: a reference back to
        # the handler would keep it, and a TLS connection's socket only it holds, open past the
        # end of the connection (the server closes the socket it accepted, not the TLS one).
        self.rfile = _FlushingReader(self.rfile, self._meter.flush)  # type: ignore[assignment]

    def _send_pg_error(
        self, severity: str, sqlstate: str, message: str, detail: str | None = None
    ) -> None:
        """``detail`` goes in the Detail field: a coded refusal's code and params, as a
        warning's are sent (``_send_warning``)."""
        from provisa.api.engine_error_names import client_text

        # REQ-2087, REQ-2152: every message a client is sent, redacted and in the model's names.
        message = client_text(message)
        buf = BVBuffer()
        fields = [
            (b"S", severity),
            (b"V", severity),
            (b"C", sqlstate),
            (b"M", message),
        ]
        if detail is not None:
            fields.append((b"D", detail))
        for field, value in fields:
            buf.write_bytes(field)
            buf.write_string(value)
        buf.write_bytes(b"\x00")
        out = buf.get_value()
        # One write: a deadline's raise lands between Python bytecodes, never inside the one
        # call, so a message is sent whole or not at all.
        self.wfile.write(struct.pack("!ci", ServerResponse.ERROR_RESPONSE, len(out) + 4) + out)
        self.wfile.flush()

    def _send_pg_notice(
        self,
        message: str,
        detail: str | None = None,
        *,
        severity: str = "NOTICE",
        sqlstate: str = "01000",  # SQLSTATE warning class
    ) -> None:
        """Send a NoticeResponse (a non-fatal, out-of-band message) — never touches result rows.
        ``detail`` goes in the Detail field."""
        buf = BVBuffer()
        fields = [
            (b"S", severity),
            (b"V", severity),
            (b"C", sqlstate),
            (b"M", message),
        ]
        if detail is not None:
            fields.append((b"D", detail))
        for field, value in fields:
            buf.write_bytes(field)
            buf.write_string(value)
        buf.write_bytes(b"\x00")
        out = buf.get_value()
        # One write: a deadline's raise lands between Python bytecodes, never inside the one
        # call, so a message is sent whole or not at all.
        self.wfile.write(struct.pack("!ci", ServerResponse.NOTICE_RESPONSE, len(out) + 4) + out)
        self.wfile.flush()

    def handle_post_auth(self, ctx):  # type: ignore[override]
        """After a successful auth, emit the REQ-1137 license nag once per connection as a
        NoticeResponse (out-of-band; the query results are never modified or gated)."""
        super().handle_post_auth(ctx)
        try:
            from provisa.licensing import emit as _lic_emit

            text = _lic_emit.nag_for_connection(f"pgwire:{getattr(ctx, 'process_id', id(ctx))}")
            if text:
                self._send_pg_notice(text.replace("\n", " "))
        except Exception:  # nag must never break a connection (REQ-1137)
            log.debug("pgwire license nag emission skipped", exc_info=True)

    def handle_startup(self, conn: Connection) -> Optional[BVContext]:  # type: ignore[override]
        head = self.r.read_bytes(4)
        if not head:
            # The client closed before sending a startup packet: a TCP health probe, or a client
            # that declined the SSL answer. PostgreSQL ends such a connection without a complaint
            # (ProcessStartupPacket); there is no session to open and nothing to answer.
            return None
        if len(head) < 4:
            raise ConnectionError("incomplete startup packet")
        msglen = struct.unpack("!I", head)[0] - 4
        code = self.r.read_uint32()
        if code == _SSL_REQUEST_CODE:
            ssl_ctx: ssl.SSLContext | None = getattr(self.server, "ssl_ctx", None)
            if ssl_ctx:
                self.wfile.write(b"S")
                self.wfile.flush()
                self.request = ssl_ctx.wrap_socket(self.request, server_side=True)
                # Re-wrap: the TLS upgrade replaces the socket, and with it the writer setup()
                # metered. Leaving it unwrapped would silently stop metering every TLS pgwire
                # session, i.e. all of them on the hosted deployment. Buffered, as setup()'s
                # (REQ-2203): the reader flushes it.
                self._meter = CountingWriter(self.request.makefile("wb", self.wbufsize), None)
                self.wfile = self._meter
                self.rfile = _FlushingReader(  # type: ignore[assignment]
                    self.request.makefile("rb", self.rbufsize), self._meter.flush
                )
                self.r = BVBuffer(self.rfile)
            else:
                self.wfile.write(b"N")
                self.wfile.flush()
            return self.handle_startup(conn)
        elif code == _CANCEL_REQUEST_CODE:
            self._cancel(self.r.read_uint32(), self.r.read_uint32())
            return None
        elif code == _PROTOCOL_VERSION_3:
            msg = [x.decode("utf-8") for x in self.r.read_bytes(msglen - 4).split(b"\x00")]
            params = dict(zip(msg[::2], msg[1::2]))
            log.info(
                "[PGWIRE] connect params: %s", {k: v for k, v in params.items() if k != "password"}
            )
            ctx = BVContext(conn.create_session(), None, params)
            self._session = ctx.session  # type: ignore[assignment]
            ctx.session.application_name = params.get("application_name", "")  # type: ignore[attr-defined]
            ctx.session.zone = SessionZone(startup_time_zone(params))  # type: ignore[attr-defined]
            try:
                ctx.session.zone.shown()  # type: ignore[attr-defined]
            except PostgresError as exc:
                self._send_pg_error("FATAL", exc.sqlstate, str(exc))
                return None
            ctx.session.client_end = self.client_address  # type: ignore[attr-defined]
            ctx.session.server_end = self.request.getsockname()  # type: ignore[attr-defined]
            try:
                # REQ-1194: provisa.redirect / provisa.redirect_format named at connect.
                ctx.session.apply_redirect_settings(startup_redirect_settings(params))  # type: ignore[attr-defined]
            except RedirectSettingInvalid as exc:
                self._send_pg_error("FATAL", "22023", str(exc))
                return None
            from provisa.auth.access_watch import Unconfirmed

            try:
                trusted = self._trust_mode()
            except Unconfirmed as exc:
                self._send_pg_error("FATAL", _CANNOT_CONNECT_NOW, str(exc))
                return None
            if trusted:
                # As PostgreSQL's trust: no password is asked for, so a client holding none (a
                # checker scanning through this endpoint, libpq with an empty password) connects.
                return ctx if self._authenticate_trusted(ctx, params.get("user", "")) else None
            self.send_auth_request(ctx)
            return ctx
        else:
            raise Exception(f"Unsupported startup message code: {code}")

    def _trust_mode(self) -> bool:
        """Explicit unsecured mode (provider: none / no auth section): the startup packet's user
        maps directly to role_id and there is no password to check."""
        return trust_mode(self._app_state())

    def _authenticate_trusted(self, ctx: BVContext, username: str) -> bool:
        """Trust mode's authentication: the startup packet's user is the only principal there is
        — it is what the audit row records. False when it was refused (and the client told)."""
        _state = self._app_state()
        try:
            if requested_role(ctx.params):
                raise PermissionError(
                    "without authentication the connection's user names the roles to act "
                    "as; name them there, not in provisa.role"
                )
            acting, roles, qualifiers = trusted_roles(_state, username)
        except PermissionError as exc:
            self._send_pg_error("FATAL", "28000", str(exc))
            return False
        ctx.session.act_as(acting, roles, qualifiers)  # type: ignore[attr-defined]
        ctx.session.user_id = username  # type: ignore[attr-defined]
        # REQ-1266: an unsecured deployment serves its own org, as the unsecured HTTP path does.
        ctx.session.org_id = _state.org_id  # type: ignore[attr-defined]
        # No principal, so no credential's environment and no pin: prod, as unsecured HTTP serves.
        ctx.session.env = PROD  # type: ignore[attr-defined]
        self.send_authentication_ok()
        self.handle_post_auth(ctx)
        return True

    def send_auth_request(self, ctx: BVContext) -> None:
        del ctx
        # REQ-1394: SCRAM when the deployment asked for it, cleartext-over-TLS otherwise. The
        # choice is made once, here, and the state machine below follows what was advertised.
        self._sasl_offered = self._scram_offered()
        self._sasl = None
        if self._sasl_offered:
            from provisa.auth.scram import MECHANISM

            # AuthenticationSASL carries the mechanism list as NUL-terminated names ended by an
            # empty one. Only SCRAM-SHA-256 is offered; -PLUS would promise channel binding that
            # the exchange does not implement.
            body = MECHANISM.encode("ascii") + b"\x00\x00"
            self.wfile.write(
                struct.pack(
                    "!cii", ServerResponse.AUTHENTICATION_REQUEST, 8 + len(body), _AUTH_SASL
                )
            )
            self.wfile.write(body)
        else:
            self.wfile.write(struct.pack("!cii", ServerResponse.AUTHENTICATION_REQUEST, 8, 3))
        self.wfile.flush()

    def _app_state(self):
        """The running application state, whichever module holds it."""
        import provisa.pgwire.server as _m

        _state = _m.state
        if _state is None:
            from provisa.api.app import state as _state  # type: ignore[assignment]
        return _state

    def _scram_offered(self) -> bool:  # REQ-1394
        """Whether this connection is offered SASL rather than a cleartext password.

        SCRAM authenticates a local password and nothing else: it proves knowledge of a verifier
        this deployment derived, so it is offered only under the basic provider. A bearer provider
        or a personal access token arrives as an opaque secret in the password field, which SCRAM
        has no way to carry — those deployments keep the cleartext request, protected by TLS.
        """
        _state = self._app_state()
        auth_config = _state.auth_config
        if auth_config is None or not getattr(_state, "auth_middleware_active", False):
            return False
        if auth_config["provider"] != "basic":
            return False
        return bool(auth_config.get("scram"))

    def handle_md5_password(self, ctx: BVContext, payload: bytes) -> None:
        session = cast(ProvisaSession, ctx.session)
        from provisa.auth import access_watch, standing

        try:
            trusted = self._trust_mode()
            if session.standing is None and not trusted:
                # REQ-2404: before anything of the credential is read. A SASL exchange keeps the
                # one its first message took.
                session.standing = standing.begin(self._app_state())
        except access_watch.Unconfirmed as exc:
            self._send_pg_error("FATAL", _CANNOT_CONNECT_NOW, str(exc))
            return
        if self._sasl_offered:
            # REQ-1394: every SASL message arrives as a PASSWORD_MESSAGE, so the negotiation is
            # dispatched from here rather than from the vendored pre-auth loop.
            self._handle_sasl(ctx, payload)
            return
        password = payload.decode("utf-8").rstrip("\x00")
        username = ctx.params.get("user", "")

        _state = self._app_state()

        if trusted:
            self._authenticate_trusted(ctx, username)
            return
        auth_config = _state.auth_config
        assert auth_config is not None  # not trust mode ⇒ a provider is configured
        provider = auth_config["provider"]

        from provisa.auth.models import DIRECTORY_NOT_ASKED, DirectoryUnreachable, OwnerListsUnread
        from provisa.auth.throttle import LockedOut

        try:
            # REQ-1228: under PROVISA_MTLS_BIND_PRINCIPAL the client certificate's common name and
            # the startup packet's user must be the same person. Checked before the password is
            # examined — a mismatched certificate is not a credential question.
            self._assert_peer_binding(username)
        except PermissionError as exc:
            self._send_pg_error("FATAL", "28000", str(exc))
            return

        auth_provider = self._build_provider(_state, auth_config)
        if auth_provider is None:
            return
        try:
            identity = self._validate_credential(auth_provider, provider, username, password)
        except LockedOut as locked:
            # REQ-1393: a distinct answer from a wrong password. 28000 is invalid_authorization_
            # specification — the attempt was refused before the credential was examined at all.
            self._send_pg_error("FATAL", "28000", str(locked))
            return
        except OwnerListsUnread as unread:  # REQ-1263
            self._send_pg_error("FATAL", "28000", str(unread))
            return
        except DirectoryUnreachable:
            self._send_pg_error("FATAL", _CANNOT_CONNECT_NOW, DIRECTORY_NOT_ASKED)  # REQ-2440
            return
        if identity is None:
            self._send_pg_error(
                "FATAL", "28P01", f'password authentication failed for user "{username}"'
            )
            return
        self._complete_auth(ctx, identity, auth_config)

    def _send_auth_message(self, code: int, body: bytes) -> None:  # REQ-1394
        """One AuthenticationRequest message carrying a SASL payload."""
        self.wfile.write(
            struct.pack("!cii", ServerResponse.AUTHENTICATION_REQUEST, 8 + len(body), code)
        )
        self.wfile.write(body)
        self.wfile.flush()

    def _handle_sasl(self, ctx: BVContext, payload: bytes) -> None:  # REQ-1394
        """One step of the SCRAM exchange, driven by whichever message just arrived.

        Two round trips, and which one this is follows from whether an exchange already exists.
        The first message names the mechanism and carries client-first; the second carries the
        proof. A protocol error ends the connection with FATAL rather than being retried — SCRAM
        has no resynchronisation point, and a client that sent the wrong thing will send it again.
        """
        from provisa.auth.scram import MECHANISM, ScramError

        username = ctx.params.get("user", "")
        if self._sasl is None:
            mechanism, sep, rest = payload.partition(b"\x00")
            if not sep or mechanism.decode("utf-8") != MECHANISM:
                self._send_pg_error(
                    "FATAL", "28000", f"unsupported SASL mechanism: {mechanism.decode('utf-8')!r}"
                )
                return
            (length,) = struct.unpack("!i", rest[:4])
            if length < 0:
                # -1 means "no initial response". SCRAM's first message is not optional, so there
                # is nothing to answer with.
                self._send_pg_error("FATAL", "28000", "SASL initial response is required")
                return
            self._sasl_start(username, rest[4 : 4 + length].decode("utf-8"))
            return

        try:
            final = self._sasl.server_final(payload.decode("utf-8").rstrip("\x00"))
        except ScramError as exc:
            # REQ-1393: a failed proof is a failed password and counts against the account exactly
            # as a wrong one over any other surface.
            from provisa.auth.throttle import login_throttle, subject_key

            login_throttle().record_failure(subject_key(username, ""))
            log.info("[PGWIRE] SCRAM authentication failed for %r: %s", username, exc)
            self._send_pg_error(
                "FATAL", "28P01", f'password authentication failed for user "{username}"'
            )
            return

        self._send_auth_message(_AUTH_SASL_FINAL, final.encode("utf-8"))
        self._sasl_complete(ctx, username)

    def _sasl_start(self, username: str, client_first: str) -> None:  # REQ-1394
        """Answer client-first with the account's salt, or a mock account's when it has none."""
        from provisa.auth.scram import ScramError, ScramExchange, mock_verifier
        from provisa.auth.scram_store import read_verifier
        from provisa.auth.throttle import LockedOut, login_throttle, subject_key

        from provisa.core.connection_loop import run_on_connection_loop

        try:
            # REQ-1393: the lockout is checked before any work is done on the account's behalf,
            # so a locked-out name cannot be used to make the server derive verifiers all day.
            login_throttle().check(subject_key(username, ""))
        except LockedOut as locked:
            self._send_pg_error("FATAL", "28000", str(locked))
            return

        _state = self._app_state()
        admin_db = _state.admin_db
        assert admin_db is not None  # the basic provider is DB-backed; _scram_offered required it
        verifier = run_on_connection_loop(read_verifier(admin_db, username), timeout=60)
        if verifier is None:
            # PostgreSQL's mock authentication. A user who has never set a password under SCRAM —
            # and a user who does not exist — gets a well-formed exchange that no proof satisfies,
            # so the handshake never becomes a name oracle.
            verifier = mock_verifier(username, _MOCK_SEED)

        exchange = ScramExchange(verifier)
        try:
            first = exchange.server_first(client_first)
        except ScramError as exc:
            self._send_pg_error("FATAL", "28000", str(exc))
            return
        self._sasl = exchange
        self._send_auth_message(_AUTH_SASL_CONTINUE, first.encode("utf-8"))

    def _sasl_complete(self, ctx: BVContext, username: str) -> None:  # REQ-1394
        """Turn a verified proof into a session.

        The proof says the password was right; it says nothing about whether the account is still
        active or what it may do. Both of those come from reading the account, which is why this
        goes through the provider rather than trusting the exchange.
        """
        from provisa.auth.throttle import login_throttle, subject_key

        from provisa.core.connection_loop import run_on_connection_loop

        _state = self._app_state()
        auth_config = _state.auth_config
        assert auth_config is not None  # _scram_offered required it
        auth_provider = self._build_provider(_state, auth_config)
        if auth_provider is None:
            return
        # REQ-1394: ``_scram_offered`` refuses SASL under any provider but ``basic``, so this
        # exchange only ever reaches a BasicAuthProvider -- the one that holds the verifier the
        # client just proved knowledge of, and the only one that can answer ``identity_for``
        # without a credential. The assert restates that guarantee where the narrow call is made.
        from provisa.auth.providers.basic import BasicAuthProvider

        assert isinstance(auth_provider, BasicAuthProvider)
        try:
            identity = run_on_connection_loop(auth_provider.identity_for(username), timeout=60)
        except ValueError:
            # The verifier matched but the account is gone or deactivated. Answered as a failed
            # password: a deactivated account must not be able to tell that its password is right.
            login_throttle().record_failure(subject_key(username, ""))
            self._send_pg_error(
                "FATAL", "28P01", f'password authentication failed for user "{username}"'
            )
            return
        login_throttle().record_success(subject_key(username, ""))
        ctx.session.system_user = f"scram-sha-256:{username}"  # type: ignore[attr-defined]
        self._complete_auth(ctx, identity, auth_config)

    def _requested_org(self) -> str | None:  # REQ-1234
        """The org this connection's TLS SNI hostname named, or None.

        None on a plaintext connection and on one dialed by IP address, which is every connection
        on a single-org deployment — those resolve their org from the principal alone, unchanged.
        The socket is the wrapped one; ``handle_startup`` replaced ``self.request`` during the
        SSLRequest exchange, and the servername callback stashed the name on it during the
        handshake.
        """
        from provisa.security.sni import indicated_host, org_from_host

        return org_from_host(indicated_host(self.request))

    def _assert_peer_binding(self, username: str) -> None:  # REQ-1228
        """Bind the TLS client certificate to the startup packet's user, when configured.

        A plaintext connection has no peer certificate to inspect; ``resolve_client_auth`` returns
        None there because mTLS is only wired onto the context when a CA is configured, and the
        binding check is then a no-op. The socket is the wrapped one — ``handle_startup`` replaced
        ``self.request`` during the SSLRequest exchange.
        """
        from provisa.security.mtls import assert_principal_binding, resolve_client_auth

        auth = resolve_client_auth(
            "PROVISA_PGWIRE_CLIENT_CA",
            "PROVISA_PGWIRE_MTLS_MODE",
            "PROVISA_PGWIRE_MTLS_BIND_PRINCIPAL",
        )
        if auth is None or not auth.bind_principal:
            return
        peer_cert = self.request.getpeercert() if isinstance(self.request, ssl.SSLSocket) else None
        assert_principal_binding(auth, peer_cert, username)

    def _build_provider(self, _state, auth_config: dict):  # REQ-124
        """The configured AuthProvider, or None after answering the client with FATAL.

        A provider that cannot be constructed — an unknown name, a missing signing key — can
        authenticate nobody. The client is told so on the wire; dropping the connection with an
        unhandled exception would leave it guessing.
        """
        from provisa.auth.wiring import build_auth_provider

        try:
            return build_auth_provider(auth_config, admin_pool=getattr(_state, "admin_db", None))
        except ValueError as exc:
            self._send_pg_error("FATAL", "28P01", f"pgwire auth provider unavailable: {exc}")
            return None

    def _validate_credential(  # REQ-124, REQ-890, REQ-1263
        self, auth_provider, provider_name: str, username: str, password: str
    ):
        """Validate the startup credential against the provider, or None.

        pgwire carries no scheme field — the startup packet holds a username and one cleartext
        secret — so the presentation is decided once, from what the secret is. A personal access
        token names itself by prefix and is a bearer credential (REQ-1263); a bearer/JWT provider
        is told to expect a token in the password field (REQ-890); everything else is a password,
        presented as ``basic``. One decision, one validator: a credential the chosen validator
        refuses is not retried against another, which would turn one rejection into a second guess.

        Validators run on this connection's loop (REQ-1882); the PAT store and DB-backed providers
        resolve their loop-bound handles per loop.
        """
        from provisa.auth.throttle import throttled

        scheme, token, validator = sign_in_validator(
            auth_provider, provider_name, username, password
        )
        if validator is None:
            return None
        # REQ-1393: the startup packet names the account, so failed guesses count against it here
        # and on every other surface alike. LockedOut propagates — the caller answers 28000.
        attempt = throttled(validator, token, principal=username if scheme == "basic" else None)
        from provisa.core.connection_loop import run_on_connection_loop

        try:
            return run_on_connection_loop(attempt, timeout=60)
        except (ValueError, jwt.PyJWTError):
            return None

    def _complete_auth(  # REQ-273, REQ-551, REQ-890, REQ-1266
        self, ctx: BVContext, identity, auth_config: dict
    ) -> None:
        """Map the validated identity to a role, bind its org, and admit the connection."""
        if not auth_config.get("default_role"):
            # No admin default: an identity matching no mapping rule is refused, not escalated
            # onto whatever role the deployment happens to have named first.
            raise RuntimeError("pgwire auth requires auth.default_role to be configured")
        # REQ-1266: bind the session to the identity's org (multitenant) so its queries route to that
        # org's data-plane runtime. Resolution + build run on this connection's loop (REQ-1882); an
        # unresolvable principal fails the connection rather than silently landing on the default.
        import provisa.pgwire.server as _m

        _state = _m.state
        if _state is None:
            from provisa.api.app import state as _state  # type: ignore[assignment]
        from provisa.api.env_routing import EnvironmentRefused
        from provisa.api.org_resolve import OrgResolutionError

        from provisa.core.connection_loop import run_on_connection_loop

        # REQ-1503, REQ-1596: the environment too, by the rule HTTP serves a request naming none.
        # A single-tenant deployment reads no org request: nothing names its one org (REQ-1235).
        multitenant = getattr(_state, "multitenancy", False)
        try:
            ctx.session.org_id, ctx.session.env = run_on_connection_loop(  # type: ignore[attr-defined]
                _resolve_and_build_org(
                    _state,
                    identity,
                    self._requested_org() if multitenant else None,
                    ctx.params.get("database"),
                    cast(ProvisaSession, ctx.session).standing,
                ),
                timeout=60,
            )
        except OrgResolutionError as exc:
            self._send_pg_error("FATAL", "28000", f"org selection failed: {exc}")
            return
        except EnvironmentRefused as exc:
            self._send_pg_error("FATAL", "28000", f"environment selection failed: {exc}")
            return
        # REQ-1452: attribute this connection's writes from here on.
        self._meter.bind_org(getattr(ctx.session, "org_id", None))
        from provisa.core.connection_loop import run_on_connection_loop
        from provisa.security import role_probe

        # REQ-2076: an IdP-signed principal whose token access to the org is suspended.
        if run_on_connection_loop(
            role_probe.suspended(identity, getattr(ctx.session, "org_id", None), "pgwire")
        ):
            self._send_pg_error("FATAL", "42501", role_probe.NOT_PERMITTED)
            return
        try:
            requested = requested_role(ctx.params)
        except PermissionError as exc:
            self._send_pg_error("FATAL", "28000", str(exc))
            return
        from provisa.auth.access_watch import Unconfirmed
        from provisa.auth.held_assignments import sign_in
        from provisa.security.meta_role import RoleNotHeld

        session = cast(ProvisaSession, ctx.session)
        try:
            serving = session.serving()
            if session.standing is not None and serving is not None:
                session.standing.in_org(*serving)
            # The role the sign-in acts as and the roles it may name, as every transport reads
            # them, in the session's org and the environment it is served by (REQ-1602).
            # REQ-1263: a personal access token's are its scopes its owner still holds; with none
            # it is refused.
            holds = run_on_connection_loop(
                _run_with_org(session, sign_in(_state, identity, session.org_id))
            )
        except Unconfirmed as exc:
            self._send_pg_error("FATAL", _CANNOT_CONNECT_NOW, str(exc))
            return
        except PermissionError as exc:
            self._send_pg_error("FATAL", "42501", str(exc))
            return
        if session.standing is not None:
            session.standing.presented(identity)
            session.standing.until(holds)
        session.named_roles = requested
        session.held_roles = tuple(holds.may_name)
        try:
            acting = _acting(_state, session.serving(), identity, holds, requested)
        except RoleNotHeld as refused:
            # REQ-2076: a security event; the connection ends with nothing said of the role.
            peer = getattr(self, "client_address", None)
            run_on_connection_loop(
                role_probe.record(
                    role_probe.probe_of(
                        identity,
                        refused,
                        org_id=session.org_id,
                        transport="pgwire",
                        endpoint="startup",
                        client=None if peer is None else str(peer[0]),
                    )
                )
            )
            self._send_pg_error("FATAL", "42501", role_probe.NOT_PERMITTED)
            return
        except PermissionError as exc:
            self._send_pg_error("FATAL", "28000", str(exc))
            return
        session.act_as(*acting)
        session.user_id = identity.user_id  # REQ-074
        session.identity = identity
        self.send_authentication_ok()
        self.handle_post_auth(ctx)

    def _cursor_command(self, ctx: BVContext, kind: int, name: str) -> str | None:
        """The DECLARE, CLOSE or MOVE a statement or portal holds, which has no rows to describe and
        runs as the simple Query's does (REQ-1862, REQ-2167); None for any other statement."""
        if kind == ord("P"):
            if name not in ctx.portals:
                return None
            name = ctx.portals[name][0]
        sql = ctx.stmts.get(name, ("",))[0]
        # REQ-913: client-utility -- a cursor command (DECLARE, FETCH, MOVE, CLOSE) read once as text
        if _DECLARE_CURSOR_RE.match(sql) or _CLOSE_CURSOR_RE.match(sql) or _MOVE_RE.match(sql):
            return sql
        return None

    def handle_describe(self, ctx: BVContext, payload: bytes) -> None:
        from provisa.compiler.sql_rewrite import holds_no_statement

        if not self._admitted(ctx):
            return
        ba = bytearray(payload)
        if self._cursor_command(ctx, ba[0], ba[1 : len(ba) - 1].decode("utf-8")) is not None:
            if ba[0] == ord("S"):
                self.send_parameter_description([])
            self.send_no_data()
            return
        if ba[0] == ord("P"):
            portal = ba[1 : len(ba) - 1].decode("utf-8")
            if not self._fetchable(ctx, portal):
                return
            stmt_name = ctx.portals.get(portal, (None,))[0] if portal in ctx.portals else None
            # REQ-2167: a statement holding only comments (Grafana's ``-- ping``) is described
            # as PostgreSQL's empty query, not run: its Execute answers EmptyQueryResponse.
            if stmt_name is not None and holds_no_statement(ctx.stmts.get(stmt_name, ("x",))[0]):
                self.send_no_data()
                return
        elif ba[0] == ord("S"):
            stmt = ba[1 : len(ba) - 1].decode("utf-8")
            if stmt not in ctx.stmts:
                self.send_error(UnknownStatement(stmt), ctx)
                return
            sql = ctx.stmts[stmt][0]
            if holds_no_statement(sql):
                self.send_parameter_description([])
                self.send_no_data()
                return
            from provisa.pgwire.parameters import (
                placeholder_numbers,
                placeholder_oids,
                resolved_oids,
            )

            statement = cast(ProvisaSession, ctx.session)._arrived(sql)
            # Kept per text: each request's Parse is a new read, and a repeat (a response-cache
            # hit included, REQ-1897) is not parsed again here.
            indices = placeholder_numbers(statement)
            stored_oids = ctx.stmts[stmt][1]
            if "typeinfo_tree" in sql.lower() and indices:
                param_oids = [1028]
            elif "set_config" in sql.lower() and indices:
                param_oids = [25] * len(indices)
            else:
                if stored_oids:
                    param_oids = stored_oids
                else:
                    param_oids = placeholder_oids(statement)
            # Update stored param_oids so describe_statement substitutes example values
            # instead of executing the SQL with unresolved $N placeholders.
            ctx.stmts[stmt] = (sql, param_oids)
            try:
                query_result = ctx.describe_statement(stmt)
            except Exception as e:
                self.send_error(e, ctx)
                return
            try:
                if not stored_oids:
                    # What only the statement's description says of an uncast parameter.
                    param_oids = resolved_oids(
                        param_oids,
                        getattr(query_result, "parameter_types", {}),
                        _described_oid,
                        TYPE_OIDS,
                    )
                    ctx.stmts[stmt] = (sql, param_oids)
                self.send_parameter_description(param_oids)
                if query_result.has_results():
                    self.send_row_description(query_result)
                else:
                    self.send_no_data()
            finally:
                # describe_statement HOLDS a parameterless statement's result for the Execute of
                # the Bind that follows (vendor buenavista add_portal), so it runs once; that held
                # result is closed by the context when used, replaced or dropped. Anything it does
                # not hold (a statement with parameters, a non-row result) is closed here —
                # asyncpg's prepare flow otherwise leaked one live cursor/source connection per
                # query (same leak class as the portal-describe one fixed in close_portal).
                if not ctx.holds_described(query_result):
                    closer = getattr(query_result, "close", None)
                    if closer is not None:
                        closer()
            return
        with self._portal_open(
            ctx, ba[1 : len(ba) - 1].decode("utf-8") if ba[0] == ord("P") else None
        ):
            super().handle_describe(ctx, payload)

    @contextlib.contextmanager
    def _portal_open(self, ctx: BVContext, portal: str | None):
        """While a portal's statement runs, the session lists it as pg_cursors does (REQ-2167)."""
        session = self._session
        if portal is None or session is None or portal not in ctx.portals:
            yield
            return
        stmt, _params, formats = ctx.portals[portal]
        sql = ctx.stmts.get(stmt, ("",))[0]
        bound = session.portal_bound.get(portal, datetime.datetime.now(datetime.timezone.utc))
        session.open_portal = (portal, sql, bool(formats) and all(f == 1 for f in formats), bound)
        try:
            yield
        finally:
            session.open_portal = None

    def _fetchable(self, ctx: BVContext, portal: str) -> bool:
        """Whether ``portal``, asked for by a message just admitted, may be read: its rows are then
        this cycle's request. One that ended with the roles it was read as is answered so."""
        session = cast(ProvisaSession, ctx.session)
        if portal in session.ended_portals:
            self.send_error(_ResultEnded("portal", portal), ctx)
            return False
        session.cycle_portals.add(portal)
        return True

    def handle_execute(self, ctx: BVContext, payload: bytes) -> None:
        from provisa.compiler.sql_rewrite import holds_no_statement

        ba = bytearray(payload)
        portal_idx = ba.index(0)
        portal = ba[:portal_idx].decode("utf-8")
        running = cast(ProvisaSession, ctx.session).cycle_portals
        if portal in ctx.result_cache and portal in running:
            # The next rows of a request still running, which finishes as it began (REQ-2404). Its
            # Sync ends it: rows asked for after that are a new request.
            self._open_request()
        elif not self._admitted(ctx) or not self._fetchable(ctx, portal):
            return
        stmt_name = ctx.portals.get(portal, (None,))[0] if portal in ctx.portals else None
        if stmt_name is not None and holds_no_statement(ctx.stmts.get(stmt_name, ("x",))[0]):
            self.wfile.write(struct.pack("!ci", ServerResponse.EMPTY_QUERY_RESPONSE, 4))
            return
        command = self._cursor_command(ctx, ord("P"), portal)
        if command is not None:
            if ctx.has_error:
                return
            if _DECLARE_CURSOR_RE.match(command):
                self._handle_declare_cursor(ctx, command)
            elif _CLOSE_CURSOR_RE.match(command):
                self._handle_close_cursor(ctx, command)
            else:
                self._handle_fetch_move(ctx, command)
            return
        try:
            with self._portal_open(ctx, portal):
                super().handle_execute(ctx, payload)
        except TimeoutError as exc:
            # REQ-1905: the deadline passed while rows were being sent. The statement ends with
            # an ErrorResponse and the rest of the cycle is skipped up to its Sync.
            timed_out = self._timed_out(exc)
            if timed_out is None:
                raise
            self._send_request_timeout(timed_out)
            ctx.mark_error()
        except PostgresError as exc:  # REQ-2171: rows that cannot be written in the session's zone
            self.send_error(exc, ctx)
        except _SourceFailed as exc:  # an engine error met as the rows were read
            self.send_error(exc.__cause__, ctx)

    def handle_query(self, ctx: BVContext, payload: bytes) -> None:
        if not self._admitted(ctx):
            self.send_ready_for_query(ctx)
            return
        from provisa.compiler.sql_rewrite import split_sql_statements

        decoded = payload.decode("utf-8").rstrip("\x00")

        # Statement-aware split: a ';' inside a string literal / comment / dollar-quote must NOT
        # mis-split, so governance and execution see identical statement boundaries (no parser
        # differential — replaces the old naive decoded.split(';')).
        stmts = split_sql_statements(decoded)
        if not stmts:
            self.wfile.write(struct.pack("!ci", ServerResponse.EMPTY_QUERY_RESPONSE, 4))
            self.send_ready_for_query(ctx)
            return

        # REQ-1266: bind the session's org on this worker thread so the DDL/COPY handlers' sync
        # state.X reads route to its runtime (SELECT re-binds inside execute_sql; nesting is safe).
        _serving = cast(ProvisaSession, ctx.session).serving()
        _org_token = None
        if _serving is not None:
            from provisa.core.request_context import set_serving

            _org_token = set_serving(*_serving)
        try:
            self._process_query_stmts(ctx, stmts)
        except TimeoutError as exc:
            # REQ-1905: the deadline passed while rows were being sent — the Query ends with an
            # ErrorResponse and ReadyForQuery, as any failed statement does.
            timed_out = self._timed_out(exc)
            if timed_out is None:
                raise
            self._send_request_timeout(timed_out)
            self.send_ready_for_query(ctx)
        except PostgresError as exc:  # REQ-2171: rows that cannot be written in the session's zone
            self.send_error(exc, ctx)
            self.send_ready_for_query(ctx)
        except _SourceFailed as exc:  # an engine error met as the rows were read
            self.send_error(exc.__cause__, ctx)
            self.send_ready_for_query(ctx)
        finally:
            if _org_token is not None:
                from provisa.core.request_context import reset_serving

                reset_serving(_org_token)

    def _handle_declare_cursor(self, ctx: BVContext, stmt: str) -> None:  # REQ-1862
        """DECLARE name [...] CURSOR [...] FOR <select> — runs the SELECT through the normal
        governed pipeline (``ctx.execute_sql``, same as any SELECT), and stores its lazy row
        generator on the session for FETCH/MOVE/CLOSE to consume."""
        from provisa.api import property_graphs
        from provisa.compiler.definitions import (
            DefinitionNotAvailable,
            definition_kind,
            definition_refusal,
        )

        # REQ-913: client-utility -- a cursor command (DECLARE, FETCH, MOVE, CLOSE) read once as text
        m = _DECLARE_CURSOR_RE.match(stmt)
        assert m is not None  # caller only dispatches here on a match
        name = _normalize_cursor_name(m.group("name"))
        inner_sql = m.group("sql") or ""
        refused = _cursor_body_refusal(inner_sql)
        if refused is not None:
            self._send_pg_error("ERROR", "42601", refused)
            ctx.mark_error()
            return
        # PostgreSQL cursors are NO SCROLL (forward-only) unless SCROLL is given explicitly —
        # thread that through so _cursor_move can bound memory for the (overwhelmingly common)
        # forward-only case instead of buffering every row forever (REQ-1862 amendment 2026-09-25).
        scroll_kw = m.group("scroll")
        # REQ-913: client-utility -- a cursor command (DECLARE, FETCH, MOVE, CLOSE) read once as text
        scrollable = scroll_kw is not None and not re.match(
            r"NO\s+SCROLL", scroll_kw, re.IGNORECASE
        )
        try:
            graph = property_graphs.statement_of(ClientStatement(inner_sql))
            if graph is not None:  # REQ-2515: a change of the model is no query either
                raise DefinitionNotAvailable(str(definition_kind(graph)))
            # ctx.execute_sql is typed to buenavista's base QueryResult, but every path through
            # ProvisaSession.execute_sql (the sole session implementation reachable here) returns
            # a ProvisaQueryResult — the only one that implements close().
            query_result: ProvisaQueryResult = ctx.execute_sql(inner_sql)  # type: ignore[assignment]
            cursors = ctx.session.cursors  # type: ignore[attr-defined]
            existing = cursors.pop(name, None)
            if existing is not None:
                existing.query_result.close()  # re-DECLARE of an open name replaces it
            data = query_result.data()
            # REQ-913: client-utility -- a cursor command (DECLARE, FETCH, MOVE, CLOSE) read once as text
            cursors[name] = _CursorState(
                name=name,
                query_result=query_result,
                source=data.take(),
                buffer=_RowBuffer(data.raw, data.rows),
                scrollable=scrollable,
                statement=stmt,
                holdable=re.search(r"\bWITH\s+HOLD\b", stmt, re.IGNORECASE) is not None,
                binary=re.search(r"\bBINARY\b", stmt.split("CURSOR")[0], re.IGNORECASE) is not None,
                created=datetime.datetime.now(datetime.timezone.utc),
            )
            ctx.session.ended_cursors.discard(name)  # type: ignore[attr-defined]
            self.send_command_complete("DECLARE CURSOR\x00")
        except PermissionError as exc:
            self._send_pg_error("ERROR", "42501", str(exc))
            ctx.mark_error()
        except Exception as exc:
            refusal = definition_refusal(exc)
            if isinstance(refusal, DefinitionNotAvailable):
                # PostgreSQL's DECLARE takes a query: a definition there is a syntax error.
                self._send_pg_error("ERROR", "42601", _near_first_word(inner_sql))
            elif refusal is not None:
                self._send_pg_error("ERROR", "0A000", str(refusal))
            else:
                self._send_pg_error("ERROR", "42601", str(exc))
            ctx.mark_error()

    def _handle_fetch_move(self, ctx: BVContext, stmt: str) -> None:  # REQ-1862
        """FETCH [...] FROM cursor / MOVE [...] FROM cursor — advances the named cursor and, for
        FETCH, sends the rows it passed over as a normal RowDescription/DataRow pair."""
        # REQ-913: client-utility -- a cursor command (DECLARE, FETCH, MOVE, CLOSE) read once as text
        is_fetch = _FETCH_RE.match(stmt) is not None
        keyword = "FETCH" if is_fetch else "MOVE"
        try:
            direction, raw_name, count = _parse_cursor_nav(stmt, keyword)
            name = _normalize_cursor_name(raw_name)
            cs = ctx.session.cursors.get(name)  # type: ignore[attr-defined]
            if name in ctx.session.ended_cursors:  # type: ignore[attr-defined]
                self.send_error(_ResultEnded("cursor", name), ctx)
                return
            if cs is None:
                raise LookupError(f'cursor "{name}" does not exist')
            fetched = _cursor_move(cs, direction, count)
        except LookupError as exc:
            self._send_pg_error("ERROR", "34000", str(exc))
            ctx.mark_error()
            return
        except _CursorNotScrollableError as exc:
            # 55000 = object_not_in_prerequisite_state, PostgreSQL's SQLSTATE for exactly this
            # (backward/absolute FETCH against a NO SCROLL cursor).
            self._send_pg_error("ERROR", "55000", str(exc))
            ctx.mark_error()
            return
        except Exception as exc:
            self._send_pg_error("ERROR", "42601", str(exc))
            ctx.mark_error()
            return
        if is_fetch:
            result = _CursorRowsResult(cs, fetched)
            try:
                self.send_row_description(result)
                self.send_data_rows(result)
            finally:
                _read_out(cs)
            self.send_command_complete(f"FETCH {_fetched_rows(fetched)}\x00")
        else:
            _read_out(cs)
            self.send_command_complete(f"MOVE {_fetched_rows(fetched)}\x00")

    def _handle_close_cursor(self, ctx: BVContext, stmt: str) -> None:  # REQ-1862
        """CLOSE cursor | CLOSE ALL — releases the underlying stream(s) and forgets the name(s)."""
        # REQ-913: client-utility -- a cursor command (DECLARE, FETCH, MOVE, CLOSE) read once as text
        m = _CLOSE_CURSOR_RE.match(stmt)
        assert m is not None  # caller only dispatches here on a match
        raw_name = m.group("name")
        cursors = ctx.session.cursors  # type: ignore[attr-defined]
        ended = ctx.session.ended_cursors  # type: ignore[attr-defined]
        try:
            if raw_name.upper() == "ALL":
                ended.clear()
                for cs in cursors.values():
                    cs.query_result.close()
                cursors.clear()
            else:
                ended.discard(_normalize_cursor_name(raw_name))
                cs = cursors.pop(_normalize_cursor_name(raw_name), None)
                if cs is not None:
                    cs.query_result.close()
            self.send_command_complete("CLOSE CURSOR\x00")
        except Exception as exc:
            self._send_pg_error("ERROR", "58000", str(exc))
            ctx.mark_error()

    def _run_do_block(self, ctx: BVContext, stmt: str) -> None:
        """A DO block of RAISE statements (``do_block``): each RAISE below EXCEPTION sent as a
        notice at its level (SQLSTATE 00000, as PL/pgSQL raises it), an EXCEPTION as the error
        that ends the block (P0001)."""
        from provisa.compiler.definitions import NotAvailableHere
        from provisa.pgwire.do_block import raised

        try:
            for r in raised(stmt):
                if r.level == "EXCEPTION":
                    self._send_pg_error("ERROR", "P0001", r.message)
                    ctx.mark_error()
                    return
                self._send_pg_notice(r.message, severity=r.level, sqlstate="00000")
        except NotAvailableHere as exc:
            self._send_pg_error("ERROR", "0A000", str(exc))
            ctx.mark_error()
            return
        except ValueError as exc:
            self._send_pg_error("ERROR", "P0001", str(exc))
            ctx.mark_error()
            return
        self.send_command_complete("DO\x00")

    def _copied(self, copy: Callable[[], int]) -> int:
        """The rows of ``copy``, its statement recorded with what it sent (REQ-1174)."""
        with answering(Answer()) as answer:
            before = self._meter.sent
            rows = copy()
            answer.sent(self._meter.sent - before)
        return rows

    def _process_query_stmts(self, ctx: BVContext, stmts: list[str]) -> None:
        for stmt in stmts:
            from provisa.pgwire.do_block import is_do_block

            if is_do_block(stmt):
                self._run_do_block(ctx, stmt)
                if ctx.has_error:
                    break
                continue
            # REQ-913: client-utility -- COPY and the cursor commands are told apart as commands, once
            if _COPY_RE.match(stmt):
                from provisa.compiler.definitions import NotAvailableHere
                from provisa.pgwire.copy_handler import CopyHandler

                try:
                    ctx.session.bind_role()  # type: ignore[attr-defined]
                    # As every statement of the session: its org and its temporary tables bound.
                    nrows = cast(ProvisaSession, ctx.session)._with_org(
                        lambda: self._copied(
                            lambda: CopyHandler(self).handle(ctx, stmt)  # type: ignore[arg-type]
                        )
                    )
                    self.send_command_complete(f"COPY {nrows}\x00")
                except PermissionError as exc:
                    self._send_pg_error("ERROR", "42501", str(exc))
                    ctx.mark_error()
                except NotAvailableHere as exc:
                    self._send_pg_error("ERROR", "0A000", str(exc))
                    ctx.mark_error()
                except Exception as exc:
                    self._send_pg_error("ERROR", _sqlstate_of(exc), str(exc))
                    ctx.mark_error()
                break
            # A statement that defines a relation (CREATE TABLE [AS], CREATE VIEW, ALTER, DROP …)
            # has no handler of its own here: it goes to the pipeline like any statement, which
            # refuses it (provisa/compiler/definitions.py) — answered 0A000 by send_error below.
            # REQ-913: client-utility -- COPY and the cursor commands are told apart as commands, once
            if _DECLARE_CURSOR_RE.match(stmt):
                self._handle_declare_cursor(ctx, stmt)
                break
            # REQ-913: client-utility -- COPY and the cursor commands are told apart as commands, once
            if _FETCH_RE.match(stmt) or _MOVE_RE.match(stmt):
                self._handle_fetch_move(ctx, stmt)
                break
            # REQ-913: client-utility -- COPY and the cursor commands are told apart as commands, once
            if _CLOSE_CURSOR_RE.match(stmt):
                self._handle_close_cursor(ctx, stmt)
                break
            try:
                from buenavista.core import Extension

                if req := Extension.check_json(stmt):
                    method = req.get("method")
                    extension = self.server.extensions.get(method)  # type: ignore[attr-defined]
                    if not extension:
                        raise Exception("Unknown method: " + str(method))
                    query_result = extension.apply(req.get("params"), ctx.session)
                else:
                    # The simple protocol answers every column in text: its result format is format
                    # 0, stated, so a Postgres source's own DataRows are forwarded as they are on
                    # an Execute that asks for text (REQ-1863), not decoded and encoded again.
                    query_result = ctx.execute_sql(stmt, None, [0])
            except PermissionError as exc:
                self._send_pg_error("ERROR", "42501", str(exc))
                ctx.mark_error()
                break
            except Exception as exc:
                self.send_error(exc, ctx)
                break

            if not query_result:
                raise Exception("No query result for: " + stmt)

            if query_result.has_results():
                self.send_row_description(query_result)
                row_count = self.send_data_rows(query_result)
                # The CommandComplete tag of a read: its verb and its row count.
                self.send_command_complete(" ".join(("SELECT", str(row_count))) + "\x00")
            else:
                status = query_result.status()
                self.send_command_complete(f"{status}\x00")

        self.send_ready_for_query(ctx)


class ProvisaServer(BuenaVistaServer):  # REQ-001, REQ-266
    allow_reuse_address = True

    def server_bind(self) -> None:
        # REQ-1900: allow_reuse_address (SO_REUSEADDR) only permits a quick rebind after this
        # socket closes -- it does NOT let two processes listen on the same port at once
        # (confirmed live: a second socketserver process still fails with "Address already in
        # use" with only allow_reuse_address set). SO_REUSEPORT is the option that actually
        # allows concurrent listeners, with the kernel load-balancing new connections between
        # them -- confirmed live the same way. Needed so multiple uvicorn `--workers N` processes
        # can each run their own pgwire listener on the same port instead of all but one crashing
        # on startup.
        import socket as _socket

        self.socket.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEPORT, 1)
        super().server_bind()

    def __init__(
        self,
        server_address: tuple[str, int],
        conn: ProvisaConnection,
        ssl_ctx: ssl.SSLContext | None = None,
        handler: type["ProvisaHandler"] | None = None,
    ) -> None:
        socketserver.ThreadingTCPServer.__init__(self, server_address, handler or ProvisaHandler)  # type: ignore[arg-type]
        self.conn = conn
        self.rewriter = None
        self.extensions: dict = {}
        self.ctxts: dict = conn.peers
        self.auth = None
        self.ssl_ctx = ssl_ctx

    def verify_request(self, request, client_address) -> bool:
        del request, client_address
        return True


def _log_statement_failure(what: str, sql: str, exc: Exception) -> None:
    """Log a statement that did not complete. A REFUSAL is the answer the statement gets, not a
    fault of the server: a 4xx ``ApiError`` (a role without the right, a withdrawn table, an unbound
    source) is one line at INFO, without a traceback, as a ``PermissionError`` refusal already
    was (not logged at all). Anything else is unexpected and keeps its traceback."""
    from provisa.api.errors import ApiError

    if isinstance(exc, ApiError) and exc.status_code < 500:
        log.info("[PGWIRE] %s refused sql=%r: %s", what, sql[:300], exc.detail)
        return
    log.warning("[PGWIRE] %s EXCEPTION sql=%r", what, sql[:300], exc_info=exc)


def stop_pgwire_server(server: ProvisaServer) -> None:
    """Stop accepting pgwire connections: end the accept loop, then close the listening socket.

    ``shutdown()`` sets the loop's flag and returns once ``serve_forever`` has (it looks every half
    second), so the socket is closed with no thread in ``accept()`` on it. NOT ``server_close()``:
    on a threading server that also waits for every connection's thread, and a connection already
    accepted is the client's to end -- its request runs to its own deadline."""
    server.shutdown()
    server.socket.close()


def start_pgwire_server(  # REQ-527
    host: str,
    port: int,
    ssl_ctx: ssl.SSLContext | None,
) -> ProvisaServer:
    """Start the pgwire server in a daemon thread. Returns the server instance.

    Each TCP connection is served on its own thread with its own event loop (REQ-1882)."""
    conn = ProvisaConnection()
    server = ProvisaServer((host, port), conn, ssl_ctx=ssl_ctx)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    log.info("[PGWIRE] listening on %s:%d (TLS=%s)", host, port, ssl_ctx is not None)
    return server
