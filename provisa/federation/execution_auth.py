# Copyright (c) 2026 Kenneth Stott
# Canary: f1a2b3c4-d5e6-7890-1234-56789abcdef0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Authorization required for every EngineRuntime engine call (REQ-1760, REQ-2302).

No caller may run a statement on an engine terminal with no accountability — not even an
internal/privileged one. Every call names what authorizes it, checked against a DIFFERENT test
depending on the type. There is no fourth path: a call that names none is refused.

  - GovernedPlanAuth: a query response. Re-checks the SAME pipeline stamp
    require_governed_plan (REQ-1176) already verified upstream of a _Plan-based call —
    execute_engine itself never trusts a caller's self-report, even one that already
    passed the Plan-level gate.
  - SystemAuth: the system's own internal work (MV refresh, cache warming, replication) — the
    Trusted Subsystem pattern: the system authenticates as itself, not as an impersonated
    user. Proven by a token minted only at genuine internal call sites (mint_system_token),
    never by request-handling code, and pinned to one statement: the SQL executed must be
    `expected_sql` exactly, so a system token can never be reused to run a different query
    than the one it was minted for. A view's refresh builds its statements from its registered
    definition only (mv.refresh), so "privileged" means "runs exactly what was registered,"
    not "runs anything" (REQ-1756 makes refresh privileged by design).
  - CatalogReadAuth: a read of the engine's catalog (a source's schemas, tables, columns and
    keys). Proven by a minted token, and the statement itself is checked: a SHOW or DESCRIBE, or
    a query whose every table is a catalog object, never a table a role's data rights gate.

Where the physical target itself has native row-security enforcement (e.g. Postgres RLS/
BYPASSRLS), that is a second, useful layer — but most sources here (NoSQL connectors,
API-based sources, JDBC-via-driver sources) have no such feature, so this module is the
one mechanism that generalizes across every target.
"""

from __future__ import annotations

import secrets
import threading
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Union

from sqlglot import exp

from provisa.transpiler.sqlglot_nodes import ExecuteImmediate, RoutinesHead, Statement

if TYPE_CHECKING:
    from provisa.api.org_runtime import SourcesRead
    from provisa.federation.file_locks import ReadersWriterGate
    from provisa.executor.result import QueryResult, ResultStream
    from provisa.transpiler.bind_style import BoundStatement

_ISSUED_SYSTEM_TOKENS: deque[str] = deque(maxlen=4096)
_ISSUED_SYSTEM_SET: set[str] = set()
# The ring's evict-then-append spans two containers; system jobs mint from the process loop and
# from worker threads alike (REQ-1882, amended 2026-09-29), so the update is serialized.
_SYSTEM_TOKEN_LOCK = threading.Lock()


def mint_system_token() -> str:
    """Issue a token proving the SYSTEM ITSELF — not a caller impersonating it — is
    making this call. Call this only from genuine internal call sites (a scheduled
    job, MV refresh, cache warming, catalog introspection), never from request-handling
    code reachable by an external caller."""
    token = secrets.token_hex(32)
    with _SYSTEM_TOKEN_LOCK:
        if len(_ISSUED_SYSTEM_TOKENS) == _ISSUED_SYSTEM_TOKENS.maxlen:
            _ISSUED_SYSTEM_SET.discard(_ISSUED_SYSTEM_TOKENS[0])
        _ISSUED_SYSTEM_TOKENS.append(token)
        _ISSUED_SYSTEM_SET.add(token)
    return token


def _system_token_is_valid(token: str) -> bool:
    return bool(token) and token in _ISSUED_SYSTEM_SET


@dataclass(frozen=True)
class GovernedPlanAuth:
    """A query response already verified by require_governed_plan (REQ-1176)."""

    stamp: str
    # REQ-1914: the sources the plan reads, as the model it is governed by was read with them.
    # None for a plan minted under no model.
    sources_read: "SourcesRead | None" = None
    sources: frozenset[str] = frozenset()
    # Whether the statement is a write: once it has run, its outcome is told whatever moved.
    writes: bool = False


@dataclass(frozen=True)
class SystemAuth:
    """The system's own internal work. `reason` is a short human-readable purpose,
    recorded for audit/logging. `expected_sql` pins this token to exactly one statement, so a
    system token cannot be reused to run a different query than the one it was minted for."""

    token: str
    reason: str
    expected_sql: str


@dataclass(frozen=True)
class CatalogReadAuth:
    """A read of the engine's catalog (REQ-1760 (c), REQ-2302). `reason` is what the read is for.
    It needs no pinned text: the statement is verified to read catalog objects alone."""

    token: str
    reason: str


ExecutionAuthorization = Union[GovernedPlanAuth, SystemAuth, CatalogReadAuth]


def system_auth(reason: str, expected_sql: str) -> SystemAuth:
    """The system's own authorization for one engine call: a freshly minted token, with what the
    call is for and the one statement it runs. Only internal work (startup warm-up, replication,
    signals, scheduled jobs) and the admin handlers behind the proven admin gate use it."""
    return SystemAuth(token=mint_system_token(), reason=reason, expected_sql=expected_sql)


def catalog_read_auth(reason: str) -> CatalogReadAuth:
    """The authorization for one read of the engine's catalog: discovery, the store's table
    listing, and the admin handlers behind the proven admin gate use it."""
    return CatalogReadAuth(token=mint_system_token(), reason=reason)


async def run_as_system(
    engine: Any,
    tree: exp.Expr,
    reason: str,
    values: tuple[object, ...] = (),  # object-ok: the statement's bound values
) -> QueryResult:
    """Run the physical ``tree`` on ``engine`` (an ``EngineRuntime``) as the system's own work,
    its authorization pinned to the statement as written for the engine's driver with ``values``
    (``$1`` first)."""
    statement = engine.bound(tree, values)
    return await engine.execute_engine(statement, authorization=system_auth(reason, statement.text))


def run_as_system_sync(
    engine: Any, tree: exp.Expr, reason: str, *, session_hints: dict[str, str] | None = None
) -> ResultStream:
    """:func:`run_as_system` on the synchronous terminal."""
    statement = engine.bound(tree, ())
    return engine.execute_engine_sync(
        statement,
        session_hints=session_hints,
        authorization=system_auth(reason, statement.text),
    )


def read_as_system(engine: Any, tree: exp.Expr, reason: str) -> ResultStream:
    """:func:`run_as_system` on the engine-read terminal (``execute_engine_read``): the answer as
    the engine gave it, never in an Arrow client's types -- for a hand-off into a store of the
    engine's own kind, which reads those types back as they were."""
    statement = engine.bound(tree, ())
    return engine.execute_engine_read(
        statement, kept=False, authorization=system_auth(reason, statement.text)
    )


def stream_as_system(engine: Any, tree: exp.Expr, reason: str) -> Any:
    """:func:`run_as_system` on the Arrow stream terminal: ``(schema, RecordBatch generator)``."""
    statement = engine.bound(tree, ())
    return engine.execute_engine_stream(
        statement, authorization=system_auth(reason, statement.text)
    )


def plan_authorization(plan: Any) -> GovernedPlanAuth:
    """The authorization a governed plan carries: its pipeline stamp. A plan without one was not
    minted by the one pipeline and authorizes nothing."""
    stamp = getattr(plan, "stamp", None)
    if not stamp:
        raise PermissionError(
            "ungoverned plan rejected: no pipeline stamp — every executed plan is produced by the "
            "one governed pipeline (_govern_and_route / _govern_and_route_compiled)"
        )
    return GovernedPlanAuth(
        stamp, plan.sources_read, frozenset(plan.sources), writes=plan.writes_tables
    )


#: The schemas an engine keeps its catalog in; a relation in one describes tables, and holds no
#: row of any.
_CATALOG_SCHEMAS = frozenset({"information_schema", "pg_catalog"})


def _not_a_catalog_read(tree: exp.Expr | None) -> str | None:
    """Why the statement ``tree`` is not a read of catalog objects alone; None when it is one.

    A table named without a catalog schema is refused whatever it resolves to (a CTE's name
    included), and so is a function sqlglot does not know: either could reach a source's rows or
    change something, and no catalog read needs one."""
    while isinstance(tree, (ExecuteImmediate, Statement, RoutinesHead)):
        tree = tree.this  # Trino's writer nodes: the statement it runs is the one inside them
    if tree is None:
        return "it was not written from a tree"
    if isinstance(tree, exp.Show):
        return None
    if isinstance(tree, exp.Command) and tree.name.upper() == "SHOW":
        return None
    if isinstance(tree, exp.Describe) and isinstance(tree.this, exp.Table):
        return None
    if not isinstance(tree, exp.Query):
        return f"it is a {type(tree).__name__.upper()}, not a read"
    refused = tree.find(exp.DML, exp.DDL, exp.Command, exp.Into, exp.Lock, exp.Anonymous)
    if refused is not None:
        return f"it holds {refused.sql()}"
    tables = list(tree.find_all(exp.Table))
    if not tables:
        return "it reads no catalog object"
    for table in tables:
        if not isinstance(table.this, exp.Identifier) or table.db.lower() not in _CATALOG_SCHEMAS:
            return f"it reads {table.sql()}"
    return None


def refuse_moved(auth: ExecutionAuthorization | None) -> None:
    """Refuse a governed statement, as it is sent, a source whose connection has changed since the
    model it is governed by was read (REQ-1914), by what this worker holds in memory
    (``SourcesRead.refuse_shared``). The system's own work has no model."""
    if isinstance(auth, GovernedPlanAuth) and auth.sources_read is not None and auth.sources:
        auth.sources_read.refuse_shared(auth.sources)


def answer[T](result: T, auth: ExecutionAuthorization | None) -> T:
    """``result``, the engine's answer to a governed read, once :func:`refuse_moved` has been asked
    again: the engine finds where a source is between the statement's sending and the head of its
    answer. A result still to be drained is asked about as its first batch comes."""
    if not isinstance(auth, GovernedPlanAuth) or auth.writes:
        return result
    from provisa.executor.result import StreamingQueryResult

    if isinstance(result, StreamingQueryResult):
        result.ask_at_head(lambda: refuse_moved(auth))
    else:
        refuse_moved(auth)
    return result


#: REQ-1914: the governed write the engine call under way runs, asked again once its terminal holds
#: what no attach passes while it is held (:func:`asked_before_kept`).
_WRITING: ContextVar[GovernedPlanAuth | None] = ContextVar("provisa_governed_write", default=None)


def _no_write() -> None:
    """:func:`before_kept`'s answer for a call that runs no governed write: the system's own work
    has no model, and a read is asked at the head of its answer (:func:`answer`)."""


@contextmanager
def asked_before_kept(auth: ExecutionAuthorization | None) -> Iterator[None]:
    """The block an engine terminal runs ``auth``'s statement in. A governed write may wait in it
    (the attach walk of its sources, the engine's own connection) while a source it writes moves;
    once a terminal stops waiting and before the write's rows are kept, it asks
    :func:`refuse_moved` again through :func:`before_kept`."""
    if not isinstance(auth, GovernedPlanAuth) or not auth.writes:
        yield
        return
    token = _WRITING.set(auth)
    try:
        yield
    finally:
        _WRITING.reset(token)


def before_kept() -> Callable[[], None]:
    """What asks the governed write of the call under way (:func:`asked_before_kept`) again:
    :func:`refuse_moved` for it. Read on the call's own context; what it returns may be called on
    any thread."""
    auth = _WRITING.get()
    if auth is None:
        return _no_write
    return lambda: refuse_moved(auth)


def kept_write() -> Callable[[], None] | None:
    """:func:`before_kept` of a call that runs a governed write, None for one that runs none: an
    engine with its own pool holds its attach still for a write alone (REQ-1895)."""
    auth = _WRITING.get()
    if auth is None:
        return None
    return lambda: refuse_moved(auth)


@contextmanager
def write_held(gate: ReadersWriterGate, ask: Callable[[], None] | None) -> Iterator[None]:
    """REQ-1895: the block an engine runs a statement in once it has what it waited for (its
    pooled connection, its turn at the engine). A governed write (``ask``, :func:`kept_write`) is
    asked again here; no attach of this process moves (``gate``) until the block ends, and the
    worker records a move it takes up meanwhile only once the block has ended
    (``core.admitted_writes``), so no other worker moves what they share under it. A read holds
    nothing: it is asked at the head of its answer."""
    if ask is None:
        yield
        return
    from provisa.core import admitted_writes

    with gate.read(), admitted_writes.admitted():
        ask()
        yield


def answer_stream(batches: Iterator[Any], auth: ExecutionAuthorization | None) -> Iterator[Any]:
    """:func:`answer` for a terminal that gives its batches bare."""
    if not isinstance(auth, GovernedPlanAuth) or auth.writes:
        return batches
    from provisa.executor.result import AskedAtHead

    return AskedAtHead(batches, lambda: refuse_moved(auth))


def verify_governed_authorization(auth: ExecutionAuthorization | None) -> None:
    """Raise PermissionError unless ``auth`` is a governed plan's: for a terminal that runs a
    query response only (a result written to a file or an object store)."""
    if not isinstance(auth, GovernedPlanAuth):
        raise PermissionError(
            f"engine call refused: a query response needs its governed plan's stamp, not {auth!r}"
        )
    _verify_stamp(auth)


def _verify_stamp(auth: GovernedPlanAuth) -> None:
    from provisa.pgwire._pipeline import stamp_is_valid

    if not stamp_is_valid(auth.stamp):
        raise PermissionError(
            "execute_engine refused: invalid/missing governed-plan stamp — every "
            "query response must be produced by the one governed pipeline "
            "(_govern_and_route / _govern_and_route_compiled)"
        )


def verify_execution_authorization(
    auth: ExecutionAuthorization | None, statement: BoundStatement
) -> None:
    """Raise PermissionError unless ``auth`` legitimately authorizes executing ``statement``."""
    if auth is None:
        raise PermissionError(
            "execute_engine refused: no authorization — every engine call names what authorizes "
            "it: a governed plan's stamp, the system's own pinned statement, or a catalog read"
        )

    if isinstance(auth, GovernedPlanAuth):
        _verify_stamp(auth)
        return

    if isinstance(auth, SystemAuth):
        if not _system_token_is_valid(auth.token):
            raise PermissionError(
                "execute_engine refused: invalid/missing system authorization token — "
                "only a genuine internal call site may mint one"
            )
        if statement.text != auth.expected_sql:
            raise PermissionError(
                f"execute_engine refused: SQL does not match the authorized definition "
                f"for {auth.reason!r} — a system token cannot be reused to run a "
                "different query than the one it was minted for"
            )
        return

    if isinstance(auth, CatalogReadAuth):
        if not _system_token_is_valid(auth.token):
            raise PermissionError(
                "execute_engine refused: invalid/missing catalog-read token — "
                "only a genuine internal call site may mint one"
            )
        why = _not_a_catalog_read(statement.lowered)
        if why is not None:
            raise PermissionError(
                f"execute_engine refused: {auth.reason!r} is authorized to read the catalog "
                f"alone, and {why}"
            )
        return

    # Statically unreachable given ExecutionAuthorization's declared type, but Python does not
    # enforce type hints at runtime — a caller ignoring them must still be refused, not trusted.
    raise PermissionError(  # pyright: ignore[reportUnreachable]
        f"execute_engine refused: unrecognized authorization {auth!r}"
    )
