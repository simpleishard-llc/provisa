# Copyright (c) 2026 Kenneth Stott
# Canary: c17e1b90-f2c3-479d-8b4c-c133452da4ff
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The layers outside authentication, run as one ASGI callable for a data request (REQ-2403).

``create_app`` registers each layer on its own, and every request but a data request goes through
them one by one. A request under ``/data/`` is served here instead: the same checks in the same
order, with one ``send`` in place of one per layer. What a layer does is that layer's own function,
called from both places, so the two cannot answer differently.

The layers are read off the stack this wraps when it is built. A layer registered among them that
this does not run fails the build, so none can be left out of a data request."""

# Requirements: REQ-1137, REQ-1350, REQ-1452, REQ-1524, REQ-1905, REQ-1916, REQ-2403

from __future__ import annotations

from typing import Any, cast

from starlette.requests import ClientDisconnect

from provisa.api.coordinator_gate import CoordinatorDataGate, refused_on_coordinator
from provisa.api.middleware.request_transport import (
    RequestTransportMiddleware,
    serve_on_transport,
)
from provisa.api.middleware.response_headers import (
    ResponseHeadersMiddleware,
    answer_client_closed,
    request_headers,
    with_headers,
)
from provisa.api.model_change_middleware import (
    ModelChangeMiddleware,
    commit_before_answer,
    request_change,
)
from provisa.api.odata.headers import ODataResponseHeaders, is_odata_path
from provisa.api.query_gate import QueryUiGate
from provisa.auth.middleware import AuthMiddleware
from provisa.core.egress import (
    EgressMeterMiddleware,
    before_sending,
    meter_response,
    open_answer,
)
from provisa.core.statement_warnings import collecting

_DATA = "/data/"

# Outermost first. Two of them have nothing to do for a request served here: no path under
# ``/data/`` is the UI's (QueryUiGate), and an OData request keeps the layers one by one.
_FOLDED = (
    QueryUiGate,
    CoordinatorDataGate,
    RequestTransportMiddleware,
    ModelChangeMiddleware,
    ResponseHeadersMiddleware,
    ODataResponseHeaders,
    EgressMeterMiddleware,
)


def _auth_layer(app: Any) -> AuthMiddleware:
    """The authentication layer under exactly the folded layers."""
    layer: Any = app
    for folded in _FOLDED:
        _require(layer, folded)
        layer = layer.app
    _require(layer, AuthMiddleware)
    return cast("AuthMiddleware", layer)


def _require(layer: Any, folded: type) -> None:
    if type(layer) is not folded:
        raise RuntimeError(
            f"a data request runs {folded.__name__} where the application registered "
            f"{type(layer).__name__}: provisa.api.middleware.data_path must run every layer "
            "between the request thread and authentication, in the order registered"
        )


class DataPathMiddleware:
    def __init__(self, app: Any, *, state: Any) -> None:
        self.app = app
        self._state = state
        self._auth = _auth_layer(app)

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        if not path.startswith(_DATA) or is_odata_path(path):
            await self.app(scope, receive, send)
            return
        if await refused_on_coordinator(send):
            return
        await serve_on_transport(self._answer, scope, receive, send)

    async def _answer(self, scope: Any, receive: Any, send: Any) -> None:
        auth = self._auth
        extra = request_headers(self._state, scope["path"])
        started = False
        sent = open_answer(scope)
        async with request_change(scope) as change:
            # One collector for the request (REQ-1350): a statement it runs, on whatever thread,
            # adds to it (the request's thread runs in a copy of this context).
            with collecting() as warnings:

                async def answer(message: Any) -> None:
                    nonlocal started
                    if message["type"] == "http.response.start":
                        started = True
                        if message["status"] == 401:
                            message = auth.challenge(message)
                        message = with_headers(message, extra, warnings)
                        await commit_before_answer(change)
                    before_sending(scope, message, sent)
                    await send(message)
                    meter_response(scope, message, sent)

                try:
                    await auth.serve(scope, receive, answer)
                except ClientDisconnect:
                    if started:
                        raise
                    await commit_before_answer(change)
                    await answer_client_closed(send)
                finally:
                    sent.done()
