# Copyright (c) 2026 Kenneth Stott
# Canary: 7b1f0a4d-52c6-4e8b-93ad-1c60e7f5d284
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``tests.kept_reads_main:app`` with a route that has Bolt's reads answered as they were before
their batches were packed (REQ-2404), and says how each was (tests/unit/test_bolt_answer.py)."""

from __future__ import annotations

import collections
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from provisa.bolt import answer
from provisa.gql import assembler
from provisa.pgwire import _pipeline
from tests import kept_reads_main

_from_rows = [False]
_counted: collections.Counter[str] = collections.Counter()
_read = answer.read
_from_cursor = answer._from_cursor
_assemble = assembler.assemble_rows


async def _switched(plan: Any, state: Any, translation: Any, version: tuple[int, int]) -> Any:
    if _from_rows[0]:
        return await _pipeline._execute_plan(plan)
    given = await _read(plan, state, translation, version)
    _counted["packed"] += isinstance(given, tuple)
    return given


async def _counted_cursor(*args: Any) -> Any:
    _counted["cursor"] += 1
    return await _from_cursor(*args)


def _counted_assemble(*args: Any, **kwargs: Any) -> Any:
    _counted["assembled"] += 1
    return _assemble(*args, **kwargs)


answer.read = _switched
answer._from_cursor = _counted_cursor
assembler.assemble_rows = _counted_assemble


async def _bolt(request: Request) -> JSONResponse:
    """``{"rows": true}``: answer from rows; false: from batches. The counts since the last call."""
    _from_rows[0] = (await request.json())["rows"]
    counts = dict(_counted)
    _counted.clear()
    return JSONResponse(counts)


# Beside the routes of the app it adds to: that app answers every path of a test's own.
kept_reads_main._OWN.routes.append(Route("/test/bolt", _bolt, methods=["PUT"]))
app = kept_reads_main.app
