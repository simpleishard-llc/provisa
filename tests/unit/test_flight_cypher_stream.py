# Copyright (c) 2026 Kenneth Stott
# Canary: 315d9772-8db0-4854-9157-fb8e39a0c06f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Cypher result over Arrow Flight is sent as it is read (REQ-1204, REQ-145).

The Cypher terminal is run behind a real Flight port, over an engine that counts what was read of
it: the first rows reach the client before the last are read, what is held does not grow with the
rows, a path split over two batches arrives whole, an error met after the first rows ends the
stream as an error, and a client that leaves gives back the cursor and the stream slot."""

# Requirements: REQ-1204, REQ-145, REQ-348, REQ-352, REQ-394, REQ-1905, REQ-1949

from __future__ import annotations

import gc
import json
import threading
import time
import tracemalloc
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pyarrow as pa
import pyarrow.flight as flight
import pytest
import sqlglot

from provisa.api.flight import stream_slots
from provisa.api.flight.deadline import request_budget
from provisa.api.flight.server import ProvisaFlightServer
from provisa.core.rpc_loop import run_rpc
from provisa.executor.result import QueryResult, StreamingQueryResult
from provisa.gql.translator_types import GraphVarKind
from provisa.pgwire import _pipeline
from provisa.pgwire._pipeline import _mint_stamp
from provisa.transpiler.router import Route
from tests.helpers import RendersTrees, stand_in_plan
from tests.unit.test_cypher_kept_plan import _state

_CAP = 2


@pytest.fixture(autouse=True)
def _graph_sessions(monkeypatch):
    from tests.unit.graph_session_double import empty_graph_sessions

    empty_graph_sessions(monkeypatch)
    monkeypatch.setattr(stream_slots, "_slots", None)


class _Source(RendersTrees):
    """The engine: ``batches`` as it is read, how many rows were, and whether it was closed."""

    dialect = "duckdb"

    def __init__(
        self, batches: Callable[[], Iterator[list[tuple]]], names: list[str], types=None
    ) -> None:
        self._make = batches
        self._names = names
        self._types = types
        self.read = 0
        self.closed = threading.Event()

    def stream(self) -> StreamingQueryResult:
        def pulled() -> Iterator[list[tuple]]:
            for batch in self._make():
                self.read += len(batch)
                yield batch

        return StreamingQueryResult(pulled(), self._names, self._types, on_release=self.closed.set)

    def execute_engine_sync(self, _statement, *, session_hints=None, authorization=None):
        return self.stream()

    def execute_native_stream(self, _handles, _source_id, _statement, *, run):
        return self.stream()


class _Flight:
    """The Cypher terminal of ``source`` behind a Flight port."""

    def __init__(self, monkeypatch, source: _Source, kinds, plan_fields) -> None:
        import provisa.api.app as app_mod

        state = _state()
        state.federation_engine = source
        state.flight_global_cap = _CAP
        state.source_pools = SimpleNamespace(has=lambda _s: True, supports_stream=lambda _s: True)
        monkeypatch.setattr(app_mod, "state", state, raising=False)
        fields: dict[str, Any] = {
            "route": Route.ENGINE,
            "physical_sql": "SELECT 1",
            "physical_tree": sqlglot.parse_one("SELECT 1"),
            "source_id": "pg",
            "stamp": _mint_stamp(),
            **plan_fields,
        }
        self.plan = stand_in_plan(**fields)
        translation = SimpleNamespace(
            graph_vars=kinds,
            node_ids=frozenset(),
            semantic=None,
            bind=lambda _p: [],
            statement=lambda _v: None,
        )
        monkeypatch.setattr(
            "provisa.api.rest.cypher_plan.TranslationRequest.planned_now",
            lambda _self, _translate: translation,
        )
        monkeypatch.setattr(
            _pipeline, "_govern_and_route_compiled", AsyncMock(return_value=self.plan)
        )
        monkeypatch.setattr(
            _pipeline, "prepare_residency_and_check_cache", AsyncMock(return_value=None)
        )
        monkeypatch.setattr(_pipeline, "response_cache_tee", lambda *_a, **_k: None)
        self.audited: list[tuple[int, int | None]] = []
        srv = ProvisaFlightServer.__new__(ProvisaFlightServer)
        srv._state = state  # pyright: ignore[reportAttributeAccessIssue]

        def finalize(plan, status, *, defer_to_drain=False):
            if plan.audit_written:
                return
            plan.audit_written = True
            if defer_to_drain:
                plan.audit_deferred = SimpleNamespace(enforced=None)
            else:
                self.audited.append((status, None))

        srv._finalize_audit = finalize  # type: ignore[method-assign]
        monkeypatch.setattr(
            "provisa.audit.pipeline.complete_audit_record",
            lambda _record, _started, status, rows: self.audited.append((status, rows)),
        )

        class _Port(flight.FlightServerBase):
            def do_get(self, _context, _ticket):
                def body():
                    with request_budget(60.0):
                        return srv._do_get_cypher(
                            {"query": "MATCH (o:Orders) RETURN o", "role": "analyst"}
                        )

                return run_rpc(body)

        self.port = _Port("grpc://127.0.0.1:0")
        self.client = flight.FlightClient(f"grpc://127.0.0.1:{self.port.port}")

    def get(self) -> Any:
        return self.client.do_get(flight.Ticket(b"{}"))

    def rows(self) -> list[dict]:
        return self.get().read_all().to_pylist()


@contextmanager
def _served(monkeypatch, source: _Source, kinds=None, **plan_fields) -> Iterator[_Flight]:
    served = _Flight(monkeypatch, source, kinds or {}, plan_fields)
    try:
        yield served
    finally:
        served.client.close()
        served.port.shutdown()


def _until(true: Callable[[], bool]) -> bool:
    end = time.monotonic() + 10
    while not true():
        if time.monotonic() > end:
            return False
        gc.collect()
        time.sleep(0.02)
    return True


def _numbers(batches: int, size: int = 1000) -> Callable[[], Iterator[list[tuple]]]:
    def made() -> Iterator[list[tuple]]:
        for b in range(batches):
            yield [(b * size + i, f"name {b * size + i}") for i in range(size)]

    return made


_ROUTES = pytest.mark.parametrize(
    "route",
    [{}, {"route": Route.DIRECT, "physical_sql": None, "physical_tree": None}],
    ids=["engine", "source"],
)


@pytest.fixture
def _direct(monkeypatch):
    """What a DIRECT stand-in plan has no model for: its source's handles and bound statement."""
    monkeypatch.setattr(_pipeline._Plan, "handles", lambda _self, _state: None)
    monkeypatch.setattr(_pipeline._Plan, "bound_statement", lambda _self, _pools: None)


@_ROUTES
def test_the_first_rows_arrive_before_the_last_are_read(monkeypatch, _direct, route):
    arrived = threading.Event()

    def held() -> Iterator[list[tuple]]:
        yield [(1, "a")]
        if not arrived.wait(10):
            raise RuntimeError("the first row was held until the last was read")
        yield [(2, "b")]

    source = _Source(held, ["id", "name"])
    with _served(monkeypatch, source, **route) as served:
        reader = served.get()
        first = reader.read_chunk().data
        assert first.to_pylist() == [{"id": 1, "name": "a"}]
        assert source.read == 1
        arrived.set()
        assert reader.read_all().to_pylist() == [{"id": 2, "name": "b"}]
        assert _until(source.closed.is_set)
        assert _until(
            lambda: served.audited == [(200, 2)]
        )  # written at the end, with what was sent


def test_what_is_held_does_not_grow_with_the_rows(monkeypatch):
    def peak(batches: int) -> int:
        with _served(monkeypatch, _Source(_numbers(batches), ["id", "name"])) as served:
            tracemalloc.start()
            try:
                seen = sum(chunk.data.num_rows for chunk in served.get())
                held = tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
        assert seen == batches * 1000
        return held

    peak(5)  # what a first run imports and keeps
    small, large = peak(40), peak(160)
    assert large < small * 1.5, f"{small} bytes held for 40,000 rows, {large} for 160,000"


def test_every_row_arrives_once_and_in_order(monkeypatch):
    # One engine batch larger than what is sent at a time, and others smaller.
    source = _Source(
        lambda: iter([[(i, "x") for i in range(20_000)], [(20_000, "x")], [(20_001, "x")]]),
        ["id", "name"],
    )
    with _served(monkeypatch, source) as served:
        assert [r["id"] for r in served.rows()] == list(range(20_002))


def _path(nodes: list[str], edges: list[tuple[str, str]]) -> str:
    return json.dumps(
        {
            "nodes": [{"id": n, "label": "P"} for n in nodes],
            "edges": [
                {
                    "id": f"{a}{b}",
                    "type": "T",
                    "startNode": {"id": a, "label": "P"},
                    "endNode": {"id": b, "label": "P"},
                }
                for a, b in edges
            ],
        }
    )


def test_a_path_split_over_two_batches_arrives_whole(monkeypatch):
    hops = [
        ("p1", 1, _path(["1"], [])),
        ("p2", 1, _path(["5"], [])),
        ("p2", 2, _path(["6"], [("5", "6")])),
        ("p3", 1, _path(["9"], [])),
    ]
    source = _Source(lambda: iter([hops[:2], hops[2:]]), ["_path_id", "_depth", "p"])
    with _served(monkeypatch, source, {"p": GraphVarKind.PATH}) as served:
        paths = [json.loads(r["p"]) for r in served.rows()]
    assert [[n["id"] for n in p["nodes"]] for p in paths] == [["1"], ["5", "6"], ["9"]]
    assert [len(p["edges"]) for p in paths] == [0, 1, 0]


@_ROUTES
def test_an_error_after_the_first_rows_reaches_the_client(monkeypatch, _direct, route):
    def failing() -> Iterator[list[tuple]]:
        yield [(1, "a")]
        raise RuntimeError("the source went away")

    source = _Source(failing, ["id", "name"])
    with _served(monkeypatch, source, **route) as served:
        reader = served.get()
        assert reader.read_chunk().data.num_rows == 1
        with pytest.raises(flight.FlightError, match="the source went away"):
            reader.read_chunk()
        assert _until(lambda: served.audited == [(500, 1)])
        assert _until(lambda: stream_slots.slots_for(_CAP).free() == _CAP)


def test_a_walk_cut_after_the_first_rows_ends_the_stream_as_an_error(monkeypatch):
    source = _Source(lambda: iter([[(1, 0)], [(2, 1)]]), ["id", "__cut"])
    with _served(monkeypatch, source, {"__cut": GraphVarKind.CUT}) as served:
        reader = served.get()
        assert reader.read_chunk().data.to_pylist() == [{"id": 1}]
        with pytest.raises(flight.FlightError, match="exceeded the maximum depth"):
            reader.read_chunk()


def test_an_error_before_any_row_is_the_calls_and_gives_all_back(monkeypatch):
    source = _Source(lambda: iter([[(2, 1)]]), ["id", "__cut"])
    with _served(monkeypatch, source, {"__cut": GraphVarKind.CUT}) as served:
        with pytest.raises(flight.FlightError, match="exceeded the maximum depth"):
            served.rows()
        assert source.closed.is_set()
        assert len(served.audited) == 1 and served.audited[0][0] != 200
        assert stream_slots.slots_for(_CAP).free() == _CAP


@_ROUTES
def test_a_client_that_leaves_gives_back_the_cursor_and_the_slot(monkeypatch, _direct, route):
    source = _Source(_numbers(5000), ["id", "name"])
    with _served(monkeypatch, source, **route) as served:
        reader = served.get()
        reader.read_chunk()
        assert stream_slots.slots_for(_CAP).free() == _CAP - 1  # held while it is sent
        reader.cancel()
        del reader
        assert _until(source.closed.is_set)
        assert source.read < 5000 * 1000
        assert _until(lambda: stream_slots.slots_for(_CAP).free() == _CAP)
        assert _until(lambda: len(served.audited) == 1)


def test_the_row_limits_cut_is_settled_once_by_the_rows_read(monkeypatch):
    asked: list[int] = []
    monkeypatch.setattr(
        _pipeline, "_stream_answer_whole", lambda plan, rows: asked.append(rows) or True
    )
    limit = SimpleNamespace(limit=3, kind="role")
    source = _Source(lambda: iter([[(1, "a"), (2, "b")], [(3, "c")]]), ["id", "name"])
    with _served(monkeypatch, source, row_limit=limit) as served:
        assert len(served.rows()) == 3
        assert asked[0] == 3
        assert _until(lambda: served.audited == [(200, 3)])


def test_a_batch_read_after_do_get_returned_is_numbered_in_the_requests_org():
    from provisa.api.flight.cypher_stream import CypherStream
    from provisa.core.request_context import current_org

    orgs: list[str | None] = []

    def number(rows: list[dict]) -> list[dict]:
        orgs.append(current_org.get())
        return rows

    source = _Source(lambda: iter([[(1,)], [(2,)]]), ["i"])
    token = current_org.set("acme")
    try:
        stream = CypherStream(
            source.stream(),
            {},
            number=number,
            whole_numbers=frozenset({"i"}),
            at_end=lambda _read: orgs.append(current_org.get()),
        )
    finally:
        current_org.reset(token)
    assert [b.to_pylist() for b in stream] == [[{"i": 1}], [{"i": 2}]]
    assert orgs == ["acme"] * 3


# -- the schema -------------------------------------------------------------------------------------


def _answered(monkeypatch, batches, names, types=None, kinds=None) -> pa.Table:
    source = _Source(lambda: iter(batches), names, types)
    with _served(monkeypatch, source, kinds) as served:
        return served.get().read_all()


@pytest.mark.parametrize(
    ("reported", "later", "held"),
    [
        ("BIGINT", 7, pa.int64()),
        ("integer", 7, pa.int64()),
        ("HUGEINT", 7, pa.int64()),
        ("DOUBLE", 1.5, pa.float64()),
        ("BOOLEAN", True, pa.bool_()),
        ("VARCHAR", "x", pa.string()),
        ("numeric", Decimal("1.50"), pa.string()),
        ("DECIMAL(18,2)", Decimal("1.50"), pa.string()),
    ],
)
def test_a_column_null_in_the_first_rows_has_the_type_reported_for_it(
    monkeypatch, reported, later, held
):
    table = _answered(monkeypatch, [[(None,)], [(later,)]], ["v"], [reported])
    assert table.schema.field("v").type == held
    assert table.column("v").to_pylist() == [
        None,
        str(later) if isinstance(later, Decimal) else later,
    ]


def test_whole_first_values_of_a_floating_point_column_are_floats(monkeypatch):
    table = _answered(monkeypatch, [[(1,)], [(2.5,)]], ["v"], ["DOUBLE"])
    assert table.column("v").to_pylist() == [1.0, 2.5]


@pytest.mark.parametrize(
    ("first", "later", "types"),
    [(1, "a", ("int64", "string")), (1, 2.5, ("int64", "double")), (True, 1, ("bool", "int64"))],
)
def test_a_later_value_of_another_type_is_an_error_naming_the_column(
    monkeypatch, first, later, types
):
    with pytest.raises(flight.FlightError) as refused:
        _answered(monkeypatch, [[(first,)], [(later,)]], ["v"])
    told = str(refused.value)
    assert "'v'" in told and f"answered as {types[0]}" in told and f"of type {types[1]}" in told


def test_a_graph_column_is_text_whatever_its_first_rows_hold(monkeypatch):
    node = json.dumps({"id": "1", "label": "Order", "tableLabel": "Order", "properties": {}})
    table = _answered(
        monkeypatch, [[(None, 1)], [(node, 2)]], ["o", "n"], kinds={"o": GraphVarKind.NODE}
    )
    assert table.schema.field("o").type == pa.string()
    assert json.loads(table.column("o").to_pylist()[1])["label"] == "Order"


def test_a_result_of_no_rows_names_and_types_every_column(monkeypatch):
    table = _answered(
        monkeypatch,
        [],
        ["o", "n", "__cut"],
        ["VARCHAR", "BIGINT", "INTEGER"],
        {"o": GraphVarKind.NODE, "__cut": GraphVarKind.CUT},
    )
    assert table.schema == pa.schema([("o", pa.string()), ("n", pa.int64())])
    assert table.num_rows == 0


def test_a_result_held_whole_is_answered_the_same(monkeypatch):
    """A response-cache hit: the shape its miss had, no slot, and no second audit row."""
    hit = QueryResult(rows=[(1, "a"), (2, "b")], column_names=["id", "name"])
    with _served(monkeypatch, _Source(_numbers(1), ["id", "name"])) as served:
        monkeypatch.setattr(
            _pipeline, "prepare_residency_and_check_cache", AsyncMock(return_value=hit)
        )
        assert served.rows() == [{"id": 1, "name": "a"}, {"id": 2, "name": "b"}]
        assert served.audited == []
