# Copyright (c) 2026 Kenneth Stott
# Canary: 4b9d1e7a-2c63-4f08-8a5d-e31f7c0b96d2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An HTTP data request is answered inside its request timeout, or with the timeout (REQ-1905).

The request's one deadline is bound around the whole ASGI call for its transport (GraphQL, REST,
JSON:API, SQL over HTTP, Cypher over HTTP). This is that transport's boundary: the last place a
response passes before it leaves. A response that reaches it after the deadline has passed is
not sent — the client is told the request timed out, naming the transport and the setting,
whatever the route had produced (a result, or an error of its own shaped from the same expiry).
A response already streaming when the deadline passes ends there, a subscription's excepted
(:func:`outlive_deadline`), and a document that ends itself excepted (:func:`stream_document`).

The timeout reply is not interrupted by the deadline it reports. The watchdog raises into the
request thread again every period until the deadline's scope ends (``request_deadline``), so a
reply sent while it still does could be cut short by that raise. Answering with the timeout
therefore first stops the deadline, inside the thread's shield: no raise is pending once the
shield is entered, and none is set after the deadline has stopped. The deterministic checks
(``Deadline.check``, a blocking call refused on its way out) still end whatever the route goes
on doing, since they read the clock."""

# Requirements: REQ-1905

from __future__ import annotations

import json
import logging
import math
import weakref
from collections.abc import Awaitable, Callable
from typing import Any

from provisa.api.errors import timeout_error
from provisa.core import request_deadline
from provisa.core.request_deadline import Deadline

log = logging.getLogger(__name__)

# The deadlines whose response is a document that ends itself when they pass (stream_document).
_ending_themselves: weakref.WeakSet[Deadline] = weakref.WeakSet()


def outlive_deadline() -> None:
    """The request being served is a subscription (REQ-258, REQ-1882): it runs until its subscriber
    leaves, under the stream bound. It has no answer for a deadline to bound, and a query it runs
    keeps the engine's own limit. Stopped inside the shield, as for the timeout's reply; and it
    never passes, since a deadline's checks read the clock, and left bound, each query after it
    would be refused."""
    deadline = request_deadline.current()
    if deadline is None:
        return
    shield = request_deadline.shielded()
    with shield.lock:
        shield.settle()
        deadline.stop()
        deadline.expires = math.inf
    request_deadline.unbind()


async def stream_document(send_body: Callable[[], Awaitable[None]]) -> None:
    """Send with ``send_body`` a streamed answer that ends itself, well formed at status 200, when
    the request's deadline passes while it streams (REQ-1905). A GraphQL document (REQ-2399) closes
    its open list and names the timeout in its errors (amended 2026-12-22; ``cache.parts``); a text
    search ends with its error message (amended 2026-12-24; ``data.text_search_stream``). The
    connection is never left with an unterminated body.

    So nothing is raised into the body: the thread's shield is held while it is sent, and the
    watchdog raises nothing there. The deadline still ends the read -- the statement in flight is
    cancelled through its driver at expiry, and the stream checks it between batches -- where the
    document can be closed. This boundary does not cut the body it lets through."""
    deadline = request_deadline.current()
    shield = request_deadline.shielded()
    with shield.lock:
        shield.settle()
        if deadline is not None:
            _ending_themselves.add(deadline)
        await send_body()


async def _send_timeout(send: Any, deadline: Deadline) -> None:
    # The answer to the expiry ends the request. The watchdog's raise (again every period after
    # expiry) is for inline work, and this is not that work: a raise landing while the answer was
    # built or sent left the client with none. Stopped inside the shield, so a raise set a moment
    # earlier is dropped and none is set after.
    shield = request_deadline.shielded()
    with shield.lock:
        shield.settle()
        deadline.stop()
    error = timeout_error(deadline.expired_error())
    body = json.dumps({"detail": error.detail, "code": error.code, "params": error.params}).encode()
    await send(
        {
            "type": "http.response.start",
            "status": error.status_code,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


async def serve_within_deadline(
    app: Any, scope: Any, receive: Any, send: Any, deadline: Deadline
) -> None:
    """Run ``app`` for one HTTP request whose deadline is ``deadline`` (already bound)."""
    shield = request_deadline.shielded()  # taken before the work (see request_deadline)
    started = False  # the route's own response has begun to leave
    streaming = False  # ... and is being sent in more than one piece
    replaced = False  # the route's response was withheld and the timeout sent in its place

    async def checked_send(message: Any) -> None:
        nonlocal started, streaming, replaced
        if replaced:
            return  # the rest of a response that was not sent
        if message["type"] == "http.response.start":
            if deadline.fired:
                with shield.lock:  # the watchdog raises nothing into the timeout reply
                    shield.settle()
                    deadline.stop()
                replaced = True
                await _send_timeout(send, deadline)
                return
            started = True
        elif message["type"] == "http.response.body":
            if streaming and deadline.fired and deadline not in _ending_themselves:
                raise deadline.expired_error()
            streaming = streaming or bool(message.get("more_body"))
        await send(message)

    try:
        # Bound here too, so that a wait of the route the deadline ended leaves it as the timeout.
        with request_deadline.bound(deadline):
            await app(scope, receive, checked_send)
    except Exception as exc:
        with shield.lock:
            shield.settle()
            answer = not (started or replaced) and deadline.fired
            if answer:
                deadline.stop()
        request_deadline.let_go(exc)  # what the interrupted frames held is released now
        if not answer:
            raise
        # The request failed after its deadline had passed and nothing has been sent: what it
        # failed with is reported here, and the client is answered with the timeout. A client
        # that disconnected ended the deadline itself: nothing failed, and no one reads the reply.
        if deadline.client_left:
            log.info("%s %s ended: the client disconnected", scope.get("method"), scope.get("path"))
        else:
            log.warning(
                "%s %s failed after its request deadline passed; answering the timeout",
                scope.get("method"),
                scope.get("path"),
                exc_info=True,
            )
        await _send_timeout(send, deadline)
