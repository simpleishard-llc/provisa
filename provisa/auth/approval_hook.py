# Copyright (c) 2026 Kenneth Stott
# Canary: 79e8861e-37fd-4012-b630-a8ae2f7098e1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""ABAC approval hook — external policy evaluation before query execution."""

from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import threading
import time
from abc import ABC, abstractmethod
from collections import OrderedDict
from dataclasses import dataclass, field
from enum import Enum
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import Any

import httpx

from provisa.core import request_deadline, settings_registry

# Requirements: REQ-203, REQ-204, REQ-246, REQ-247, REQ-2404

# An HTTP hook's idle connections: how long one is kept for the next call, and how many at most.
_IDLE_TTL_S = 30.0
_MAX_IDLE = 32
# How old a kept connection gets, however busy: the next one is opened at the service's address of
# that moment, and on its certificate.
_MAX_AGE_S = 60.0

# Carries a question's random id, which a service returns in the same header of its answer.
_QUESTION_ID = "X-Provisa-Question-Id"


class _NamesNoQuestion(Exception):
    """An answer on a kept connection that says no question's id: it may be another's."""


class _NamesAnotherQuestion(Exception):
    """An answer that says another question's id: on a kept connection, it may be another's."""


# How a kept connection fails when the question got no answer on it. An answer on it that names
# another question is not this one's either (REQ-203): it is asked again on a new connection, where
# an answer naming another question is a failed answer.
_UNANSWERED = (
    httpx.RemoteProtocolError,
    httpx.ReadError,
    httpx.WriteError,
    _NamesNoQuestion,
    _NamesAnotherQuestion,
)


def _time_left(timeout: float) -> float:
    """``timeout``, or what is left of the request's own deadline when that is less."""
    budget = request_deadline.remaining()
    return timeout if budget is None else min(timeout, budget)


def _nothing_follows(answer: httpx.Response) -> bool:
    """Whether the connection ``answer`` came on is open with no byte read past the answer.

    Only its HTTP parser knows, and httpx gives no way to it but these attributes. A connection
    that cannot be shown clean is not kept (REQ-203), so one that lacks them is not clean."""
    link: Any = answer
    for name in ("stream", "_stream", "_httpcore_stream", "_stream", "_connection", "_h11_state"):
        link = getattr(link, name, None)
    return getattr(link, "trailing_data", None) == (b"", False)


class FallbackPolicy(str, Enum):  # REQ-556
    ALLOW = "allow"
    DENY = "deny"


class HookType(str, Enum):  # REQ-246
    WEBHOOK = "webhook"
    GRPC = "grpc"
    UNIX_SOCKET = "unix_socket"


@dataclass
class ApprovalRequest:  # REQ-555
    """Payload sent to the approval hook (REQ-203)."""

    user: str
    roles: list[str]
    tables: list[str]
    columns: list[str]
    operation: str
    session_vars: dict[str, str] = field(default_factory=dict)
    # REQ-1924: a command call's name and the arguments it is called with; empty for a query.
    command: str = ""
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass
class ApprovalResponse:  # REQ-555
    """Result from the approval hook (REQ-203).

    ``additional_filter`` is an optional SQL condition held on every covered table of the request
    (``compiler.approval_filter``).

    Only True approves. An answer that says neither true nor false, or whose filter is no text, is
    a denial that says so, whichever hook gave it: read as truth, ``"false"`` would approve.
    """

    approved: bool
    reason: str = ""
    additional_filter: str | None = None
    # Not the service's answer: the fallback's, for a service that gave none (down, slow, circuit
    # open). Never remembered.
    fallback: bool = field(default=False, compare=False)
    # Answered from the hook's remembered answers, not by asking the service (REQ-203).
    remembered: bool = field(default=False, compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.approved, bool):
            self.approved, self.reason = False, "its answer is neither true nor false"
        elif self.approved and self.additional_filter is not None:
            if not isinstance(self.additional_filter, str) or not self.additional_filter.strip():
                self.approved, self.reason = False, "its filter is not one condition"


def _answered(response: httpx.Response) -> ApprovalResponse:
    """What an HTTP hook answered. A body that is no JSON object approves nothing: it is an answer,
    so the fallback, which is for a hook that gives none, does not stand in for it."""
    try:
        answer = response.json()
    except ValueError:
        answer = None
    if not isinstance(answer, dict):
        return ApprovalResponse(approved=False, reason="its answer is not a JSON object")
    return ApprovalResponse(
        approved=answer.get("approved"),  # pyright: ignore[reportArgumentType]  # judged there
        reason=str(answer.get("reason", "")),
        additional_filter=answer.get("additional_filter"),
    )


@dataclass
class ApprovalHookConfig:  # REQ-247
    """Configuration for the approval hook."""

    type: HookType = HookType.WEBHOOK
    url: str = ""
    socket_path: str = ""
    timeout_ms: int = 500
    fallback: FallbackPolicy = FallbackPolicy.DENY
    scope: str = ""
    circuit_breaker_threshold: int = 5
    circuit_breaker_cooldown_s: float = 30.0


# REQ-203, REQ-1913: how long a service's answer to a query is remembered, in whole seconds; 0 is
# off, the default. On, a change at the service takes up to this long to hold, and the service no
# longer sees every query. An operator setting (provisa/core/settings_catalog.py), read by the
# running hook at each query, so a change saved on any worker holds on every one with no restart.
REMEMBER_SETTING = "auth.approval_hook.remember_s"
# The time the settings page turns remembering on with.
REMEMBER_ON_S = 5


class RememberedApprovals:  # REQ-203
    """The answers an approval service gave to queries, each held for ``seconds``.

    Laid out for a compiled adapter to read without the GIL, as plain values only:

    - the key is the SHA-256 digest of the question exactly as the service is sent it
      (:func:`question_bytes`): who asks, the roles, the tables, the columns, the operation and
      the session values, so two questions that differ in any of them are two entries;
    - an entry is ``(expires_ns, approved, reason, additional_filter)``, ``expires_ns`` on the
      monotonic clock in nanoseconds (``CLOCK_MONOTONIC``, which Rust's ``Instant`` reads too).

    A filter is held with its approval and comes back with it, so it is applied each time the
    approval is used. Only a service's answer is held: a fallback (service down or slow, circuit
    open) never is. Commands, writes and builds are asked every time (:func:`remembers`). The
    store lives in memory, in the hook that made it: a hook made for a changed configuration
    starts with none, and so does a hook whose remembering time changes. It holds at most :attr:`MAX_ENTRIES`; past that the oldest go first.

    Every entry is held for the same time, so the order entries were put in is the order they
    expire in: a put drops expired entries and those past the bound from the front only, each in
    constant time, and never reads the whole store under the lock."""

    MAX_ENTRIES = 65536

    def __init__(self, seconds: int) -> None:
        self.seconds = seconds
        self._ttl_ns = seconds * 1_000_000_000
        self._entries: OrderedDict[bytes, tuple[int, bool, str, str | None]] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: bytes) -> ApprovalResponse | None:
        """The answer held for ``key`` while it is fresh; None when there is none."""
        now = time.monotonic_ns()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if entry[0] <= now:
                del self._entries[key]
                return None
        _expires, approved, reason, additional_filter = entry
        return ApprovalResponse(approved, reason, additional_filter, remembered=True)

    def put(self, key: bytes, answer: ApprovalResponse) -> None:
        """Hold ``answer``, the service's own, for ``key``."""
        assert not answer.fallback, "a fallback is not the service's answer"
        entry = (
            time.monotonic_ns() + self._ttl_ns,
            answer.approved,
            answer.reason,
            answer.additional_filter,
        )
        now = entry[0] - self._ttl_ns
        entries = self._entries
        with self._lock:
            entries.pop(key, None)  # last, as the newest
            entries[key] = entry
            while True:  # the front is the oldest: drop it while expired or past the bound
                oldest, held = entries.popitem(last=False)
                if held[0] > now and len(entries) < self.MAX_ENTRIES:
                    entries[oldest] = held
                    entries.move_to_end(oldest, last=False)
                    break

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


def question_bytes(request: "ApprovalRequest") -> bytes:
    """The question as the service is sent it, in one canonical form: JSON with its keys sorted,
    no spaces, UTF-8. What the store's key is the digest of."""
    return json.dumps(
        _request_to_dict(request),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    ).encode()


def question_key(request: "ApprovalRequest") -> bytes:
    """The store's key for ``request``: the SHA-256 digest of :func:`question_bytes`."""
    return hashlib.sha256(question_bytes(request)).digest()


def remembers(request: "ApprovalRequest") -> bool:
    """Whether an answer to ``request`` may be remembered: a query's. A command, a write and a
    build are asked every time (REQ-203)."""
    return request.operation == "query" and not request.command


class CircuitBreaker:  # REQ-556
    """Track consecutive failures; open after threshold, half-open after cooldown.

    Half-open, one call is let through as a trial: it closes the breaker, or opens it for another
    cooldown. A hook is asked from many threads at once (REQ-1882)."""

    def __init__(self, threshold: int = 5, cooldown_s: float = 30.0) -> None:
        self._threshold = threshold
        self._cooldown_s = cooldown_s
        self._consecutive_failures = 0
        self._opened_at: float | None = None
        self._lock = threading.Lock()

    def admits(self) -> bool:
        """Whether a call may be made now. The trial of a half-open breaker is taken by asking:
        every other call finds it open until the trial ends, or another cooldown passes."""
        with self._lock:
            if self.is_open:
                return False
            if self.is_half_open:
                self._opened_at = time.monotonic()
            return True

    @property
    def is_open(self) -> bool:
        if self._consecutive_failures < self._threshold:
            return False
        if self._opened_at is None:
            return True
        elapsed = time.monotonic() - self._opened_at
        if elapsed >= self._cooldown_s:
            return False  # half-open: allow one attempt
        return True

    @property
    def is_half_open(self) -> bool:
        if self._consecutive_failures < self._threshold:
            return False
        if self._opened_at is None:
            return False
        return (time.monotonic() - self._opened_at) >= self._cooldown_s

    def record_success(self) -> None:
        with self._lock:
            self._consecutive_failures = 0
            self._opened_at = None

    def record_failure(self) -> None:
        with self._lock:
            self._consecutive_failures += 1
            if self._consecutive_failures >= self._threshold:
                self._opened_at = time.monotonic()


class ApprovalHook(ABC):  # REQ-203
    """Abstract base for approval hook implementations."""

    @abstractmethod
    async def evaluate(self, request: ApprovalRequest) -> ApprovalResponse: ...


class _ServiceHook(ApprovalHook):  # REQ-203
    """A hook that asks an approval service, and remembers its answers to queries for the time
    the operator set (:data:`REMEMBER_SETTING`) when that is on (:class:`RememberedApprovals`)."""

    def __init__(self, config: ApprovalHookConfig) -> None:
        self._fallback = config.fallback
        self._breaker = CircuitBreaker(
            config.circuit_breaker_threshold, config.circuit_breaker_cooldown_s
        )
        self._remembered: RememberedApprovals | None = None
        self._remembered_lock = threading.Lock()

    @property
    def remembered(self) -> RememberedApprovals | None:
        """The answers held for the time set now; None while remembering is off. The setting is
        read each time, so a change holds on the next query. A changed time starts a new store:
        an answer held under the old time is not served under the new one, and every entry of a
        store is held for the same time (:class:`RememberedApprovals`)."""
        seconds = settings_registry.value(REMEMBER_SETTING)
        store = self._remembered
        if not seconds:
            self._remembered = None
            return None
        if store is not None and store.seconds == seconds:
            return store
        with self._remembered_lock:
            store = self._remembered
            if store is None or store.seconds != seconds:
                store = self._remembered = RememberedApprovals(seconds)
        return store

    async def evaluate(self, request: ApprovalRequest) -> ApprovalResponse:
        request_deadline.check()
        store = self.remembered
        if store is None or not remembers(request):
            return await self._ask_service(request)
        key = question_key(request)
        held = store.get(key)
        if held is not None:
            return held
        answer = await self._ask_service(request)
        if not answer.fallback:
            store.put(key, answer)
        return answer

    @abstractmethod
    async def _ask_service(self, request: ApprovalRequest) -> ApprovalResponse: ...

    def _fallback_response(self, reason: str) -> ApprovalResponse:
        if self._fallback == FallbackPolicy.ALLOW:
            return ApprovalResponse(
                approved=True, reason=f"fallback allow: {reason}", fallback=True
            )
        return ApprovalResponse(approved=False, reason=f"fallback deny: {reason}", fallback=True)


@dataclass
class _Connection:
    """One client, which holds one connection, between the calls it serves."""

    client: httpx.Client
    opened: float
    idle_since: float = 0.0


class _HttpApprovalHook(_ServiceHook):  # REQ-246, REQ-2404
    """HTTP POST approval hook that keeps its connections between calls.

    Each request runs on its own thread's event loop (REQ-1882, provisa.core.connection_loop), and
    an ``httpx.AsyncClient`` answers only on the loop that opened its connection, so the clients
    are synchronous. Each holds one connection and serves one call at a time: a call takes an idle
    one, or makes one.

    An answer belongs to a question only if it says so (REQ-203): nothing in HTTP/1.1 tells a
    second answer to the last question from the first answer to this one. Each question carries an
    id of its own, and a connection is kept for the next only when the answer returned that id and
    nothing was read past it. Any other is closed."""

    _failed: str  # what the fallback's reason says of a call that got no answer

    def __init__(self, config: ApprovalHookConfig, url: str) -> None:
        super().__init__(config)
        self._url = url
        self._timeout = config.timeout_ms / 1000.0
        # Reading the trusted certificates is most of the cost of a client: read once.
        self._ssl = httpx.create_ssl_context()
        self._idle: list[_Connection] = []  # most recently used last
        self._idle_lock = threading.Lock()

    def _transport(self, limits: httpx.Limits) -> httpx.BaseTransport | None:
        """What the connection is opened over; None for httpx's own."""
        del limits
        return None

    def _open(self) -> _Connection:
        limits = httpx.Limits(
            max_connections=1, max_keepalive_connections=1, keepalive_expiry=_IDLE_TTL_S
        )
        client = httpx.Client(
            verify=self._ssl,
            limits=limits,
            transport=self._transport(limits),
            # No cookie is taken: one set on a user's call would be sent with the next user's.
            cookies=CookieJar(DefaultCookiePolicy(allowed_domains=[])),
        )
        return _Connection(client, opened=time.monotonic())

    def _take(self) -> _Connection | None:
        """The idle connection used last, unless it is past its age."""
        with self._idle_lock:
            if not self._idle:
                return None
            kept = self._idle.pop()
        if time.monotonic() - kept.opened < _MAX_AGE_S:
            return kept
        kept.client.close()
        return None

    def _give_back(self, used: _Connection) -> None:
        now = used.idle_since = time.monotonic()
        with self._idle_lock:
            self._idle.append(used)
            # Oldest first: those past their time, and those over the most kept.
            drop = 0
            while (
                len(self._idle) - drop > _MAX_IDLE
                or now - self._idle[drop].idle_since > _IDLE_TTL_S
            ):
                drop += 1
            dropped, self._idle = self._idle[:drop], self._idle[drop:]
        for old in dropped:
            old.client.close()

    def _ask(self, payload: dict[str, Any]) -> httpx.Response:
        """The service's answer to this question.

        Each wait on the network, for the connection and for each part of the answer, is given
        what is left of the hook's timeout, or of the request's own deadline when that is less. An
        answer that comes in parts may so take longer than the timeout; ``evaluate`` uses none that
        ends past the request's deadline.

        A kept connection may have been closed by the service, which can show only once the question
        is sent, and what comes on it may name no question or another, and so be another's. The
        question is then asked again, once, on a new connection: no answer to it was given, so none
        is lost, and none is taken as given. A connection just opened that ends the same way is the
        service failing, as is one that is slow."""
        ends = time.monotonic() + self._timeout
        kept = self._take()
        if kept is not None:
            try:
                return self._post(kept, payload, ends, kept=True)
            except _UNANSWERED:
                pass  # asked again below
        return self._post(self._open(), payload, ends, kept=False)

    def _post(
        self, connection: _Connection, payload: dict[str, Any], ends: float, *, kept: bool
    ) -> httpx.Response:
        """The answer given on ``connection``, which is then kept or closed. One that names no
        question is this one's only where no other was asked: not on a ``kept`` connection."""
        question = secrets.token_hex(16)
        keep = False
        try:
            left = _time_left(ends - time.monotonic())
            if left <= 0:
                raise httpx.PoolTimeout("no time left to ask the approval service")
            answer = connection.client.post(
                self._url, json=payload, headers={_QUESTION_ID: question}, timeout=left
            )
            named = answer.headers.get(_QUESTION_ID)
            if named is None:
                if kept:
                    raise _NamesNoQuestion
            elif named != question:
                raise _NamesAnotherQuestion
            else:
                keep = _nothing_follows(answer)
        finally:
            if not keep:
                connection.client.close()
        if keep:
            self._give_back(connection)
        return answer

    async def _ask_service(self, request: ApprovalRequest) -> ApprovalResponse:
        if not self._breaker.admits():
            return self._fallback_response("circuit breaker open")

        payload = _request_to_dict(request)
        try:
            # Off the event loop: on a connection loop it runs inline, on its request's thread.
            resp = await asyncio.to_thread(self._ask, payload)
            resp.raise_for_status()
        except Exception:
            # The request ran out of its own time: it ends, and says nothing of the service.
            request_deadline.check()
            self._breaker.record_failure()
            return self._fallback_response(self._failed)
        self._breaker.record_success()
        # The service answered, but an approval past the request's own deadline is not used.
        request_deadline.check()
        return _answered(resp)


class WebhookApprovalHook(_HttpApprovalHook):  # REQ-246
    """HTTP POST approval hook via httpx."""

    _failed = "webhook call failed"

    def __init__(self, config: ApprovalHookConfig) -> None:
        super().__init__(config, config.url)


class GrpcApprovalHook(_ServiceHook):  # REQ-246, REQ-555
    """gRPC approval hook with one persistent channel per instance (REQ-555).

    The channel is grpc's synchronous one, which any thread may call. Each request runs on its own
    thread's event loop (REQ-1882, provisa.core.connection_loop), and a grpc.aio channel answers
    only on the loop that made it: the first request's loop held it, and a call from any other
    request's loop failed and was refused by the fallback (run 45940557737, call 3 of 5)."""

    def __init__(self, config: ApprovalHookConfig) -> None:
        super().__init__(config)
        self._url = config.url
        self._timeout = config.timeout_ms / 1000.0
        self._channel: Any = None
        self._stub: Any = None
        self._channel_lock = threading.Lock()

    def _ensure_channel(self) -> None:
        with self._channel_lock:
            if self._channel is not None:
                return
            try:
                import grpc  # type: ignore[import-untyped]
                from provisa.auth import approval_pb2_grpc

                self._channel = grpc.insecure_channel(self._url)
                self._stub = approval_pb2_grpc.ApprovalServiceStub(self._channel)
            except ImportError:
                raise RuntimeError("grpcio required for gRPC approval hook")

    async def _ask_service(self, request: ApprovalRequest) -> ApprovalResponse:
        if not self._breaker.admits():
            return self._fallback_response("circuit breaker open")

        try:
            self._ensure_channel()
            from provisa.auth import approval_pb2

            proto_req = approval_pb2.ApprovalRequest(  # type: ignore[attr-defined]
                user=request.user,
                roles=list(request.roles),
                tables=list(request.tables),
                columns=list(request.columns),
                operation=request.operation,
                session_vars=dict(request.session_vars),
                command=request.command,
                arguments_json=json.dumps(request.arguments, default=str),
            )
            # Off the event loop: on a connection loop it runs inline, on its request's thread.
            proto_resp = await asyncio.to_thread(
                self._stub.Evaluate, proto_req, timeout=_time_left(self._timeout)
            )
        except Exception:
            # The request ran out of its own time: it ends, and says nothing of the service.
            request_deadline.check()
            self._breaker.record_failure()
            return self._fallback_response("grpc call failed")
        self._breaker.record_success()
        request_deadline.check()
        return ApprovalResponse(
            approved=proto_resp.approved,
            reason=proto_resp.reason,
            # proto3 has no unset string: an empty one is no filter.
            additional_filter=proto_resp.additional_filter or None,
        )


class UnixSocketApprovalHook(_HttpApprovalHook):  # REQ-246
    """HTTP POST over Unix domain socket (for OPA / same-machine sidecars)."""

    _failed = "unix socket call failed"

    def __init__(self, config: ApprovalHookConfig) -> None:
        super().__init__(config, config.url or "http://localhost/evaluate")
        self._socket_path = config.socket_path

    def _transport(self, limits: httpx.Limits) -> httpx.BaseTransport:
        return httpx.HTTPTransport(uds=self._socket_path, verify=self._ssl, limits=limits)


def create_hook(config: ApprovalHookConfig) -> ApprovalHook:  # REQ-246
    """Factory: create the appropriate hook from config."""
    if config.type == HookType.WEBHOOK:
        return WebhookApprovalHook(config)
    if config.type == HookType.GRPC:
        return GrpcApprovalHook(config)
    if config.type == HookType.UNIX_SOCKET:
        return UnixSocketApprovalHook(config)
    raise ValueError(f"Unknown hook type: {config.type}")


def load_approval_hook_config(block: dict | None) -> ApprovalHookConfig | None:  # REQ-247
    """Build an ApprovalHookConfig from the `auth.approval_hook` YAML block (REQ-247).

    Returns None when no block is configured (hook disabled).
    """
    if not block:
        return None
    return ApprovalHookConfig(
        type=HookType(block.get("type", "webhook")),
        url=block.get("url", ""),
        socket_path=block.get("socket_path", ""),
        timeout_ms=int(block.get("timeout_ms", 500)),
        fallback=FallbackPolicy(block.get("fallback", "deny")),
        scope=block.get("scope", ""),
        circuit_breaker_threshold=int(block.get("circuit_breaker_threshold", 5)),
        circuit_breaker_cooldown_s=float(block.get("circuit_breaker_cooldown_s", 30.0)),
    )


def should_check(  # REQ-204
    table_ids: list[str],
    source_ids: list[str],
    config: ApprovalHookConfig,
    *,
    table_hooks: dict[str, bool] | None = None,
    source_hooks: dict[str, bool] | None = None,
) -> bool:
    """Determine whether approval hook should fire for this query.

    Args:
        table_ids: tables referenced in the query.
        source_ids: sources for those tables.
        config: global approval hook config.
        table_hooks: per-table approval_hook flag (table_id -> bool).
        source_hooks: per-source approval_hook flag (source_id -> bool).
    """
    if config.scope == "all":
        return True

    table_hooks = table_hooks or {}
    source_hooks = source_hooks or {}

    for tid in table_ids:
        if table_hooks.get(tid):
            return True

    for sid in source_ids:
        if source_hooks.get(sid):
            return True

    return False


def _request_to_dict(request: ApprovalRequest) -> dict:
    return {
        "user": request.user,
        "roles": request.roles,
        "tables": request.tables,
        "columns": request.columns,
        "operation": request.operation,
        "session_vars": request.session_vars,
        "command": request.command,
        "arguments": request.arguments,
    }
