# Copyright (c) 2026 Kenneth Stott
# Canary: f893a8c1-461a-43fe-b608-bacfe74421b1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Egress byte meter (REQ-1452, REQ-1455).

Starter includes 25 GB of egress and bills $0.48/GB beyond it; the trial ends at 25 GB. Both need
the same number: bytes the org's clients received.

Counted at the transport, not at the audit seam: a streaming result is finalized before it is
drained, so a count taken where the statement completes includes rows the client never got. Each
protocol reports its own writes here.

Exact counts: HTTP (EgressMeterMiddleware), pgwire (CountingWriter), Bolt (BoltSession._send).
Approximate counts: Arrow Flight and gRPC hand payloads to C writers with no Python byte seam, so
they report Table/RecordBatch.nbytes and Message.ByteSize() — payload size, missing framing.

Reports buffer in memory and a scheduled job drains them. Per-report upserts would be too many (a
pgwire result set is thousands of writes) and pgwire's socketserver threads cannot await.

A process that dies with a full buffer loses those bytes: under-counting, never over-billing. A
failing drain raises rather than retrying.
"""

# Requirements: REQ-1452, REQ-1455

from __future__ import annotations

import io
import logging
import threading
from typing import TYPE_CHECKING, Any

from provisa.core.held_sizes import held

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, MutableMapping

log = logging.getLogger(__name__)

# Well under the quarter-hourly trial sweep, so it never reads a stale meter.
DRAIN_INTERVAL_SECONDS = 30

_LOCK = threading.Lock()
_PENDING: dict[str, int] = {}
held(__name__, "_PENDING", _PENDING)


def report(org_id: str | None, n_bytes: int) -> None:
    """Report ``n_bytes`` written to a client of ``org_id``. Callable from any thread.

    A None org (unauthenticated request, health probe, login page) is unattributable and dropped
    rather than charged to a default.
    """
    if org_id is None or n_bytes <= 0:
        return
    with _LOCK:
        _PENDING[org_id] = _PENDING.get(org_id, 0) + n_bytes


def take_pending() -> dict[str, int]:
    """Atomically remove and return everything reported since the last call."""
    with _LOCK:
        drained = _PENDING.copy()
        _PENDING.clear()
    return drained


def restore(counts: "MutableMapping[str, int]") -> None:
    """Put drained counts back after a failed write, so the bytes are metered on the next drain."""
    with _LOCK:
        for org_id, n_bytes in counts.items():
            _PENDING[org_id] = _PENDING.get(org_id, 0) + n_bytes


async def drain(pool: Any) -> None:
    """Write every pending report into the meter, restoring unwritten counts on failure."""
    from provisa.core.commerce import meter_egress

    counts = take_pending()
    if not counts:
        return
    try:
        for org_id, n_bytes in list(counts.items()):
            await meter_egress(pool, org_id, n_bytes)
            del counts[org_id]  # so a mid-loop failure restores only what was not yet written
    except BaseException:
        restore(counts)
        raise


async def drain_job() -> None:
    """The scheduled drain."""
    from provisa.api.app import state

    pool = state.admin_db
    if pool is None:
        # No control plane means no org registry and nothing to bill.
        return
    await drain(pool)


# --- the HTTP seam --------------------------------------------------------------------------- #


def meter_response(scope: dict, message: dict) -> None:
    """Report the body bytes of an ASGI ``message`` already sent to the client of ``scope``. The one
    that ends the body ends what the answer is made of (REQ-1174): a statement the request runs
    after it is no part of it."""
    if message["type"] != "http.response.body":
        return
    state = scope.get("state", {})
    body = message.get("body", b"")
    if body:
        # Read per chunk, not once: auth resolves the org after the request begins.
        report(state.get("active_org_id"), len(body))
    if not message.get("more_body", False) and "answer" in state:
        state["answer"].made()


#: Where a server leaves, in its requests' state, what says how much of an answer its client's
#: socket has taken (provisa/api/client_bytes.py). The protocol it is has ``answering(answer)``.
CLIENT_BYTES = "provisa.client_bytes"


class AnswerMiddleware:
    """The bytes each HTTP answer's statements are recorded with (REQ-1174): those of its body the
    client's socket took, counted outside every layer that holds or rewrites a body. The server
    says how many that is, also once the answer has left this process's hands."""

    def __init__(self, app: "Callable[..., Awaitable[None]]") -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        from provisa.usage.delivery import Answer

        state = scope.setdefault("state", {})
        # Authentication binds it with its caller (``AuditIdentity.answer``).
        answer = state["answer"] = Answer()
        # No server, and so no socket, for a request made inside this process (httpx's
        # ASGITransport): its caller has what it is given.
        client = state.get(CLIENT_BYTES)
        sending = None if client is None else client.answering(answer)
        bodiless = scope.get("method") == "HEAD"  # the server sends its headers alone

        async def counted(message: dict) -> None:
            await send(message)
            if message["type"] == "http.response.start":
                if sending is not None:
                    sending.begun()
                return
            if message["type"] != "http.response.body":
                return
            n_bytes = 0 if bodiless else len(message.get("body", b""))
            answer.sent(n_bytes if sending is None else sending.written(n_bytes))
            if not message.get("more_body", False):
                answer.done()
            if sending is not None:
                sending.look()

        try:
            await self.app(scope, receive, counted)
        finally:
            answer.done()
            if sending is not None:
                sending.look()


class EgressMeterMiddleware:
    """Count response body bytes per org (REQ-1452).

    Plain ASGI, not ``BaseHTTPMiddleware``: that class relays the body through a background task
    and never completes for an unbounded ``StreamingResponse`` (SSE subscriptions, REQ-219).

    Registered outside the auth middleware, so it also counts responses auth itself produced.
    """

    def __init__(self, app: "Callable[..., Awaitable[None]]") -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            # Bolt-over-WS meters at its own writer; counting here too would double-bill it.
            await self.app(scope, receive, send)
            return

        async def counting_send(message: dict) -> None:
            await send(message)
            meter_response(scope, message)

        await self.app(scope, receive, counting_send)


# --- the stream-socket seam ------------------------------------------------------------------ #


class CountingWriter(io.BufferedIOBase):
    """A binary file-like proxy that meters every byte written through it (pgwire).

    Delegates everything else to the wrapped object.

    A real ``BufferedIOBase`` because it IS the handler's ``wfile``: socketserver declares that
    attribute as one and flushes and closes it at the end of every connection. The four members
    ``IOBase`` supplies by default (``flush``, ``close``, ``closed``, ``writable``) are forwarded
    explicitly -- inherited defaults would resolve on this class and never reach ``__getattr__``,
    so the socket would go unflushed and unclosed while reporting itself open.
    """

    __slots__ = ("_inner", "_org_id", "sent")

    def __init__(self, inner: Any, org_id: str | None) -> None:
        self._inner = inner
        self._org_id = org_id
        # Every byte written so far: what was written between two moments is their difference
        # (REQ-1174, a statement's).
        self.sent = 0

    def bind_org(self, org_id: str | None) -> None:
        """Attribute subsequent writes to ``org_id``. Called once the session authenticates."""
        self._org_id = org_id

    def write(self, data: Any) -> Any:
        written = self._inner.write(data)
        self.sent += len(data)
        report(self._org_id, len(data))
        return written

    def flush(self) -> None:
        self._inner.flush()

    def close(self) -> None:
        self._inner.close()

    @property
    def closed(self) -> bool:
        return self._inner.closed

    def writable(self) -> bool:
        return True

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)
