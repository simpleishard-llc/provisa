# Copyright (c) 2026 Kenneth Stott
# Canary: 64da9bb0-d693-4748-8d1a-67e563ab0f24
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The transport an HTTP request is on, bound around the whole request (REQ-1905).

Names the transport by the request's data route (graphql, sql_http, cypher_http, rest, jsonapi)
and binds that transport's request deadline around the WHOLE request -- routing, auth, governance,
execution, shaping, encoding and the send. This is the transport's boundary: a response that
reaches it after the deadline is answered with the timeout (:mod:`provisa.api.request_timeout`). A
route that is not a transport of its own binds none here; its statements are timed where they run
(``pgwire._pipeline._execute_plan``)."""

# Requirements: REQ-1191, REQ-1882, REQ-1905, REQ-2403

from __future__ import annotations

from functools import lru_cache
from typing import Any

from starlette.requests import Request

from provisa.api.request_timeout import serve_within_deadline
from provisa.core import request_deadline
from provisa.core.limits import bound_request_transport, http_transport_for_path
from provisa.core.request_thread import client_watch
from provisa.executor.local_results import bound_request_base


@lru_cache(maxsize=256)
def _base_uri(
    scheme: str, server: tuple[str, int | None] | None, host: bytes | None, root_path: str
) -> str:
    """Starlette's base URL of a request, from the only parts of its scope that one reads."""
    return str(
        Request(
            {
                "type": "http",
                "scheme": scheme,
                "server": server,
                "headers": [] if host is None else [(b"host", host)],
                "path": "/",
                "root_path": root_path,
            }
        ).base_url
    )


def request_base_uri(scope: Any) -> str:
    """The base URI the client reached this server at (REQ-1191)."""
    host = next((value for name, value in scope["headers"] if name == b"host"), None)
    server = scope.get("server")
    return _base_uri(
        scope.get("scheme", "http"),
        None if server is None else tuple(server),
        host,
        scope.get("app_root_path", scope.get("root_path", "")),
    )


async def serve_on_transport(app: Any, scope: Any, receive: Any, send: Any) -> None:
    """Run ``app`` for one HTTP request with its base URI, transport and deadline bound."""
    # REQ-1191: a result kept on this server is answered at this request's own base URI.
    base_uri = request_base_uri(scope)
    transport = http_transport_for_path(scope.get("path", ""))
    if transport is None:
        with bound_request_transport(None), bound_request_base(base_uri):
            await app(scope, receive, send)
        return
    with (
        bound_request_base(base_uri),
        bound_request_transport(transport),
        request_deadline.request(transport) as deadline,
    ):
        # The client leaving ends this deadline: its statement is cancelled on the engine
        # instead of running on for nobody (provisa.core.request_thread).
        watch = client_watch(scope)
        if watch is not None:
            watch.watch(deadline)
        await serve_within_deadline(app, scope, receive, send, deadline)


class RequestTransportMiddleware:
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        await serve_on_transport(self.app, scope, receive, send)
