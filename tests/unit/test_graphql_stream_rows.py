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

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import sqlglot

from provisa.pgwire import _pipeline as P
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
_DIRECT = SimpleNamespace(bound=lambda style, values: ("SELECT n FROM t", list(values)))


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
