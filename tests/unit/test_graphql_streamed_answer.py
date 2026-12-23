# Copyright (c) 2026 Kenneth Stott
# Canary: 3f0c9b2e-7a51-4d8e-b6c4-1e9d2a7f5c30
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A GraphQL answer over HTTP is never held whole (REQ-2399): each root field is governed as a
read that streams, its rows read from the cursor batch by batch, written by the field writer and
landed as a part in the response cache's Redis store; the body streams from the parts once every
part is landed, and a request the cache keeps the answer for is streamed back from its parts.

The body is the buffered answer's document byte for byte (the GraphQL golden corpus's answers),
a cursor that fails part way answers its data then the field's error, a cursor that fails before
its first row answers as a buffered answer does, and the memory held does not grow with the
rows."""

# Requirements: REQ-2399, REQ-2405, REQ-1905, REQ-1986

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import logging
import sys
import tracemalloc
import uuid
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import duckdb
import fakeredis
import pytest
import sqlglot.expressions as exp
from fastapi import HTTPException
from graphql import parse, validate
from starlette.requests import ClientDisconnect

from provisa.api.data import endpoint as E
from provisa.api.data import materialization as mat
from provisa.api.json_response import Fragment
from provisa.audit.provenance import data_age
from provisa.cache.parts import Keep, PartsStore
from provisa.cache.store import RedisCacheStore
from provisa.compiler.directives import CacheHint
from provisa.compiler.sql_gen import compile_query
from provisa.compiler.sql_rewrite import make_semantic_sql
from provisa.compiler.sql_types import ColumnRef, answer_columns
from provisa.core import connection_loop, request_deadline
from provisa.core.connection_loop import spawn_background
from provisa.core.redis_factory import SharedRedis
from provisa.core.statement_warnings import collecting
from provisa.executor import json_encoders as je
from provisa.observability.request_facts import DocumentResponse
from provisa.pgwire import _pipeline as P
from provisa.transpiler.router import Route
from tests import city_rows
from tests.unit.json_encoder.rows import identified, joined
from tests.helpers import stand_in_plan

_REPO = Path(__file__).resolve().parents[2]

_FIELD_ARGS = {
    "delivery": None,
    "steward_hint": None,
    "query_session_props": None,
    "cache_hint": CacheHint(opt_in=False, ttl=None),
}


def _compiled(root: str, columns: list[ColumnRef], **kw: Any) -> Any:
    fields = {
        "root_field": root,
        "canonical_field": root,
        "columns": columns,
        "result_limit": None,
        "is_aggregate": False,
        "is_group_by": False,
        "single_row": False,
        "has_nodes": False,
        "agg_alias": None,
        "sources": set(),
        **kw,
    }
    return SimpleNamespace(**fields, pipeline_statement=lambda: root)


def _plan() -> Any:
    return stand_in_plan(
        route=Route.ENGINE,
        sources=set(),
        source_id="pg",
        dialect="duckdb",
        route_reason="",
        sql="",
        cache_hit=None,
    )


def _store() -> RedisCacheStore:
    """The response cache's store on a Redis of its own."""
    store = RedisCacheStore(None)
    store._redis = SharedRedis(fakeredis.FakeRedis(server=fakeredis.FakeServer()))
    return store


def _state(store: Any) -> Any:
    return SimpleNamespace(response_cache_store=store, redis_url=None)


class _Reads:
    """The pipeline seen by the endpoint: each root governed to a plan, its rows the batches
    ``rows[root]`` gives (a callable, called once per read), every audit row recorded."""

    def __init__(self, monkeypatch: Any, rows: dict[str, Any], keep: Keep | None = None) -> None:
        self.opened: list[str] = []
        self.routed: list[str] = []
        self.audits: list[tuple[int, bool]] = []
        # What each root read from a replica, and what each hit's audit row was given of it.
        self.replicas: dict[str, dict[tuple[str, str, str], datetime]] = {}
        self.ages: list[Any] = []
        plans: dict[int, str] = {}

        async def _govern(statement: Any, role_id: str, **kw: Any) -> Any:
            root = kw["compiled"].root_field

            async def _route() -> Any:
                self.routed.append(root)
                plan = _plan()
                plans[id(plan)] = root
                return plan

            if keep is None:
                return await _route()
            # One that opted into the cache is held for its answer (REQ-1897).
            return stand_in_plan(route=Route.CACHE, route_when_missed=_route)

        async def _routed(plan: Any, state: Any) -> Any:
            return plan if plan.route_when_missed is None else await plan.route_when_missed()

        async def _open(plan: Any, state: Any) -> Any:
            root = plans[id(plan)]
            self.opened.append(root)
            plan.replicas_read = self.replicas.get(root, {})
            columns, types, batches = rows[root]()
            return P.PlanRows(columns, types, batches)

        async def _audit(plan: Any, status: int, state: Any = None, **kw: Any) -> None:
            self.audits.append((status, kw.get("cache_hit", False)))
            if kw.get("cache_hit"):
                self.ages.append(data_age(plan, kw["cache_entry"], kw["cache_statement"]))

        monkeypatch.setattr(P, "govern_graphql_stream", _govern)
        monkeypatch.setattr(P, "route_held", _routed)
        monkeypatch.setattr(P, "open_plan_rows", _open)
        monkeypatch.setattr(P, "finalize_audit", _audit)
        monkeypatch.setattr(P, "graphql_part_keep", lambda plan, state: keep)
        monkeypatch.setattr(P, "_response_cache_org_id", lambda state: "acme")
        # The per-source stats read the model's context; they have their own tests.
        monkeypatch.setattr(E, "_record_per_source_stats", lambda *a, **k: None)


def _batches(rows: list[tuple], size: int):
    async def _gen():
        for i in range(0, len(rows), size):
            yield rows[i : i + size]

    return _gen()


async def _answer(prepared: list, store: Any, ctx: Any = None) -> tuple[Any, bytes]:
    """The endpoint's answer to ``prepared`` and its whole body, as a client reads it."""
    with collecting():
        response = await E._streamed_answer(prepared, ctx, _state(store), "r", _FIELD_ARGS)
        body = b"".join([chunk async for chunk in response.body_iterator])
    return response, body


def _buffered(prepared: list, rows: dict[str, list[tuple]]) -> bytes:
    """The answer as the buffered path writes it (``_execute_one_field``, ``DocumentResponse``)."""
    data = {}
    for c in prepared:
        batches = je._encoders().RowBatches(
            [rows[c.root_field]] if rows[c.root_field] else [], None
        )
        if c.is_aggregate:
            data[c.root_field] = Fragment(je.graphql_aggregate(batches, c.columns, c.agg_alias))
            continue
        answer = je.graphql_field(batches, c.columns, c.result_limit)
        data[c.root_field] = Fragment(je.single_row_body(answer) if c.single_row else answer.body)
    return bytes(DocumentResponse({"data": data}).body)


def _keys(store: RedisCacheStore) -> list[bytes]:
    return [k for k in store._redis.client().keys() if b":answer-part:" in k]


# --------------------------------------------------------------------------- the golden corpus


def _golden() -> Any:
    spec = importlib.util.spec_from_file_location(
        "graphql_golden", _REPO / "scripts" / "graphql_golden.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["graphql_golden"] = module  # its dataclass reads its own module
    spec.loader.exec_module(module)
    return module


def _golden_entries() -> list[dict]:
    out = []
    for path in sorted(
        (_REPO / "tests" / "fixtures" / "graphql_golden" / "answers").glob("*.json")
    ):
        out += [e for e in json.loads(path.read_text()) if "rows" in e]
    return out


_ENTRIES = _golden_entries()


def _read_rows(rows: list, columns: list[ColumnRef]) -> list[tuple]:
    """The corpus's ``rows`` as the read of ``columns`` gives them: the corpus holds the answered
    columns, the read numbers the rows its objects are built of beside them (REQ-2405) and orders
    each root's together (REQ-2399)."""
    answered = answer_columns(columns)
    ids = columns[len(answered) :]
    read = identified([tuple(r) for r in rows], answered, ids)
    root = [len(answered) + i for i, c in enumerate(ids) if c.nested_in is None]
    return sorted(read, key=lambda r: tuple(r[i] for i in root))


@pytest.fixture(scope="module")
def golden_roots() -> dict[tuple[str, str], Any]:
    from provisa.compiler.parser import coerce_variable_defaults

    golden = _golden()
    origins = {e["origin"] for e in _ENTRIES}
    models: dict[Path, Any] = {}
    roots = {}
    for read in golden._demo_reads():
        if read.origin not in origins:
            continue
        if read.config not in models:
            models[read.config] = golden.model(read.config)
        _schema, ctx = models[read.config]
        document = parse(read.text)
        for c in compile_query(document, ctx, coerce_variable_defaults(document, read.variables)):
            roots[(read.origin, c.root_field)] = (c, ctx)
    return roots


@pytest.mark.parametrize(
    "entry",
    _ENTRIES,
    ids=[f"{e['origin']}:{e['root_field']}:{e['engine']}" for e in _ENTRIES],
)
async def test_the_streamed_body_is_the_buffered_answer_byte_for_byte(
    monkeypatch, golden_roots, entry
):
    compiled, ctx = golden_roots[(entry["origin"], entry["root_field"])]
    rows = _read_rows(entry["rows"], compiled.columns)
    prepared = [compiled]
    _Reads(monkeypatch, {compiled.root_field: lambda: (entry["columns"], None, _batches(rows, 2))})
    try:
        want = _buffered(prepared, {compiled.root_field: rows})
    except Exception as exc:  # noqa: BLE001 -- the streamed answer must refuse it the same way
        with pytest.raises(type(exc), match=None) as refused:
            await _answer(prepared, _store(), ctx)
        assert str(refused.value) == str(exc)
        return
    _response, body = await _answer(prepared, _store(), ctx)
    assert body == want


def test_the_golden_corpus_has_answers_to_compare():
    assert len(_ENTRIES) > 20


# --------------------------------------------------------------------------- shapes


_ORDER_COLUMNS = [
    ColumnRef(None, "id", "id", None, integer=True),
    ColumnRef(None, "status", "status", None),
    ColumnRef("t1", "item_id", "item_id", "items", "one-to-many", integer=True),
    ColumnRef("t2", "cust", "cust", "items.cust", "many-to-one"),
]
_ORDER_ROWS, _ORDERS = joined(
    [
        (1, "new", 10, "a"),
        (1, "new", 11, "a"),
        (2, "paid", None, None),
        (3, None, 30, "b"),
        (3, None, 31, "c"),
    ],
    _ORDER_COLUMNS,
)
_FLAT = [ColumnRef(None, "id", "id", None, integer=True), ColumnRef(None, "name", "name", None)]


async def test_several_roots_lists_and_values_are_the_buffered_document(monkeypatch):
    prepared = [
        _compiled("orders", _ORDERS),
        _compiled("order_by_pk", _FLAT, single_row=True),
        _compiled("pets", _FLAT, result_limit=2),
        _compiled("none", _FLAT),
    ]
    rows = {
        "orders": _ORDER_ROWS,
        "order_by_pk": [(7, "x")],
        "pets": [(i, f"p{i}") for i in range(5)],
        "none": [],
    }
    reads = _Reads(
        monkeypatch, {k: (lambda v=v: (["a"], None, _batches(v, 1))) for k, v in rows.items()}
    )
    store = _store()
    response, body = await _answer(prepared, store)
    assert body == _buffered(prepared, rows)
    assert response.media_type == "application/json"
    assert response.headers["X-Provisa-Cache"] == "MISS"
    assert sorted(reads.opened) == sorted(rows)
    assert _keys(store) == []  # parts the cache does not keep are gone once the body is sent


async def test_an_answer_the_request_did_not_ask_to_cache_sends_redis_nothing(monkeypatch):
    """REQ-2399: an answer the cache will not keep is held in the process while it fits in one
    batch's room; a small one sends Redis no command at all (no push, range read or delete)."""

    class _Counting(SharedRedis):
        def __init__(self) -> None:
            super().__init__(fakeredis.FakeRedis(server=fakeredis.FakeServer()))
            self.sent: list[str] = []

        def pipeline(self, *args: Any, **kwargs: Any) -> Any:
            self.sent.append("pipeline")
            return super().pipeline(*args, **kwargs)

        def __getattr__(self, name: str) -> Any:
            self.sent.append(name)
            return super().__getattr__(name)

    prepared = [_compiled("orders", _ORDERS), _compiled("pets", _FLAT)]
    rows = {"orders": _ORDER_ROWS, "pets": [(i, f"p{i}") for i in range(3)]}
    _Reads(monkeypatch, {k: (lambda v=v: (["a"], None, _batches(v, 1))) for k, v in rows.items()})
    store = RedisCacheStore(None)
    counting = _Counting()
    store._redis = counting
    _response, body = await _answer(prepared, store)
    assert body == _buffered(prepared, rows)
    assert counting.sent == []


@pytest.mark.parametrize("size", [1, 2, 100])
async def test_the_compiled_read_streams_every_row_of_equal_parents_and_children(monkeypatch, size):
    """REQ-2405: the statement's row numbers reach the streamed writer, so two zones equal in
    every selected column stay two, as do two trips of one fare, as the buffered answer has them,
    however the cursor cuts the rows into batches."""
    schema, ctx = city_rows.schema_and_context()
    document = parse(
        "{ zones(order_by: [{id: asc}]) { kind trips(order_by: [{id: asc}]) { fare }"
        " signs(order_by: [{colour: asc}]) { colour } } }"
    )
    assert not validate(schema, document)
    prepared = compile_query(document, ctx)
    [zones] = prepared
    with duckdb.connect() as con:
        for name, columns in city_rows.TABLES.items():
            con.execute(f"CREATE TABLE {name} ({', '.join(f'{c} INTEGER' for c in columns)})")
            con.executemany(
                f"INSERT INTO {name} VALUES ({', '.join('?' for _ in columns)})",
                city_rows.ROWS[name],
            )
        tree = make_semantic_sql(zones.statement_tree.copy(), ctx)
        for table in tree.find_all(exp.Table):
            table.set("db", None)
            table.set("catalog", None)
        rows = con.execute(city_rows.on_duckdb(tree), zones.params).fetchall()
    _Reads(monkeypatch, {"zones": lambda: (["a"], None, _batches(rows, size))})
    _response, body = await _answer(prepared, _store(), ctx)
    assert body == _buffered(prepared, {"zones": rows})
    assert [
        (z["kind"], Counter(t["fare"] for t in z["trips"]), [s["colour"] for s in z["signs"]])
        for z in json.loads(body)["data"]["zones"]
    ] == [
        (132, Counter({7: 2, None: 1}), [4, 4]),
        (132, Counter({7: 1}), [4]),
        (5, Counter(), []),
    ]


async def test_warnings_and_stats_are_written_where_the_buffered_document_has_them(monkeypatch):
    from provisa.api.data.endpoint_helpers import (
        _inject_stats_into_response,
        _inject_warnings_into_response,
    )
    from provisa.core.statement_warnings import ServerWarning

    prepared = [_compiled("pets", _FLAT)]
    rows = {"pets": [(1, "a"), (2, "b")]}
    _Reads(monkeypatch, {"pets": lambda: (["id", "name"], None, _batches(rows["pets"], 1))})
    warning = ServerWarning("cut", "cut short", {"n": 1})
    with collecting():
        streamed = await E._streamed_answer(prepared, None, _state(_store()), "r", _FIELD_ARGS)
        streamed = _inject_stats_into_response(
            _inject_warnings_into_response(streamed, [warning]), {"fields": 1}
        )
        body = b"".join([chunk async for chunk in streamed.body_iterator])
    buffered = DocumentResponse(json.loads(_buffered(prepared, rows)))
    buffered = _inject_stats_into_response(
        _inject_warnings_into_response(buffered, [warning]), {"fields": 1}
    )
    assert body == bytes(buffered.body)


async def test_a_cursor_failing_part_way_answers_its_data_then_the_fields_error(monkeypatch):
    async def _failing():
        yield [(1, "a"), (2, "b")]
        yield [(3, "c")]
        raise RuntimeError("source went away")

    prepared = [_compiled("pets", _FLAT), _compiled("owners", _FLAT)]
    _Reads(
        monkeypatch,
        {
            "pets": lambda: (["id", "name"], None, _failing()),
            "owners": lambda: (["id", "name"], None, _batches([(9, "z")], 1)),
        },
    )
    store = _store()
    response, body = await _answer(prepared, store)
    assert response.status_code == 200
    assert json.loads(body) == {
        "data": {
            "pets": [{"id": 1, "name": "a"}, {"id": 2, "name": "b"}, {"id": 3, "name": "c"}],
            "owners": [{"id": 9, "name": "z"}],
        },
        "errors": [{"message": "source went away", "path": ["pets"]}],
    }
    assert _keys(store) == []


async def test_a_cursor_failing_before_its_first_row_answers_as_a_buffered_read(monkeypatch):
    async def _failing():
        raise RuntimeError("relation does not exist")
        yield  # pragma: no cover -- an async generator that fails at its first batch

    prepared = [_compiled("owners", _FLAT), _compiled("pets", _FLAT)]
    _Reads(
        monkeypatch,
        {
            "owners": lambda: (["id", "name"], None, _batches([(9, "z")], 1)),
            "pets": lambda: (["id", "name"], None, _failing()),
        },
    )
    store = _store()
    with pytest.raises(HTTPException) as refused:
        await _answer(prepared, store)
    assert refused.value.status_code == 500
    assert refused.value.detail == "relation does not exist"
    assert _keys(store) == []  # the parts landed before it are deleted


@pytest.mark.parametrize("single_row", [False, True], ids=["list", "value"])
async def test_a_client_that_left_is_a_cancellation_in_a_streamed_read_too(
    monkeypatch, caplog, single_row
):
    """REQ-1905: the read of a client that disconnected fails with whatever its ended deadline
    made it fail with; it goes up as the cancellation, unlogged, as a buffered read's does."""

    async def _failing():
        raise RuntimeError("couldn't get a connection after 0.00 sec")
        yield  # pragma: no cover -- an async generator that fails at its first batch

    _Reads(monkeypatch, {"pets": lambda: (["id", "name"], None, _failing())})
    store = _store()
    deadline = request_deadline.Deadline(30)
    request_deadline.bind(deadline)
    try:
        deadline.expire(request_deadline.CLIENT_DISCONNECTED)
        with caplog.at_level(logging.WARNING), pytest.raises(TimeoutError) as raised:
            await _answer([_compiled("pets", _FLAT, single_row=single_row)], store)
    finally:
        request_deadline.unbind()
        deadline.stop()
    assert "the client disconnected" in str(raised.value)
    assert isinstance(raised.value.__cause__, RuntimeError)
    assert not caplog.records
    assert _keys(store) == []


async def test_a_kept_answer_streams_back_as_the_identical_document(monkeypatch):
    prepared = [_compiled("orders", _ORDERS), _compiled("pets", _FLAT)]
    rows = {"orders": _ORDER_ROWS, "pets": [(i, f"p{i}") for i in range(4)]}
    keep = Keep(f"k-{uuid.uuid4().hex}", 60, frozenset({3}))
    reads = _Reads(
        monkeypatch, {k: (lambda v=v: (["a"], None, _batches(v, 2))) for k, v in rows.items()}, keep
    )
    store = _store()
    reads.replicas["pets"] = {("crm", "public", "pets"): datetime(2026, 1, 2, tzinfo=UTC)}
    first, missed = await _answer(prepared, store)
    assert first.headers["X-Provisa-Cache"] == "MISS"
    assert len(_keys(store)) == 2  # kept: the answer's two parts
    opened = list(reads.opened)
    assert reads.routed == ["orders", "pets"]
    hit, body = await _answer(prepared, store)
    assert reads.routed == ["orders", "pets"]  # REQ-1897: nothing was routed for the hit
    assert body == missed == _buffered(prepared, rows)
    assert hit.headers["X-Provisa-Cache"] == "HIT"
    assert reads.opened == opened  # no cursor was opened for the hit
    assert reads.audits[-2:] == [(200, True), (200, True)]
    # REQ-1920: each root's row names the region and the replicas that root was read from
    orders, pets = reads.ages
    assert list(orders) == ["cache_age_seconds", "cached_region"]
    built = {"source": "crm", "schema": "public", "table": "pets"}
    assert pets["replicas"] == [{**built, "built_at": "2026-01-02T00:00:00+00:00"}]


async def test_the_memory_held_does_not_grow_with_the_rows(monkeypatch):
    """A million rows through the endpoint: the cursor's batches, the writer, the parts pushed
    to a Redis server (outside the process: it holds only what it is sent, counted here) and the
    body read back. What the process holds at its peak is a batch's worth, not the answer's."""

    class _Server(SharedRedis):
        """A Redis server elsewhere: it keeps each part's entries' sizes, not their bytes (they
        are in its memory, not the server's), and reads back an entry of the same size."""

        def __init__(self) -> None:
            super().__init__(fakeredis.FakeRedis(server=fakeredis.FakeServer()))
            self.parts: dict[str, list[int]] = {}
            self.sent = 0

        @property
        def embedded(self) -> bool:
            return True  # no maxmemory to read

        def pipeline(self, *args: Any, **kwargs: Any) -> Any:
            server = self

            class _Pipe:
                def __init__(self) -> None:
                    self.results: list[Any] = []

                def rpush(self, key: str, *values: bytes) -> None:
                    server.parts.setdefault(key, []).extend(len(v) for v in values)
                    server.sent += sum(len(v) for v in values)
                    self.results.append(len(server.parts[key]))

                def expire(self, key: str, ttl: int) -> None:
                    self.results.append(True)

                def lrange(self, key: str, start: int, end: int) -> None:
                    sizes = server.parts[key][start : end + 1]
                    self.results.append([b"{" + b" " * (n - 2) + b"}" for n in sizes])

                async def execute(self) -> list[Any]:
                    out, self.results = self.results, []
                    return out

            return _Pipe()

        async def delete(self, *keys: str) -> int:
            for key in keys:
                self.parts.pop(key, None)
            return len(keys)

    # Every list lands: an answer the cache does not keep is otherwise sent straight from its
    # cursor past the room in the process, and this measures the landing path.
    _no_room_in_the_process(monkeypatch)
    store = RedisCacheStore(None)
    server = _Server()
    store._redis = server
    n, size = 1_000_000, 1_000

    async def _cursor():
        for start in range(0, n, size):
            yield [(i, f"name-{i:07d}") for i in range(start, start + size)]

    _Reads(monkeypatch, {"pets": lambda: (["id", "name"], None, _cursor())})
    tracemalloc.start()
    try:
        with collecting():
            response = await E._streamed_answer(
                [_compiled("pets", _FLAT)], None, _state(store), "r", _FIELD_ARGS
            )
            body = 0
            async for chunk in response.body_iterator:
                body += len(chunk)
        _now, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert server.sent > 30_000_000  # the answer: a million rows of about 32 bytes
    assert body > server.sent
    assert peak < 4_000_000, f"held {peak} bytes at the peak for {server.sent} bytes of answer"
    assert server.parts == {}  # not kept: deleted once the body was sent


async def test_an_answer_the_cache_does_not_keep_streams_from_its_cursor(monkeypatch):
    """REQ-2399, found by the bench of 2026-12-18 (first byte at 136.1 s of 140.9 s, memory
    growing 1.16 bytes per answer byte): an answer the cache will not keep is not landed in the
    response cache's Redis before its body starts. Past the room held in the process its body is
    sent as the cursor is read: the first body bytes leave before the cursor is exhausted, the
    embedded Redis (fakeredis, in this process) is sent nothing, and the memory held at the peak
    is a batch's worth, not the answer's."""

    class _Embedded(SharedRedis):
        """The embedded Redis a desktop or bench server runs: fakeredis, in Provisa's own
        process, so whatever it holds is the process's memory. Every command is recorded."""

        def __init__(self) -> None:
            super().__init__(fakeredis.FakeRedis(server=fakeredis.FakeServer()))
            self.sent: list[str] = []

        def pipeline(self, *args: Any, **kwargs: Any) -> Any:
            self.sent.append("pipeline")
            return super().pipeline(*args, **kwargs)

        def __getattr__(self, name: str) -> Any:
            self.sent.append(name)
            return super().__getattr__(name)

    store = RedisCacheStore(None)
    embedded = _Embedded()
    store._redis = embedded
    n, size = 1_000_000, 1_000
    read = 0

    async def _cursor():
        nonlocal read
        for start in range(0, n, size):
            read = start + size
            yield [(i, f"name-{i:07d}") for i in range(start, start + size)]

    _Reads(monkeypatch, {"pets": lambda: (["id", "name"], None, _cursor())})
    tracemalloc.start()
    try:
        with collecting():
            response = await E._streamed_answer(
                [_compiled("pets", _FLAT)], None, _state(store), "r", _FIELD_ARGS
            )
            chunks = response.body_iterator
            first = await anext(chunks)
            read_at_first_byte = read
            body = len(first)
            async for chunk in chunks:
                body += len(chunk)
        _now, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert read == n
    assert read_at_first_byte < n // 10, f"first byte after {read_at_first_byte} of {n} rows"
    assert body > 30_000_000  # the answer: a million rows of about 32 bytes
    assert embedded.sent == []
    assert peak < 4_000_000, f"held {peak} bytes at the peak for {body} bytes of answer"


async def test_a_kept_answer_is_served_under_another_requests_aliases(monkeypatch):
    """REQ-544: two reads of one field under different aliases are one answer; the hit is written
    under the aliases its own request reads the roots by."""
    rows = {"a": [(1, "x"), (2, "y")], "b": [(1, "x"), (2, "y")]}
    keep = Keep(f"k-{uuid.uuid4().hex}", 60, frozenset())
    reads = _Reads(
        monkeypatch,
        {k: (lambda v=v: (["id", "name"], None, _batches(v, 1))) for k, v in rows.items()},
        keep,
    )
    store = _store()
    await _answer([_compiled("a", _FLAT)], store)
    hit, body = await _answer([_compiled("b", _FLAT)], store)
    assert hit.headers["X-Provisa-Cache"] == "HIT"
    assert reads.opened == ["a"]
    assert body == _buffered([_compiled("b", _FLAT)], rows)


# --------------------------------------------------------------------------- scratch tables


class _Scratch:
    """Each root's plan holds one scratch table, named for the root (REQ-1986). ``dropped``: those
    the endpoint dropped, with the deadline each drop ran under. A plan that is run has its own
    dropped by its terminal, which is not the endpoint's to do again."""

    def __init__(self, monkeypatch: Any, refused: str | None = None) -> None:
        self.drops: list[tuple[str, Any]] = []
        self.spawned: list[Any] = []
        self.landed: list[str] = []
        route = P.route_held
        roots: dict[int, str] = {}
        govern = P.govern_graphql_stream

        async def _govern(statement: Any, role_id: str, **kw: Any) -> Any:
            root = kw["compiled"].root_field
            if root == refused:
                raise PermissionError(f"{root} is not yours to read")
            plan = await govern(statement, role_id, **kw)
            if plan.route_when_missed is None:
                return _landed(plan, root)
            roots[id(plan)] = root
            return plan

        def _landed(plan: Any, root: str) -> Any:
            self.landed.append(root)
            plan.scratch = (("loc", root),)
            return plan

        async def _route(plan: Any, state: Any) -> Any:
            if plan.route_when_missed is None:
                return plan
            return _landed(await route(plan, state), roots[id(plan)])

        async def _drop(scratch: Any, state: Any) -> None:
            self.drops += [(table, request_deadline.current()) for _loc, table in scratch]

        monkeypatch.setattr(P, "govern_graphql_stream", _govern)
        monkeypatch.setattr(P, "route_held", _route)

        def _spawn(coro: Any, *, name: str) -> Any:
            self.spawned.append(spawn_background(coro, name=name))
            return self.spawned[-1]

        monkeypatch.setattr(mat, "drop_scratch", _drop)
        monkeypatch.setattr(connection_loop, "spawn_background", _spawn)

    def dropped(self) -> list[str]:
        for drop in self.spawned:
            drop.result(timeout=20)  # it runs on a background worker
        return sorted(table for table, _deadline in self.drops)


def _two_roots(monkeypatch: Any, keep: Keep | None = None) -> tuple[list, _Reads]:
    rows = {"a": [(1, "x")], "b": [(2, "y")]}
    reads = _Reads(
        monkeypatch,
        {k: (lambda v=v: (["id", "name"], None, _batches(v, 1))) for k, v in rows.items()},
        keep,
    )
    return [_compiled("a", _FLAT), _compiled("b", _FLAT)], reads


async def test_an_answer_from_the_cache_lands_nothing_for_its_fields(monkeypatch):
    keep = Keep(f"k-{uuid.uuid4().hex}", 60, frozenset())
    prepared, reads = _two_roots(monkeypatch, keep)
    scratch = _Scratch(monkeypatch)
    store = _store()
    await _answer(prepared, store)
    assert reads.opened == ["a", "b"]
    assert scratch.dropped() == []  # both were run: their terminal's to drop
    assert scratch.landed == ["a", "b"]
    hit, _body = await _answer(prepared, store)
    assert hit.headers["X-Provisa-Cache"] == "HIT"
    assert scratch.landed == ["a", "b"]


async def test_a_field_not_held_for_the_cache_is_answered_by_it_once_routed(monkeypatch):
    """One that reads a row-level table by no key is routed first, which may refuse it (REQ-1915);
    what was landed for the request is dropped when the cache then answers."""
    keep = Keep(f"k-{uuid.uuid4().hex}", 60, frozenset())
    prepared, reads = _two_roots(monkeypatch, keep)
    govern = P.govern_graphql_stream

    async def _govern(statement: Any, role_id: str, **kw: Any) -> Any:
        plan = await govern(statement, role_id, **kw)
        return await plan.route_when_missed() if kw["compiled"].root_field == "a" else plan

    monkeypatch.setattr(P, "govern_graphql_stream", _govern)
    scratch = _Scratch(monkeypatch)
    store = _store()
    _missed, whole = await _answer(prepared, store)
    hit, body = await _answer(prepared, store)
    assert hit.headers["X-Provisa-Cache"] == "HIT"
    assert body == whole
    assert reads.opened == ["a", "b"]
    assert scratch.dropped() == ["a", "b"]


async def test_a_later_field_refused_drops_what_was_landed_for_the_earlier(monkeypatch):
    prepared, reads = _two_roots(monkeypatch)
    scratch = _Scratch(monkeypatch, refused="b")
    with pytest.raises(PermissionError):
        await _answer(prepared, _store())
    assert reads.opened == []
    assert scratch.dropped() == ["a"]


@pytest.mark.parametrize("single_row", [False, True], ids=["list", "value"])
async def test_a_field_that_fails_drops_what_was_landed_for_the_later(monkeypatch, single_row):
    async def _failing():
        raise RuntimeError("relation does not exist")
        yield  # pragma: no cover -- an async generator that fails at its first batch

    reads = _Reads(monkeypatch, {"a": lambda: (["id", "name"], None, _failing())})
    scratch = _Scratch(monkeypatch)
    with pytest.raises(HTTPException):
        await _answer(
            [_compiled("a", _FLAT, single_row=single_row), _compiled("b", _FLAT)], _store()
        )
    assert reads.opened == ["a"]
    assert scratch.dropped() == ["b"]


async def test_a_request_past_its_deadline_still_drops_them(monkeypatch):
    """No statement runs under a deadline that passed, so the drop is under none."""
    prepared, _reads = _two_roots(monkeypatch)
    scratch = _Scratch(monkeypatch, refused="b")
    deadline = request_deadline.Deadline(30)
    request_deadline.bind(deadline)
    try:
        deadline.expire(request_deadline.CLIENT_DISCONNECTED)
        with pytest.raises(PermissionError):
            await _answer(prepared, _store())
    finally:
        request_deadline.unbind()
        deadline.stop()
    assert scratch.dropped() == ["a"]
    assert scratch.drops == [("a", None)]


def _no_room_in_the_process(monkeypatch: Any) -> None:
    """Every list lands in Redis: an answer the cache does not keep is otherwise held in the
    process while it fits in one batch's room, and these small answers would never reach the
    store whose room they test."""
    import provisa.cache.parts as parts_mod

    monkeypatch.setattr(parts_mod, "HELD_ANSWER_BYTES", 0)


async def test_a_client_that_left_before_a_field_was_read_leaves_none_of_its_tables(monkeypatch):
    """The store has no room, so the later root is read as the body is sent (REQ-2399)."""

    async def _full(self: PartsStore, key: str, batch: list[bytes]) -> bool:
        return False

    monkeypatch.setattr(PartsStore, "_push", _full)
    _no_room_in_the_process(monkeypatch)
    prepared, reads = _two_roots(monkeypatch)
    scratch = _Scratch(monkeypatch)
    with collecting():
        response = await E._streamed_answer(prepared, None, _state(_store()), "r", _FIELD_ARGS)
        assert scratch.dropped() == []  # the body may still read it
        body = response.body_iterator
        await anext(body)
        await body.aclose()  # type: ignore[attr-defined]
    assert reads.opened == ["a"]
    assert scratch.dropped() == ["b"]


@pytest.mark.parametrize("spec", ["2.3", "2.4"])
async def test_a_client_gone_before_the_first_byte_leaves_nothing_landed(monkeypatch, spec):
    """The store had room for the first root's part and none for the second's, so the second's
    rest and the third are read as the body is sent (REQ-2399). A client gone before the body's
    first byte never starts it: the part landed is deleted and the third root's tables dropped
    all the same (REQ-1986); the second's are its terminal's, run when it was landed.
    ``spec``: the ASGI version, whose server says a client left by ``http.disconnect`` (2.3) or
    by failing the send (2.4)."""
    push = PartsStore._push
    pushes: list[str] = []

    async def _one(self: PartsStore, key: str, batch: list[bytes]) -> bool:
        pushes.append(key)
        return len(pushes) == 1 and await push(self, key, batch)

    monkeypatch.setattr(PartsStore, "_push", _one)
    _no_room_in_the_process(monkeypatch)
    rows = {"a": [(1, "x")], "b": [(2, "y")], "c": [(3, "z")]}
    reads = _Reads(
        monkeypatch,
        {k: (lambda v=v: (["id", "name"], None, _batches(v, 1))) for k, v in rows.items()},
    )
    prepared = [_compiled(root, _FLAT) for root in rows]
    scratch = _Scratch(monkeypatch)
    store = _store()
    with collecting():
        response = await E._streamed_answer(prepared, None, _state(store), "r", _FIELD_ARGS)
    assert len(_keys(store)) == 1  # the first root's part

    async def _gone() -> dict:
        return {"type": "http.disconnect"}

    async def _send(message: dict) -> None:
        if spec == "2.4":
            raise OSError("the client is gone")
        await asyncio.sleep(1)  # the disconnect is heard first

    with pytest.raises(ClientDisconnect) if spec == "2.4" else contextlib.nullcontext():
        await response({"type": "http", "asgi": {"spec_version": spec}}, _gone, _send)
    assert reads.opened == ["a", "b"]
    assert scratch.dropped() == ["c"]
    assert _keys(store) == []


# --------------------------------------------------------------------------- the tier ceiling


class _PetCursor:
    """A DIRECT source's server-side cursor of ``n`` pets, three to a fetch."""

    def __init__(self, n: int) -> None:
        self.column_names = ["id", "name"]
        self.column_types = ["integer", "text"]
        self.libpq_columns = None
        self._left = [(i, f"p{i}") for i in range(n)]
        self.closed = False

    async def fetch(self, size: int) -> list[tuple]:
        batch, self._left = self._left[:3], self._left[3:]
        return batch

    async def close(self) -> None:
        self.closed = True


class _PetStream:
    """The engine's synchronous stream of ``n`` pets, three to a batch."""

    def __init__(self, n: int) -> None:
        self.column_names = ["id", "name"]
        self.column_types = ["integer", "varchar"]
        self._n = n
        self.closed = False

    def batches(self):
        for start in range(0, self._n, 3):
            yield [(i, f"p{i}") for i in range(start, min(start + 3, self._n))]

    def close(self) -> None:
        self.closed = True


async def _answer_past_ceiling(
    monkeypatch, ceiling: int, route: Route = Route.DIRECT
) -> tuple[Any, Any, list[int]]:
    """A trial org's GraphQL read over HTTP of a DIRECT PostgreSQL source (or, ``route`` ENGINE,
    through the federation engine), its plan bound to an output-row ceiling of ``ceiling``
    (REQ-1044); the real terminal (``open_plan_rows``) reads the cursor. Returns the answer (or
    the refusal raised), the cursor and the audit statuses."""
    from tests.helpers import RendersTrees
    from tests.unit.test_graphql_stream_rows import _DIRECT, _Ceiling, _Pools

    monkeypatch.setattr("provisa.core.commerce.load", lambda: _Ceiling(ceiling))
    cursor: Any = _PetCursor(7) if route is Route.DIRECT else _PetStream(7)
    engine_read: dict[str, Any] = {}
    if route is Route.ENGINE:
        import sqlglot

        from provisa.federation import engine_wake, query_residency

        # The engine is awake and nothing is landed for the read, as the stream-rows tests hold.
        monkeypatch.setattr(engine_wake, "ensure_engine_awake", AsyncMock())
        monkeypatch.setattr(query_residency, "prepare_engine_residency", AsyncMock())
        engine_read = {
            "physical_sql": "SELECT id, name FROM pets",
            "physical_tree": sqlglot.parse_one("SELECT id, name FROM pets"),
        }

    class _PetPools(_Pools):
        async def open_stream(self, source_id: str, statement: Any) -> Any:
            return cursor

    class _PetEngine(RendersTrees):
        dialect = "trino"

        def execute_engine_sync(
            self, statement, params=None, *, session_hints=None, authorization=None
        ):
            self.ran(statement)
            return cursor

    audits: list[int] = []

    async def _govern(statement: Any, role_id: str, **kw: Any) -> Any:
        return stand_in_plan(
            route=route,
            source_id="pg",
            sources={"pg"},
            sql="SELECT id, name FROM pets",
            direct=_DIRECT,
            answer_parts=True,
            tier_caps=object(),
            tier_plan="trial",
            stamp=P._mint_stamp(),
            **engine_read,
        )

    async def _audit(plan: Any, status: int, state: Any = None, **kw: Any) -> None:
        audits.append(status)

    monkeypatch.setattr(P, "govern_graphql_stream", _govern)
    monkeypatch.setattr(P, "finalize_audit", _audit)
    monkeypatch.setattr(P, "graphql_part_keep", lambda plan, state: None)
    monkeypatch.setattr(P, "_response_cache_org_id", lambda state: "acme")
    monkeypatch.setattr(E, "_record_per_source_stats", lambda *a, **k: None)
    state = SimpleNamespace(
        response_cache_store=_store(),
        redis_url=None,
        source_pools=_PetPools(cursor),
        federation_engine=_PetEngine(),
    )
    with collecting():
        try:
            response = await E._streamed_answer(
                [_compiled("pets", _FLAT)], None, state, "r", _FIELD_ARGS
            )
            body = b"".join([chunk async for chunk in response.body_iterator])
        except HTTPException as exc:
            return exc, cursor, audits
    return (response, json.loads(body)), cursor, audits


async def test_a_direct_read_past_the_tier_ceiling_before_its_first_row_is_refused_402(
    monkeypatch,
):
    from provisa.api.errors import ApiError

    refused, cursor, audits = await _answer_past_ceiling(monkeypatch, 2)
    assert isinstance(refused, ApiError)
    assert (refused.status_code, refused.code) == (402, "billing.tier_cap_exceeded")
    assert cursor.closed
    assert audits == [402]


@pytest.mark.parametrize("route", [Route.DIRECT, Route.ENGINE])
async def test_a_read_past_the_tier_ceiling_after_its_first_rows_ends_with_the_refusal(
    monkeypatch, route
):
    (response, document), cursor, audits = await _answer_past_ceiling(monkeypatch, 4, route)
    assert response.status_code == 200  # the first rows were already answered
    assert document == {
        "data": {"pets": [{"id": i, "name": f"p{i}"} for i in range(3)]},
        # The late frame every streamed root's failure is written as (``cache.parts._guarded``):
        # an ApiError's code and params under ``extensions``, as a refused root field's are
        # (``api.data.endpoint._field_error``), on every route.
        "errors": [
            {
                "message": "The trial plan answers at most 4 rows",
                "path": ["pets"],
                "extensions": {"code": "billing.tier_cap_exceeded", "params": {"plan": "trial"}},
            }
        ],
    }
    if route is Route.DIRECT:
        # The engine's stream is closed through the ceiling's re-wrapped stream, which the
        # stand-in plugin (``_Ceiling``) builds without a close: only the cursor is checked.
        assert cursor.closed
    assert audits == [402]
