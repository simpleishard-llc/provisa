# Copyright (c) 2026 Kenneth Stott
# Canary: 90b4c7d2-6e1f-4a35-8d0c-f27a5b9e3c16
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A SPARQL answer and an RDF export are written from their read's batches as they come (REQ-2194):
each batch written before the next is pulled, what is held not growing with the rows, and a read
that fails recorded as it failed."""

# Requirements: REQ-2135, REQ-2165, REQ-2194

from __future__ import annotations

import tracemalloc
from types import SimpleNamespace
from typing import Any

import pyarrow as pa
import pytest

from provisa.api.rest import sparql_read
from provisa.api.rest.sparql_read import HELD_BYTES, Read, begun, rest_of
from provisa.api.rest.sparql_router import _document
from provisa.sparql_query.results import RESULT_FORMATS, open_graph, open_results
from tests.unit.rdflib_writers import rdflib_graph, rdflib_select

BASE = "https://data.example"
GRAPH = ("turtle", "nt", "json-ld")
ROWS = 1000


def _rows(at: int) -> list[dict]:
    return [
        {
            "s": {"node": {"domain": "sales", "table": "orders", "key": [at * ROWS + i]}},
            "p": {"iri": f"{BASE}/vocab/sales/orders#total"},
            "o": {"literal": i, "datatype": "http://www.w3.org/2001/XMLSchema#integer"},
        }
        for i in range(ROWS)
    ]


def _batch(at: int) -> pa.RecordBatch:
    import json

    rows = _rows(at)
    return pa.record_batch({k: [json.dumps(r[k]) for r in rows] for k in ("s", "p", "o")})


def _read(batches: Any, *, live: bool = False) -> Read:
    rows = SimpleNamespace(
        column_names=["s", "p", "o"], column_types=None, libpq_columns=None, cache_entry=None
    )
    plan = SimpleNamespace(row_limit=None, audit=SimpleNamespace(start=None))
    return Read(plan, SimpleNamespace(), rows, batches, live=live)


def _writer(fmt: str) -> Any:
    names = ["s", "p", "o"]
    if fmt in GRAPH:
        return open_graph(names, BASE, {}, fmt)
    return open_results("SELECT", names, names, BASE, fmt)


class _Source:
    """``count`` batches, the same one each time: how many were pulled, and whether it was closed."""

    def __init__(self, count: int, fails: Exception | None = None) -> None:
        self.count, self.fails, self.pulled, self.closed = count, fails, 0, False

    async def batches(self) -> Any:
        try:
            for at in range(self.count):
                self.pulled += 1
                yield _batch(at)
            if self.fails is not None:
                raise self.fails
        finally:
            self.closed = True


@pytest.mark.parametrize("fmt", ("json", "xml", "csv", "tsv", "nt"))
async def test_each_batch_is_written_before_the_next_is_pulled(fmt):
    source = _Source(40)
    chunks = _document(_read(source.batches()), _writer(fmt))
    head, ended = await begun(chunks)
    assert not ended and len(head) >= HELD_BYTES
    assert source.pulled < 10
    first = source.pulled
    body = b""
    async for chunk in rest_of(head, chunks):
        body += chunk
        assert source.pulled <= first
        first += 1
    assert source.closed
    rows = [row for at in range(40) for row in _rows(at)]
    if fmt == "nt":
        whole = rdflib_graph(rows, BASE).serialize(format="nt", encoding="utf-8")
        assert sorted(body.splitlines()) == sorted(line for line in whole.splitlines() if line)
    else:
        assert body == rdflib_select(["s", "p", "o"], rows, BASE, fmt)


@pytest.mark.parametrize("fmt", ("json", "xml", "csv", "tsv", "turtle", "nt", "json-ld"))
async def test_what_is_held_does_not_grow_with_the_rows(fmt):
    async def peak(count: int) -> int:
        source = _Source(count)
        chunks = _document(_read(source.batches()), _writer(fmt))
        head, _ = await begun(chunks)
        tracemalloc.reset_peak()
        base = tracemalloc.get_traced_memory()[0]
        async for _ in rest_of(head, chunks):
            pass
        return tracemalloc.get_traced_memory()[1] - base

    tracemalloc.start()
    try:
        few, many = await peak(20), await peak(120)
    finally:
        tracemalloc.stop()
    assert many < few + 2_000_000


async def test_an_answer_within_what_is_held_is_whole():
    chunks = _document(_read(_Source(1).batches()), _writer("json"))
    body, ended = await begun(chunks)
    assert ended and body == rdflib_select(["s", "p", "o"], _rows(0), BASE, "json")


async def test_an_answer_that_is_to_be_whole_is_held_to_its_end():
    source = _Source(20)
    body, ended = await begun(_document(_read(source.batches()), _writer("csv")), whole=True)
    assert ended and source.pulled == 20 and len(body) > HELD_BYTES


@pytest.mark.parametrize("batches", [1, 20], ids=["before the head", "after the head"])
async def test_a_read_that_fails_is_recorded_as_it_failed_and_ends_the_answer(monkeypatch, batches):
    recorded: list[int] = []

    async def finalize_audit(plan, status, state):
        recorded.append(status)

    monkeypatch.setattr("provisa.pgwire._pipeline.finalize_audit", finalize_audit)
    source = _Source(batches, PermissionError("no longer yours"))
    chunks = _document(_read(source.batches(), live=True), _writer("json"))
    with pytest.raises(PermissionError, match="no longer yours"):
        head, ended = await begun(chunks)
        assert batches > 1 and not ended
        async for _ in rest_of(head, chunks):
            pass
    assert recorded == [403] and source.closed


async def test_an_answer_its_client_leaves_closes_its_read(monkeypatch):
    async def finalize_audit(plan, status, state):
        return None

    monkeypatch.setattr("provisa.pgwire._pipeline.finalize_audit", finalize_audit)
    source = _Source(40)
    chunks = _document(_read(source.batches(), live=True), _writer("json"))
    head, _ = await begun(chunks)
    answer = rest_of(head, chunks)
    await anext(answer)
    await answer.aclose()
    assert source.closed and source.pulled < 10


async def test_a_number_json_has_none_of_is_the_answers_refusal(monkeypatch):
    """REQ-1965: the engine's own error that stands for the refusal is answered as it, and the read
    recorded with its status."""
    from provisa.core.json_refusal import NON_FINITE, NonFiniteNumber

    recorded: list[int] = []

    async def finalize_audit(plan, status, state):
        recorded.append(status)

    monkeypatch.setattr("provisa.pgwire._pipeline.finalize_audit", finalize_audit)
    source = _Source(1, RuntimeError(f"Invalid Input Error: {NON_FINITE}"))
    with pytest.raises(NonFiniteNumber):
        await begun(_document(_read(source.batches(), live=True), _writer("json")))
    assert recorded == [422]


async def test_a_batch_of_more_rows_than_are_written_at_a_time_is_written_in_parts():
    async def one():
        yield (
            pa.Table.from_batches([_batch(at) for at in range(20)]).combine_chunks().to_batches()[0]
        )

    pieces = [chunk async for chunk in _document(_read(sparql_read._sliced(one())), _writer("csv"))]
    assert len(pieces) == 4  # 8192, 8192, 3616 rows, and the end


async def test_an_answer_is_never_landed_in_place_of_its_rows(monkeypatch):
    """A buffered read past the redirect threshold (REQ-1224) is landed and answers a link and no
    rows, which a SPARQL answer has no place for: it came back as an answer of no solution."""
    from provisa.api.rest import sparql_router
    from tests.helpers import stand_in_plan

    asked: dict[str, Any] = {}

    async def governed(statement, role_id, **how):
        asked.update(how)
        return stand_in_plan(role_id=role_id)

    monkeypatch.setattr("provisa.pgwire._pipeline._govern_and_route_compiled", governed)
    statement = SimpleNamespace(text="SELECT 1")
    await sparql_router.planned(
        "ASK {}", statement, "analyst", None, cache_hint=None, serve_cached=True, as_of=None
    )
    assert asked["buffered"] is False


@pytest.mark.parametrize(
    ("role_ms", "cursor"), [(None, True), (20_000, False), (60_000, True)], ids=str
)
def test_a_roles_time_limit_tighter_than_the_requests_is_the_buffered_terminals(
    monkeypatch, role_ms, cursor
):
    """The rows are read under the request's deadline to the last, and not under the shorter one of
    the statement's start, which has ended by then: a role's limit between the two still holds."""
    from provisa.core import request_deadline
    from provisa.pgwire import _pipeline
    from provisa.transpiler.router import Route
    from tests.helpers import stand_in_plan

    monkeypatch.setattr("provisa.compiler.limits.role_max_query_time_ms", lambda _role: role_ms)
    monkeypatch.setattr(_pipeline, "streams_from_terminal", lambda _plan: True)
    answers = SimpleNamespace(row_level=False)
    monkeypatch.setattr("provisa.federation.model_answers.answers_in_force", lambda _state: answers)
    plan = stand_in_plan(route=Route.ENGINE, role_id="analyst", audit=SimpleNamespace(start=None))
    state = SimpleNamespace(roles={"analyst": {}})
    with request_deadline.within(30) as request:
        with request_deadline.within(10):
            assert sparql_read._has_cursor(plan, state, request) is cursor


async def test_the_engines_arrow_batches_are_written_past_the_deadline_they_were_begun_under(
    monkeypatch,
):
    """DuckDB's own stream through the pipeline's cursor terminal: the encoder is given its record
    batches, and the rest of them after the scope the statement was begun in has ended."""
    import time
    from unittest.mock import AsyncMock

    import duckdb

    from provisa.core import request_deadline
    from provisa.executor.result import ArrowStreamResult
    from provisa.pgwire import _pipeline
    from provisa.transpiler.router import Route
    from tests.unit.test_graphql_stream_rows import _Engine, _plan, _state

    audits: list[int] = []

    async def finalize_audit(plan, status, state=None, **_):
        audits.append(status)

    monkeypatch.setattr(_pipeline, "finalize_audit", finalize_audit)
    monkeypatch.setattr("provisa.federation.engine_wake.ensure_engine_awake", AsyncMock())
    monkeypatch.setattr("provisa.federation.query_residency.prepare_engine_residency", AsyncMock())
    told: list[int] = []
    monkeypatch.setattr(
        "provisa.executor.plan_stats.record_plan_execution",
        lambda _plan, _state, *, rows, elapsed_ms: told.append(rows),
    )
    con = duckdb.connect()
    reader = con.sql(
        'SELECT \'{"node": {"domain": "sales", "table": "orders", "key": [\' || i || \']}}\' AS s, '
        "CASE WHEN i % 7 > 0 THEN '{\"literal\": ' || i || '}' END AS o FROM range(30000) t(i)"
    ).to_arrow_reader(2000)
    stream = ArrowStreamResult(reader.schema, reader, to_rows=lambda _batch: pytest.fail("a row"))
    with request_deadline.within(0.5):
        rows = await _pipeline.open_plan_rows(
            _plan(Route.ENGINE), _state(_Engine(stream)), arrow=True
        )
        read = Read(_plan(Route.ENGINE), SimpleNamespace(), rows, rows.batches, live=True)
        writer = open_results("SELECT", ["s", "o"], read.column_names, BASE, "json")
        chunks = _document(read, writer)
        head, ended = await begun(chunks)
    assert not ended
    time.sleep(0.6)
    body = b"".join([chunk async for chunk in rest_of(head, chunks)])
    solutions = [
        {
            "s": {"node": {"domain": "sales", "table": "orders", "key": [i]}},
            "o": {"literal": i} if i % 7 else None,
        }
        for i in range(30000)
    ]
    assert body == rdflib_select(["s", "o"], solutions, BASE, "json")
    assert (audits, told) == ([200], [30000])


async def _asked(query: str, media: str, monkeypatch) -> Any:
    """What the endpoint answers ``query`` in ``media`` over a model that holds nothing it asks for."""
    from provisa.api.rest import sparql_router
    from provisa.sparql_query.compiler import compile_sparql
    from provisa.sparql_query.vocabulary import build_vocabulary
    from tests.unit.test_sparql_compiler import _COLUMNS, _TYPES, _model

    model = _model()
    vocab = build_vocabulary(model, BASE, _TYPES, _COLUMNS)
    compiled = compile_sparql(query, vocab, model)
    assert compiled.empty

    async def compiled_query(*_):
        return compiled, SimpleNamespace(vocab=vocab, terms=None, graph=model, model=model)

    monkeypatch.setattr(sparql_router, "compiled_query", compiled_query)
    request: Any = SimpleNamespace(headers={"accept": media})
    return await sparql_router._answered_query(query, request, None, "analyst", None, None)


@pytest.mark.parametrize(
    ("projected", "variables", "row"),
    [
        ("(MAX(?v) AS ?max)", ["max"], {}),
        ("(MAX(?v) AS ?max) (MIN(?v) AS ?min)", ["max", "min"], {}),
        (
            "(MAX(?v) AS ?max) (COUNT(?v) AS ?n)",
            ["max", "n"],
            {"n": {"literal": 0, "datatype": "http://www.w3.org/2001/XMLSchema#integer"}},
        ),
    ],
    ids=["none-bound", "two-none-bound", "one-bound"],
)
@pytest.mark.parametrize(("media", "fmt"), RESULT_FORMATS)
async def test_the_one_solution_of_an_empty_group_is_answered_whatever_it_binds(
    monkeypatch, media, fmt, projected, variables, row
):
    """SPARQL 1.1's agg-empty-group-max-2: an aggregate over no solution is one solution, which a MAX
    leaves unbound. It was answered as no solution at all where none of its variables is bound."""
    query = f"SELECT {projected} {{ ?s <http://example.com/held-by-nothing> ?v }}"
    response = await _asked(query, media, monkeypatch)
    assert response.media_type == media
    assert response.body == rdflib_select(variables, [row], BASE, fmt)


@pytest.mark.parametrize(("media", "fmt"), RESULT_FORMATS)
async def test_a_group_of_no_solution_is_answered_as_none(monkeypatch, media, fmt):
    """agg-empty-group-max-1: a GROUP BY of no solution has no group, and answers none."""
    query = "SELECT ?s (MAX(?v) AS ?max) { ?s <http://example.com/held-by-nothing> ?v } GROUP BY ?s"
    response = await _asked(query, media, monkeypatch)
    assert response.body == rdflib_select(["s", "max"], [], BASE, fmt)


@pytest.mark.parametrize("held", [1, HELD_BYTES], ids=["streamed", "whole"])
@pytest.mark.parametrize("form", ["rows", "arrow"])
@pytest.mark.parametrize("fmt", ["json", "xml", "csv", "tsv"])
async def test_a_solution_a_statement_leaves_unbound_is_answered(monkeypatch, fmt, form, held):
    """One solution of no bound variable a batch, as a source's rows or the engine's Arrow gives it,
    in an answer held whole and in one past what is held."""
    monkeypatch.setattr(sparql_read, "HELD_BYTES", held)
    one = pa.record_batch({"max": pa.array([None], pa.string())}) if form == "arrow" else [(None,)]

    async def batches():
        for _ in range(3):
            yield one

    reading = _read(batches())
    reading.column_names = ["max"]
    chunks = _document(reading, open_results("SELECT", ["max"], ["max"], BASE, fmt))
    head, ended = await begun(chunks)
    assert ended is (held == HELD_BYTES)
    body = head if ended else b"".join([chunk async for chunk in rest_of(head, chunks)])
    assert body == rdflib_select(["max"], [{}] * 3, BASE, fmt)
