# Copyright (c) 2026 Kenneth Stott
# Canary: b0e8529b-b808-4025-a7ad-72f85795fa26
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""GraphQL over WebSocket with the graphql-transport-ws protocol (REQ-2397).

The socket is served at ``/data/graphql``, beside the ``POST`` of the same path. It is a transport
only: each ``subscribe`` message is answered by sending that ``POST`` through the application, the
operation as its JSON body and the ``connection_init`` payload's headers as its HTTP headers. So
the operation is authenticated, routed to its org, governed by the role's rights, row rules and
masks, audited and executed exactly as the same operation over HTTP is -- a subscription's events
are the frames its server-sent events stream carries, each sent as a ``next`` message.

Mapping of the HTTP answer to the protocol:

* an event stream: each ``data:`` frame is a ``next``; the stream's end is ``complete``. A stream
  whose first frame carries ``errors`` and no ``data`` was refused before execution (an unknown
  subscription field): that is a request error, one ``error`` message. After a first ``next`` an
  ``errors`` frame is a result and stays a ``next``;
* a JSON answer with a ``data`` key (a query or mutation sent over the socket): one ``next``, then
  ``complete``;
* a request error -- a 2xx ``errors`` body without ``data`` (a document that does not validate),
  or any non-2xx answer (a role refused, a credential not accepted): one ``error`` message.

Close codes are graphql-ws's: 4400 an invalid message, 4401 subscribe before ``connection_ack``,
4406 the subprotocol not offered, 4408 no ``connection_init`` in time, 4409 a running id reused,
4429 a second ``connection_init``.
"""

# Requirements: REQ-2397

from __future__ import annotations

import asyncio
import codecs
import json
import logging
from collections.abc import AsyncGenerator
from contextlib import aclosing
from typing import Any

from fastapi import APIRouter, WebSocket
from starlette.types import Message, Scope

from provisa.api.engine_error_names import client_text
from provisa.api.json_response import dumps, loads

log = logging.getLogger(__name__)

router = APIRouter(prefix="/data", tags=["data"])

GRAPHQL_TRANSPORT_WS = "graphql-transport-ws"

#: Seconds a socket has to send ``connection_init``: graphql-ws's ``connectionInitWaitTimeout``
#: default (3 s), so a client tuned for that server is tuned for this one.
CONNECTION_INIT_WAIT_SECONDS = 3.0

# The handshake's own headers: they describe the socket, not the operation's request.
_TRANSPORT_HEADERS = frozenset(
    {
        b"connection",
        b"upgrade",
        b"sec-websocket-key",
        b"sec-websocket-version",
        b"sec-websocket-extensions",
        b"sec-websocket-protocol",
        b"content-length",
        b"content-type",
        b"accept",
        b"transfer-encoding",
    }
)


class ProtocolError(Exception):
    """The socket is closed with ``code`` and ``reason``."""

    def __init__(self, code: int, reason: str) -> None:
        super().__init__(reason)
        self.code = code
        self.reason = reason


def connection_headers(
    handshake: list[tuple[bytes, bytes]], init_payload: Any, body: bytes
) -> list[tuple[bytes, bytes]]:
    """The HTTP headers of an operation sent on this socket.

    The handshake's headers (its Host names the org, as an HTTP request's does), with the
    ``connection_init`` payload's headers over them. The payload carries headers as Hasura v2's
    clients send them, under ``headers``, and as graphql-ws ``connectionParams`` usually do, as
    its own string-valued keys (``{"Authorization": "Bearer ..."}``); REQ-2397 keeps both kinds of
    client unchanged. Any other value is not a header and is refused by name.
    """
    named: dict[str, str] = {}
    if init_payload is not None:
        if not isinstance(init_payload, dict):
            raise ProtocolError(4400, "connection_init payload must be an object")
        for key, value in init_payload.items():
            if key == "headers":
                if not isinstance(value, dict) or not all(
                    isinstance(v, str) for v in value.values()
                ):
                    raise ProtocolError(
                        4400, "connection_init payload.headers must map names to strings"
                    )
                continue
            if not isinstance(value, str):
                raise ProtocolError(
                    4400, f"connection_init payload {key!r} is not a header: its value is not text"
                )
            named[key] = value
        if "headers" in init_payload:
            # The ``headers`` object is the explicit form: it wins over a same-named top-level key.
            named.update(init_payload["headers"])
    overrides = {k.lower().encode("latin-1"): v.encode("latin-1") for k, v in named.items()}
    headers = [
        (name, value)
        for name, value in handshake
        if name not in _TRANSPORT_HEADERS and name not in overrides
    ]
    headers.extend(
        (name, value) for name, value in overrides.items() if name not in _TRANSPORT_HEADERS
    )
    headers.append((b"content-type", b"application/json"))
    # JSON for a query or mutation's answer; a subscription is answered as an event stream
    # whatever Accept says (endpoint.graphql_endpoint).
    headers.append((b"accept", b"application/json"))
    headers.append((b"content-length", str(len(body)).encode()))
    return headers


def sse_data_frames(text: str) -> tuple[list[Any], str]:
    """The complete server-sent events in ``text``, each its ``data`` decoded as JSON, and what
    is left of ``text`` after the last complete one. Comment lines are not events. A GraphQL
    subscription's frames are ``data`` only (stream_end.graphql_stream_error), so any other field
    is refused rather than dropped."""
    frames: list[Any] = []
    *blocks, rest = text.split("\n\n")
    for block in blocks:
        data: list[str] = []
        for line in block.split("\n"):
            if not line or line.startswith(":"):
                continue
            field, _, value = line.partition(":")
            if field != "data":
                raise ProtocolError(1011, f"Unexpected server-sent event field {field!r}")
            data.append(value[1:] if value.startswith(" ") else value)
        if data:
            frames.append(loads("\n".join(data)))
    return frames, rest


def _request_errors(status: int, body: Any) -> list[dict] | None:
    """The GraphQL errors of a JSON answer that is a request error, or None for a result."""
    if 200 <= status < 300:
        if isinstance(body, dict) and "errors" in body and "data" not in body:
            return body["errors"]
        return None
    if isinstance(body, dict) and isinstance(body.get("errors"), list):
        return body["errors"]
    if isinstance(body, dict) and "detail" in body:
        # The shape a stream's own failure frame has (stream_end.graphql_stream_error): the
        # detail as the message, the code and params under extensions.
        extensions = {k: v for k, v in body.items() if k != "detail"}
        detail = body["detail"]
        error: dict = {
            "message": client_text(detail if isinstance(detail, str) else json.dumps(detail))
        }
        if extensions:
            error["extensions"] = extensions
        return [error]
    raise ValueError(f"A {status} answer with no errors and no detail: {body!r}")


def _http_scope(ws_scope: Scope, headers: list[tuple[bytes, bytes]]) -> Scope:
    return {
        "type": "http",
        # This module is the server of the request: it tells the application of a disconnect
        # through receive() (ASGI 2.3), not by failing a send, so a subscription waiting on its
        # next change ends when the operation is completed.
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "https" if ws_scope["scheme"] == "wss" else "http",
        "server": ws_scope["server"],
        "client": ws_scope["client"],
        "root_path": ws_scope["root_path"],
        # The socket's own path: the POST of the same route.
        "path": ws_scope["path"],
        "raw_path": ws_scope["raw_path"],
        "query_string": ws_scope["query_string"],
        "headers": headers,
        # Its own state: the auth layer writes the request's identity there.
        "state": dict(ws_scope["state"]),
    }


_END = object()


async def answer_operation(
    ws_scope: Scope, init_payload: Any, operation: dict
) -> AsyncGenerator[tuple[str, Any], None]:
    """``("next", result)`` for each result of ``operation`` sent over HTTP through the
    application, or one ``("error", errors)`` when the request is refused. Closing the iterator
    ends the request as a client leaving ends it."""
    body = json.dumps(operation).encode()
    scope = _http_scope(ws_scope, connection_headers(ws_scope["headers"], init_payload, body))
    app = ws_scope["app"]
    out: asyncio.Queue = asyncio.Queue()
    released = asyncio.Event()  # the response is complete, or the operation is ended
    body_sent = False
    answered = False
    frames_sent = 0
    status = 0
    content_type = ""
    streamed = codecs.getincrementaldecoder("utf-8")()
    pending = ""
    whole = bytearray()

    async def receive() -> Message:
        nonlocal body_sent
        if not body_sent:
            body_sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        await released.wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        nonlocal status, content_type, pending, answered, frames_sent
        if message["type"] == "http.response.start":
            status = message["status"]
            for name, value in message.get("headers", []):
                if name.lower() == b"content-type":
                    content_type = value.decode("latin-1").split(";")[0].strip().lower()
            return
        if message["type"] != "http.response.body":
            return
        chunk = message.get("body", b"")
        more = message.get("more_body", False)
        if content_type == "text/event-stream" and 200 <= status < 300:
            pending += streamed.decode(chunk, final=not more)
            frames, pending = sse_data_frames(pending)
            for frame in frames:
                refused = (
                    frames_sent == 0
                    and isinstance(frame, dict)
                    and "errors" in frame
                    and "data" not in frame
                )
                frames_sent += 1
                if refused:
                    out.put_nowait(("error", frame["errors"]))
                    break
                out.put_nowait(("next", frame))
        else:
            whole.extend(chunk)
        if more:
            return
        answered = True
        released.set()
        if content_type == "text/event-stream" and 200 <= status < 300:
            return
        if content_type == "application/json" or content_type.endswith("+json"):
            parsed = loads(bytes(whole))
            errors = _request_errors(status, parsed)
            out.put_nowait(("error", errors) if errors is not None else ("next", parsed))
        elif not 200 <= status < 300:
            out.put_nowait(
                ("error", [{"message": client_text(bytes(whole).decode("utf-8", "replace"))}])
            )
        else:
            raise ValueError(f"A {status} answer in {content_type!r} to a GraphQL operation")

    async def run() -> None:
        try:
            await app(scope, receive, send)
        except Exception:
            log.exception("GraphQL over WebSocket: the operation's request failed")
            if not answered:
                out.put_nowait(("error", [{"message": "Internal server error"}]))
        finally:
            out.put_nowait(_END)

    task = asyncio.create_task(run())
    try:
        while True:
            item = await out.get()
            if item is _END:
                return
            yield item
    finally:
        released.set()
        await task


class _Connection:
    """One socket's protocol state: whether it is acknowledged, its headers and its running
    operations by id."""

    def __init__(self, ws: WebSocket) -> None:
        self.ws = ws
        self.init_received = False
        self.init_payload: Any = None
        self.operations: dict[str, asyncio.Task] = {}
        self._send_lock = asyncio.Lock()

    async def send(self, message: dict) -> None:
        async with self._send_lock:
            await self.ws.send_text(dumps(message).decode())

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + CONNECTION_INIT_WAIT_SECONDS
        while True:
            if self.init_received:
                message = await self.ws.receive()
            else:
                remaining = deadline - loop.time()
                try:
                    if remaining <= 0:
                        raise TimeoutError
                    message = await asyncio.wait_for(self.ws.receive(), remaining)
                except TimeoutError:
                    raise ProtocolError(4408, "Connection initialisation timeout") from None
            if message["type"] == "websocket.disconnect":
                return
            text = message.get("text")
            if text is None:
                text = message["bytes"].decode("utf-8")
            await self.handle(_parsed(text))

    async def handle(self, message: dict) -> None:
        kind = message["type"]
        if kind == "connection_init":
            if self.init_received:
                raise ProtocolError(4429, "Too many initialisation requests")
            payload = message.get("payload")
            connection_headers([], payload, b"")  # refused here, not at its first subscribe
            self.init_received = True
            self.init_payload = payload
            await self.send({"type": "connection_ack"})
        elif kind == "ping":
            pong: dict = {"type": "pong"}
            if "payload" in message:
                pong["payload"] = message["payload"]
            await self.send(pong)
        elif kind == "pong":
            return
        elif kind == "subscribe":
            if not self.init_received:
                raise ProtocolError(4401, "Unauthorized")
            op_id, operation = _subscribe(message)
            if op_id in self.operations:
                raise ProtocolError(4409, f"Subscriber for {op_id} already exists")
            self.operations[op_id] = asyncio.create_task(self.operate(op_id, operation))
        elif kind == "complete":
            op_id = message.get("id")
            if not isinstance(op_id, str) or not op_id:
                raise ProtocolError(4400, "complete needs an id")
            task = self.operations.pop(op_id, None)
            if task is not None:
                task.cancel()
        else:
            raise ProtocolError(4400, f"Unexpected message of type {kind!r} received")

    async def operate(self, op_id: str, operation: dict) -> None:
        try:
            answers = answer_operation(self.ws.scope, self.init_payload, operation)
            async with aclosing(answers):
                async for kind, payload in answers:
                    await self.send({"id": op_id, "type": kind, "payload": payload})
                    if kind == "error":
                        return
            await self.send({"id": op_id, "type": "complete"})
        except Exception:
            # Its socket is gone (a send failed) or its request could not be answered: recorded,
            # and the operation ends; the socket's other operations go on.
            log.exception("GraphQL over WebSocket: operation %s ended on a failure", op_id)
        finally:
            if self.operations.get(op_id) is asyncio.current_task():
                del self.operations[op_id]

    async def end(self) -> None:
        """End every running operation, as each client leaving its HTTP request would."""
        tasks = list(self.operations.values())
        self.operations.clear()
        for task in tasks:
            task.cancel()
        for outcome in await asyncio.gather(*tasks, return_exceptions=True):
            if isinstance(outcome, Exception):
                log.error(
                    "GraphQL over WebSocket: an operation failed as its socket closed",
                    exc_info=(type(outcome), outcome, outcome.__traceback__),
                )


def _parsed(text: str) -> dict:
    try:
        message = json.loads(text)
    except ValueError:
        raise ProtocolError(4400, "Invalid message received: not JSON") from None
    if not isinstance(message, dict) or not isinstance(message.get("type"), str):
        raise ProtocolError(4400, "Invalid message received: no type")
    return message


def _subscribe(message: dict) -> tuple[str, dict]:
    """A subscribe message's id and the operation it asks for, as the HTTP request's body."""
    op_id = message.get("id")
    payload = message.get("payload")
    if not isinstance(op_id, str) or not op_id:
        raise ProtocolError(4400, "subscribe needs an id")
    if not isinstance(payload, dict) or not isinstance(payload.get("query"), str):
        raise ProtocolError(4400, "subscribe payload needs a query")
    for key, kind in (("variables", dict), ("operationName", str), ("extensions", dict)):
        if payload.get(key) is not None and not isinstance(payload[key], kind):
            raise ProtocolError(4400, f"subscribe payload {key} has the wrong type")
    operation = {
        key: payload[key]
        for key in ("query", "variables", "operationName", "extensions")
        if payload.get(key) is not None
    }
    return op_id, operation


@router.websocket("/graphql")
async def graphql_ws_endpoint(websocket: WebSocket) -> None:  # REQ-2397
    """GraphQL operations over WebSocket with graphql-transport-ws."""
    if GRAPHQL_TRANSPORT_WS not in websocket.scope["subprotocols"]:
        await websocket.accept()
        await websocket.close(4406, "Subprotocol not acceptable")
        return
    await websocket.accept(subprotocol=GRAPHQL_TRANSPORT_WS)
    connection = _Connection(websocket)
    try:
        await connection.run()
    except ProtocolError as refused:
        await connection.end()
        await websocket.close(refused.code, refused.reason)
        return
    await connection.end()
