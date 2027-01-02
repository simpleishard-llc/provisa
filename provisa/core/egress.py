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

import asyncio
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


#: How much of a body the server is given at a time, so its flow control says what the client took.
_PART = 64 * 1024
#: What can be on its way when a client leaves: a part and asyncio's own buffer above it, what the
#: kernel holds between this process's server and its listener, and the listener's one read.
_ON_ITS_WAY = 512 * 1024


class AnswerMiddleware:
    """The bytes each HTTP answer's statements are recorded with (REQ-1174): counted here, outside
    every layer that holds or rewrites a body, as the server takes them and never before. A client
    that leaves is counted at most what reached it: a body is handed on in parts, none is once it
    has left, and what was still on its way is taken back."""

    def __init__(self, app: "Callable[..., Awaitable[None]]") -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        from provisa.usage.delivery import Answer

        # Authentication binds it with its caller (``AuditIdentity.answer``).
        answer = scope.setdefault("state", {})["answer"] = Answer()
        bodiless = scope.get("method") == "HEAD"  # the server sends its headers alone
        left = cut = False

        async def heard() -> dict:
            nonlocal left
            message = await receive()
            left = left or message["type"] == "http.disconnect"
            return message

        def taken(n_bytes: int) -> None:
            nonlocal cut
            if left and not cut:
                answer.unsent(_ON_ITS_WAY)
                cut = True
            elif not left and not bodiless:
                answer.sent(n_bytes)

        async def counted(message: dict) -> None:
            if message["type"] != "http.response.body":
                await send(message)
                return
            body, more = message.get("body", b""), message.get("more_body", False)
            last = max(len(body) - 1, 0) // _PART * _PART
            for at in range(0, last, _PART):
                await send({**message, "body": body[at : at + _PART], "more_body": True})
                # A write the client's leaving failed: the server learns of it on the loop's next
                # turn, and its disconnect is heard on the one after.
                await asyncio.sleep(0)
                await asyncio.sleep(0)
                taken(_PART)
                if left:
                    return
            await send({**message, "body": body[last:]} if last else message)
            taken(len(body) - last)
            if not more:
                answer.done()

        try:
            await self.app(scope, heard, counted)
        finally:
            answer.done()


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
