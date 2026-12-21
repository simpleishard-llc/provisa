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
(REQ-2404; docs/arch/compiled-operations.md, section 7).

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
another. What changes with no write in this process is looked at by :meth:`_Serving._tend`.

WHAT THE ADAPTER LEAVES TO PYTHON, done by one thread (:meth:`_Serving._tend`): connections for
psycopg's pool to close, the access log, the metered egress, and the requests' spans and metrics.

A SOURCE THAT IS NOT POSTGRESQL. The statement of a kept read of a MySQL, Oracle or SQL Server
source runs through the source's own Python driver and pool (:class:`_DriverRead`), on threads of
Python's that take each run from the source's line (:class:`_Lines`); the adapter does the rest of
the request. Those threads are the pool's size: a run waits its turn in the line within its
deadline, as a PostgreSQL read waits for its connection."""

# Requirements: REQ-2404, REQ-2403, REQ-596, REQ-1452, REQ-1905, REQ-1910

from __future__ import annotations

import functools
import json
import logging
import secrets
import threading
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from provisa.compiler.naming import POSTGRAPHILE_OPERATORS
from provisa._encoders import bind, http_graphql, redis
from provisa._encoders.plans import Epochs
from provisa.core import handed_failure, model_epochs, request_deadline
from provisa.security.redaction import note_live_credential
from provisa.transpiler.router import Route

if TYPE_CHECKING:
    import uvicorn
    from starlette.requests import Request

    from provisa.api.otel_setup import ServedTemplate
    from provisa.audit.writer import AuditRecord
    from provisa.core.connection_loop import LongLived

log = logging.getLogger(__name__)
_access = logging.getLogger("uvicorn.access")

#: What one org may keep: reads, and the memory they take.
_ENTRIES = 4096
_BYTES = 64 * 1024 * 1024
#: How long the tending thread waits for a connection to give back before it looks at the rest.
_TEND_S = 0.5

_FAILURE_HEADER = "x-provisa-kept-failure"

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
#: Stands for how old the response cache's answer is.
_AGE = b"{age}"


@dataclass(frozen=True)
class _ServerFacts:
    """What the HTTP server writes around an answer."""

    dated: bool
    headers: tuple[tuple[bytes, bytes], ...]
    access_log: bool


@dataclass(frozen=True)
class _Headers:
    """An answer's headers as they are written after its Date; for a page of another origin,
    before and after that origin; and of an answer the response cache gave, both the same way
    around its age as well."""

    own: bytes
    to_origin: tuple[bytes, bytes]
    hit: tuple[tuple[bytes, bytes], tuple[bytes, bytes, bytes]]


@dataclass
class _Front:
    """What the published front was built from."""

    generation: int
    home: str
    secured: bool


class _Serving:
    """This process's adapter: one, however many sockets its servers listen on."""

    def __init__(self, facts: _ServerFacts) -> None:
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
        # The requests whose reads are not kept, though nothing but compiling them says so.
        self._refused: set[_Refused] = set()
        self._refused_under = 0
        # The lines of the sources whose statements Python's drivers run.
        self.lines = _Lines(self.adapter)
        self._cancelling: threading.Thread | None = None

    # -- while the application serves -----------------------------------------------------------

    def start(self, state: Any) -> None:
        from provisa.core.connection_loop import spawn_long_lived

        self._stopping.clear()
        self._unannounced = None
        self._open = True
        model_epochs.watch(self._moved)
        self._tending = spawn_long_lived(self._tend(state), name="http-graphql-adapter")
        self._cancelling = threading.Thread(
            target=self._cancel, name="http-graphql-cancels", daemon=True
        )
        self._cancelling.start()

    async def stop(self) -> None:
        """Serve nothing more. Called once the servers have answered their last request."""
        with self._lock:
            self._open = False
            model_epochs.watch(None)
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

    def _moved(self) -> None:
        """Something a read may have been decided under has changed."""
        with self._lock:
            held = [org for org in self._orgs.values() if len(org)]
            if held:
                epochs = _epochs(model_epochs.current())
                for org in held:
                    org.publish(epochs)

    @property
    def serving(self) -> bool:
        return self._open

    def settled(self, org_id: str, request: _Asked, role: str | None) -> bool:
        """Whether ``request`` is already known: its read is kept, or is not one that is."""
        org = self._orgs.get(org_id)
        if org is not None and org.holds(request.headers, request.body, role):
            return True
        with self._lock:
            return (
                self._refused_under == model_epochs.current()
                and request.refused(org_id, role) in self._refused
            )

    def refuse(self, observed: Observed, org_id: str, role: str | None) -> None:
        """Compile the observed request no more to find that its read is not kept."""
        with self._lock:
            if self._refused_under != observed.generation or len(self._refused) >= _ENTRIES:
                self._refused.clear()
                self._refused_under = observed.generation
            self._refused.add(observed.asked.refused(org_id, role))

    def keep(
        self,
        observed: Observed,
        state: Any,
        org_id: str,
        role: str | None,
        read: tuple[Any, ...],
        **kept: Any,
    ) -> bool:
        """Keep a read decided under ``observed.generation``, unless something has moved since.
        ``read``: the variables it binds and its fields, or of one the response cache answers,
        that cache, the key and the fields' names and records."""
        from provisa.auth.wiring import resolve_default_org_id

        front = _Front(observed.generation, resolve_default_org_id(state.config), role is not None)
        headers = self._answer_headers(state)
        with self._lock:
            if not self._open or model_epochs.current() != observed.generation:
                return False
            org = self._orgs.get(org_id)
            if org is None:
                org = self._orgs[org_id] = http_graphql.Org(org_id, _ENTRIES, _BYTES)
                self._front = None
            if self._front != front:
                published = self._built(state, front, headers)
                if published is None:
                    return False
                self.adapter.publish(published)
                self._front = front
            epochs = _epochs(observed.generation)
            org.publish(epochs)
            asked = observed.asked
            keep = org.keep if observed.hit is None else org.keep_cached
            return keep(self.adapter, asked.headers, asked.body, role, *read, epochs=epochs, **kept)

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
            trusted=_trusted() if address.tls else None,
            most=POOL_MAX_CONNECTIONS,
        )
        with self._lock:
            return self._answers.setdefault(url, answers)

    def _answer_headers(self, state: Any) -> _Headers:
        """What is written after an answer's Date."""
        own, to_origin = self._headers_of(state, _ANSWER_HEADERS)
        hit, hit_to_origin = self._headers_of(state, _hit_headers(_AGE))
        before, _, after = hit.partition(_AGE)
        first, _, rest = hit_to_origin.partition(_AGE)
        return _Headers(
            own,
            _around(to_origin, _ORIGIN.encode()),
            ((before, after), (first, *_around(rest, _ORIGIN.encode()))),
        )

    def _headers_of(self, state: Any, answer: list[tuple[bytes, bytes]]) -> tuple[bytes, bytes]:
        """An answer's headers, and those of one to a page of another origin: the server's, the
        route's, the response middleware's, then the CORS policy's."""
        from provisa.api.middleware.cors import headers_to
        from provisa.api.middleware.response_headers import request_headers

        own = [*self.facts.headers, *answer, *request_headers(state, "/data/graphql")]
        return _written(own), _written(headers_to(_ORIGIN, own))

    def _built(self, state: Any, front: _Front, headers: _Headers) -> http_graphql.Front | None:
        from provisa.audit.context import ANONYMOUS_USER
        from provisa.auth import kept_principals
        from provisa.core.limits import request_timeout_for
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
        orgs = []
        for org_id, org in self._orgs.items():
            runtime = state.org_registry.get(org_id)
            if runtime is not None and runtime.model_stamp is not None:
                orgs.append((org, runtime.model_stamp))
        return http_graphql.Front(
            orgs,
            home=front.home,
            secured=secured,
            anonymous=ANONYMOUS_USER,
            timeout_s=request_timeout_for("graphql"),
            batch_rows=_STREAM_BATCH_ROWS,
            dated=self.facts.dated,
            headers=headers.own,
            origin_headers=headers.to_origin,
            hit_headers=headers.hit,
            access_log=self.facts.access_log,
        )

    # -- what the adapter leaves to Python ------------------------------------------------------

    async def _tend(self, state: Any) -> None:
        """Until the adapter stops: whatever it owes Python, and what changes unannounced."""
        from provisa.executor.drivers.postgresql import PostgreSQLDriver

        try:
            while True:
                last = self._stopping.is_set()
                for held in self.adapter.take_returned(0.0 if last else _TEND_S):
                    try:
                        PostgreSQLDriver.put_back(held)
                    except Exception:
                        # Lost to its pool, which opens another; the rest go back.
                        log.exception("a connection could not be given back to its pool")
                self._settle()
                self.lines.close_gone()
                if last:
                    return
                await self._look(state)
        finally:
            # Nothing is answered that nothing settles: every request is Python's from here.
            with self._lock:
                self._open = False
                self.adapter.publish(None)
                self._front = None

    def _cancel(self) -> None:
        """Until the adapter stops: the statement of each run of Python's whose client left is
        cancelled through its driver, as Python's own request's is (``ClientWatch``), and each run
        no thread took in time is told what its source's pool says (:func:`_untaken`), off the
        listener's thread."""
        from provisa.core.request_deadline import CLIENT_DISCONNECTED

        while True:
            last = self._stopping.is_set()
            for deadline in self.adapter.take_cancelled(0.0 if last else _TEND_S):
                deadline.expire(CLIENT_DISCONNECTED)
            for job, wait_s in self.adapter.take_untaken():
                _untaken(job, wait_s)
            if last:
                return

    def _settle(self) -> None:
        """The access log, the metered bytes, the spans and the metrics of the requests answered."""
        from provisa.api.otel_setup import record_served
        from provisa.core import egress

        for org_id, sent in self.adapter.take_egress().items():
            egress.report(org_id, sent)
        for ip, port, status in self.adapter.take_log():
            _access.info(
                '%s - "%s %s HTTP/%s" %d', f"{ip}:{port}", "POST", "/data/graphql", "1.1", status
            )
        for name, why in self.adapter.take_cut():
            log.warning("GraphQL root %r failed part way: %s", name, why)
        for traced in self.adapter.take_traces():
            record_served(*traced)

    async def _look(self, state: Any) -> None:
        """End every kept read when the licence notice, or the operator's debug-trace windows as
        another process wrote them, are not what they were."""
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
        seen = (request_headers(state, "/data/graphql"), windows)
        if seen != self._unannounced:
            self._unannounced = seen
            if not first:
                model_epochs.moved()


def _epochs(generation: int) -> Epochs:
    """The one number in the place of each version: every one of them moves it."""
    return Epochs(
        "",
        generation,
        governance=generation,
        replicas=generation,
        hot=generation,
        views=generation,
        sources=generation,
        engine=generation,
    )


def _written(headers: list[tuple[bytes, bytes]]) -> bytes:
    return b"".join(name + b": " + value + b"\r\n" for name, value in headers)


def _around(text: bytes, value: bytes) -> tuple[bytes, bytes]:
    before, found, after = text.partition(value)
    assert found  # the CORS policy allows credentials, so it names the origin
    return before, after


def _trusted() -> list[bytes]:
    """The certificate authorities redis-py checks a server's certificate against when a URL names
    none, each as DER: what OpenSSL reads of its default file and directory."""
    import ssl
    from pathlib import Path

    context = ssl.create_default_context()
    paths = ssl.get_default_verify_paths()
    if paths.capath is not None:
        # OpenSSL reads the directory as it meets each authority, so the context lists none of it.
        for held in Path(paths.capath).glob("[0-9a-f]*.[0-9]"):
            context.load_verify_locations(held)
    return context.get_ca_certs(binary_form=True)


_serving: _Serving | None = None
#: The application's state, while it serves.
_ready: Any = None


async def adapter_for(config: uvicorn.Config) -> http_graphql.Adapter | None:
    """The adapter the compiled listener of the server of ``config`` asks first. None for a server
    whose limits only uvicorn applies, or that writes other headers than this process's first."""
    global _serving
    if config.limit_concurrency is not None or config.limit_max_requests is not None:
        return None
    facts = _ServerFacts(
        dated=config.date_header,
        headers=tuple(config.encoded_headers),
        access_log=config.access_log and _access.isEnabledFor(logging.INFO),
    )
    if _serving is None:
        _serving = _Serving(facts)
        request_deadline.expires_elsewhere(_serving.adapter.expire)
        # uvicorn starts an application before its sockets listen.
        if _ready is not None:
            await _begin(_ready)
    return _serving.adapter if _serving.facts == facts else None


async def start(state: Any) -> None:
    """Keep reads from now on: the application is ready to serve."""
    global _ready
    _ready = state
    if _serving is not None:
        await _begin(state)


async def _begin(state: Any) -> None:
    assert _serving is not None
    if state.admin_db is not None and state.admin_db.engine.dialect.name == "postgresql":
        from provisa.auth import kept_principals

        kept_principals.open_store(state)
    _serving.start(state)


async def stop() -> None:
    """Keep and serve nothing more: the application is stopping."""
    global _ready
    _ready = None
    if _serving is None:
        return
    await _serving.stop()
    from provisa.auth import kept_principals

    kept_principals.close_store()


def served() -> int:
    """The requests this process's adapter has answered."""
    return 0 if _serving is None else _serving.adapter.served


# -- one request, observed ------------------------------------------------------------------------


#: An org, its principal's role, a body, and the names of the headers sent with it.
_Refused = tuple[str, str | None, bytes, tuple[str, ...]]


@dataclass(frozen=True)
class _Asked:
    headers: list[tuple[str, str]]
    body: bytes

    def refused(self, org_id: str, role: str | None) -> _Refused:
        sent = (
            f"{name}:{value}" if name in ("accept", "x-provisa-role", "x-org-provisa") else name
            for name, value in self.headers
        )
        return org_id, role, self.body, tuple(sorted(sent))


@dataclass(frozen=True)
class _Decided:
    """The role, the schema and the directives the request is answered by."""

    role: dict[str, Any]
    role_id: str
    schema: Any
    ctx: Any
    directives: Any


class _Pythons(Exception):
    """Why a read is not kept: every request of it is Python's."""


@dataclass
class Observed:
    """A request the Python pipeline answers, and what it decided in doing so."""

    generation: int
    asked: _Asked
    secured: bool
    records: list[AuditRecord]
    fields: list[Any] = field(default_factory=list)  # endpoint._StreamedField, as answered
    hit: Any = None  # cache.store.CachedResult, when the response cache answered
    limit_s: float | None = None
    decided: _Decided | None = None
    warned: bool = False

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
        except (_Pythons, SourceBeingRebuilt) as why:  # REQ-1914: its source has moved since
            log.debug("a GraphQL read is not kept: %s", why)

    def _keep(self, raw_request: Request, state: Any, request: Any, response: Any) -> None:
        from provisa.auth import kept_principals
        from provisa.core.request_context import require_current_org

        serving, decided = _serving, self.decided
        if serving is None or not serving.serving:
            raise _Pythons("the application is stopping")
        if decided is None or self.limit_s is None or not self.fields:
            raise _Pythons("it was not answered as a streamed read")
        if response.status_code != 200 or self.warned:
            raise _Pythons("it was refused, or answered with a warning")
        if self.secured and kept_principals.opened() is None:
            raise _Pythons("no principal is kept here")
        _check_request(decided.directives, cached=self.hit is not None)
        _check_deployment(state)
        org_id = require_current_org()
        _check_org(state, org_id, decided.role, decided.role_id)
        for answered in self.fields:
            _check_answer(answered.plan, cached=self.hit is not None)
        if self.hit is None:
            for answered in self.fields:
                _check_plan(answered, state)
            _check_cut(self.fields, state)
            plan = self.fields[0].plan
            if any(
                f.plan.route != plan.route or f.plan.source_id != plan.source_id
                for f in self.fields
            ):
                raise _Pythons("its root fields are read from several sources")
        # A field's own record each, then the request's (audit.graphql).
        if len(self.records) != len(self.fields) + 1:
            raise _Pythons(f"{len(self.records)} audit records for {len(self.fields)} fields")
        headers = [(k.lower(), v) for k, v in response.raw_headers]
        # How old the answer is, it said as it was found.
        age = dict(headers).get(b"x-provisa-cache-age", b"")
        if headers != (_ANSWER_HEADERS if self.hit is None else _hit_headers(age)):
            raise _Pythons(f"its answer's headers are {headers}")
        principal = decided.role_id if self.secured else None
        if serving.settled(org_id, self.asked, principal):
            return
        trace = _template(org_id, [f.plan for f in self.fields], cached=self.hit is not None)
        try:
            if self.hit is not None:
                read, more = self._cached(serving, state), {}
            else:
                read, more = self._compiled(state, request)
            self._give(serving, raw_request, state, org_id, principal, read, trace=trace, **more)
        except _Pythons:
            serving.refuse(self, org_id, principal)
            raise

    def _compiled(self, state: Any, request: Any) -> tuple[tuple[Any, ...], dict[str, Any]]:
        """The read as statements the adapter runs."""
        assert self.decided is not None  # _keep()
        binding = _Binding.of(request, self.decided.ctx, [f.compiled for f in self.fields])
        fields = [
            _kept_field(f, n, binding, state, record)
            for n, (f, record) in enumerate(zip(self.fields, self.records))
        ]
        plan = self.fields[0].plan
        if plan.route == Route.ENGINE:
            # REQ-2404: read on a connection the engine's read pool lends, as Python read it.
            pool, source_id = state.federation_engine.lent_pool().pool_name, ""
        else:
            source_id = plan.source_id
            pool = plan.handles(state).get(source_id).pool_name
        until = [f.plan.replicas_fresh_until for f in self.fields]
        valid_until = min((u.timestamp() for u in until if u is not None), default=None)
        return (binding.names, fields), {
            "source_id": source_id,
            "pool": pool,
            "valid_until": valid_until,
        }

    def _cached(self, serving: _Serving, state: Any) -> tuple[Any, ...]:
        """The read as the answer the response cache keeps of it. Its key holds the statement as
        governed for the role, and every value given."""
        from provisa.api.json_response import dumps

        store = state.response_cache_store
        answers = None if store.url is None else serving.answers(store.url)
        if answers is None:
            raise _Pythons("only Python reads the response cache's store")
        return (
            answers,
            store.entry_key(self.hit.key, self.hit.tenant_id),
            [dumps(f.compiled.root_field) + b":" for f in self.fields],
            [_owed(record) for record in self.records[:-1]],
        )

    def _give(
        self,
        serving: _Serving,
        raw_request: Request,
        state: Any,
        org_id: str,
        principal: str | None,
        read: tuple[Any, ...],
        **more: Any,
    ) -> None:
        from provisa.audit.writer import audit_writer
        from provisa.security.sni import org_from_host

        assert self.limit_s is not None  # _keep()
        host = raw_request.headers.get("host", "")
        serving.adapter.host(host, org_from_host(host))
        if not serving.keep(
            self,
            state,
            org_id,
            principal,
            read,
            role_limit_ms=int(self.limit_s * 1000),
            record=_owed(self.records[-1]),
            queue=audit_writer().queue,
            **more,
        ):
            raise _Pythons("the adapter does not read such a request, or a change overtook it")


#: An answer's headers as the route gives them, on a kept read: JSON, and no cached answer.
_ANSWER_HEADERS = [(b"x-provisa-cache", b"MISS"), (b"content-type", b"application/json")]


def _hit_headers(age: bytes) -> list[tuple[bytes, bytes]]:
    """Those of an answer the response cache gave, ``age`` seconds old."""
    return [
        (b"x-provisa-cache", b"HIT"),
        (b"x-provisa-cache-age", age),
        (b"content-type", b"application/json"),
    ]


_observed: ContextVar[Observed | None] = ContextVar("provisa_observed_read", default=None)


async def observe(raw_request: Request) -> Observed | None:
    """The current request, when the adapter may be given its next like: called before anything is
    decided for it. Binds the failure the adapter met, when it handed this request over."""
    if _serving is None or not _serving.serving:
        return None
    from provisa.audit.writer import request_records

    scope = raw_request.scope
    if scope["method"] != "POST" or scope["path"] != "/data/graphql" or scope["query_string"]:
        return None
    named = raw_request.headers.get(_FAILURE_HEADER)
    if named is not None:
        _bind_failure(named)
        return None
    began: int | None = scope["state"].get("model_generation")
    if began is None:
        return None  # its caller was not resolved by the authentication middleware
    headers = [(k.decode("latin-1"), v.decode("latin-1")) for k, v in scope["headers"]]
    observed = Observed(
        generation=began,
        asked=_Asked(headers, await raw_request.body()),
        secured=scope["state"]["secured"],
        records=[],
    )
    _observed.set(observed)
    request_records.set(observed.records)
    return observed


def observed_request() -> Observed | None:
    """The current request's observation, when it has one."""
    return _observed.get()


def _bind_failure(named: str) -> None:
    assert _serving is not None  # observe() found it
    failure = _serving.adapter.take_failure(named)
    if failure is None:
        return  # a client's own header: it names nothing
    number, kind, sqlstate, message, fields, raised = failure

    def error() -> BaseException:
        if kind == "raised":
            assert raised is not None  # the adapter gives the exception of every raised failure
            return raised
        if kind == "deadline":
            deadline = request_deadline.current()
            assert deadline is not None  # every request has one (REQ-1905)
            return deadline.spent()
        from provisa.executor.drivers.postgresql import failed_statement

        return failed_statement(None if kind == "lost" else sqlstate, message, fields)

    handed_failure.bind(number, error)


# -- what may be kept -----------------------------------------------------------------------------


def _check_request(directives: Any, *, cached: bool) -> None:
    """``cached``: the response cache answered it, as it asked."""
    from provisa.compiler.directives import QueryDirectives

    if cached:
        directives = replace(directives, cache_opt_in=False, cache_ttl=None)
    if directives != QueryDirectives():
        raise _Pythons("it says how it is to be answered")


def _check_deployment(state: Any) -> None:
    """What this deployment has done for each request that only Python does."""
    from provisa import otel_compat
    from provisa.api.app import rebuild_in_progress
    from provisa.core import process_mode

    if process_mode.is_coordinator():
        raise _Pythons("a coordinator serves no data")
    if state.approval_hook is not None:
        raise _Pythons("the approval hook is asked for every statement")  # REQ-203
    if state.security_high:
        raise _Pythons("high security checks each request")
    if otel_compat.process_trace_detail() != "normal":
        raise _Pythons("every stage has a span")
    if rebuild_in_progress():
        raise _Pythons("the model is being rebuilt")


def _check_org(state: Any, org_id: str, role: dict[str, Any], role_id: str) -> None:
    """What decides a request of ``role`` in the org by more than the model."""
    from provisa.core.environments import PROD
    from provisa.core.org_ids import is_demo_sandbox
    from provisa.core.request_context import active_env
    from provisa.core.trace_scope import held_windows
    from provisa.entitlements.runtime import names_anyone
    from provisa.mv.load_window import has_windowed_views

    if active_env() != PROD:
        raise _Pythons("it is served by another environment than production")
    if is_demo_sandbox(org_id):
        raise _Pythons("a sandbox's every request is recorded as its use")  # REQ-2006
    if (role.get("rate_limit") or {}).get("requests_per_second") is not None:
        raise _Pythons("Python counts the role's requests")  # REQ-1174
    if names_anyone(state, role_id):
        raise _Pythons("a person's own lists may narrow the role")  # REQ-2219
    if has_windowed_views(state):
        raise _Pythons("a view is read only within its window")  # REQ-2066
    # REQ-1910: an open window traces whatever it covers; unread, it is not known to be closed.
    if state.admin_db is not None and held_windows(state.admin_db) != ():
        raise _Pythons("a debug-trace window is open, or they were not read lately")


#: What a plan holds when more than its one statement answers it, or its answer says more.
_MORE_THAN_A_READ = (
    "cache_hit",
    "materialize",
    "auto_deliver",
    "temp",
    "kept",
    "two_step",
    "staged",
    "code_write",
    "keyed_write",
    "scratch",
    "embedded",
    "columns",
    "no_rows_yet",
    "tier_caps",
    "live_caps",
    "warnings",
    "cache_zone",
    "replicas_read",
    "stored_views",
    "views_read",
    "answered_in",
    "pk_bounds",
    "optimizations",
    "limit_outcome",
    "writes_tables",
    "reads_session",
    "session_hints",
)

#: Those of them that say only how the statement's rows are read, and so say nothing of an answer
#: the response cache gives: no statement is run for it, by Python or by the adapter. The rest stay
#: Python's on a hit too. ``tier_caps``: the org's plan is asked for on every request, and may
#: refuse it. ``warnings``, ``no_rows_yet``: Python gives no such answer from the cache.
#: ``reads_session``: the answer is the one caller's whose values the statement reads.
#: ``cache_zone``: part of the cache's key that the session says and the request does not.
#: ``replicas_read``, ``views_read``, ``answered_in``, ``limit_outcome``: set by running the
#: statement, so the answer was not the cache's. The others are a write, a delivery, or a read of
#: several steps.
_OF_THE_RUN = frozenset(
    {
        "pk_bounds",  # the rows a table replicated by key is asked for
        "live_caps",  # the sources whose connections the run waits for (REQ-1909)
        "session_hints",  # the engine's settings: the request's own are refused by _check_request
        "scratch",  # what was landed for the statement to read, and nothing else reads (REQ-1986)
        "stored_views",  # the views it would read the stored rows of
        "optimizations",  # what the statement reads in a table's place; a view: _check_answer
    }
)


def _check_answer(plan: Any, *, cached: bool) -> None:
    """Whether the field's answer is one statement's and nothing more, or one the response cache
    keeps (``cached``), and the role's."""
    if not cached and not plan.replicas_aged:
        raise _Pythons("more than their age says the replicas it reads are fresh")
    for name in _MORE_THAN_A_READ:
        if not getattr(plan, name) or (cached and name in _OF_THE_RUN):
            continue
        if name == "replicas_read" and not cached:
            # REQ-2404: fresh for its reader by their age alone, the read is kept until the first
            # is not (Observed._compiled), and a new generation of any ends it (replica_state_view).
            continue
        raise _Pythons(f"its plan has {name}")
    # A view is read in its tables' place until its refresh time passes, which moves no epoch:
    # from then on the record of a cached answer names the tables' sources, not the view's.
    if any(label.startswith("materialized view: ") for label in plan.optimizations):
        raise _Pythons("a materialized view answers it, until its time passes")
    from provisa.compiler import temp_tables

    if temp_tables.slot_key():
        raise _Pythons("its session holds temporary tables")


def _check_plan(answered: Any, state: Any) -> None:
    """Whether the field was one statement on a PostgreSQL source, on a source whose Python
    driver runs it for the adapter (:func:`_run_by_python`), or on the PostgreSQL engine on a
    connection its read pool lent (REQ-2404), whose values every request of the read gives."""
    from provisa.executor.drivers.postgresql import PostgreSQLDriver
    from provisa.pgwire._pipeline import wakes_engine
    from provisa.transpiler.router import CODE_SOURCES

    plan, compiled = answered.plan, answered.compiled
    if plan.cache_opt_in:
        raise _Pythons("its answer is kept by the response cache, which had none")
    if plan.route == Route.ENGINE:
        if plan.engine_explain is not None:
            raise _Pythons("it explains its statement")
        if wakes_engine(state):
            raise _Pythons("the engine is woken for each read")  # REQ-1448
        if any(state.source_types.get(s) in CODE_SOURCES for s in plan.sources or ()):
            raise _Pythons("a code source's sidecar is started again for a read")  # REQ-2267
        # Only a read the engine lends a connection (EngineRuntime.lends) says how its columns
        # are encoded from libpq: libpq_columns, below.
        if answered.libpq_columns is None:
            raise _Pythons("the encoder does not read one of its columns from libpq")
    elif plan.route != Route.DIRECT or plan.direct is None or plan.direct_explain is not None:
        raise _Pythons(f"its route is {plan.route}")
    else:
        pools = plan.handles(state)  # REQ-1914: refused a source moved since the plan's model
        if not pools.has(plan.source_id):
            raise _Pythons("its source is not open")
        driver = pools.get(plan.source_id)
        if type(driver) is not PostgreSQLDriver and not _run_by_python(driver):
            raise _Pythons(
                f"its source's driver, {type(driver).__name__}, runs no statement for it"
            )
        if type(driver) is PostgreSQLDriver and answered.libpq_columns is None:
            raise _Pythons("the encoder does not read one of its columns from libpq")
    if compiled.api_args or compiled.gql_remote_extra_selections:
        raise _Pythons("part of it is asked of an API")


def _check_cut(fields: list[Any], state: Any) -> None:
    """Whether a row limit that may cut the answer is settled before any of it is sent: the
    warning is in the answer's head (REQ-1949), and the adapter sends an answer of more rows than
    a batch as it reads them."""
    from provisa.executor.drivers.postgresql import row_bound
    from provisa.federation.runtime_support import _STREAM_BATCH_ROWS

    if all(f.plan.row_limit is None for f in fields):
        return
    for f in fields:
        compiled = f.compiled
        if compiled.single_row or (compiled.is_aggregate and not compiled.has_nodes):
            continue
        if f.plan.route != Route.ENGINE and _run_by_python(
            f.plan.handles(state).get(f.plan.source_id)
        ):
            most = _stated_bound(f.plan.direct.tree, f.plan.exec_params or [])
        else:
            most = row_bound(_bound_statement(f.plan, state))
        if most is None or most > _STREAM_BATCH_ROWS:
            raise _Pythons("a row limit may cut it past one batch")


def _bound_statement(plan: Any, state: Any) -> Any:  # noqa: ANN401 -- a BoundStatement
    """The statement ``plan`` runs, with its values: on its source, or on the engine."""
    if plan.route == Route.ENGINE:
        from provisa.pgwire._pipeline import engine_statement

        return engine_statement(plan, state.federation_engine)
    return plan.bound_statement(plan.handles(state))  # REQ-1914


def _stated_bound(tree: Any, values: list[Any]) -> int | None:  # noqa: ANN401 -- a lowered tree
    """The most rows a lowered statement can return, when its outermost row count says so (a
    LIMIT, TOP or FETCH FIRST, in whichever form its dialect writes it): a number, or a value bound
    as ``$N``. None when it states none. (REQ-913: read from the tree, never the text.)"""
    import sqlglot.expressions as exp

    stated = tree.args.get("limit")
    if isinstance(stated, exp.Limit):
        count = stated.expression
    elif isinstance(stated, exp.Fetch):
        count = stated.args.get("count")
    else:
        stated = tree.args.get("fetch")
        count = stated.args.get("count") if isinstance(stated, exp.Fetch) else None
    if isinstance(count, exp.Literal) and count.is_int:
        return int(count.this)
    if isinstance(count, exp.Parameter) and isinstance(count.this, exp.Literal):
        at = int(count.this.this) - 1
        value = values[at] if 0 <= at < len(values) else None
        return value if type(value) is int else None
    return None


# -- which variables a kept read binds ------------------------------------------------------------


@dataclass
class _Binding:
    """The request's variables a kept read binds (``names``), and for each root field the values
    of its statement, with the variable each bound one is. A value written in the query's text is
    one of its variables, named by its number as the adapter reads it (``http_graphql.written``,
    REQ-1877): two texts that differ only in it share the read."""

    names: list[str]
    values: list[list[Any]]
    variables: list[dict[int, str]]
    types: dict[str, str]

    @classmethod
    def of(cls, request: Any, ctx: Any, compiled: list[Any]) -> _Binding:
        from graphql import parse

        from provisa.compiler.params import ValueUse, recorded_uses
        from provisa.compiler.parser import coerce_variable_defaults
        from provisa.compiler.sql_gen import compile_query
        from provisa.compiler.sql_where import TimestampText

        given = request.variables or {}
        query = request.query
        document = parse(query)
        statements = [_statement(c) for c in compiled]

        def compiles(
            text: Any, variables: dict[str, Any], reads: Callable[[ValueUse], bool]
        ) -> list[tuple[str, list[Any]]] | None:
            """The statements of ``text`` with ``variables``; None when the compiler reads the
            value ``reads`` names at any place of it, though it binds it at others, or binds it by
            a step that may refuse or change another (``ValueUse.read``): the adapter binds each as
            it is sent. A timestamp bound with a space for its 'T' is bound as sent (``_spells``)."""
            variables = coerce_variable_defaults(text, variables)
            with recorded_uses() as uses:
                try:
                    fields = compile_query(text, ctx, variables)
                except (ValueError, TypeError):
                    return None
            if any(
                reads(use) for use in uses.not_as_given() if not isinstance(use.read, TimestampText)
            ):
                return None
            return [_statement(c) for c in fields]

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

        binding = cls([], [list(values) for _, values in statements], [{} for _ in compiled], {})

        def bind_as(name: str, declared: str, value: Any, probed: Callable[[Any], Any]) -> None:
            probes = _PROBES.get(type(value))
            if probes is None or not http_graphql.bindable(json.dumps(value)):
                return
            places = [_places(statements, value, probed(probe), probe) for probe in probes]
            if places[0] is None or places[0] != places[1]:
                return
            binding.names.append(name)
            binding.types[name] = declared
            for at, place in places[0]:
                binding.variables[at][place] = name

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


def _statement(compiled: Any) -> tuple[str, list[Any]]:
    """A root field's statement as the pipeline is given it, and its values."""
    entry = compiled.pipeline_statement()
    return entry.text, list(entry.exec_params or [])


def _places(
    held: list[tuple[str, list[Any]]],
    value: Any,
    probed: list[tuple[str, list[Any]]] | None,
    probe: Any,
) -> list[tuple[int, int]] | None:
    """Where ``probe`` stands in place of ``value``: each root field's number and the value's.
    None unless that is all that differs."""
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
            places.append((at, place))
    return places or None


def _spells(bound: Any, value: Any) -> bool:
    """Whether the compiler bound ``value`` as ``bound``: itself, or a timestamp with a space for
    its 'T' (``sql_where.timestamp_text``). A kept read binds the value as it is sent: it runs on
    PostgreSQL, whose cast reads the two alike."""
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


def _kept_field(
    answered: Any, number: int, binding: _Binding, state: Any, record: AuditRecord
) -> http_graphql.Field:
    """The field as the adapter answers it."""
    from provisa.api.json_response import dumps
    from provisa.executor.json_encoders import plan_tuples, written_by
    from provisa.executor.serialize import to_one_truncated

    plan, compiled = answered.plan, answered.compiled
    values = list(plan.exec_params or [])
    given = binding.values[number]
    if len(values) != len(given) or any(
        type(a) is not type(b) or a != b for a, b in zip(values, given)
    ):
        raise _Pythons("the pipeline changed the values the compiler gave")
    variables = binding.variables[number]
    if plan.route == Route.ENGINE:
        from provisa.transpiler.transpile import Lowered

        # REQ-2404: as the engine's read pool runs it (PgFederationRuntime.lent_read).
        written = Lowered(plan.physical_tree, "postgres").numbered(len(values)).compiled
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
        raise _Pythons(f"the binder holds no such value: {why}") from why
    nested = set()
    for path in {c.nested_in for c in compiled.columns if c.nested_in}:
        parts = path.split(".")
        nested.update(".".join(parts[:n]) for n in range(1, len(parts) + 1))
    kind = "aggregate" if compiled.is_aggregate else "one" if compiled.single_row else "rows"
    to_one = {path: dumps(to_one_truncated(path).as_dict()).decode() for path in nested}
    cut_at = None if plan.row_limit is None else plan.row_limit.limit
    handles = None if plan.route == Route.ENGINE else plan.handles(state)  # REQ-1914
    driver = None if handles is None else handles.get(plan.source_id)
    if handles is not None and _run_by_python(driver):
        assert _serving is not None  # _keep()
        read = _DriverRead(
            driver,
            plan.direct,
            handles.bind_style(plan.source_id),
            compiled.columns,
            written_by(plan),
            kind,
            compiled.result_limit,
            compiled.agg_alias if compiled.is_aggregate else None,
        )
        return http_graphql.Field.by_python(
            dumps(compiled.root_field) + b":",
            template,
            _serving.lines.line(driver, plan.source_id),
            read,
            list=kind == "rows",
            cut_at=cut_at,
            record=_owed(record),
        )
    # A source the adapter reads on its own connections: the engine's read pool, or the
    # PostgreSQL source's own (REQ-1914). A driver that runs the statement itself has no lender.
    if plan.route == Route.ENGINE:
        lender = state.federation_engine.lent_pool().lender
    else:
        lender = plan.handles(state).get(plan.source_id).lender
    return http_graphql.Field(
        dumps(compiled.root_field) + b":",
        template,
        lender,
        plan_tuples(compiled.columns, written_by(plan)),
        answered.libpq_columns,
        kind=kind,
        limit=compiled.result_limit,
        alias=compiled.agg_alias if compiled.is_aggregate else None,
        to_one=to_one,
        cut_at=cut_at,
        record=_owed(record),
    )


def _owed(record: AuditRecord) -> AuditRecord | None:
    """``record`` when something comes of one like it: with the query audit log off, nothing
    metered, no grant to mark and no Hot count, a request pays for none (REQ-596)."""
    return record if record.is_read else None


def _template(org_id: str, plans: list[Any], *, cached: bool) -> ServedTemplate | None:
    """What the server span and the metrics of each request of the read are written from: this
    request's. None when neither is."""
    from provisa.api import otel_setup
    from provisa.observability.request_facts import NO_ENGINE

    span = None
    if otel_setup.serves_spans():
        span = otel_setup.served_span()
        if span is None:
            raise _Pythons("this request of it has no span to write the next one's from")
    statements = ()
    if otel_setup.counts_requests():
        statements = tuple(
            # As request_facts.observe_plan counts a statement the response cache answered.
            otel_setup.ServedStatement("cache", NO_ENGINE)
            if cached
            else otel_setup.ServedStatement(p.route.name.lower(), p.dialect)
            for p in plans
        )
    if span is None and not statements:
        return None
    return otel_setup.ServedTemplate(org_id, span, statements)


# -- a source whose Python driver runs the statement ----------------------------------------------


def _run_by_python(driver: Any) -> bool:
    """Whether a kept read of ``driver``'s source has its statement run by the driver itself, for
    the adapter. REQ-2404 (amended 2026-12-14): a direct source that is not PostgreSQL, where its
    driver's call leaves room under the budget of a request; measured for MySQL, Oracle and SQL
    Server, the drivers named here. Any other is Python's, request and all. The MySQL family's is
    the Rust driver (REQ-2415), whose statements Python calls as it called PyMySQL's."""
    from provisa.executor.drivers.mysql import MySQLDriver
    from provisa.executor.drivers.mysql_rust import MySQLRustDriver
    from provisa.executor.drivers.oracle import OracleDriver
    from provisa.executor.drivers.sqlserver import SQLServerDriver

    return type(driver) in (MySQLDriver, MySQLRustDriver, OracleDriver, SQLServerDriver)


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

    def answer(self, job: Any) -> None:  # noqa: ANN401 -- http_graphql.Job
        """Runs the statement with ``job``'s values, and hands ``job`` the field's text."""
        from provisa.api.data.endpoint import _row_kinds
        from provisa.executor.json_encoders import (
            _encoded,
            _encoders,
            graphql_aggregate,
            graphql_field,
            plan_tuples,
            single_row_body,
        )
        from provisa.federation.runtime_support import _STREAM_BATCH_ROWS

        from provisa.core import sync_pool

        statement = self.statement.bound(self.style, job.values())
        # Its wait for a connection began in the line: the pool has it wait only what is left of
        # that wait, and names the whole of it, as Python's own path does (REQ-2404). Only the
        # pool's wait reads it; the statement's execute is bounded by the request's deadline.
        with sync_pool.line_waited(left_s=job.pool_wait_left_s, whole_s=job.pool_wait_s):
            stream = _now(self.driver.open_stream(statement))
        try:
            kinds = _row_kinds(stream)
            row_batches = _encoders().RowBatches
            read = 0
            if self.kind == "rows":
                writer = _encoders().graphql.open_field(
                    plan_tuples(self.columns, self.written_by), self.limit
                )
                while batch := _now(stream.fetch(_STREAM_BATCH_ROWS)):
                    read += len(batch)
                    text = _writing(
                        lambda: _encoded(lambda: writer.push(row_batches([batch], kinds)))
                    )
                    if text and not job.send(text, read):
                        return
                tail, rows, _joined, truncated = _writing(lambda: _encoded(writer.finish))
                job.done(tail, read, rows, _warnings(truncated))
                return
            batches = []
            while batch := _now(stream.fetch(_STREAM_BATCH_ROWS)):
                read += len(batch)
                batches.append(batch)
            if self.kind == "aggregate":
                alias = self.alias
                assert alias is not None  # _kept_field
                body = _writing(
                    lambda: graphql_aggregate(
                        row_batches(batches, kinds), self.columns, alias, self.written_by
                    )
                )
                job.done(body, read, 0, [])
                return
            answer = _writing(
                lambda: graphql_field(
                    row_batches(batches, kinds), self.columns, self.limit, self.written_by
                )
            )
            body = _writing(lambda: single_row_body(answer))
            job.done(body, read, answer.rows or 0, _warnings(answer.truncated))
        finally:
            _now(stream.close())

    def no_connection(self, wait_s: float) -> BaseException:
        """What the source's pool tells a borrower that waited ``wait_s`` for a connection: a
        run no thread took in as long is answered so (REQ-2404), as Python's own path is."""
        return self.driver.no_connection(wait_s)


def _untaken(job: Any, wait_s: float) -> None:  # noqa: ANN401 -- http_graphql.Job
    """A run no thread of its line took in ``wait_s``, as long as its source's pool has a borrower
    wait for a connection: its request raises what the pool raises at such a borrower
    (``_DriverRead.no_connection``), as Python's own path does (REQ-2404)."""
    read: _DriverRead = job.reader
    try:
        error = read.no_connection(wait_s)
    except Exception as exc:  # noqa: BLE001 -- what failed in saying it is what the request raises
        error = exc
    job.raised(str(error), error)


class _Unwritten(Exception):  # noqa: N818 -- what it says, not an error's name
    """Writing the answer of rows read failed, and the encoder refused nothing: on Python's own
    path that failure is the request's, never the read's own. Rows read whole fail it after the
    read (the audit row says the read succeeded); a root's first rows fail it as it lands
    (``endpoint._StreamedField.rows``: ``Unanswered``, a 500 with no audit row of the statement);
    later ones are the field's error in the answer."""


def _writing(write: Any) -> Any:  # noqa: ANN401 -- what ``write`` returns
    """``write()``, the answer of rows read; its failure, :class:`_Unwritten`."""
    from provisa.core.json_refusal import JsonRefused

    try:
        return write()
    except JsonRefused:
        raise
    except Exception as exc:
        raise _Unwritten(str(exc)) from exc


def _warnings(truncated: list[str]) -> list[str]:
    """Each to-one path that matched several rows, as the answer's ``extensions.warnings`` holds
    its warning."""
    from provisa.api.json_response import dumps
    from provisa.executor.serialize import to_one_truncated

    return [dumps(to_one_truncated(path).as_dict()).decode() for path in truncated]


def _now(call: Any) -> Any:  # noqa: ANN401 -- a driver's coroutine, and what it returns
    """A driver's coroutine that never waits (``DirectDriver``: async only for the contract; each
    call runs synchronously in its thread), run to its end on the calling thread."""
    try:
        call.send(None)
    except StopIteration as done:
        return done.value
    call.close()
    raise RuntimeError(f"{call.__qualname__} waited for an event loop")


def _timed_out(deadline: Any, exc: Exception) -> bool:  # noqa: ANN401 -- request_deadline.Deadline
    """Whether a run's failure is its request's timeout, as Python's own path tells
    (``endpoint._answer_error``): its client left, or a timeout once its deadline has passed. Any
    other failure is the read's, however late: a pool whose wait for a connection the deadline
    bounds says none was returned as it passes (``BlockingPool.getconn``). A failure to write the
    rows read is told by what failed: the deadline's own raise while a batch is written
    (``Deadline._at_expiry``) is the request's timeout there too (``_StreamedField.rows``)."""
    failed = exc.__cause__ if isinstance(exc, _Unwritten) else exc
    return deadline.client_left or (isinstance(failed, TimeoutError) and deadline.fired)


def _run(job: Any) -> None:  # noqa: ANN401 -- http_graphql.Job
    """One run, under a deadline that is the request's: its failure is handed to the request,
    the exception itself, which is dropped with it when the request no longer waits. An encoder's
    refusal is said back instead, and the request is Python's own, as a PostgreSQL read's is."""
    from provisa.core import request_deadline
    from provisa.core.json_refusal import JsonRefused

    read: _DriverRead = job.reader
    shield = request_deadline.shielded()
    deadline = None
    try:
        with request_deadline.within(job.remaining_s) as deadline:
            if not job.begin(deadline):
                return  # its client left before it began
            read.answer(job)
    except JsonRefused as exc:
        job.refused(str(exc))
    except Exception as exc:
        if deadline is not None and _timed_out(deadline, exc):
            job.expired()
        elif isinstance(exc, _Unwritten):
            # The request is Python's own, which reads the rows and fails writing them there.
            job.refused(str(exc))
        else:
            job.raised(str(exc), exc)
    finally:
        with shield.lock:
            shield.settle()
            shield.quiesce()


class _Line:
    """One source's line, and the threads of Python's that run its statements: as many as its
    pool holds connections."""

    def __init__(self, adapter: http_graphql.Adapter, driver: Any, source_id: str) -> None:
        self.driver = driver
        self.source_id = source_id
        # A run waits to be taken as long as the pool has a borrower wait for a connection.
        self.line = http_graphql.Line(adapter, driver._ACQUIRE_TIMEOUT)
        self.threads = [
            threading.Thread(target=self._serve, name=f"http-graphql-{source_id}-{n}", daemon=True)
            for n in range(driver.pool_max)
        ]
        for thread in self.threads:
            thread.start()

    def _serve(self) -> None:
        while not self.line.closed:
            job = self.line.take(_TEND_S)
            if job is None:
                continue
            try:
                _run(job)
            except Exception:
                # One run's failure to be told is that request's; the thread serves the next.
                log.exception("a run of the source %s was not answered", self.source_id)

    def close(self) -> None:
        self.line.close()


class _Lines:
    """The line of each source whose statements its Python driver runs for the adapter."""

    def __init__(self, adapter: http_graphql.Adapter) -> None:
        self._adapter = adapter
        self._lock = threading.Lock()
        self._lines: dict[int, _Line] = {}  # by the driver's id: one line per open driver

    def line(self, driver: Any, source_id: str) -> http_graphql.Line:  # noqa: ANN401 -- DirectDriver
        with self._lock:
            held = self._lines.get(id(driver))
            if held is None or held.driver is not driver:
                held = self._lines[id(driver)] = _Line(self._adapter, driver, source_id)
            return held.line

    def close_gone(self) -> None:
        """Closes the line of each driver closed: its source was removed, or opened again (a
        driver is closed before its source's next one opens, ``SourcePool``)."""
        with self._lock:
            gone = [key for key, held in self._lines.items() if not held.driver.is_connected]
            closed = [self._lines.pop(key) for key in gone]
        for held in closed:
            held.close()

    def close_all(self) -> None:
        with self._lock:
            closed, self._lines = list(self._lines.values()), {}
        for held in closed:
            held.close()
