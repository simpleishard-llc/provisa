# Copyright (c) 2026 Kenneth Stott
# Canary: ca14b8f1-f005-44e4-9dbe-2309345d7861
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``main:app`` with routes of a test's own (tests/unit/test_http_graphql_adapter.py): what the
compiled adapter has answered, a setting stored, and the process's GIL held for a while."""

from __future__ import annotations

import ctypes
import logging
from pathlib import Path
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route, Router

import main
from provisa.api import http_graphql
from provisa.core import model_epochs

# Why a read was not kept, in the server's log.
_why = logging.getLogger("provisa.api.http_graphql")
_why.setLevel(logging.DEBUG)
_why.addHandler(logging.StreamHandler())

# PyDLL keeps the GIL through the call, as no Python code can.
_usleep = ctypes.PyDLL(None).usleep


async def _state(_request: Request) -> JSONResponse:
    serving = http_graphql._serving
    assert serving is not None
    return JSONResponse(
        {
            "served": http_graphql.served(),
            "generation": model_epochs.current(),
            "kept": sum(len(org) for org in serving._orgs.values()),
            "refused": len(serving._refused),
        }
    )


async def _hold(request: Request) -> JSONResponse:
    """Hold the GIL for ``us`` microseconds, once ``began`` is there to say so."""
    Path(request.query_params["began"]).touch()
    _usleep(int(request.query_params["us"]))
    return JSONResponse({})


async def _setting(request: Request) -> JSONResponse:
    """Store a deployment setting as the settings page does, with no one signed in to do it."""
    from provisa.api.app import state
    from provisa.core import settings_registry

    values = await request.json()
    settings_registry.validate(values)
    settings_registry.store(state.admin_db, values, updated_by="test")
    return JSONResponse({})


_OWN = Router(
    [
        Route("/test/state", _state),
        Route("/test/hold", _hold),
        Route("/test/setting", _setting, methods=["PUT"]),
    ]
)


class _WithRoutes:
    """The test's routes, which ask no one to sign in, and every other request as it is served."""

    def __init__(self, app: Any) -> None:
        self.app = app  # where http_listener finds the application it is to stand in front of

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        own = scope["type"] == "http" and scope["path"].startswith("/test/")
        await (_OWN if own else self.app)(scope, receive, send)


app = _WithRoutes(main.app)
