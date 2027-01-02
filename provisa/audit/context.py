# Copyright (c) 2026 Kenneth Stott
# Canary: 4a1d9b77-6c02-4e15-9f83-2d70bb4c5e91
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The acting principal an audit row is written for.

REQ-074/REQ-1386: ``query_audit_log`` records WHO ran a statement and over WHICH protocol. The one
query pipeline (:mod:`provisa.pgwire._pipeline`) is handed a role, never a user — every surface
authenticates its caller at its own boundary. This module is the single channel by which that
boundary hands the acting principal down to the pipeline, so the audit write lives in the pipeline
(one place, every surface) rather than being re-implemented per transport.

A context with no identity bound is a statement with no acting principal — startup seeding, schema
rebuilds, materialization refreshes. Those are not user queries and are not audited; the pipeline
checks :func:`current_audit_identity` for None and writes nothing. Every caller-facing surface
binds one, and the surface-coverage test asserts that.

A deployment with no auth provider authenticates nobody, but its requests are still requests:
every surface attributes them to :data:`ANONYMOUS_USER` (pgwire and Bolt to the principal name
the client supplied, when it supplied one), so a transport is audited with or without auth.

Work of Provisa's own that reads rows through the pipeline for no person binds a
:class:`SystemReader` instead (REQ-203): it is no acting principal, so nothing is audited for it,
and it is the name the approval hook is asked as.
"""

# Requirements: REQ-074, REQ-203, REQ-1386

from __future__ import annotations

import functools
from collections.abc import Callable, Coroutine, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any, ParamSpec, TypeVar

_P = ParamSpec("_P")
_T = TypeVar("_T")


@dataclass(frozen=True)
class AuditIdentity:
    """The authenticated caller behind the statements run in this context.

    user_id    the authenticated principal (audit log's ``user_id``)
    surface    the protocol the statement arrived on — the audit log's ``source``, which
               ``surface_mix``/``query_health`` group by (e.g. ``http``, ``pgwire``, ``flight``,
               ``grpc``, ``mcp``, ``bolt``)
    statement  the SQL text the client sent, where the surface governs a text it wrote from
               it; None where what is governed is what was sent
    exported_to  where the rows read are sent on to, for a read made to be exported (an address
               without its login): the row's ``enforced`` says it; None for every other read
    """

    user_id: str
    surface: str
    statement: str | None = None
    exported_to: str | None = None


# The principal an unauthenticated deployment's requests are attributed to — the ``anonymous``
# dev identity the HTTP auth middleware binds in its no-auth mode.
ANONYMOUS_USER = "anonymous"


class SystemReader(StrEnum):
    """Provisa's own readers: the name the approval hook is asked as where rows are read for no
    person (REQ-203). A policy may name each; docs/security.md lists them."""

    VIEW_REFRESH = "system:view-refresh"  # a view's stored rows, every reader's
    BUILD_CHECK = "system:build-check"  # what a check of a build's rows asks Provisa for
    LIVE_OUTPUT = "system:live-output"  # a live query's configured output, as its named role
    PROFILER = "system:profiler"  # a Data Profiler's scheduled run
    FAKE_CHECKS = "system:fake-checks"  # the scheduled checks of what fakes disclose
    MODEL_BUILD = "system:model-build"  # what a model build measures for its faked columns
    METADATA_EXPORT = "system:metadata-export"  # the scheduled publishes to a catalog
    DEMO_DATA = "system:demo-data"  # a demo template's profiles and generated data
    STARTUP = "system:startup"  # the read a worker makes of itself before it is ready


Reader = AuditIdentity | SystemReader


class ReaderNotNamed(RuntimeError):
    """Work that reads rows for nobody it names, where the approval hook must be told who asks."""


_current_identity: ContextVar[Reader | None] = ContextVar("provisa_audit_identity", default=None)


def set_audit_identity(identity: AuditIdentity) -> Token:
    """Bind the acting principal for this context. Returns a token for :func:`reset_audit_identity`."""
    return _current_identity.set(identity)


def reset_audit_identity(token: Token) -> None:
    _current_identity.reset(token)


def current_audit_identity() -> AuditIdentity | None:
    """The bound principal, or None when nothing user-initiated is running in this context."""
    reader = _current_identity.get()
    return reader if isinstance(reader, AuditIdentity) else None


def bound_reader() -> Reader | None:
    """Who the work running now reads as: a person, one of Provisa's own readers, or None where
    nothing has said. Taken where work on someone's behalf is handed to a thread or a schedule
    that does not carry this context, to bind there again (:func:`reader_scope`)."""
    return _current_identity.get()


def asking_user() -> str:
    """Who the approval hook is told asks (REQ-203): the authenticated principal, or the named
    :class:`SystemReader` of the server's own work, which no person asked for. Never a role: a
    policy that names users would judge it as one. Work nobody is named for is refused: asked as
    no one, it would lose what the policy holds for the person it is done for."""
    reader = _current_identity.get()
    name = reader.user_id if isinstance(reader, AuditIdentity) else reader
    if name is None or not name.strip():
        raise ReaderNotNamed(
            "the approval hook is not asked: the work reading here names neither the person it "
            "reads for nor a system reader (provisa.audit.context)"
        )
    return str(name)


@contextmanager
def reader_scope(reader: Reader | None) -> Iterator[None]:
    """Bind ``reader`` for the block, in place of whoever is bound around it."""
    token = _current_identity.set(reader)
    try:
        yield
    finally:
        _current_identity.reset(token)


def read_as(
    reader: SystemReader,
) -> Callable[[Callable[_P, Coroutine[Any, Any, _T]]], Callable[_P, Coroutine[Any, Any, _T]]]:
    """The decorated coroutine function runs as ``reader``, whoever started it."""

    def wrap(work: Callable[_P, Coroutine[Any, Any, _T]]) -> Callable[_P, Coroutine[Any, Any, _T]]:
        @functools.wraps(work)
        async def run(*args: _P.args, **kwargs: _P.kwargs) -> _T:
            with reader_scope(reader):
                return await work(*args, **kwargs)

        return run

    return wrap


@contextmanager
def exporting(surface: str, to: str) -> Iterator[None]:
    """The block reads, as whoever is bound, what is then sent ``to``: its rows and its denials
    are recorded under ``surface`` and name the destination."""
    person = current_audit_identity()
    if person is None:
        raise ReaderNotNamed(f"an export to {to} is read for nobody (provisa.audit.context)")
    with reader_scope(replace(person, surface=surface, exported_to=to)):
        yield


@contextmanager
def audit_identity_scope(user_id: str, surface: str):
    """Bind ``user_id``/``surface`` for the duration of the block."""
    token = _current_identity.set(AuditIdentity(user_id=user_id, surface=surface))
    try:
        yield
    finally:
        _current_identity.reset(token)


async def with_audit_identity(user_id: str, surface: str, coro, *, statement: str | None = None):
    """Await ``coro`` with the acting principal bound INSIDE it.

    Surfaces that govern on the main event loop from a worker thread (pgwire, Flight SQL, gRPC)
    submit via ``run_coroutine_threadsafe``, which does not carry ContextVars across the thread
    boundary — the identity set on the worker thread is invisible to the loop-side coroutine that
    calls :func:`provisa.audit.pipeline.begin_audit`. Wrapping the coroutine binds it where it runs.
    """
    identity = AuditIdentity(user_id=user_id, surface=surface, statement=statement)
    token = _current_identity.set(identity)
    try:
        return await coro
    finally:
        _current_identity.reset(token)


# ---------------------------------------------------------------------------------------------
# What a request's own terminal reports for its audit row.
#
# A surface that executes at its own terminal (``/data/graphql``) writes one row per REQUEST, and
# the facts that row needs — the route each field was answered by, the rows returned, whether a
# statement of the request already wrote a row of its own — are produced deeper in the call than
# the place the row is written. They are noted here, on an object bound for the request.
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class StatementRead:
    """What an audit row says a statement was answered from (``provisa.audit.provenance``)."""

    route_reason: str | None
    sources: frozenset[str]
    data_age: dict[str, Any] | None
    answered_in: str | None  # the one other region whose data answered; None: this node's


@dataclass
class RequestAudit:
    routes: list[str] = field(default_factory=list)
    rows: int = 0
    # What each audited statement of the request recorded, as it finished: a GraphQL field's, whose
    # own row says the same (REQ-1920).
    reads: list["StatementRead"] = field(default_factory=list)
    # Rows already written for statements this request ran (an action field's governed statement).
    statements_audited: int = 0
    # A statement of the request was refused, and its denial left to the request's own row
    # (REQ-1386), which names the tables it was refused (``refused_tables``) besides the document's.
    refusal_left: bool = False
    refused_tables: list[int] = field(default_factory=list)
    # REQ-203: a statement of the request was approved by a remembered answer of the approval
    # service, not by asking it.
    approval_remembered: bool = False

    def route(self) -> str | None:
        """The route the request was answered by; several, when its fields took different ones."""
        return ",".join(sorted(set(self.routes))) or None

    def read(self) -> "StatementRead | None":
        """What the request was answered from: its statements' route reasons, each once,
        every source any of them read, and how old their rows were. None: it ran none."""
        if not self.reads:
            return None
        from provisa.audit.provenance import merged_age

        regions = {r.answered_in for r in self.reads}
        return StatementRead(
            route_reason="; ".join(sorted({r.route_reason for r in self.reads if r.route_reason}))
            or None,
            sources=frozenset().union(*(r.sources for r in self.reads)),
            data_age=merged_age([r.data_age for r in self.reads]),
            # Another region's only when every statement read that one region's data.
            answered_in=regions.pop() if len(regions) == 1 else None,
        )


_current_request_audit: ContextVar[RequestAudit | None] = ContextVar(
    "provisa_request_audit", default=None
)


def bind_request_audit() -> RequestAudit:
    """Bind a fresh :class:`RequestAudit` in the current context and return it. Called by the
    request's own handler, whose context ends with the request; every task the request spawns
    shares the object (a task copies the context, not what it holds)."""
    outcome = RequestAudit()
    _current_request_audit.set(outcome)
    return outcome


def note_request_route(route: str) -> None:
    outcome = _current_request_audit.get()
    if outcome is not None:
        outcome.routes.append(route)


def note_request_rows(rows: int) -> None:
    outcome = _current_request_audit.get()
    if outcome is not None:
        outcome.rows += rows


def note_statement_read(read: StatementRead) -> None:
    outcome = _current_request_audit.get()
    if outcome is not None:
        outcome.reads.append(read)


# A statement carried out in steps of its own (a Reversible environment's kept write, which reads
# its rows as governed reads; a write that reads first), while its terminal runs. A step refused
# is the statement refused: the statement's own row records it (REQ-1386).
_statement_running: ContextVar[bool] = ContextVar("provisa_statement_running", default=False)


@contextmanager
def statement_running() -> Iterator[None]:
    """The block a statement's terminal runs it in: a refusal of a step it governs and runs
    there is left to the statement's own row."""
    token = _statement_running.set(True)
    try:
        yield
    finally:
        _statement_running.reset(token)


def refusal_left_to_the_request(table_ids: Iterable[int] = ()) -> bool:
    """Whether the work running now is part of a request whose own row records how it ended
    (:class:`RequestAudit`): the refusal, of a statement reading ``table_ids``, is then noted
    there, for that row to be the denial and to name them."""
    outcome = _current_request_audit.get()
    if outcome is None:
        return False
    outcome.refusal_left = True
    outcome.refused_tables.extend(t for t in table_ids if t not in outcome.refused_tables)
    return True


def refusal_recorded_above(table_ids: Iterable[int] = ()) -> bool:
    """Whether a refusal found now, of a statement reading ``table_ids``, is recorded by a record
    above the statement refused (REQ-1386): the running statement it is a step of, or else the
    request it is part of. One refusal is one row, and that record says how what was asked for
    ended."""
    return _statement_running.get() or refusal_left_to_the_request(table_ids)


def note_statement_audited() -> None:
    """A statement of the current request wrote its own audit row."""
    outcome = _current_request_audit.get()
    if outcome is not None:
        outcome.statements_audited += 1


def note_approval(remembered: bool) -> None:
    """REQ-203: the approval stage answered a statement from what the hook ``remembered``. The
    request's audit (a GraphQL request, whose row is the request's) says so when any of its
    statements was. A statement's own row reads its plan's ``approval_remembered``."""
    if remembered:
        outcome = _current_request_audit.get()
        if outcome is not None:
            outcome.approval_remembered = True


# ---------------------------------------------------------------------------------------------
# What tables the work of a block read: an agent's answer is gone on with only while its role reads
# them as it did (provisa.agents.paused, REQ-2469).
# ---------------------------------------------------------------------------------------------


@dataclass
class TablesRead:
    """The registered tables some work read, by id."""

    ids: set[int] = field(default_factory=set)
    #: Something was read that names no tables (a command's rows): any table may be behind it.
    any_table: bool = False


_tables_read: ContextVar[TablesRead | None] = ContextVar("provisa_tables_read", default=None)


@contextmanager
def noting_tables_read(into: TablesRead) -> Iterator[None]:
    """The block's reads are noted on ``into``."""
    token = _tables_read.set(into)
    try:
        yield
    finally:
        _tables_read.reset(token)


def note_plan_read(plan: Any) -> None:
    """``plan``, a governed statement's, is about to run: the tables it reads, those a row rule
    reads and the views it was expanded from among them (``served_plan.tables_read``), and the
    ontology Classes it reads rows as."""
    read = _tables_read.get()
    if read is None:
        return
    from provisa.pgwire.served_plan import tables_read

    read.ids.update(tables_read(plan))
    # REQ-2469: a plan whose route did not record them says nothing of what else it reads.
    if plan.read_table_ids is None or plan.views_expanded is None or plan.classes_read is None:
        read.any_table = True
    if plan.classes_read is not None:
        read.ids.update(plan.classes_read)


def note_command_run() -> None:
    """A command is about to run: what its code reads is told by no plan."""
    read = _tables_read.get()
    if read is not None:
        read.any_table = True
