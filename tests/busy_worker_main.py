# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 297f3fd3-6a8a-4a2f-95b6-a8a56d334c94
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``main:app`` with a route that keeps its worker as busy as one long call does: the interpreter is
held for the seconds asked, so no other Python thread of the worker runs, the one that answers
uvicorn's supervisor among them. A full garbage collection of a large heap holds it so."""

# Requirements: REQ-1900

from __future__ import annotations

import ctypes
import os

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route, Router

import main
from tests.settled_main import WithRoutes

#: The C library through PyDLL, whose calls keep the interpreter (CDLL's let it go).
_HELD = ctypes.PyDLL(None)


async def hold(request: Request) -> JSONResponse:
    _HELD.sleep(int(request.query_params["seconds"]))
    return JSONResponse({"pid": os.getpid()})


app = WithRoutes(main.app, Router([Route("/test/hold", hold)]))
