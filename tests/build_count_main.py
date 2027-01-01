# Copyright (c) 2026 Kenneth Stott
# Canary: 3f1c9a64-7e2b-4d58-b0a3-9c6e1f2d8a47
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``tests.kept_reads_main``'s application with one more route: each build this worker has ended
since its start, with its cause, outcome and seconds (``/test/builds``)."""

# Requirements: REQ-2320, REQ-1914

from __future__ import annotations

import time
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route, Router

from provisa.api import rebuild_trace
from tests import kept_reads_main
from tests.settled_main import WithRoutes

#: Each call for a build that has ended, oldest first.
_ended: list[dict[str, Any]] = []
_finished = rebuild_trace.finished


def _recorded_finish(record: rebuild_trace.BuildRecord, *, slow_s: float) -> None:
    _ended.append(
        {
            "at": time.time(),
            "org_id": record.org_id,
            "env": record.env,
            "cause": record.cause,
            "outcome": record.outcome,
            "took_s": record.took_s,
            "read_stamps": dict(record.read_stamps),
        }
    )
    _finished(record, slow_s=slow_s)


rebuild_trace.finished = _recorded_finish


async def _builds(_request: Request) -> JSONResponse:
    return JSONResponse(_ended)


app = WithRoutes(
    kept_reads_main.main.app,
    Router([*kept_reads_main._OWN.routes, Route("/test/builds", _builds)]),
)
