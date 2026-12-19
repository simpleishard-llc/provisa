# Copyright (c) 2026 Kenneth Stott
# Canary: 5c1e7a93-2f64-4d08-b3a9-7e0d9c41b26f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913, REQ-1877: a repeated SQL text request (/data/sql, Flight SQL, pgwire) copies no
expression tree and writes none again.

The first request of a statement governs, lowers and routes it; a repeat reuses the kept governed
statement, its kept lowering, that lowering's kept text and the kept route, as a compiled request
does (test_req_913_compiled_repeat_no_copy). No stage changes the kept lowering, so none copies it,
and its text is the routing key and the engine-form key without being written again. Every
SQLGlot tree copy (``Expression.__deepcopy__``) and every render (``Expression.sql``) made by a
frame of the read path (``pgwire/_pipeline.py``, ``api/data/``) is counted, by function."""

# Requirements: REQ-913, REQ-1877

from __future__ import annotations

import sys
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import sqlglot.expressions as exp

from provisa.audit.context import audit_identity_scope
from provisa.pgwire import _pipeline, governed_plan
from provisa.transpiler.bind_style import DOLLAR
from provisa.transpiler.router import Route
from tests.unit.test_req_913_compiled_repeat_no_copy import _Engine
from tests.unit.test_req_913_one_parse import GOVERNED_JOIN, _state
from tests.bound_statements import handed

_READ_PATH = ("pgwire/_pipeline.py", "api/data/")
POINT_LOOKUP = "SELECT o.id, o.amount FROM sales.orders o WHERE o.id = 12345"


@pytest.fixture
def planning(monkeypatch):
    """The stand-in state of the one-parse test (a Postgres source, a row rule and a mask), served
    as the app's."""
    import provisa.api.app as app_mod

    state = _state()
    monkeypatch.setattr(app_mod, "state", state, raising=False)
    monkeypatch.setattr(governed_plan, "_rebuild_in_progress", lambda: False)
    monkeypatch.setattr("provisa.audit.pipeline.write_audit", AsyncMock(return_value=None))
    with audit_identity_scope("u-1", "test"):
        yield state


def _caller() -> str | None:
    """The read-path function that asked, or None for a caller outside it."""
    frame = sys._getframe(2)
    while frame is not None:
        name = frame.f_code.co_filename
        if "/provisa/" in name and "/sqlglot/" not in name:
            at = name.split("/provisa/", 1)[1]
            return f"{at}:{frame.f_code.co_name}" if at.startswith(_READ_PATH) else None
        frame = frame.f_back
    return None


@contextmanager
def _work() -> Iterator[tuple[Counter[str], Counter[str]]]:
    """Every tree copy and every render made inside, by the read-path function that asked."""
    copies: Counter[str] = Counter()
    renders: Counter[str] = Counter()
    real_copy, real_sql = exp.Expression.__deepcopy__, exp.Expression.sql

    def deepcopy(self, memo):  # type: ignore[no-untyped-def]
        at = _caller()
        if at is not None:
            copies[at] += 1
        return real_copy(self, memo)

    def sql(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        at = _caller()
        if at is not None:
            renders[at] += 1
        return real_sql(self, *args, **kwargs)

    exp.Expression.__deepcopy__ = deepcopy  # type: ignore[method-assign]
    exp.Expression.sql = sql  # type: ignore[method-assign]
    try:
        yield copies, renders
    finally:
        exp.Expression.__deepcopy__ = real_copy  # type: ignore[method-assign]
        exp.Expression.sql = real_sql  # type: ignore[method-assign]


async def _repeated(statement: str) -> tuple:
    first = await _pipeline._govern_and_route(statement, "analyst")  # governs, lowers, routes
    with _work() as (copies, renders):
        again = await _pipeline._govern_and_route(statement, "analyst")
        third = await _pipeline._govern_and_route(statement, "analyst")
    return first, again, third, copies, renders


@pytest.mark.parametrize("statement", [POINT_LOOKUP, GOVERNED_JOIN])
async def test_a_repeated_direct_read_copies_and_writes_no_tree(planning, statement):
    first, again, third, copies, renders = await _repeated(statement)
    assert first.route == again.route == third.route == Route.DIRECT
    assert first.sql == again.sql == third.sql
    assert copies == Counter(), dict(copies)
    assert renders == Counter(), dict(renders)


@pytest.mark.parametrize("statement", [POINT_LOOKUP, GOVERNED_JOIN])
async def test_a_repeated_engine_read_copies_and_writes_no_tree(planning, statement):
    # No source is held for a direct read: the engine reads it.
    planning.source_pools = handed(
        SimpleNamespace(
            source_ids=["sales-pg"], bind_style=lambda _sid: DOLLAR, has=lambda _sid: False
        )
    )
    planning.federation_engine = _Engine()
    first, again, third, copies, renders = await _repeated(statement)
    assert first.route == again.route == third.route == Route.ENGINE
    # The kept lowering is never changed: each repeat runs the first request's statement.
    assert first.physical_sql == again.physical_sql == third.physical_sql
    assert copies == Counter(), dict(copies)
    assert renders == Counter(), dict(renders)
