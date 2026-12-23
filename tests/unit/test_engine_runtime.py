# Copyright (c) 2026 Kenneth Stott
# Canary: 7e4f2b83-6d2b-4f97-a034-5e9c2f6d1e39
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-825: EngineRuntime — terminal-route dispatch + capability-gated engine transports."""

from __future__ import annotations

import types

import pytest
import sqlglot.expressions as exp

from provisa.federation.execution_auth import system_auth
from provisa.executor.result import QueryResult
from provisa.federation.engine import (
    build_duckdb_engine,
    build_sqlalchemy_engine,
    build_trino_engine,
)
from provisa.federation.runtime import (
    EngineCapability,
    EngineRuntime,
    UnsupportedCapabilityError,
)
from provisa.transpiler.router import Route, RouteDecision
from tests.bound_statements import Binds


class _FakePools(Binds):
    """The pools of PostgreSQL sources ``present``."""

    def __init__(self, present: set[str]) -> None:
        super().__init__("postgresql")
        self._present = present

    def has(self, source_id: str) -> bool:
        return source_id in self._present


def _state(*, engine_conn=object(), flight_client=None, present=()):
    return types.SimpleNamespace(
        engine_conn=engine_conn,
        engine_conn_kwargs={"source": "provisa/org-1", "catalog": "system", "schema": "org_1"},
        engine_session_hints={},
        active_engine_endpoint=None,
        active_isolated_org=None,
        # REQ-2284: AppState always carries the bound org and its tier (None: no tier set).
        active_org_id="org-1",
        active_org_tier=None,
        flight_client=flight_client,
        source_pools=_FakePools(set(present)),
    )


# ---- capability advertisement (REQ-825) -------------------------------------


def test_trino_advertises_all_transports():
    rt = EngineRuntime(build_trino_engine(), _state())
    assert rt.capabilities == frozenset(
        {EngineCapability.ROWS, EngineCapability.ARROW, EngineCapability.ARROW_STREAM}
    )
    assert rt.supports(EngineCapability.ARROW_STREAM) is True


def test_duckdb_advertises_flight_stream():
    # REQ-986: DuckDB surfaces ARROW and lazy ARROW_STREAM through the Flight server.
    rt = EngineRuntime(build_duckdb_engine(), _state())
    assert rt.supports(EngineCapability.ARROW) is True
    assert rt.supports(EngineCapability.ARROW_STREAM) is True


def test_sqlalchemy_advertises_arrow_via_adapter():
    # REQ-1219: a ROWS-only runtime (sqlalchemy/pg) now DECLARES ARROW/ARROW_STREAM — the generic
    # row→Arrow-batch adapter backs the Flight/airport transports over its lazy row stream.
    rt = EngineRuntime(build_sqlalchemy_engine("postgresql://h/db"), _state())
    assert rt.supports(EngineCapability.ARROW) is True
    assert rt.supports(EngineCapability.ARROW_STREAM) is True


def test_require_fails_closed_for_unsupported_transport():
    # An engine that advertises only ROWS still fails closed on an Arrow transport request.
    rows_only = types.SimpleNamespace(
        name="rows-only", capabilities=frozenset({EngineCapability.ROWS})
    )
    rt = EngineRuntime(build_sqlalchemy_engine("postgresql://h/db"), _state())
    rt.engine = rows_only  # type: ignore[assignment]
    with pytest.raises(UnsupportedCapabilityError):
        rt.require(EngineCapability.ARROW_STREAM)


# ---- terminal-route dispatch (REQ-825) --------------------------------------


@pytest.mark.asyncio
async def test_direct_route_uses_native_terminal(monkeypatch):
    seen = {}

    async def _fake_direct(
        pools, source_id, statement, span_attrs=None, *, reports_generated=False
    ):
        seen.update(
            pools=pools,
            source_id=source_id,
            statement=statement,
            span_attrs=span_attrs,
            reports_generated=reports_generated,
        )
        return QueryResult(rows=[(1,)], column_names=["x"])

    monkeypatch.setattr("provisa.executor.direct.execute_direct", _fake_direct)
    rt = EngineRuntime(build_trino_engine(), _state(present={"pg"}))
    decision = RouteDecision(route=Route.DIRECT, source_id="pg", dialect="postgres", reason="")

    result = await rt.execute(decision, "SELECT $1", [7], source_pools=rt._state.source_pools)

    assert result.rows == [(1,)]
    assert seen["source_id"] == "pg"
    # REQ-913: the PostgreSQL statement lowered for the source, written for its driver.
    assert (seen["statement"].text, seen["statement"].values) == ("SELECT %(p1)s", (7,))


@pytest.mark.asyncio
async def test_engine_route_uses_engine_terminal(monkeypatch):
    seen = {}

    def _fake_trino(transport, statement, **kwargs):
        seen.update(transport=transport, statement=statement, kwargs=kwargs)
        return QueryResult(rows=[(2,)], column_names=["y"])

    # REQ-2194: the engine terminal reads through the Zaychik Flight transport.
    monkeypatch.setattr("provisa.executor.trino_flight.execute_trino_flight", _fake_trino)
    transport = object()
    rt = EngineRuntime(build_trino_engine(), _state(flight_client=transport, present={"pg"}))
    # Multi-source / non-direct → ENGINE terminal even though a direct source exists.
    decision = RouteDecision(route=Route.ENGINE, source_id=None, dialect=None, reason="")

    result = await rt.execute(
        decision,
        "SELECT 2",
        [],
        source_pools=rt._state.source_pools,
        authorization=system_auth("test", "SELECT 2"),
    )

    assert result.rows == [(2,)]
    assert seen["transport"] is transport
    assert seen["kwargs"]["context"].source == "provisa/org-1"


@pytest.mark.asyncio
async def test_direct_route_falls_to_engine_when_source_absent(monkeypatch):
    def _fake_trino(transport, statement, **kwargs):
        return QueryResult(rows=[(3,)], column_names=["z"])

    monkeypatch.setattr("provisa.executor.trino_flight.execute_trino_flight", _fake_trino)
    rt = EngineRuntime(build_trino_engine(), _state(flight_client=object(), present=frozenset()))
    # DIRECT decision but the source has no pool → ENGINE terminal.
    decision = RouteDecision(route=Route.DIRECT, source_id="pg", dialect="postgres", reason="")

    result = await rt.execute(
        decision,
        "SELECT 3",
        [],
        source_pools=rt._state.source_pools,
        authorization=system_auth("test", "SELECT 3"),
    )

    assert result.rows == [(3,)]


# ---- flight transport fail-closed (REQ-825) ---------------------------------


def test_arrow_transport_fails_closed_when_proxy_unconfigured():
    rt = EngineRuntime(build_trino_engine(), _state(flight_client=None))
    with pytest.raises(RuntimeError, match="Arrow Flight transport is not configured"):
        statement = rt.bound(exp.select(exp.Literal.number(1)), ())
        rt.execute_engine_arrow(statement, authorization=system_auth("test", statement.text))


# ---- what an engine terminal runs (REQ-913) ---------------------------------


@pytest.mark.parametrize(
    "terminal",
    [
        "execute_engine_sync",
        "execute_engine_arrow",
        "execute_engine_stream",
        "execute_engine_read",
        "describe_engine_sync",
    ],
)
def test_an_engine_terminal_refuses_a_str_by_name(terminal):
    rt = EngineRuntime(build_duckdb_engine(), _state())
    with pytest.raises(TypeError, match="an engine terminal was handed a str"):
        getattr(rt, terminal)(
            "SELECT 1", **({"kept": True} if terminal == "execute_engine_read" else {})
        )


@pytest.mark.asyncio
async def test_the_async_engine_terminal_refuses_a_str_by_name():
    rt = EngineRuntime(build_duckdb_engine(), _state())
    with pytest.raises(TypeError, match="an engine terminal was handed a str"):
        await rt.execute_engine("SELECT 1")


def test_a_tree_is_written_for_the_engine_driver_with_no_values(monkeypatch):
    seen = {}

    def _execute_sync(state, statement, **kwargs):
        seen["statement"] = statement
        return "stream"

    rt = EngineRuntime(build_duckdb_engine(), _state())
    monkeypatch.setattr(rt._backend, "execute_sync", _execute_sync)

    assert (
        rt.execute_engine_sync(
            exp.select(exp.column("n")).from_("t"),
            authorization=system_auth("test", "SELECT n FROM t"),
        )
        == "stream"
    )
    assert (seen["statement"].text, seen["statement"].values) == ("SELECT n FROM t", ())


def test_a_bound_statement_is_run_as_written(monkeypatch):
    seen = {}

    def _execute_sync(state, statement, **kwargs):
        seen["statement"] = statement
        return "stream"

    rt = EngineRuntime(build_duckdb_engine(), _state())
    monkeypatch.setattr(rt._backend, "execute_sync", _execute_sync)
    statement = rt.bound(exp.select(exp.Parameter(this=exp.Literal.number(1))), [7])

    rt.execute_engine_sync(statement, authorization=system_auth("test", statement.text))

    assert seen["statement"] is statement


@pytest.mark.parametrize("detail", ["normal", "debug"])
def test_a_native_engine_stream_is_one_execute_stage_with_its_statement(
    monkeypatch, sdk_request_spans, detail
):
    """REQ-1910: the native engine's stream opening (GraphQL's engine read, pgwire's) is ONE
    execute stage of the request, carrying db.system and, in debug detail, its statement."""
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from provisa.api.otel_setup import _trace_detail_sampler
    from provisa.federation import native_backend
    from provisa.otel_compat import request_span, reset_trace_detail, set_trace_detail

    exporter = InMemorySpanExporter()
    provider = TracerProvider(sampler=_trace_detail_sampler(1.0))
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("test")
    monkeypatch.setattr(native_backend, "_tracer", tracer)
    rt = EngineRuntime(build_duckdb_engine(), _state())
    runtime = types.SimpleNamespace(run_sync=lambda *call: "stream")
    monkeypatch.setattr(rt._backend, "_reading", lambda state, statement: runtime)
    monkeypatch.setattr(rt._backend, "_runtime_call", lambda statement: ())
    statement = rt.bound(exp.select(exp.column("n")).from_("t"), [])

    token = set_trace_detail(detail)
    try:
        with request_span(tracer, "POST /data/graphql", transport="http"):
            rt.execute_engine_sync(statement, authorization=system_auth("test", statement.text))
    finally:
        reset_trace_detail(token)
    provider.shutdown()

    spans = exporter.get_finished_spans()
    (request,) = [s for s in spans if s.name == "POST /data/graphql"]
    assert request.attributes["stage.execute.ms"] >= 0
    assert "stage.execute.count" not in request.attributes
    if detail == "normal":
        assert request.attributes["db.system"] == "duckdb"
        return
    (executed,) = [s for s in spans if "db.statement" in s.attributes]
    assert (executed.attributes["db.system"], executed.attributes["db.statement"]) == (
        "duckdb",
        statement.text,
    )
