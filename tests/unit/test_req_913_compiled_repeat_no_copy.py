# Copyright (c) 2026 Kenneth Stott
# Canary: 8d3f0b6e-41a2-4c7d-9e58-2b6a1f0c73d4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913, REQ-1877: a repeated compiled request (gRPC, GraphQL, REST) copies no expression tree.

The first request of a shape lowers its governed statement and routes it; a repeat reuses the
kept lowering, its kept text and the kept route: no stage changes the kept tree, so none copies
it. Every SQLGlot tree copy (``Expression.__deepcopy__``) made by a frame of the read path
(``pgwire/_pipeline.py``, ``api/data/``) is counted, by function, as the gRPC plan-reuse
integration test counts them on a live server. The stand-in role's row rule is written out for
its provenance by ``compiler.rls``, outside the read path, and is not counted here."""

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
from provisa.compiler.directives import NO_CACHE_HINT
from provisa.pgwire import _pipeline, governed_plan
from provisa.transpiler.bind_style import DOLLAR
from provisa.transpiler.router import Route
from tests.sql_text import entry_statement
from tests.unit.test_buffered_auto_threshold import _Source
from tests.unit.test_req_913_one_parse import _graphql_compiled, _state
from tests.bound_statements import handed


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


_READ_PATH = ("pgwire/_pipeline.py", "api/data/")


@contextmanager
def _copies() -> Iterator[Counter[str]]:
    """Every tree copy made inside, by the pipeline function that asked for it."""
    counts: Counter[str] = Counter()
    real = exp.Expression.__deepcopy__

    def deepcopy(self, memo):  # type: ignore[no-untyped-def]
        frame = sys._getframe(1)
        while frame is not None:
            name = frame.f_code.co_filename
            if "/provisa/" in name and "/sqlglot/" not in name:
                at = name.split("/provisa/", 1)[1]
                if at.startswith(_READ_PATH):
                    counts[f"{at}:{frame.f_code.co_name}"] += 1
                break
            frame = frame.f_back
        return real(self, memo)

    exp.Expression.__deepcopy__ = deepcopy  # type: ignore[method-assign]
    try:
        yield counts
    finally:
        exp.Expression.__deepcopy__ = real  # type: ignore[method-assign]


async def _plan(state, compiled):
    return await _pipeline._govern_and_route_compiled(
        entry_statement(compiled.sql),
        "analyst",
        state=state,
        cache_hint=NO_CACHE_HINT,
        sdl_joins=True,
        compiled=compiled,
    )


class _Engine(_Source):
    """The engine as the pipeline reads it (``_Source``), with DuckDB's declared connector
    capabilities for governance's mask planning."""

    def __init__(self) -> None:
        from provisa.federation.engine import build_duckdb_engine

        super().__init__(lambda _sql, _params: [])
        self._duckdb = build_duckdb_engine()

    def connector_pushdown(self, source):  # type: ignore[no-untyped-def]
        return self._duckdb.connector_pushdown(source)


async def _repeated(state) -> tuple:
    compiled = _graphql_compiled(state)
    first = await _plan(state, compiled)  # lowers, routes and keeps them
    with _copies() as counts:
        again = await _plan(state, compiled)
        third = await _plan(state, compiled)
    return first, again, third, counts


async def test_a_repeated_direct_read_copies_no_tree(planning):
    first, again, third, counts = await _repeated(planning)
    assert first.route == again.route == third.route == Route.DIRECT
    assert first.sql == again.sql == third.sql
    assert counts == Counter(), dict(counts)


async def test_a_repeated_engine_read_copies_no_tree(planning):
    # No source is held for a direct read: the engine reads it.
    planning.source_pools = handed(
        SimpleNamespace(
            source_ids=["sales-pg"], bind_style=lambda _sid: DOLLAR, has=lambda _sid: False
        )
    )
    planning.federation_engine = _Engine()
    first, again, third, counts = await _repeated(planning)
    assert first.route == again.route == third.route == Route.ENGINE
    # The kept lowering is never changed: each repeat runs the first request's statement.
    assert first.exec_sql == again.exec_sql == third.exec_sql
    assert first.physical_sql == again.physical_sql == third.physical_sql
    assert counts == Counter(), dict(counts)
