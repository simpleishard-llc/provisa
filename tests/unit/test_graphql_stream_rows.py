# Copyright (c) 2026 Kenneth Stott
# Canary: f34e74ad-d9bb-424e-8248-6f24d3ee816f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A GraphQL list is read from the cursor unbuffered and never landed on the REQ-1224 threshold
(REQ-2399, amended 2026-12-10; REQ-1224 amended 2026-12-10). ``govern_graphql_stream`` governs a
root field as a read that is not buffered, ``open_plan_rows`` yields its rows batch by batch from
the engine's stream or the source's cursor, and its answer is never written as a raw-SQL entry
bounded in rows: it is kept as parts (``cache.parts``)."""

# Requirements: REQ-2399, REQ-1224

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import sqlglot

from provisa.core import request_deadline
from provisa.pgwire import _pipeline as P
from provisa.transpiler.bind_style import BoundStatement
from provisa.transpiler.router import Route
from tests.helpers import RendersTrees
from tests.bound_statements import Handed


class _EngineStream:
    """The engine's synchronous stream: batches pulled one at a time, each pull recorded."""

    def __init__(self, n: int, size: int) -> None:
        self.column_names = ["n"]
        self.column_types = ["bigint"]
        self._n, self._size = n, size
        self.pulled = 0
        self.closed = False

    def batches(self):
        for start in range(0, self._n, self._size):
            self.pulled += 1
            yield [(i,) for i in range(start, min(start + self._size, self._n))]

    def close(self) -> None:
        self.closed = True


class _Engine(RendersTrees):
    dialect = "trino"

    def __init__(self, stream: _EngineStream) -> None:
        self.stream = stream

    def execute_engine_sync(
        self, statement, params=None, *, session_hints=None, authorization=None
    ):
        self.ran(statement)
        return self.stream


class _Cursor:
    def __init__(self, n: int) -> None:
        self.column_names = ["n"]
        self.column_types = ["integer"]
        self.libpq_columns = None  # DirectResultStream's: not read by the libpq reader
        self._left = list(range(n))
        self.fetches = 0
        self.closed = False

    async def fetch(self, size: int) -> list[tuple]:
        self.fetches += 1
        batch, self._left = self._left[:3], self._left[3:]
        return [(i,) for i in batch]

    async def close(self) -> None:
        self.closed = True


class _Pools(Handed):
    def __init__(self, cursor: _Cursor) -> None:
        self.cursor = cursor

    def has(self, source_id: str) -> bool:
        return source_id == "pg"

    def supports_stream(self, source_id: str) -> bool:
        return True

    async def open_stream(self, source_id: str, statement: Any) -> _Cursor:
        return self.cursor

    def bind_style(self, source_id: str) -> str:
        return "dollar"


# The DIRECT statement as the planner lowered it, written for the driver.
_DIRECT = SimpleNamespace(
    bound=lambda style, values: BoundStatement("SELECT n FROM t", tuple(values), style)
)


def _state(engine: Any = None, pools: Any = None) -> Any:
    from provisa.cache.store import NoopCacheStore

    return SimpleNamespace(
        federation_engine=engine,
        source_pools=pools,
        response_cache_store=NoopCacheStore(),
    )


def _plan(route: Route, **fields: Any) -> P._Plan:
    return P._Plan(
        approval_asked=False,
        route=route,
        sql="SELECT n FROM t",
        source_id="pg",
        dialect="postgres",
        physical_sql="SELECT n FROM t",
        physical_tree=sqlglot.parse_one("SELECT n FROM t"),
        stamp=P._mint_stamp(),
        **{"answer_parts": True, "read_table_ids": (), **fields},
    )


@pytest.fixture
def audits(monkeypatch):
    statuses: list[int] = []

    async def _finalize(plan, status_code, state=None, **_: Any) -> None:
        statuses.append(status_code)

    monkeypatch.setattr(P, "finalize_audit", _finalize)
    from provisa.federation import engine_wake, query_residency

    monkeypatch.setattr(engine_wake, "ensure_engine_awake", AsyncMock())
    monkeypatch.setattr(query_residency, "prepare_engine_residency", AsyncMock())
    return statuses


async def test_engine_rows_stream_batch_by_batch_past_the_threshold(audits, monkeypatch):
    # A redirect threshold of 5 rows: a buffered read of 100 rows would be landed. This one is not.
    monkeypatch.setenv("PROVISA_REDIRECT_ENABLED", "true")
    monkeypatch.setenv("PROVISA_REDIRECT_THRESHOLD", "5")
    stream = _EngineStream(100, 10)
    rows = await P.open_plan_rows(_plan(Route.ENGINE), _state(_Engine(stream)))
    assert rows.column_names == ["n"]
    first = await anext(rows.batches)
    assert first == [(i,) for i in range(10)]
    assert stream.pulled == 1  # one batch read, not the result
    rest = [b async for b in rows.batches]
    assert sum(len(b) for b in [first, *rest]) == 100
    assert stream.closed
    assert audits == [200]


class _SlowStream(_EngineStream):
    """Its statement runs until ``ended``, as it is opened or as its first batch is read."""

    def __init__(self, at: str, ended: Callable[[], None]) -> None:
        super().__init__(10, 10)
        self._at, self._ended = at, ended

    def opened(self) -> None:
        if self._at == "open":
            self._ended()

    def batches(self):
        if self._at == "batch":
            self._ended()
        yield from super().batches()


class _SlowEngine(_Engine):
    def execute_engine_sync(self, statement, params=None, **how):
        stream = super().execute_engine_sync(statement, params, **how)
        stream.opened()
        return stream


def _runs_until_cancelled() -> None:
    """A statement only its driver's cancel ends, as DuckDB's interrupt does."""
    cancelled = threading.Event()
    with request_deadline.cancel_on_deadline(cancelled.set):
        assert cancelled.wait(30)
        raise RuntimeError("INTERRUPT Error: Interrupted!")


async def _reads_to_its_failure(plan: P._Plan, stream: _SlowStream) -> None:
    rows = await P.open_plan_rows(plan, _state(_SlowEngine(stream)))
    async for _ in rows.batches:
        pass


@pytest.fixture
def passing():
    """A deadline bound to the request whose scope no thread is in, so that nothing but the read
    under test ends it."""
    deadline = request_deadline.Deadline(0.01)
    request_deadline.bind(deadline)

    def passes() -> request_deadline.Deadline:
        while not deadline.fired:
            time.sleep(0.005)
        return deadline

    yield passes
    request_deadline.unbind()
    deadline.stop()


_AT = pytest.mark.parametrize("at", ["open", "batch"])


@_AT
async def test_an_engine_read_its_driver_ends_at_the_deadline_is_the_requests_to_record(audits, at):
    """REQ-2404, REQ-074: the deadline cancels the statement and the wait for it. Whichever ends
    the read, the request's record alone tells the timeout: here the statement ended first."""
    with pytest.raises(TimeoutError):
        with request_deadline.within(0.05):
            await _reads_to_its_failure(_plan(Route.ENGINE), _SlowStream(at, _runs_until_cancelled))
    assert audits == []


async def test_an_engine_read_the_deadline_raises_into_is_the_requests_to_record(
    audits, monkeypatch
):
    """REQ-1905: the watchdog raises in the request's thread until its scope has ended. Here it does
    as the read, its wait cancelled, gives back what it held."""
    from provisa.federation import live_concurrency

    def raised_into() -> None:
        raise request_deadline.DeadlinePassed

    def cancelled() -> None:
        while not request_deadline.current().fired:
            time.sleep(0.005)
        raise asyncio.CancelledError

    permits = SimpleNamespace(release=raised_into)
    monkeypatch.setattr(live_concurrency, "acquire_plan_permits", lambda _state, _plan: permits)
    with pytest.raises(TimeoutError):
        with request_deadline.within(0.05):
            await _reads_to_its_failure(_plan(Route.ENGINE), _SlowStream("open", cancelled))
    assert audits == []


async def test_a_replica_still_building_at_the_deadline_is_recorded(audits, monkeypatch, passing):
    """What the read failed with says more than that the time passed."""
    from provisa.federation import query_residency

    class Building(TimeoutError):
        """As ``replica_state.ReplicaBuilding``."""

    async def waits(*_: Any) -> None:
        passing()
        raise Building("orders is still being built")

    monkeypatch.setattr(query_residency, "prepare_engine_residency", waits)
    with pytest.raises(Building):
        await _reads_to_its_failure(_plan(Route.ENGINE), _SlowStream("open", lambda: None))
    assert audits == [500]


@_AT
async def test_a_started_engine_read_the_deadline_ends_has_its_outcome(audits, passing, at):
    """REQ-2410: the log holds its start."""

    def ends() -> None:
        raise passing().expired_error()

    plan = _plan(Route.ENGINE, audit=SimpleNamespace(start=SimpleNamespace(commit=lambda: None)))
    with pytest.raises(TimeoutError):
        await _reads_to_its_failure(plan, _SlowStream(at, ends))
    assert audits == [500]


@_AT
async def test_an_engine_read_that_fails_before_the_deadline_is_recorded(audits, at):
    def fails() -> None:
        raise TimeoutError("the engine gave up a lock")

    with pytest.raises(TimeoutError, match="gave up a lock"):
        with request_deadline.within(30):
            await _reads_to_its_failure(_plan(Route.ENGINE), _SlowStream(at, fails))
    assert audits == [500]


async def test_direct_rows_stream_from_the_source_cursor(audits):
    cursor = _Cursor(7)
    plan = _plan(Route.DIRECT, direct=_DIRECT)
    rows = await P.open_plan_rows(plan, _state(pools=_Pools(cursor)))
    assert await anext(rows.batches) == [(0,), (1,), (2,)]
    assert cursor.fetches == 1
    rest = [b async for b in rows.batches]
    assert [r for b in rest for r in b] == [(i,) for i in range(3, 7)]
    assert cursor.closed
    assert plan.row_count == 7
    assert audits == [200]


async def test_a_failing_cursor_is_audited_and_closed(audits):
    class _Failing(_Cursor):
        async def fetch(self, size: int) -> list[tuple]:
            raise RuntimeError("source went away")

    cursor = _Failing(3)
    rows = await P.open_plan_rows(_plan(Route.DIRECT, direct=_DIRECT), _state(pools=_Pools(cursor)))
    with pytest.raises(RuntimeError, match="source went away"):
        await anext(rows.batches)
    assert cursor.closed
    assert audits == [500]


async def test_a_requested_redirect_is_not_streamed(audits):
    from provisa.executor.redirect import Delivery, RedirectConfig

    config = RedirectConfig(
        enabled=True, threshold=5, bucket="b", endpoint_url="", access_key="", secret_key="", ttl=60
    )
    plan = _plan(
        Route.ENGINE, materialize=Delivery(output_format="parquet", config=config, role="r")
    )
    with pytest.raises(ValueError, match="redirect"):
        await P.open_plan_rows(plan, _state())


async def test_govern_graphql_stream_is_never_a_buffered_read(monkeypatch):
    governed = _plan(Route.ENGINE, answer_parts=False)
    seen: dict[str, Any] = {}

    async def _govern(statement, role_id, **kwargs: Any) -> P._Plan:
        seen.update(kwargs)
        return governed

    monkeypatch.setattr(P, "_govern_and_route_compiled", _govern)
    plan = await P.govern_graphql_stream(
        "stmt", "r", state=None, deliver=None, cache_hint=None, compiled=None
    )
    assert plan is governed and plan.answer_parts
    assert seen["buffered"] is False  # no auto_deliver: the threshold lands nothing
    assert seen["serve_cached"] is False  # no raw-SQL entry is read for it
    assert seen["hold_for_cache"] is True  # its answer is looked for before it is routed
    assert seen["sdl_joins"] is True


def test_an_answer_kept_as_parts_is_never_a_row_bounded_raw_entry(monkeypatch):
    monkeypatch.setattr(P, "_response_cache_key", lambda plan, wire_formats: "k")
    monkeypatch.setattr(P, "_response_cache_policy", lambda plan, state: (60, {7}))
    monkeypatch.setattr(P, "_response_cache_org_id", lambda state: None)
    state = SimpleNamespace(response_cache_store=SimpleNamespace(stores_results=True))
    other = _plan(Route.ENGINE, answer_parts=False)
    assert P._cache_tee(other, state, None, None) is not None  # another surface: bounded tee
    assert P._cache_tee(_plan(Route.ENGINE), state, None, None) is None


def test_graphql_part_keep_names_the_entry_its_life_and_tables(monkeypatch):
    from provisa.cache.parts import Keep

    monkeypatch.setattr(P, "_response_cache_key", lambda plan, wire_formats: "k")
    monkeypatch.setattr(P, "_response_cache_policy", lambda plan, state: (60, {7}))
    state = SimpleNamespace(response_cache_store=SimpleNamespace(stores_results=True))
    assert P.graphql_part_keep(_plan(Route.ENGINE), state) == Keep("k", 60, frozenset({7}))
    assert P.graphql_part_keep(_plan(Route.ENGINE, warnings=["cut"]), state) is None
    monkeypatch.setattr(P, "_response_cache_key", lambda plan, wire_formats: None)
    assert P.graphql_part_keep(_plan(Route.ENGINE), state) is None


# --------------------------------------------------------------------------- the tier ceiling


class _Ceiling:
    """The commercial plugin's contract (REQ-1044): the stream re-wrapped, ended with the tier
    refusal at the row past the ceiling -- never a short result."""

    def __init__(self, ceiling: int) -> None:
        self.ceiling = ceiling

    def enforce_output_cap(self, result, caps, plan):
        from provisa.api.errors import ApiError
        from provisa.executor.result import StreamingQueryResult

        ceiling = self.ceiling

        def _batches():
            seen = 0
            for batch in result.batches():
                seen += len(batch)
                if seen > ceiling:
                    raise ApiError(
                        402,
                        "billing.tier_cap_exceeded",
                        f"The {plan} plan answers at most {ceiling} rows",
                        plan=plan,
                    )
                yield batch

        return StreamingQueryResult(
            _batches(), column_names=list(result.column_names), column_types=result.column_types
        )


def _capped_plan(route: Route, **fields: Any) -> P._Plan:
    return _plan(route, tier_caps=object(), tier_plan="trial", **fields)


@pytest.mark.parametrize("ceiling", [2, 4], ids=["first-batch", "after-first-batch"])
async def test_a_direct_read_past_the_tier_ceiling_is_refused_402(audits, monkeypatch, ceiling):
    from provisa.api.errors import ApiError

    monkeypatch.setattr("provisa.core.commerce.load", lambda: _Ceiling(ceiling))
    cursor = _Cursor(7)  # batches of 3
    rows = await P.open_plan_rows(
        _capped_plan(Route.DIRECT, direct=_DIRECT), _state(pools=_Pools(cursor))
    )
    sent = []
    with pytest.raises(ApiError) as refused:
        async for batch in rows.batches:
            sent.append(batch)
    assert refused.value.status_code == 402
    assert refused.value.code == "billing.tier_cap_exceeded"
    assert sum(len(b) for b in sent) <= ceiling  # never a row past the ceiling
    assert len(sent) == (0 if ceiling < 3 else 1)
    assert cursor.closed
    assert audits == [402]


async def test_an_engine_read_past_the_tier_ceiling_is_refused_402_the_same(audits, monkeypatch):
    from provisa.api.errors import ApiError

    monkeypatch.setattr("provisa.core.commerce.load", lambda: _Ceiling(4))
    stream = _EngineStream(7, 3)
    rows = await P.open_plan_rows(_capped_plan(Route.ENGINE), _state(_Engine(stream)))
    assert await anext(rows.batches) == [(0,), (1,), (2,)]
    with pytest.raises(ApiError) as refused:
        await anext(rows.batches)
    assert (refused.value.status_code, refused.value.code) == (402, "billing.tier_cap_exceeded")
    assert audits == [402]


async def test_a_direct_read_under_the_tier_ceiling_is_whole(audits, monkeypatch):
    monkeypatch.setattr("provisa.core.commerce.load", lambda: _Ceiling(7))
    cursor = _Cursor(7)
    plan = _capped_plan(Route.DIRECT, direct=_DIRECT)
    rows = await P.open_plan_rows(plan, _state(pools=_Pools(cursor)))
    assert [r for b in [b async for b in rows.batches] for r in b] == [(i,) for i in range(7)]
    assert cursor.closed
    assert plan.row_count == 7
    assert audits == [200]


# --------------------------------------------------------------------------- the execute stage


@pytest.fixture
def traced(monkeypatch, sdk_request_spans):
    """The pipeline's tracer on a provider that samples as setup_otel's does, and its exporter."""
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from provisa.api.otel_setup import _trace_detail_sampler

    exporter = InMemorySpanExporter()
    provider = TracerProvider(sampler=_trace_detail_sampler(1.0))
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("test")
    monkeypatch.setattr(P, "_tracer", tracer)
    yield tracer, exporter
    provider.shutdown()


class _LentEngine(_Engine):
    """A PostgreSQL engine that reads a statement on a connection its read pool lends."""

    dialect = "postgres"

    def __init__(self, cursor: _Cursor) -> None:
        self.cursor = cursor

    def lends(self, statement, *, streamed: bool = False) -> bool:
        return True

    def names_its_databases(self, statement) -> bool:
        return False

    def execute_engine_lent(self, statement, *, authorization=None):
        return self.cursor


_READS = {
    "direct": lambda: (_plan(Route.DIRECT, direct=_DIRECT), _state(pools=_Pools(_Cursor(4)))),
    "lent": lambda: (_plan(Route.ENGINE), _state(_LentEngine(_Cursor(2)))),
}


async def _read_in_request(tracer: Any, read: str) -> Any:
    from provisa.otel_compat import request_span

    plan, state = _READS[read]()
    with request_span(tracer, "POST /data/graphql", transport="http") as request:
        rows = await P.open_plan_rows(plan, state)
        [b async for b in rows.batches]
    return request


@pytest.mark.parametrize("read", sorted(_READS))
async def test_a_streamed_read_is_one_execute_stage(audits, traced, read):
    """REQ-1910: each streamed GraphQL read is ONE execute stage of its request, counted once."""
    tracer, exporter = traced
    await _read_in_request(tracer, read)
    (request,) = exporter.get_finished_spans()  # normal detail: the request span alone
    assert request.attributes["stage.execute.ms"] >= 0, request.attributes
    assert "stage.execute.count" not in request.attributes, request.attributes
    assert request.attributes["db.system"] == "postgres"
    assert "db.statement" not in request.attributes  # statement text is debug detail only


@pytest.mark.parametrize("read", sorted(_READS))
async def test_a_streamed_read_in_debug_detail_is_one_execute_span_with_its_statement(
    audits, traced, read
):
    """REQ-1910: in debug detail the read's execute stage is one span carrying db.system and the
    statement it ran."""
    from provisa.otel_compat import reset_trace_detail, set_trace_detail

    tracer, exporter = traced
    token = set_trace_detail("debug")
    try:
        await _read_in_request(tracer, read)
    finally:
        reset_trace_detail(token)
    stated = [s for s in exporter.get_finished_spans() if "db.statement" in s.attributes]
    assert len(stated) == 1, [(s.name, dict(s.attributes)) for s in stated]
    assert stated[0].attributes["db.statement"] == "SELECT n FROM t"
    assert stated[0].attributes["db.system"] == "postgres"


# ------------------------------------------- pgwire's passthrough: one execute stage, counted once


def _opened_rows(stage_name: str, tracer: Any) -> Any:
    """A decoded terminal's ``open_rows`` that, as each real one does, opens its execute stage."""
    from provisa.executor.result import StreamingQueryResult
    from provisa.otel_compat import stage

    def _open() -> Any:
        with stage(tracer, stage_name, name="execute") as span:
            span.set_attribute("db.system", "postgres")
            span.set_attribute("db.statement", "SELECT n FROM t")
            return StreamingQueryResult(iter([[(1,)]]), column_names=["n"], column_types=["int"])

    return _open


def _passthrough(declines: bool) -> Any:
    from provisa.executor.result import StreamingQueryResult
    from provisa.pgwire.pg_passthrough import PassthroughError

    def _open() -> Any:
        if declines:
            raise PassthroughError("the destination connection is TLS-encrypted")
        return StreamingQueryResult(iter([[b"D"]]), column_names=["n"], column_types=["int"])

    return ([1], _open)


@pytest.mark.parametrize("route", [Route.DIRECT, Route.ENGINE])
@pytest.mark.parametrize("declines", [False, True], ids=["forwarded", "declined"])
@pytest.mark.parametrize("detail", ["normal", "debug"])
def test_a_pgwire_stream_is_one_execute_stage_with_its_statement(traced, route, declines, detail):
    """REQ-1910: a read pgwire forwards raw (REQ-1863) opens one execute stage carrying db.system
    and its statement. A declined forward (its prepare round trip at the source) is timed as
    execute but is no error of the request and carries no statement: the decoded read that follows
    is the one stage with its statement."""
    from provisa.otel_compat import request_span, reset_trace_detail, set_trace_detail

    tracer, exporter = traced
    token = set_trace_detail(detail)
    try:
        with request_span(tracer, "pgwire.query", transport="pgwire"):
            P.serve_stream_through_cache(
                _plan(route),
                _state(),
                run=lambda coro: coro.close(),
                check_rows=False,
                passthrough=_passthrough(declines),
                open_rows=_opened_rows("direct.stream", tracer),
            )
    finally:
        reset_trace_detail(token)
    spans = exporter.get_finished_spans()
    (request,) = [s for s in spans if s.name == "pgwire.query"]
    assert request.attributes["stage.execute.ms"] >= 0, request.attributes
    assert request.attributes.get("stage.execute.count", 1) == (2 if declines else 1)
    assert "stage.execute.error" not in request.attributes, request.attributes
    if detail == "normal":
        assert list(spans) == [request]
        assert request.attributes["db.system"] == "postgres"
        return
    stated = [s for s in spans if "db.statement" in s.attributes]
    assert len(stated) == 1, [(s.name, dict(s.attributes)) for s in stated]
    assert stated[0].attributes["db.statement"] == "SELECT n FROM t"
    assert stated[0].attributes["db.system"] == "postgres"
