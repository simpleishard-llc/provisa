# Copyright (c) 2026 Kenneth Stott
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

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from main import app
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


app.router.routes[:0] = [
    Route("/test/state", _state),
    Route("/test/hold", _hold),
    Route("/test/setting", _setting, methods=["PUT"]),
]
