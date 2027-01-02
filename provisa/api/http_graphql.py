# Copyright (c) 2026 Kenneth Stott
# Canary: 134cd1b2-8e55-478c-b4c3-e29c55c52d91
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Keeps a GraphQL read for the compiled HTTP adapter, and does the Python half of serving it
(REQ-2404; docs/arch/compiled-operations.md, sections 7 and 8). GraphQL is the adapter's first
front: what decides whether any front's read may be kept, and the runs of a source whose Python
driver runs the statement, are the core's (``provisa.api.kept_reads``); what is GraphQL's own (its
request, its variables, its fields' text) is here.

``provisa._encoders.http_graphql`` answers a ``POST /data/graphql`` whose read is kept, on the
compiled listener's thread and without the GIL. Nothing is compiled for it here: the first request
of a read is answered by the Python pipeline, observed (:func:`observe`), and what that pipeline
decided is kept once it has answered (:meth:`Observed.keep`) -- the governed statement, the
encoder's columns, the audit records -- when the next request of it is decided the same way. A
read that opted into the response cache is kept once that cache has answered it here: the key its
answer is found by, the rights being part of it. An answer the cache no longer holds is Python's to
read and to keep again. Any read of which something else decides is left to Python, by name, in this module.

WHAT ENDS A KEPT READ. ``provisa.core.model_epochs``: one number, moved after every change to
anything a read is decided under. The adapter is told at once, and serves no read kept under
another. What changes with no write in this process is looked at by :meth:`_Serving._tend`. What is
known of a source ends the reads run on that source alone, and the rows held hot of a table for
every read the reads of that table alone (each kept with the tables it reads).

WHAT THE ADAPTER LEAVES TO PYTHON, done by one thread (:meth:`_Serving._tend`): connections for
psycopg's pool to close, the access log, the metered egress, the requests' spans and metrics, and
the sources the reads it served were sent to, each in use and keeping what is known of its indexes
(``core.source_indexes``) as a read Python compiles does.

A SOURCE THAT IS NOT POSTGRESQL. The statement of a kept read of a MySQL, Oracle or SQL Server
source runs through the source's own Python driver and pool (:class:`_DriverRead`), on threads of
Python's that take each run from the source's line (``kept_reads.Lines``); the adapter does the
rest of the request. Those threads are the pool's size: a run waits its turn in the line within its
deadline, as a PostgreSQL read waits for its connection."""

# Requirements: REQ-2404, REQ-2444, REQ-2403, REQ-596, REQ-1452, REQ-1905, REQ-1910

from __future__ import annotations

import asyncio
import collections
import contextlib
import contextvars
import functools
import json
import logging
import re
import secrets
import sys
import threading
import time
from collections.abc import Callable, Collection, Generator, Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from provisa.compiler.naming import POSTGRAPHILE_OPERATORS
from provisa._encoders import bind, http_graphql, redis
from provisa.api import kept_reads
from provisa.core import handed_failure, model_epochs, request_deadline
from provisa.security.redaction import note_live_credential
from provisa.transpiler.router import Route

if TYPE_CHECKING:
    import uvicorn
    from starlette.requests import Request

    from provisa.audit.writer import AuditRecord
    from provisa._encoders.http_graphql import _FieldStats, _StatsPiece
    from provisa.core.connection_loop import LongLived
    from provisa.core.statement_warnings import ServerWarning

log = logging.getLogger(__name__)
_access = logging.getLogger("uvicorn.access")

#: How many access log lines, and how many spans, are written between two looks at whether this
#: process is saving or building a model (``_Serving._write_held``).
_WRITTEN_AT_ONCE = 256

#: What one org may keep: reads, and the memory they take.
_ENTRIES = 4096
_BYTES = 64 * 1024 * 1024

_FAILURE_HEADER = "x-provisa-kept-failure"

_PATH = "/data/graphql"
_SPARQL_PATH = "/data/sparql"
REST_PATH = "/data/rest"
JSONAPI_PATH = "/data/jsonapi"
ODATA_PATH = "/data/odata"
#: What the path of each table read by GET begins with, and the media type of its answer, as the
#: route's Response names it, in the adapter's order.
TABLE_MEDIA = {
    REST_PATH: b"application/json",
    JSONAPI_PATH: b"application/vnd.api+json",
    ODATA_PATH: b"application/json;odata.metadata=minimal",
}
#: The paths of the reads asked by one document's POST.
_POSTED = (_PATH, "/data/sql", "/data/cypher")
#: The paths whose reads the adapter answers.
_PATHS = (*_POSTED, _SPARQL_PATH, *TABLE_MEDIA)
#: The media type of each form a SPARQL answer is written in, in the adapter's order
#: (sparql_query.results.RESULT_FORMATS), as the route's Response names it.
SPARQL_MEDIA = (
    b"application/sparql-results+json",
    b"application/sparql-results+xml",
    b"text/csv; charset=utf-8",
    b"text/tab-separated-values; charset=utf-8",
)

#: Two values of each kind a kept read binds. A text's second is an ISO timestamp (REQ-1877,
#: amended 2026-12-14): a place where the compiler reads a date apart from other text, a column
#: of no registered type, compiles it apart from the first, so a value there is never bound.
_PROBES: dict[type, tuple[Any, Any]] = {
    int: (1_073_741_789, 1_073_741_783),
    str: ("provisa first probe", "2001-02-03T04:05:06.7+08:00"),
}
#: The types of a variable a kept read may bind, each with the type the binder holds its value
#: as: a date or a timestamp is sent as text, which the statement casts to its column's type.
_BOUND_TYPES = {
    "Int": "Int",
    "String": "String",
    "ID": "ID",
    "Date": "String",
    "DateTime": "String",
}
#: The conditions whose value reaches the statement as one bound parameter and nowhere else, under
#: the name each naming convention gives them.
_COMPARISONS = frozenset(
    name
    for op in ("eq", "neq", "gt", "gte", "lt", "lte")
    for name in (op, f"_{op}", POSTGRAPHILE_OPERATORS[op])
)
#: How each convention ends the name of a read by primary key.
_BY_PK = ("_by_pk", "ByPk")
#: Stands for the client's origin in the headers the CORS policy writes.
_ORIGIN = "https://origin.invalid"
#: What stands for each value an answer's headers have of its own, and what the adapter calls it.
_AGE, _WARNED, LENGTH = b"{age}", b"{warned}", b"{length}"
_PLACES: dict[bytes, Literal["length", "age", "warned", "origin"]] = {
    _AGE: "age",
    _WARNED: "warned",
    LENGTH: "length",
    _ORIGIN.encode(): "origin",
}
_PLACE = re.compile(b"(" + b"|".join(re.escape(place) for place in _PLACES) + b")")


@dataclass(frozen=True)
class _ServerFacts:
    """What the HTTP server writes around an answer."""

    dated: bool
    headers: tuple[tuple[bytes, bytes], ...]
    access_log: bool


#: An answer's headers as they are written after its Date: each stretch of text, and between them the
#: name of the value that stands there. To its own origin's client, then to a page of another.
_Place = Literal["text", "length", "age", "warned", "origin"]
_Parts = list[tuple[_Place, bytes]]
_Written = tuple[_Parts, _Parts]


@dataclass
class _Front:
    """What the published front was built from."""

    generation: int
    home: str
    secured: bool


def under_now() -> tuple[int, int, int]:
    """The numbers a read is decided under, as they stand: ``Begun``'s ``generation``, ``sources``
    and ``tables``."""
    return model_epochs.current(), model_epochs.sources_current(), model_epochs.tables_current()


class _Serving:
    """This process's adapter: one, however many sockets its servers listen on. ``facts``: what an
    HTTP answer says of its server; None while no compiled HTTP listener asks it, but Bolt does
    (``provisa.bolt.kept``)."""

    def __init__(self, facts: _ServerFacts | None) -> None:
        self.facts = facts
        self.adapter = http_graphql.Adapter(
            note_live_credential("http_listener", secrets.token_urlsafe(24), platform=True)
        )
        # Leaf lock: held only for calls into the adapter, which take no Python lock.
        self._lock = threading.Lock()
        self._orgs: dict[str, http_graphql.Org] = {}
        self._front: _Front | None = None
        # The response cache's Redis, by its URL.
        self._answers: dict[str, redis.Store] = {}
        self._open = False
        self._tending: LongLived | None = None
        self._stopping = threading.Event()
        # What no write in this process announces: the licence notice and the debug-trace windows.
        self._unannounced: Any = None
        #: The glossary's version in each org whose SPARQL reads are kept, and when it was read.
        self._glossaries: dict[str, Any] = {}
        self._glossaries_read_at = 0.0
        # The requests whose reads are not kept, though nothing but compiling them says so.
        self._refused: set[_Refused] = set()
        self._refused_under = (0, 0)
        # The lines of the sources whose statements Python's drivers run.
        self.lines = kept_reads.Lines(self.adapter)
        # The access log lines and the spans of requests answered, not written yet (_write_held).
        self._unlogged: collections.deque[tuple[str, int, str, str, int]] = collections.deque()
        self._untraced: collections.deque[tuple[Any, ...]] = collections.deque()
        self._untraced_runs: collections.deque[tuple[Any, str, int, int, int | None]] = (
            collections.deque()
        )
        self._cancelling: threading.Thread | None = None
        self._holding: threading.Thread | None = None

    # -- while the application serves -----------------------------------------------------------

    def start(self, state: Any) -> None:
        from provisa.core.connection_loop import spawn_long_lived

        self._stopping.clear()
        self._unannounced = None
        self._glossaries = {}
        self._open = True
        model_epochs.watch(self._moved, self._sources_moved, self._tables_moved)
        with self._lock:
            self.adapter.under(model_epochs.current())
        self._tending = spawn_long_lived(self._tend(state), name="http-graphql-adapter")
        self._cancelling = threading.Thread(
            target=self._cancel, name="http-graphql-cancels", daemon=True
        )
        self._cancelling.start()
        self._holding = threading.Thread(
            target=self._hold, args=(state,), name="http-graphql-sign-in", daemon=True
        )
        self._holding.start()

    async def stop(self) -> None:
        """Serve nothing more. Called once the servers have answered their last request."""
        with self._lock:
            self._open = False
            model_epochs.watch(None)
            self.adapter.under(0)
            self.adapter.publish(None)
            self._front = None
            self._orgs.clear()
        self._stopping.set()
        tending, self._tending = self._tending, None
        if tending is not None:
            await tending.wait()
        self.lines.close_all()
        cancelling, self._cancelling = self._cancelling, None
        if cancelling is not None:
            cancelling.join()
        holding, self._holding = self._holding, None
        if holding is not None:
            holding.join()

    def _moved(self) -> None:
        """Something a read may have been decided under has changed."""
        with self._lock:
            if self._open:
                # Read here: of two changes at once, the last to come says the last number.
                self.adapter.under(model_epochs.current())
            held = [org for org in self._orgs.values() if len(org)]
            if held:
                epochs = kept_reads.epochs(model_epochs.current())
                for org in held:
                    org.publish(epochs)

    def _sources_moved(self, org_id: str, source_ids: Collection[str]) -> None:
        """What is known of these sources of the org has changed: the reads run on them end."""
        with self._lock:
            org = self._orgs.get(org_id)
            if org is not None:
                org.end_sources(list(source_ids))

    def _tables_moved(self, table_ids: Collection[int]) -> None:
        """The rows held hot of these tables for every read have changed: the reads of them end, in
        every org (REQ-2404)."""
        with self._lock:
            for org in self._orgs.values():
                org.end_tables(list(table_ids))

    @property
    def serving(self) -> bool:
        return self._open

    def settled(self, org_id: str, request: _Asked, role: str | None) -> bool:
        """Whether ``request`` is already known: its read is kept, or is not one that is."""
        org = self._orgs.get(org_id)
        if org is not None and org.holds(
            request.scheme, request.path, request.headers, request.body, role
        ):
            return True
        with self._lock:
            return (
                self._refused_under == under_now()
                and request.refused(org_id, role) in self._refused
            )

    def refuse(self, observed: Begun, org_id: str, role: str | None) -> None:
        """Compile the observed request no more to find that its read is not kept."""
        under = (observed.generation, observed.sources, observed.tables)
        self.refuse_asked(under, observed.asked.refused(org_id, role))

    def refuse_asked(self, under: tuple[int, int, int], asked: _Refused) -> None:
        """What is ``asked`` is not kept, decided ``under`` those numbers (:func:`under_now`)."""
        with self._lock:
            if self._refused_under != under or len(self._refused) >= _ENTRIES:
                self._refused.clear()
                self._refused_under = under
            self._refused.add(asked)

    def is_refused(self, asked: _Refused) -> bool:
        """Whether what is ``asked`` is known not to be kept, as things stand."""
        with self._lock:
            return self._refused_under == under_now() and asked in self._refused

    def org(self, org_id: str) -> http_graphql.Org:
        """The org's kept reads, with none yet when nothing of it was kept."""
        with self._lock:
            return self._org(org_id)

    def _org(self, org_id: str) -> http_graphql.Org:
        org = self._orgs.get(org_id)
        if org is None:
            org = self._orgs[org_id] = http_graphql.Org(org_id, _ENTRIES, _BYTES)
            # What is published names each org: the next read kept for HTTP publishes this one.
            self._front = None
        return org

    def keep_run(
        self, under: tuple[int, int, int], org: http_graphql.Org, message: bytes, **kept: Any
    ) -> bool:
        """Keep in ``org`` (:meth:`org`) the read a Bolt RUN was answered by, decided ``under``
        those numbers, unless one has moved since. False when the adapter does not write its
        rows, or a change overtook it. ``kept``: as ``bolt_keep`` is given it."""
        with self._lock:
            if not self._open or under_now() != under:
                return False
            epochs = kept_reads.epochs(under[0])
            org.publish(epochs)
            return http_graphql.bolt_keep(org, self.adapter, message, epochs=epochs, **kept)

    def keep(
        self,
        observed: Begun,
        state: Any,
        org_id: str,
        role: str | None,
        read: tuple[Any, ...],
        **kept: Any,
    ) -> bool:
        """Keep a read decided under ``observed.generation``, unless something has moved since, or
        what is known of a source has (``observed.sources``: of which is not asked, it is rare), or
        the rows held hot of a table for every read have (``observed.tables``: as rare).
        ``read``: the variables it binds and its fields, or of one the response cache answers,
        that cache, the key and what its front keeps such a read by (``Begun.hit_keeper``)."""
        from provisa.auth.wiring import resolve_default_org_id

        front = _Front(observed.generation, resolve_default_org_id(state.config), role is not None)
        graphql, sql, cypher = (self._answers_at(state, path) for path in _POSTED)
        tables = [self._answers_at(state, path, media) for path, media in TABLE_MEDIA.items()]
        sparql = [self._answers_at(state, _SPARQL_PATH, media) for media in SPARQL_MEDIA]
        with self._lock:
            if not self._open or model_epochs.current() != observed.generation:
                return False
            if model_epochs.sources_current() != observed.sources:
                return False
            if model_epochs.tables_current() != observed.tables:
                return False
            org = self._org(org_id)
            if self._front != front:
                published = self._built(state, front, graphql, sql, cypher, sparql, tables)
                if published is None:
                    return False
                self.adapter.publish(published)
                self._front = front
            epochs = kept_reads.epochs(observed.generation)
            org.publish(epochs)
            asked = observed.asked
            keep = org.keep if observed.hit is None else observed.hit_keeper(org)
            return keep(
                self.adapter,
                asked.scheme,
                asked.path,
                asked.headers,
                asked.body,
                role,
                *read,
                epochs=epochs,
                **kept,
            )

    def answers(self, url: str) -> redis.Store | None:
        """The response cache at ``url``; None for a URL that asks for what the adapter's client
        does not do."""
        from provisa.core.redis_factory import POOL_MAX_CONNECTIONS, address_of

        with self._lock:
            answers = self._answers.get(url)
        if answers is not None:
            return answers
        address = address_of(url)
        if address is None:
            return None
        answers = redis.Store(
            address.host,
            address.port,
            username=address.username,
            password=address.password,
            database=address.database,
            trusted=kept_reads.trusted() if address.tls else None,
            most=POOL_MAX_CONNECTIONS,
        )
        with self._lock:
            return self._answers.setdefault(url, answers)

    def _answers_at(
        self, state: Any, path: str, media: bytes = b"application/json"
    ) -> http_graphql.Answers:
        """How the requests to ``path`` are answered, in ``media``."""
        from provisa.core.limits import http_transport_for_path, request_timeout_for

        transport = http_transport_for_path(path)
        assert transport is not None  # each of _PATHS is a transport's (core/limits.py)
        graphql = path == _PATH
        answer = ANSWER_HEADERS if graphql else answer_headers(media)
        return http_graphql.Answers(
            timeout_s=request_timeout_for(transport),
            headers=self._headers_of(state, path, answer),
            hit=self._headers_of(
                state, path, hit_headers(_AGE, None if graphql else LENGTH, media)
            ),
            warned=self._headers_of(state, path, answer, warned=_WARNED),
        )

    def _headers_of(
        self,
        state: Any,
        path: str,
        answer: list[tuple[bytes, bytes]],
        warned: bytes | None = None,
    ) -> _Written:
        """An answer's headers, and those of one to a page of another origin: the server's, the
        route's, the response middleware's (``warned`` its warnings, when it has any), then the
        CORS policy's."""
        from provisa.api.middleware.cors import headers_to
        from provisa.api.middleware.response_headers import WARNINGS_HEADER, request_headers
        from provisa.api.odata.headers import odata_headers

        assert self.facts is not None  # begun(): an HTTP listener asks this adapter
        own = [
            *self.facts.headers,
            *answer,
            *odata_headers(path),
            *request_headers(state, path),
        ]
        if warned is not None:
            own.append((WARNINGS_HEADER, warned))
        return _parts(own), _parts(headers_to(_ORIGIN, own))

    def _built(
        self,
        state: Any,
        front: _Front,
        graphql: http_graphql.Answers,
        sql: http_graphql.Answers,
        cypher: http_graphql.Answers,
        sparql: list[http_graphql.Answers],
        tables: list[http_graphql.Answers],
    ) -> http_graphql.Front | None:
        from provisa.audit.context import ANONYMOUS_USER
        from provisa.auth import kept_principals
        from provisa.federation.runtime_support import _STREAM_BATCH_ROWS

        secured = None
        if front.secured:
            principals = kept_principals.opened()
            if principals is None:
                return None
            secured = (
                principals.store,
                principals.stamps,
                state.auth_reconfig_generation,
            )
        if state.request_rates is None:
            return None  # nothing counts a role's requests before a config is loaded
        orgs = []
        for org_id, org in self._orgs.items():
            runtime = state.org_registry.get(org_id)
            if runtime is not None and runtime.model_stamp is not None:
                orgs.append((org, runtime.model_stamp))
        rest, jsonapi, odata = tables
        assert self.facts is not None  # begun(): an HTTP listener asks this adapter
        return http_graphql.Front(
            orgs,
            home=front.home,
            secured=secured,
            anonymous=ANONYMOUS_USER,
            graphql=graphql,
            sql=sql,
            cypher=cypher,
            sparql=sparql,
            rest=rest,
            jsonapi=jsonapi,
            odata=odata,
            batch_rows=_STREAM_BATCH_ROWS,
            dated=self.facts.dated,
            access_log=self.facts.access_log,
            rates=state.request_rates.rates,
        )

    # -- what the adapter leaves to Python ------------------------------------------------------

    async def _tend(self, state: Any) -> None:
        """Until the adapter stops: whatever it owes Python, and what changes unannounced."""
        from provisa.executor.drivers.postgresql import PostgreSQLDriver

        try:
            while True:
                last = self._stopping.is_set()
                for held in self.adapter.take_returned(0.0 if last else kept_reads.TEND_S):
                    try:
                        PostgreSQLDriver.put_back(held)
                    except Exception:
                        # Lost to its pool, which opens another; the rest go back.
                        log.exception("a connection could not be given back to its pool")
                self._settle(state, last=last)
                self.lines.close_gone()
                if last:
                    return
                await self._look(state)
        finally:
            # Nothing is answered that nothing settles: every request is Python's from here.
            self._leave_to_python()

    def _leave_to_python(self) -> None:
        with self._lock:
            self._open = False
            self.adapter.under(0)
            self.adapter.publish(None)
            self._front = None

    def _hold(self, state: Any) -> None:
        """Until the adapter stops: :meth:`_hold_unsecured`, on a thread of its own. How soon it
        looks again is part of how long setup waits (``sign_in_turned_on.KNOWN_WITHIN_S``), so it
        waits for no source and no control plane."""
        try:
            while not self._stopping.wait(kept_reads.TEND_S):
                self._hold_unsecured(state)
        finally:
            self._leave_to_python()  # no kept read is answered that nothing holds

    def _hold_unsecured(self, state: Any) -> None:
        """End every kept read of a deployment with no sign-in unless this worker knows that it
        is still off (REQ-120): the next request asks (``sign_in_turned_on.confirm_off``)."""
        from provisa.auth import sign_in_turned_on

        front = self._front
        if front is None or front.secured or state.admin_db is None:
            return
        if any(len(org) for org in list(self._orgs.values())) and not (
            sign_in_turned_on.still_off(state)
        ):
            model_epochs.moved()

    def _cancel(self) -> None:
        """Until the adapter stops: the statement of each run of Python's whose client left is
        cancelled through its driver, as Python's own request's is (``ClientWatch``), each run
        no thread took in time is told what its source's pool says (:func:`kept_reads.untaken`), and
        each connection a read waits for is opened, off the listener's thread."""
        from provisa.core.request_deadline import CLIENT_DISCONNECTED

        while True:
            last = self._stopping.is_set()
            for deadline in self.adapter.take_cancelled(0.0 if last else kept_reads.TEND_S):
                deadline.expire(CLIENT_DISCONNECTED)
            for job, wait_s in self.adapter.take_untaken():
                kept_reads.untaken(job, wait_s)
            for opening in self.adapter.take_openings():
                # A thread each: one source slow to connect holds up no other's.
                threading.Thread(
                    target=kept_reads.open_for,
                    args=(opening,),
                    name="http-graphql-opens",
                    daemon=True,
                ).start()
            if last:
                return

    def _settle(self, state: Any, *, last: bool = False) -> None:
        """The access log, the metered bytes, the spans and the metrics of the requests answered,
        and the sources they read, each in use as one Python reads is (REQ-2404); and why the others
        were left to Python. The log lines and the spans are written by :meth:`_write_held`;
        ``last``: the adapter has stopped, and everything held is written now."""
        from provisa.core import egress, source_indexes
        from provisa.observability import kept_plan_reasons

        kept_plan_reasons.count(self.adapter.take_passes())

        for org_id, sent in self.adapter.take_egress().items():
            egress.report(org_id, sent)
        for org_id, source_id in self.adapter.take_answered():
            source_indexes.answered_in(state, org_id, source_id)
        self._unlogged.extend(self.adapter.take_log())
        for name, why in self.adapter.take_cut():
            log.warning("GraphQL root %r failed part way: %s", name, why)
        self._untraced.extend(self.adapter.take_traces())
        if last or not self._untraced_runs:
            # The adapter bounds how many it holds: while these wait, the next stay there.
            self._untraced_runs.extend(self.adapter.take_runs())
        self._write_held(everything=last)

    def _write_held(self, *, everything: bool) -> None:
        """Write the access log line and record the span and metrics of each request answered,
        a few at a time, and hold the rest while this process saves a model change or builds a
        model (REQ-2404, REQ-1914). Each costs the interpreter as long as a short read of the
        control plane does, and kept reads come by the thousand a second: written while a save
        ran, they took the interpreter from its build and its commit at every read they made, and
        the save waited twice as long beside kept reads as beside Python's. They are written once
        it ends: a span with its request's own times, a log line stamped as it is written, up to a
        save late. ``everything``: the adapter has stopped, and nothing is held back."""
        from provisa.api.model_reload import model_changing
        from provisa.api.otel_setup import record_runs, record_served

        while self._unlogged or self._untraced or self._untraced_runs:
            if not everything and model_changing():
                return
            for _ in range(min(_WRITTEN_AT_ONCE, len(self._unlogged))):
                ip, port, method, target, status = self._unlogged.popleft()
                _access.info(
                    '%s - "%s %s HTTP/%s" %d', f"{ip}:{port}", method, target, "1.1", status
                )
            for _ in range(min(_WRITTEN_AT_ONCE, len(self._untraced))):
                record_served(*self._untraced.popleft())
            runs = min(_WRITTEN_AT_ONCE, len(self._untraced_runs))
            if runs:
                record_runs([self._untraced_runs.popleft() for _ in range(runs)])

    async def _glossaries_moved(self, state: Any) -> bool:
        """Whether the glossary of an org whose SPARQL reads are kept is not what they were
        planned under, read at most once each ``kept_reads.TEND_S``. A SPARQL read is planned over
        the vocabulary built from its terms (``sparql_router.vocabulary_for``), whose version
        Python reads at each request; no write to them moves the model's epoch (REQ-2403)."""
        from provisa.core.environments import PROD
        from provisa.core.repositories.glossary_version import glossary_version
        from provisa.core.request_context import serving

        now = time.monotonic()
        if now - self._glossaries_read_at < kept_reads.TEND_S:
            return False
        self._glossaries_read_at = now
        with self._lock:
            held = [o for o in self._glossaries if o in self._orgs and len(self._orgs[o])]
        versions: dict[str, Any] = {}
        # The reads answer within one interval, or are unread: a read that hangs would hold the
        # tend loop, and with it the end of every kept read (docs/arch/compiled-operations.md).
        deadline = asyncio.get_running_loop().time() + kept_reads.TEND_S
        for org_id in held:
            try:
                async with asyncio.timeout_at(deadline):
                    # A kept read is of an org's production environment (kept_reads.check_org).
                    with serving(org_id, PROD):
                        async with state.model_db.acquire() as conn:
                            versions[org_id] = await glossary_version(conn)
            except Exception:
                # Unknown is not unchanged: nothing is served until the control plane answers,
                # and Python's own read of the version decides each SPARQL request.
                log.exception("the glossary of org %s was not read; no kept read is served", org_id)
                versions[org_id] = "unread"
        with self._lock:
            moved = any(self._glossaries.get(org_id) != at for org_id, at in versions.items())
            self._glossaries.update(versions)
        return moved

    def glossary_holds(self, org_id: str, version: Any) -> bool:
        """Whether a SPARQL read planned under the glossary's ``version`` in ``org_id`` may be kept:
        it is the version the reads kept there were planned under, or the first. Another ends
        those reads, and is the one they are planned under from now."""
        with self._lock:
            held = self._glossaries.setdefault(org_id, version)
            self._glossaries[org_id] = version
        if held == version:
            return True
        model_epochs.moved()
        return False

    async def _look(self, state: Any) -> None:
        """End every kept read when the licence notice, or the operator's debug-trace windows as
        another process wrote them, are not what they were, or when the glossary of an org whose
        SPARQL reads are kept is not what they were planned under. The first look has nothing to
        compare the notice and the windows with; a glossary it reads is compared with the version
        each kept read was planned under (``glossary_holds``), so a change before it ends them."""
        from provisa.api.middleware.response_headers import request_headers
        from provisa.core import trace_scope

        first = self._unannounced is None
        if not first and not any(len(org) for org in list(self._orgs.values())):
            return
        windows = None
        if state.admin_db is not None:
            try:
                windows = (await trace_scope.current_snapshot(state.admin_db)).windows
            except Exception:
                # Unknown is not unchanged: nothing is served until the control plane answers,
                # and Python's own read of the windows decides each request.
                log.exception("the debug-trace windows were not read; no kept read is served")
                windows = "unread"
        glossaries = await self._glossaries_moved(state)
        seen = ([request_headers(state, path) for path in _PATHS], windows)
        moved = glossaries or (not first and seen != self._unannounced)
        self._unannounced = seen
        if moved:
            model_epochs.moved()


def _parts(headers: list[tuple[bytes, bytes]]) -> _Parts:
    """``headers`` as they are written, each value of an answer's own by its name."""
    text = b"".join(name + b": " + value + b"\r\n" for name, value in headers)
    return [
        (_PLACES[part], b"") if part in _PLACES else ("text", part)
        for part in _PLACE.split(text)
        if part
    ]


_serving: _Serving | None = None
#: The application's state, while it serves.
_ready: Any = None


async def adapter_for(config: uvicorn.Config) -> http_graphql.Adapter | None:
    """The adapter the compiled listener of the server of ``config`` asks first. None for a server
    whose limits only uvicorn applies, or that writes other headers than this process's first."""
    if config.limit_concurrency is not None or config.limit_max_requests is not None:
        return None
    facts = _ServerFacts(
        dated=config.date_header,
        headers=tuple(config.encoded_headers),
        access_log=config.access_log and _access.isEnabledFor(logging.INFO),
    )
    serving = _made()
    if serving.facts is None:
        # uvicorn starts an application before its sockets listen.
        serving.facts = facts
        if _ready is not None:
            _open_principals(_ready)
            if not serving.serving:  # Bolt began it otherwise
                serving.start(_ready)
    return serving.adapter if serving.facts == facts else None


def _made() -> _Serving:
    """This process's adapter, made by the first listener that asks it."""
    global _serving
    if _serving is None:
        _serving = _Serving(None)
        request_deadline.expires_elsewhere(_serving.adapter.expire)
    return _serving


async def start(state: Any) -> None:
    """Keep reads from now on: the application is ready to serve."""
    global _ready
    _ready = state
    if state._bolt_listener is not None and sys.platform != "win32":
        # Bolt asks it, whether or not a compiled HTTP listener does. It answers none on Windows.
        _made()
    if _serving is not None:
        if _serving.facts is not None:
            _open_principals(state)
        _serving.start(state)


def _open_principals(state: Any) -> None:
    if state.admin_db is not None and state.admin_db.engine.dialect.name == "postgresql":
        from provisa.auth import kept_principals

        kept_principals.open_store(state)


async def stop() -> None:
    """Keep and serve nothing more: the application is stopping."""
    global _ready
    _ready = None
    if _serving is None:
        return
    await _serving.stop()
    from provisa.auth import kept_principals

    kept_principals.close_store()


def serving_now() -> _Serving | None:
    """The adapter, while reads are kept and answered."""
    return _serving if _serving is not None and _serving.serving else None


def served() -> int:
    """The requests this process's adapter has answered."""
    return 0 if _serving is None else _serving.adapter.served


def passed() -> dict[str, int]:
    """The requests this process's adapter has left to Python, by why."""
    from provisa.observability import kept_plan_reasons

    if _serving is not None:
        kept_plan_reasons.count(_serving.adapter.take_passes())
    return kept_plan_reasons.passed()


# -- one request, observed ------------------------------------------------------------------------


#: A path, an org, its principal's role, a body, and the names of the headers sent with it.
_Refused = tuple[str, str, str | None, bytes, tuple[str, ...]]


#: The headers whose values, not their presence alone, say whether the adapter reads a request.
_READ_HEADERS = ("accept", "content-type", "x-provisa-role", "x-org-provisa")


@dataclass(frozen=True)
class _Asked:
    scheme: str
    path: str
    headers: list[tuple[str, str]]
    body: bytes

    def refused(self, org_id: str, role: str | None) -> _Refused:
        sent = (
            f"{name}:{value}" if name in _READ_HEADERS else name for name, value in self.headers
        )
        return self.path, org_id, role, self.body, tuple(sorted(sent))


@dataclass(frozen=True)
class _Decided:
    """The role, the schema and the directives the request is answered by."""

    role: dict[str, Any]
    role_id: str
    schema: Any
    ctx: Any
    directives: Any


@dataclass
class Begun:
    """A request the Python pipeline is to answer, whose next like the adapter may be given."""

    generation: int
    sources: int  # model_epochs.sources_current, before anything was decided
    tables: int  # model_epochs.tables_current, before anything was decided
    asked: _Asked
    secured: bool
    records: list[AuditRecord]
    hit: Any = None  # cache.store.CachedResult, when the response cache answered
    #: When it was made, before anything was decided.
    began: float = field(default_factory=time.monotonic)

    def hit_keeper(self, org: http_graphql.Org) -> Callable[..., bool]:
        """What of ``org`` keeps a read of this front that the response cache answers."""
        return org.keep_cached

    def give(
        self,
        serving: _Serving,
        raw_request: Request,
        state: Any,
        org_id: str,
        principal: str | None,
        read: tuple[Any, ...],
        *,
        limit_s: float | None,
        record: AuditRecord | None,
        **more: Any,
    ) -> None:
        """Give the adapter the read. ``limit_s``: its role's own time limit, in place of the
        transport's; ``record``: the whole request's, when each statement's is not the only one."""
        from provisa.audit.writer import audit_writer
        from provisa.security.sni import org_from_host

        host = raw_request.headers.get("host", "")
        serving.adapter.host(host, org_from_host(host))
        if not serving.keep(
            self,
            state,
            org_id,
            principal,
            read,
            role_limit_ms=None if limit_s is None else int(limit_s * 1000),
            rate=_rate_of(raw_request, state),
            record=None if record is None else kept_reads.owed(record),
            queue=audit_writer().queue_of(self.records[-1].record_db),
            **more,
        ):
            raise kept_reads.Pythons(
                "the adapter does not read such a request, or a change overtook it"
            )


def serving_for(begun: Begun) -> _Serving:
    """The adapter that may be given ``begun``'s read."""
    from provisa.auth import kept_principals

    serving = serving_now()
    if serving is None:
        raise kept_reads.Pythons("the application is stopping")
    if begun.secured and kept_principals.opened() is None:
        raise kept_reads.Pythons("no principal is kept here")
    return serving


@contextlib.contextmanager
def refuse_from_now(
    serving: _Serving, begun: Begun, org_id: str, principal: str | None
) -> Generator[None]:
    """Compile ``begun``'s request no more when what is enclosed finds that its read is Python's."""
    try:
        yield
    except kept_reads.Pythons:
        serving.refuse(begun, org_id, principal)
        raise


@dataclass
class Observed(Begun):
    """A GraphQL request the Python pipeline answers, and what it decided in doing so."""

    fields: list[Any] = field(default_factory=list)  # endpoint._StreamedField, as answered
    limit_s: float | None = None
    decided: _Decided | None = None
    warnings: list[ServerWarning] = field(default_factory=list)  # what the answer says of itself

    def decide(
        self, role: dict[str, Any], role_id: str, schema: Any, ctx: Any, directives: Any
    ) -> None:
        self.decided = _Decided(role, role_id, schema, ctx, directives)

    def keep(self, raw_request: Request, state: Any, request: Any, response: Any) -> None:
        """Keep the read just answered with ``response``, when another request of it is decided
        the same way."""
        from provisa.api.errors import SourceBeingRebuilt

        try:
            self._keep(raw_request, state, request, response)
        except (
            kept_reads.Pythons,
            SourceBeingRebuilt,
        ) as why:  # REQ-1914: its source has moved since
            log.debug("a GraphQL read is not kept: %s", why)

    def _keep(self, raw_request: Request, state: Any, request: Any, response: Any) -> None:
        from provisa.core.request_context import require_current_org

        serving, decided = serving_for(self), self.decided
        if decided is None or self.limit_s is None or not self.fields:
            raise kept_reads.Pythons("it was not answered as a streamed read")
        if response.status_code != 200 or not kept_reads.only_old_copies(self.warnings):
            raise kept_reads.Pythons("it was refused, or answered with a warning")
        _check_request(decided.directives, cached=self.hit is not None)
        kept_reads.check_deployment(state)
        org_id = require_current_org()
        kept_reads.check_org(state, org_id, decided.role, decided.role_id, began=self.began)
        for answered in self.fields:
            kept_reads.check_answer(answered.plan, cached=self.hit is not None)
            # REQ-2066: judged per field; a field of a windowed view stays Python's, cached or not.
            kept_reads.check_windows(state, answered.compiled.table_ids, answered.plan.table_ids)
        if self.hit is None:
            for answered in self.fields:
                _check_plan(answered, state)
            _check_cut(self.fields, state)
            plan = self.fields[0].plan
            if any(
                f.plan.route != plan.route or f.plan.source_id != plan.source_id
                for f in self.fields
            ):
                raise kept_reads.Pythons("its root fields are read from several sources")
        # A field's own record each, then the request's (audit.graphql).
        if len(self.records) != len(self.fields) + 1:
            raise kept_reads.Pythons(
                f"{len(self.records)} audit records for {len(self.fields)} fields"
            )
        headers = [(k.lower(), v) for k, v in response.raw_headers]
        # How old the answer is, it said as it was found.
        age = dict(headers).get(b"x-provisa-cache-age", b"")
        if headers != (ANSWER_HEADERS if self.hit is None else hit_headers(age)):
            raise kept_reads.Pythons(f"its answer's headers are {headers}")
        principal = decided.role_id if self.secured else None
        if serving.settled(org_id, self.asked, principal):
            return
        trace = kept_reads.template(
            org_id,
            [f.plan for f in self.fields],
            cached=self.hit is not None,
            transport="graphql",
        )
        with refuse_from_now(serving, self, org_id, principal):
            if self.hit is not None:
                read = self._cached(serving, state)
                more = {"stats": _shows_stats(decided.role)}
            else:
                read, more = self._compiled(state, request)
            self.give(
                serving,
                raw_request,
                state,
                org_id,
                principal,
                read,
                limit_s=self.limit_s,
                record=self.records[-1],
                trace=trace,
                tables=_tables_read(self.fields),
                **more,
            )

    def _compiled(self, state: Any, request: Any) -> tuple[tuple[Any, ...], dict[str, Any]]:
        """The read as statements the adapter runs."""
        assert self.decided is not None  # _keep()
        first = self.fields[0].plan
        as_sent = first.route != Route.ENGINE and kept_reads.read_from_file(
            first.handles(state).get(first.source_id)
        )
        binding = Binding.of(
            request, self.decided.ctx, [f.compiled for f in self.fields], as_sent=as_sent
        )
        shows_stats = _shows_stats(self.decided.role)
        fields = [
            _kept_field(f, n, binding, state, record, shows_stats)
            for n, (f, record) in enumerate(zip(self.fields, self.records))
        ]
        plan = first
        if plan.route == Route.ENGINE:
            # REQ-2404: read by the engine's own driver, or on a connection its read pool lends,
            # as Python read it.
            engine = state.federation_engine
            line = engine.kept_line()
            pool = engine.lent_pool().pool_name if line is None else line.pool_name
            source_id = ""
        else:
            source_id = plan.source_id
            pool = plan.handles(state).get(source_id).pool_name
        from provisa.mv.load_window import until_a_window_opens

        # REQ-2066: once a stored view's window opens, it may answer the read in its tables'
        # place (mv.load_window.readable_now), and no epoch moves to say so.
        return (binding.names, fields), {
            "source_id": source_id,
            "pool": pool,
            "valid_until": until_a_window_opens(state),
        }

    def _cached(self, serving: _Serving, state: Any) -> tuple[Any, ...]:
        """The read as the answer the response cache keeps of it. Its key holds the statement as
        governed for the role, and every value given."""
        from provisa.api.json_response import dumps

        return (
            *held_at(serving, state, self.hit),
            [dumps(f.compiled.root_field) + b":" for f in self.fields],
            [kept_reads.owed(record) for record in self.records[:-1]],
        )


def held_at(serving: _Serving, state: Any, hit: Any) -> tuple[redis.Store, str]:
    """The response cache's store as the adapter reads it, and the key ``hit`` is held at there."""
    store = state.response_cache_store
    answers = None if store.url is None else serving.answers(store.url)
    if answers is None:
        raise kept_reads.Pythons("only Python reads the response cache's store")
    return answers, store.entry_key(hit.key, hit.tenant_id)


def _rate_of(raw_request: Request, state: Any) -> tuple[str, int] | None:
    """REQ-369, REQ-2404: the bucket the middleware counts the request's role in and its requests a
    second, read as the middleware reads them; None for a role with no such limit. The adapter
    counts each request it serves of the kept read there, in the same count."""
    from provisa.api.middleware.rate_limit_middleware import bucket_of

    request_state = raw_request.scope["state"]
    role_id, active_org_id = request_state.get("role"), request_state.get("active_org_id")
    roles = state.platform_roles if active_org_id is None else state.roles
    # As the middleware: no role, or no roles loaded, is no limit.
    if not role_id or not roles:
        return None
    rps = ((roles[role_id] or {}).get("rate_limit") or {}).get("requests_per_second")
    if not rps:
        return None
    return bucket_of(active_org_id, role_id), rps


#: An answer's headers as the route gives them, on a kept read: JSON, and no cached answer.
ANSWER_HEADERS = [(b"x-provisa-cache", b"MISS"), (b"content-type", b"application/json")]


def answer_headers(media: bytes = b"application/json") -> list[tuple[bytes, bytes]]:
    """Those of ``/data/sql``, ``/data/cypher``, ``/data/sparql`` and
    of each table read by GET, whose document goes whole
    behind its length, in ``media``."""
    return [(b"x-provisa-cache", b"MISS"), (b"content-length", LENGTH), (b"content-type", media)]


SQL_ANSWER_HEADERS = answer_headers()


def hit_headers(
    age: bytes, length: bytes | None = None, media: bytes = b"application/json"
) -> list[tuple[bytes, bytes]]:
    """Those of an answer the response cache gave, ``age`` seconds old; ``length``: a document's
    that goes whole behind it."""
    return [
        (b"x-provisa-cache", b"HIT"),
        (b"x-provisa-cache-age", age),
        *([] if length is None else [(b"content-length", length)]),
        (b"content-type", media),
    ]


_observed: ContextVar[Observed | None] = ContextVar("provisa_observed_read", default=None)


async def observe(raw_request: Request) -> Observed | None:
    """The current GraphQL request, when the adapter may be given its next like (:func:`begun`)."""
    observed = await begun(raw_request, _PATH, Observed)
    _observed.set(observed)
    return observed


async def begun[B: Begun](raw_request: Request, path: str, kind: type[B]) -> B | None:
    """The current request to ``path`` (or, of a table read by GET, under it) as ``kind``, when the adapter may be given its next like:
    called before anything is decided for it. Binds the failure the adapter met, when it handed
    this request over."""
    if _serving is None or not _serving.serving or _serving.facts is None:
        return None
    from provisa.audit.writer import request_records

    scope = raw_request.scope
    by_get, string = scope["method"] == "GET", scope["query_string"]
    if path in TABLE_MEDIA:
        asked = by_get and scope["path"].startswith(f"{path}/")
    else:
        # A SPARQL query may be asked with GET too, in its query string (SPARQL 1.1 Protocol).
        asked = scope["path"] == path and (
            (by_get and path == _SPARQL_PATH and string)
            or (scope["method"] == "POST" and not string)
        )
    if not asked:
        return None
    named = raw_request.headers.get(_FAILURE_HEADER)
    if named is not None:
        _bind_failure(named)
        return None
    generation: int | None = scope["state"].get("model_generation")
    if generation is None:
        return None  # its caller was not resolved by the authentication middleware
    headers = [(k.decode("latin-1"), v.decode("latin-1")) for k, v in scope["headers"]]
    observed = kind(
        generation=generation,
        sources=model_epochs.sources_current(),
        tables=model_epochs.tables_current(),
        asked=_Asked(scope["scheme"], _target(scope), headers, await raw_request.body()),
        secured=scope["state"]["secured"],
        records=[],
    )
    request_records.set(observed.records)
    return observed


def _target(scope: Any) -> str:
    """The request's target as it was sent, its path still escaped, and a GET's query string: what
    the adapter reads."""
    query = scope["query_string"]
    return scope["raw_path"].decode("latin-1") + ("?" + query.decode("latin-1") if query else "")


def observed_request() -> Observed | None:
    """The current request's observation, when it has one."""
    return _observed.get()


def _bind_failure(named: str) -> None:
    assert _serving is not None  # observe() found it
    failure = _serving.adapter.take_failure(named)
    if failure is None:
        return  # a client's own header: it names nothing
    number, kind = failure[:2]
    # No read is begun for a client that is gone, nor one made before the read it left during.
    handed_failure.bind(0 if kind == "left" else number, failure_of(failure))


def failure_of(failure: tuple[Any, ...]) -> Callable[[], BaseException]:
    """What raises as Python's own read does the ``failure`` the adapter met in one, in the request
    it is part of: its number, its kind, its SQLSTATE, its message and the fields its source sent,
    and the exception a run of Python's raised."""
    _number, kind, sqlstate, message, fields, raised = failure

    def error() -> BaseException:
        if kind == "raised":
            assert raised is not None  # the adapter gives the exception of every raised failure
            return raised
        if kind in ("deadline", "left"):
            deadline = request_deadline.current()
            assert deadline is not None  # every request has one (REQ-1905)
            return deadline.spent() if kind == "deadline" else deadline.left()
        from provisa.executor.drivers.postgresql import failed_statement

        return failed_statement(None if kind == "lost" else sqlstate, message, fields)

    return error


# -- what may be kept -----------------------------------------------------------------------------


def _check_request(directives: Any, *, cached: bool) -> None:
    """``cached``: the response cache answered it, as it asked."""
    from provisa.compiler.directives import QueryDirectives

    if cached:
        directives = replace(directives, cache_opt_in=False, cache_ttl=None)
    if directives != QueryDirectives():
        raise kept_reads.Pythons("it says how it is to be answered")


def _tables_read(fields: list[Any]) -> list[int]:
    """Every registered table and view the fields read: those each names, its views unexpanded,
    and those its governed statement reads (``served_plan.tables_read``). A change of the rows held
    hot of one for every read ends the kept read (REQ-2404)."""
    from provisa.pgwire.served_plan import tables_read

    read: dict[int, None] = {}
    for answered in fields:
        read.update(dict.fromkeys(answered.compiled.table_ids))
        read.update(dict.fromkeys(tables_read(answered.plan)))
    return list(read)


def _check_plan(answered: Any, state: Any) -> None:
    """Whether the field was one statement the adapter runs (``kept_reads.check_route``), whose
    values every request of the read gives."""
    plan, compiled = answered.plan, answered.compiled
    kept_reads.check_route(plan, answered.libpq_columns, state, files=True)
    if compiled.api_args or compiled.gql_remote_extra_selections:
        raise kept_reads.Pythons("part of it is asked of an API")


def _check_cut(fields: list[Any], state: Any) -> None:
    """Whether a row limit that may cut the answer is settled before any of it is sent: the
    warning is in the answer's head (REQ-1949), and the adapter sends an answer of more rows than
    a batch as it reads them."""
    from provisa.federation.runtime_support import _STREAM_BATCH_ROWS

    if all(f.plan.row_limit is None for f in fields):
        return
    for f in fields:
        compiled = f.compiled
        if compiled.single_row or (compiled.is_aggregate and not compiled.has_nodes):
            continue
        most = kept_reads.most_rows(f.plan, state)
        if most is None or most > _STREAM_BATCH_ROWS:
            raise kept_reads.Pythons("a row limit may cut it past one batch")


# -- which variables a kept read binds ------------------------------------------------------------


@dataclass
class Binding:
    """The request's variables a kept read binds (``names``), and for each root field the values
    of its statement, with the variable each bound one is. A value written in the query's text is
    one of its variables, named by its number as the adapter reads it (``http_graphql.written``,
    REQ-1877): two texts that differ only in it share the read."""

    names: list[str]
    values: list[list[Any]]
    variables: list[dict[int, str]]
    types: dict[str, str]

    @classmethod
    def of(cls, request: Any, ctx: Any, compiled: list[Any], *, as_sent: bool) -> Binding:
        """``as_sent``: a value is bound only when the statement holds it exactly as it was sent.
        SQLite compares a timestamp as text (REQ-2444), where PostgreSQL reads two spellings of it
        alike (:func:`_spells`)."""
        from graphql import parse

        from provisa.compiler.conditional_selection import selected
        from provisa.compiler.params import ValueUse, recorded_uses
        from provisa.compiler.parser import coerce_variable_defaults
        from provisa.compiler.sql_gen import compile_query
        from provisa.compiler.sql_where import TimestampText

        given = request.variables or {}
        query = request.query
        document = parse(query)
        statements = [statement_of(c) for c in compiled]

        def compiles(
            text: Any, variables: dict[str, Any], reads: Callable[[ValueUse], bool]
        ) -> list[tuple[str, list[Any]]] | None:
            """The statements of ``text`` with ``variables``; None when the compiler reads the
            value ``reads`` names at any place of it, though it binds it at others, or binds it by
            a step that may refuse or change another (``ValueUse.read``): the adapter binds each as
            it is sent. A timestamp bound with a space for its 'T' is bound as sent (``_spells``),
            unless ``as_sent``."""
            variables = coerce_variable_defaults(text, variables)
            with recorded_uses() as uses:
                try:
                    fields = compile_query(selected(text, variables), ctx, variables)
                except (ValueError, TypeError):
                    return None
            if any(
                reads(use)
                for use in uses.not_as_given()
                if as_sent or not isinstance(use.read, TimestampText)
            ):
                return None
            return [statement_of(c) for c in fields]

        def variable(name: str, probe: Any) -> list[tuple[str, list[Any]]] | None:
            return compiles(document, {**given, name: probe}, lambda use: use.variable == name)

        def written(start: int, end: int, probe: Any) -> list[tuple[str, list[Any]]] | None:
            text = parse(query[:start] + json.dumps(probe) + query[end:])
            return compiles(
                text,
                given,
                lambda use: (
                    use.variable is None and type(use.value) is type(probe) and use.value == probe
                ),
            )

        binding = cls.over(statements)
        bind_as = functools.partial(binding.bind, statements, as_sent=as_sent)
        compared, literals = _compared(document)
        for name, declared in compared.items():
            bind_as(name, declared, given.get(name), functools.partial(variable, name))
        for number, (start, end) in enumerate(http_graphql.written(query)):
            if start not in literals:
                continue
            value = json.loads(query[start:end])
            declared = "Int" if type(value) is int else "String"
            bind_as(str(number), declared, value, functools.partial(written, start, end))
        return binding

    @classmethod
    def over(cls, statements: list[tuple[str, list[Any]]]) -> Binding:
        """That of a request whose ``statements`` (:func:`statement_of`) bind none of its values."""
        return cls([], [list(values) for _, values in statements], [{} for _ in statements], {})

    def bind(
        self,
        statements: list[tuple[str, list[Any]]],
        name: str,
        declared: str,
        value: Any,
        probed: Callable[[Any], list[tuple[str, list[Any]]] | None],
        *,
        as_sent: bool,
    ) -> None:
        """Bind the value ``name`` is read by, held as ``declared``, when ``statements`` hold it as
        parameters alone. ``probed``: the statements with another in its place (:meth:`of`'s
        ``compiles``)."""
        probes = _PROBES.get(type(value))
        if probes is None or not http_graphql.bindable(json.dumps(value)):
            return
        places = [_places(statements, value, probed(probe), probe, as_sent) for probe in probes]
        if places[0] is None or places[0] != places[1]:
            return
        self.names.append(name)
        self.types[name] = declared
        for at, place in places[0]:
            self.variables[at][place] = name


def statement_of(compiled: Any) -> tuple[str, list[Any]]:
    """A root field's statement as the pipeline is given it, and its values."""
    entry = compiled.pipeline_statement()
    return entry.text, list(entry.exec_params or [])


def _places(
    held: list[tuple[str, list[Any]]],
    value: Any,
    probed: list[tuple[str, list[Any]]] | None,
    probe: Any,
    as_sent: bool,
) -> list[tuple[int, int]] | None:
    """Where ``probe`` stands in place of ``value``: each root field's number and the value's.
    None unless that is all that differs. ``as_sent``: see :meth:`Binding.of`."""
    if probed is None or [text for text, _ in probed] != [text for text, _ in held]:
        return None
    places = []
    for at, ((_, values), (_, others)) in enumerate(zip(held, probed)):
        if len(values) != len(others):
            return None
        for place, (own, other) in enumerate(zip(values, others)):
            if type(own) is type(other) and own == other:
                continue
            if not _spells(own, value) or not _spells(other, probe):
                return None
            if as_sent and (own != value or other != probe):
                return None
            places.append((at, place))
    return places or None


def _spells(bound: Any, value: Any) -> bool:
    """Whether the compiler bound ``value`` as ``bound``: itself, or a timestamp with a space for
    its 'T' (``sql_where.timestamp_text``). A kept read binds the value as it is sent: on
    PostgreSQL, whose cast reads the two alike (on SQLite, ``_places`` takes the first alone)."""
    from provisa.compiler.sql_where import timestamp_text

    if type(bound) is not type(value):
        return False
    return bound == value or (isinstance(value, str) and bound == timestamp_text(value))


def _compared(document: Any) -> tuple[dict[str, str], set[int]]:
    """The variables of a type a kept read binds (``_BOUND_TYPES``) that ``document`` only
    compares a column with, each with the type its value is bound as; and where each Int or String written in its text that it compares a
    column with begins."""
    from graphql import Visitor, visit
    from graphql.language import ast as gql

    declared: dict[str, str] = {}
    refused: set[str] = set()
    literals: set[int] = set()

    def compares(parent: Any, ancestors: Any) -> bool:
        inside = [a for a in ancestors if isinstance(a, gql.Node)]
        argument = next((a for a in inside if isinstance(a, gql.ArgumentNode)), None)
        holder = next((a for a in reversed(inside) if isinstance(a, gql.FieldNode)), None)
        if isinstance(parent, gql.ArgumentNode):
            compared = holder is not None and holder.name.value.endswith(_BY_PK)
        else:
            compared = (
                isinstance(parent, gql.ObjectFieldNode)
                and parent.name.value in _COMPARISONS
                and argument is not None
                and argument.name.value == "where"
            )
        return compared and not any(isinstance(a, gql.DirectiveNode) for a in inside)

    class _Uses(Visitor):
        def enter_variable_definition(self, node: Any, *_: Any) -> None:
            kind = node.type.type if isinstance(node.type, gql.NonNullTypeNode) else node.type
            if isinstance(kind, gql.NamedTypeNode) and kind.name.value in _BOUND_TYPES:
                declared[node.variable.name.value] = _BOUND_TYPES[kind.name.value]

        def enter_variable(
            self, node: Any, _key: Any, parent: Any, _path: Any, ancestors: Any
        ) -> None:
            if isinstance(parent, gql.VariableDefinitionNode):
                return
            if not compares(parent, ancestors):
                refused.add(node.name.value)

        def enter_int_value(
            self, node: Any, _key: Any, parent: Any, _path: Any, ancestors: Any
        ) -> None:
            if compares(parent, ancestors):
                literals.add(node.loc.start)

        def enter_string_value(
            self, node: Any, _key: Any, parent: Any, _path: Any, ancestors: Any
        ) -> None:
            if not node.block and compares(parent, ancestors):
                literals.add(node.loc.start)

    visit(document, _Uses())
    return {name: kind for name, kind in declared.items() if name not in refused}, literals


# -- one root field, kept -------------------------------------------------------------------------


def _shows_stats(role: dict[str, Any]) -> bool:
    """REQ-2155: whether ``role`` may be shown the statements the query stats name. A request for
    them of one that may not is Python's, which refuses it."""
    from provisa.security.rights import Capability, has_capability

    return has_capability(role, Capability.QUERY_DEVELOPMENT)


#: The values of a field's query stats that each request has of its own.
_StatsValue = Literal["elapsed", "elapsed whole", "rows", "joined"]


class _StandIn(str):
    """Stands for a value of each request's own while a field's query stats are written: rounded
    or not, it is the text that names its place."""

    __slots__ = ()

    def __round__(self, digits: int | None = None) -> _StandIn:
        return self


def _field_stats(answered: Any, state: Any) -> _FieldStats:
    """The field's part of the query stats (REQ-1517, REQ-2441), as Python's own path writes it,
    with the place of each value a request of the read has of its own."""
    from provisa.api.data.endpoint import _record_field_stats
    from provisa.api.data.endpoint_helpers import _count_rows_per_source
    from provisa.api.json_response import dumps
    from provisa.executor import stats as query_stats

    compiled, plan, ctx = answered.compiled, answered.plan, answered.ctx
    # No name of the model's is one of these: each holds the token of this field alone.
    token = uuid4().hex
    elapsed, rows = _StandIn(f"{token}elapsed;"), _StandIn(f"{token}rows;")
    places: dict[str, tuple[_StatsValue, list[str]]] = {
        elapsed: ("elapsed", []),
        rows: ("rows", []),
    }

    def recorded() -> query_stats.QueryStats:
        held = query_stats.begin()
        _record_field_stats(
            compiled,
            plan,
            plan.route,
            None,
            ctx,
            state,
            compiled.root_field,
            elapsed,  # pyright: ignore[reportArgumentType] -- the place of the number
            rows,  # pyright: ignore[reportArgumentType] -- the place of the number
        )
        return held

    # In a context of its own: the request's stats, when it has any, are not these.
    held = contextvars.copy_context().run(recorded)
    # A source a relationship reads counts that relationship's rows, not the field's.
    joined: dict[str, list[str]] = {}
    if not compiled.is_aggregate:
        root_type = ctx.tables[compiled.canonical_field].type_name
        for name in sorted({c.nested_in.split(".")[0] for c in compiled.columns if c.nested_in}):
            for source in _count_rows_per_source({name: 1}, ctx, root_type):
                joined.setdefault(source, []).append(name)
    for number, entry in enumerate(held.entries):
        if entry.source in joined:
            place = _StandIn(f"{token}joined{number};")
            places[place] = ("joined", joined[entry.source])
            entry.rows = place  # pyright: ignore[reportAttributeAccessIssue] -- as above
    written = held.to_dict()
    # A place that is a value of its own is a number there: its quotes go with it.
    split = re.compile(f'("?)({token}[a-z]+[0-9]*;)("?)')

    def pieces(text: str) -> list[_StatsPiece]:
        given: list[_StatsPiece] = []
        parts = split.split(text)
        for at in range(0, len(parts), 4):
            if parts[at]:
                given.append(("text", parts[at], []))
            if at + 1 < len(parts):
                opened, place, closed = parts[at + 1 : at + 4]
                kind, names = places[place]
                if not (opened and closed):
                    # Within a text: the diagram's.
                    if kind == "elapsed":
                        kind = "elapsed whole"
                    if opened:
                        given.append(("text", opened, []))
                given.append((kind, "", names))
                if closed and not opened:
                    given.append(("text", closed, []))
        return given

    sources = ",".join(dumps(source).decode() for source in written["sources"])
    diagram = dumps(written["mermaid"]).decode()[1:-1] if "mermaid" in written else ""
    return pieces(sources), pieces(diagram)


def to_one_warnings(columns: list[Any]) -> dict[str, str]:
    """The JSON of the warning of each nested path of ``columns`` that matched several rows for one
    parent, as a kept field takes them."""
    from provisa.api.json_response import dumps
    from provisa.executor.serialize import to_one_truncated

    nested = set()
    for path in {c.nested_in for c in columns if c.nested_in}:
        parts = path.split(".")
        nested.update(".".join(parts[:n]) for n in range(1, len(parts) + 1))
    return {path: dumps(to_one_truncated(path).as_dict()).decode() for path in nested}


def _kept_field(
    answered: Any,
    number: int,
    binding: Binding,
    state: Any,
    record: AuditRecord,
    shows_stats: bool,
) -> http_graphql.Field:
    """The field as the adapter answers it. ``shows_stats``: its role may be shown the query
    stats."""
    from provisa.api.json_response import dumps
    from provisa.executor.json_encoders import plan_tuples, written_by

    plan, compiled = answered.plan, answered.compiled
    values = list(plan.exec_params or [])
    given = binding.values[number]
    if len(values) != len(given) or any(
        type(a) is not type(b) or a != b for a, b in zip(values, given)
    ):
        raise kept_reads.Pythons("the pipeline changed the values the compiler gave")
    variables = binding.variables[number]
    engine = state.federation_engine if plan.route == Route.ENGINE else None
    if engine is not None:
        from provisa.transpiler.transpile import Lowered

        # REQ-2404: as the engine's read pool runs it (PgFederationRuntime.lent_read), or its own
        # driver (_EngineRead).
        written = Lowered(plan.physical_tree, engine.dialect).numbered(len(values)).compiled
    else:
        written = plan.direct.numbered(len(values)).compiled
    slots: list[tuple[Any, ...]] = [
        ("variable", variables[at], [], binding.types[variables[at]])
        if at in variables
        else ("constant", value)
        for at, value in enumerate(values)
    ]
    try:
        template = bind.Template(written, slots)
    except TypeError as why:
        # REQ-2404 (docs/arch/compiled-operations.md, "Rules"): a value of a type the binder does
        # not hold, as text no UTF-8 writes, is Python's to bind.
        raise kept_reads.Pythons(f"the binder holds no such value: {why}") from why
    kind = "aggregate" if compiled.is_aggregate else "one" if compiled.single_row else "rows"
    to_one = to_one_warnings(compiled.columns)
    cut_at = None if plan.row_limit is None else plan.row_limit.limit
    replicas = kept_reads.judged_replicas(plan)
    stats = _field_stats(answered, state) if shows_stats else None
    run = kept_reads.run_of(plan, state)
    if isinstance(run, kept_reads.OnLine):
        assert _serving is not None  # _keep()
        how = (
            compiled.columns,
            written_by(plan),
            kind,
            compiled.result_limit,
            compiled.agg_alias if compiled.is_aggregate else None,
        )
        if engine is not None:
            read = _EngineRead.of(plan, engine, plan.physical_tree, *how)
        else:
            # REQ-2152: whose names an error is told in.
            statement = replace(plan.direct, served=plan.ctx)
            style = plan.handles(state).bind_style(plan.source_id)  # REQ-1914
            read = _DriverRead(run.driver, statement, style, *how)
        return http_graphql.Field.by_python(
            dumps(compiled.root_field) + b":",
            template,
            _serving.lines.line(run.driver, run.name),
            read,
            list=kind == "rows",
            cut_at=cut_at,
            replicas=replicas,
            record=kept_reads.owed(record),
            stats=stats,
        )
    return http_graphql.Field(
        dumps(compiled.root_field) + b":",
        template,
        run,
        plan_tuples(compiled.columns, written_by(plan)),
        answered.libpq_columns,
        kind=kind,
        limit=compiled.result_limit,
        alias=compiled.agg_alias if compiled.is_aggregate else None,
        to_one=to_one,
        cut_at=cut_at,
        replicas=replicas,
        record=kept_reads.owed(record),
        stats=stats,
    )


# -- a source, or an engine, whose Python driver runs the statement ------------------------------


@dataclass(frozen=True)
class _DriverRead:
    """A kept root field's statement as its source's Python driver runs it, and how its rows are
    written: as the Python pipeline runs and writes them (``endpoint._StreamedField``), its rows
    read from the driver's stream (``_pipeline._direct_plan_rows``) a batch at a time."""

    driver: Any  # DirectDriver
    statement: Any  # transpile.Lowered: the plan's DIRECT statement
    style: Any  # the driver's BindStyle
    columns: list[Any]  # the compiled field's ColumnRefs
    written_by: str | None
    kind: str  # "rows", "one" or "aggregate"
    limit: int | None
    alias: str | None

    def writer(self) -> Any:  # noqa: ANN401 -- graphql.FieldWriter
        """What writes its rows a batch at a time."""
        return _rows_writer(self)

    def answer(self, job: Any) -> None:  # noqa: ANN401 -- http_graphql.Job
        """Runs the statement with ``job``'s values, and hands ``job`` the field's text."""
        from provisa.api.data.endpoint import _row_kinds
        from provisa.core import sync_pool
        from provisa.executor.json_encoders import _encoders
        from provisa.federation.runtime_support import _STREAM_BATCH_ROWS

        statement = self.statement.bound(self.style, job.values())
        # Its wait for a connection began in the line: the pool has it wait only what is left of
        # that wait, and names the whole of it, as Python's own path does (REQ-2404). Only the
        # pool's wait reads it; the statement's execute is bounded by the request's deadline.
        with sync_pool.line_waited(left_s=job.pool_wait_left_s, whole_s=job.pool_wait_s):
            stream = kept_reads.now(self.driver.open_stream(statement))

        def batches() -> Iterator[list[tuple]]:
            while batch := kept_reads.now(stream.fetch(_STREAM_BATCH_ROWS)):
                yield batch

        try:
            kinds = _row_kinds(stream)
            _write_field(self, job, batches(), lambda held: _encoders().RowBatches(held, kinds))
        finally:
            kept_reads.now(stream.close())

    def no_connection(self, wait_s: float) -> BaseException | None:
        """What the source's pool tells a borrower that waited ``wait_s`` for a connection: a
        run no thread took in as long is answered so (REQ-2404), as Python's own path is. None
        when the request's deadline ended the wait: the answer is the request's timeout."""
        from provisa.core import sync_pool

        if sync_pool.cut_by_deadline(wait_s, self.driver._ACQUIRE_TIMEOUT):
            return None
        return self.driver.no_connection(wait_s)


@dataclass(frozen=True)
class _EngineRead:
    """A kept root field's statement as the engine's own driver runs it, and how its rows are
    written (REQ-2404): as the Python pipeline runs it (``_pipeline._engine_plan_rows``), and of
    the engine's Arrow columns, with no Python rows between."""

    engine: Any  # EngineRuntime
    tree: Any  # the plan's physical tree
    served: Any  # REQ-2152: whose names an error is told in
    authorization: Any  # GovernedPlanAuth: the kept plan's
    org_id: str
    env: str
    columns: list[Any]  # the compiled field's ColumnRefs
    written_by: str | None
    kind: str  # "rows", "one" or "aggregate"
    limit: int | None
    alias: str | None

    @classmethod
    def of(cls, plan: Any, engine: Any, tree: Any, *how: Any) -> _EngineRead:  # noqa: ANN401
        """``tree``: ``plan``'s physical tree, or the same with a tighter bound of its rows."""
        from provisa.core.request_context import active_env, require_current_org
        from provisa.federation.execution_auth import plan_authorization

        authorization = plan_authorization(plan)
        org_id, env = require_current_org(), active_env()
        return cls(engine, tree, plan.ctx, authorization, org_id, env, *how)

    def writer(self) -> Any:  # noqa: ANN401 -- graphql.FieldWriter
        """What writes its rows a batch at a time."""
        return _rows_writer(self)

    def answer(self, job: Any) -> None:  # noqa: ANN401 -- http_graphql.Job
        """Runs the statement with ``job``'s values, and hands ``job`` the field's text."""
        from provisa.api.data.endpoint import _row_kinds
        from provisa.core.request_context import serving
        from provisa.executor.drivers.duckdb_arrow import written_as_its_rows
        from provisa.executor.json_encoders import _encoders, arrow_batches
        from provisa.pgwire._pipeline import _mint_stamp

        statement = replace(self.engine.bound(self.tree, job.values()), served=self.served)
        # This run's own stamp: the kept plan's leaves the ring of those issued, as
        # served_plan's does.
        authorization = replace(self.authorization, stamp=_mint_stamp())
        with serving(self.org_id, self.env):  # what the engine has attached, it has for an org
            stream = self.engine.execute_engine_kept(statement, authorization=authorization)
            if stream is None:
                job.refused("a source it reads is attached first")
                return
            try:
                if written_as_its_rows(stream.schema):
                    _write_field(self, job, _held(stream.arrow_batches()), arrow_batches)
                else:
                    kinds = _row_kinds(stream)
                    _write_field(
                        self,
                        job,
                        stream.batches(),
                        lambda held: _encoders().RowBatches(held, kinds),
                    )
            finally:
                stream.close()

    def no_connection(self, wait_s: float) -> BaseException | None:
        """The engine has no pool: a run waits for a thread of its line until the request's
        deadline, and the answer is the request's timeout."""
        del wait_s
        return None


@dataclass(frozen=True)
class _EngineStatement(_EngineRead):
    """A kept ``/data/sql`` statement as the engine's own driver runs it: its rows as
    ``json_response.dumps`` writes them. ``columns``: each one's name, whether its values are
    written as integers, and whether as the JSON their text holds."""

    exact: bool = False  # REQ-2171: whether a decimal is written as text

    def writer(self) -> Any:  # noqa: ANN401 -- graphql.FieldWriter
        from provisa.executor.json_encoders import _encoders

        return _encoders().graphql.open_statement(self.columns, self.exact)


def engine_statement_field(
    plan: Any,  # noqa: ANN401 -- _Plan
    tree: Any,  # noqa: ANN401 -- its physical tree, its rows bounded
    state: Any,  # noqa: ANN401
    opens: bytes,
    template: bind.Template,
    columns: list[tuple[str, bool, bool]],
    *,
    cut_at: int | None,
    record: AuditRecord | None,
) -> http_graphql.Field:
    """A ``/data/sql`` statement the engine's own driver runs, as the adapter answers it (REQ-2404).
    ``columns``: as :class:`_EngineStatement`'s."""
    from provisa.core.settings_catalog_responses import exact_decimals

    assert _serving is not None  # http_sql.ObservedStatement.keep_answered
    run = kept_reads.run_of(plan, state)
    assert isinstance(run, kept_reads.OnLine)  # the engine has a kept_line
    how = (columns, None, "rows", None, None, exact_decimals())
    return http_graphql.Field.by_python(
        opens,
        template,
        _serving.lines.line(run.driver, run.name),
        _EngineStatement.of(plan, state.federation_engine, tree, *how),
        list=True,
        cut_at=cut_at,
        replicas=kept_reads.judged_replicas(plan),
        record=record,
        stats=None,
    )


def _held(batches: Iterator[Any]) -> Iterator[Any]:
    """The Arrow batches that hold rows."""
    return (batch for batch in batches if batch.num_rows)


def _rows_writer(read: _DriverRead | _EngineRead) -> Any:  # noqa: ANN401 -- graphql.FieldWriter
    """What writes the rows of a root field's list."""
    from provisa.executor.json_encoders import _encoders, plan_tuples

    return _encoders().graphql.open_field(plan_tuples(read.columns, read.written_by), read.limit)


def _write_field(
    read: _DriverRead | _EngineRead,
    job: Any,  # noqa: ANN401 -- http_graphql.Job
    batches: Iterator[Any],
    source: Callable[[list[Any]], Any],
) -> None:
    """Hands ``job`` the text of ``read``'s field, written of ``batches``; ``source``: batches of
    them as the encoders read them."""
    from provisa.executor.json_encoders import (
        _encoded,
        graphql_aggregate,
        graphql_field,
        single_row_body,
    )

    rows_read = 0
    if read.kind == "rows":
        writer = read.writer()
        for batch in batches:
            rows_read += len(batch)
            text = kept_reads.writing(lambda: _encoded(lambda: writer.push(source([batch]))))
            if text and not job.send(text, rows_read):
                return
        tail, rows, joined, truncated = kept_reads.writing(lambda: _encoded(writer.finish))
        job.done(tail, rows_read, rows, _warnings(truncated), joined)
        return
    held = list(batches)
    rows_read = sum(len(batch) for batch in held)
    if read.kind == "aggregate":
        alias = read.alias
        assert alias is not None  # _kept_field
        body = kept_reads.writing(
            lambda: graphql_aggregate(source(held), read.columns, alias, read.written_by)
        )
        job.done(body, rows_read, 0, [], {})
        return
    answer = kept_reads.writing(
        lambda: graphql_field(source(held), read.columns, read.limit, read.written_by)
    )
    body = kept_reads.writing(lambda: single_row_body(answer))
    job.done(body, rows_read, answer.rows or 0, _warnings(answer.truncated), answer.joined)


def _warnings(truncated: list[str]) -> list[str]:
    """Each to-one path that matched several rows, as the answer's ``extensions.warnings`` holds
    its warning."""
    from provisa.api.json_response import dumps
    from provisa.executor.serialize import to_one_truncated

    return [dumps(to_one_truncated(path).as_dict()).decode() for path in truncated]
