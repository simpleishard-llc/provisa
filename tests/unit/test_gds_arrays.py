# Copyright (c) 2026 Kenneth Stott
# Canary: db8b2b99-f6cc-4bd8-b3bc-2bb099dd4d5b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2448: a projected graph held as arrays. What every algorithm answers over it is what it
answered over the networkx graph it was before; its parallel, self, isolated and weighted
relationships are kept; each worker's copy of it is served for the row as it is now, to the
principal whose row it is; and one held in the form before the arrays is refused by name.

Two workers are two handles on two engines of one control-plane database
(tests/unit/test_graph_session_cache.py)."""

# Requirements: REQ-2448, REQ-2006

from __future__ import annotations

import asyncio
import functools
import gzip
import json
import time
import zlib
from decimal import Decimal
from pathlib import Path

import duckdb
import networkx as nx
import numpy as np
import pyarrow as pa
import pytest
from sqlalchemy import event, update

from provisa._encoders import graph as compiled
from provisa.api import graph_session
from provisa.api.errors import ApiError
from provisa.core import request_deadline
from provisa.core.schema_org import graph_projections
from provisa.executor.drivers.duckdb_arrow import engine_rows
from provisa.executor.result import ArrowResult, QueryResult
from provisa.gql.assembler import PathDepthExceeded
from provisa.gql.translator_types import CUT_COLUMN
from provisa.graph_analytics import algorithms, catalog, columnar, kept, procedures
from provisa.graph_analytics.arrays import MISSING, View, column_of, values_of
from tests.unit import gds_answers
from tests.unit.gds_graphs import compiled_graph, nodes_of, relationships_of
from tests.unit.gds_graphs import scored as _scored
from tests.unit.test_cypher_page_session import ended  # noqa: F401
from tests.unit.test_graph_session_cache import worker, workers  # noqa: F401

_ANSWERS = Path(__file__).parent.parent / "fixtures" / "gds_answers.json.gz"


def _mixed(undirected: bool) -> nx.MultiDiGraph:
    nodes, relationships = gds_answers.mixed(undirected)
    graph = nx.MultiDiGraph()
    for node, labels, properties in nodes:
        graph.add_node(node, labels=labels, properties=properties)
    for source, target, kind in relationships:
        graph.add_edge(source, target, type=kind)
    return graph


# --- the arrays ----------------------------------------------------------------------------------


def _same(said, expected) -> bool:
    """Whether two answers are one, each score to 12 digits: the processors Provisa runs on do not
    round the last ones alike."""
    if isinstance(expected, dict):
        return said.keys() == expected.keys() and all(_same(said[k], expected[k]) for k in said)
    if isinstance(expected, list):
        return len(said) == len(expected) and all(map(_same, said, expected))
    if isinstance(expected, float) and isinstance(said, float):
        return said == pytest.approx(expected, rel=1e-12, abs=1e-12)
    return type(said) is type(expected) and said == expected


@pytest.mark.parametrize("undirected", [False, True])
def test_every_algorithm_answers_as_it_did_over_a_networkx_graph(undirected):
    way = "UNDIRECTED" if undirected else "NATURAL"
    graph = compiled.Graph.unpacked(compiled_graph(_mixed(undirected)).packed())
    held = catalog.Projection("g", graph, {}, {}, {"R": way, "S": way})
    said = gds_answers.answers(
        lambda labels, types: algorithms.subgraph(held, "p", labels, types), undirected
    )
    listed = procedures._listed(held, degrees=True)
    said["list"] = {
        key: listed[key]
        for key in (
            "nodeCount",
            "relationshipCount",
            "schema",
            "schemaWithOrientation",
            "degreeDistribution",
            "density",
        )
    }
    expected = json.loads(gzip.decompress(_ANSWERS.read_bytes()))[
        "undirected" if undirected else "directed"
    ]
    said = json.loads(json.dumps(said))
    assert said.keys() == expected.keys()
    assert [case for case in said if not _same(said[case], expected[case])] == []


def test_parallel_self_isolated_and_weighted_relationships_are_held():
    graph = nx.MultiDiGraph()
    graph.add_nodes_from([1, 2, 2**40, -3])  # 2**40 has no relationship
    graph.add_edges_from([(1, 2), (1, 2), (2, 2), (-3, 1)], type="R")
    one = compiled_graph(graph)
    two = one.with_relationships(
        np.array([2, 1], dtype=np.int64),
        np.array([1, 2], dtype=np.int64),
        "W",
        "cost",
        np.array([0.5, 2.5]),
    )
    read = compiled.Graph.unpacked(two.packed())
    assert list(nodes_of(read)) == [1, 2, 2**40, -3]
    assert sorted(relationships_of(read), key=str) == sorted(
        [
            (1, 2, {"type": "R"}),
            (1, 2, {"type": "R"}),
            (1, 2, {"type": "W", "properties": {"cost": 2.5}}),
            (2, 2, {"type": "R"}),
            (2, 1, {"type": "W", "properties": {"cost": 0.5}}),
            (-3, 1, {"type": "R"}),
        ],
        key=str,
    )
    assert read.relationship_schema() == [("W", "cost")]
    # What it was made from holds what it held.
    assert (one.relationship_count, two.relationship_count) == (4, 6)
    every, weighted = View(read.view(None, None)), View(read.view(None, ["W"]))
    assert every.led_to() == {1: [2], 2: [1, 2], 2**40: [], -3: [1]}
    assert every.degrees().tolist() == [3, 2, 0, 1]
    assert weighted.degrees().tolist() == [1, 1, 0, 0]


@pytest.mark.parametrize(
    "values",
    [
        [1, -(2**63), 2**63 - 1],
        [1, None, MISSING, 4],
        [0.5, float("inf"), MISSING],
        [[1, 2], [], None, [3]],
        [[0.5], [1.5, 2.5]],
        [[1, 2.5], ["a", None]],
        [2**64, 1],
        [1, 1.5, True, "text", None, MISSING, {"a": [1]}],
        [None, None],
        [],
    ],
)
def test_a_column_gives_back_the_values_it_was_given(values):
    column = column_of(values)
    # As the compiled graph gives one back: each part a buffer of bytes.
    parts = [
        part
        if part is None
        else bytearray(memoryview(part).cast("B"))
        if len(part)
        else bytearray()
        for part in column[1:]
    ]
    back = values_of(type(column)(column.kind, *parts))
    assert back == values and [type(v) for v in back] == [type(v) for v in values]


@pytest.mark.parametrize("data", [b"", b"junk", zlib.compress(b'{"nodes": []}')])
def test_what_is_no_graph_is_not_read_as_one(data):
    with pytest.raises(ValueError):
        compiled.Graph.unpacked(data)


def test_the_least_used_copy_is_let_go_first_and_the_limit_holds():
    graph = compiled_graph(_mixed(False))
    copies = compiled.Kept(2 * graph.bytes)
    for name in ("a", "b"):
        copies.put("ada", name, "1", graph)
    assert copies.get("ada", "a", "1") is not None  # b is now the least used
    copies.put("ada", "c", "1", graph)
    assert [copies.get("ada", n, "1") is not None for n in "abc"] == [True, False, True]
    assert copies.size() == (2, 2 * graph.bytes)
    assert copies.get("bob", "a", "1") is None and copies.get("ada", "a", "2") is None
    small = compiled.Kept(graph.bytes - 1)
    small.put("ada", "a", "1", graph)
    assert small.size() == (0, 0)


# --- a read as columns ---------------------------------------------------------------------------

_READ = """SELECT 'provisa:node-number:Pet|' || (i % 7) AS id,
    CASE WHEN i % 5 = 0 THEN NULL ELSE 't' || (i % 3) END AS text, i AS whole,
    CASE WHEN i % 4 = 0 THEN NULL ELSE i END AS some, i / 3.0::DOUBLE AS real,
    (i / 4)::DECIMAL(10, 2) AS exact, i % 2 = 0 AS truth, [i, i + 1] AS list,
    TIMESTAMP '2026-01-01' + to_days(i::INTEGER) AS at, i::REAL AS short, NULL AS nothing
FROM range({rows}) AS t(i)"""


@pytest.mark.parametrize("rows", [0, 1, 150_000])
@pytest.mark.parametrize("of", ["the engine's table", "rows"])
def test_the_columns_of_a_read_hold_what_its_rows_do(rows, of):
    table = duckdb.sql(_READ.format(rows=rows)).to_arrow_table()
    result: QueryResult = ArrowResult(table, to_rows=engine_rows)
    expected = result.rows
    if of == "rows":
        result = QueryResult(rows=expected, column_names=list(table.column_names))
    held = columnar._whole(result).held()
    columns = columnar.Columns(list(held), rows, held)
    assert columns.names == table.column_names
    for i, name in enumerate(columns.names):
        values = columns.values(name)
        assert values == [row[i] for row in expected], name
        assert {type(v) for v in values} == {type(row[i]) for row in expected}, name
    if rows:
        assert isinstance(held["id"], columnar.Texts) and len(held["id"].distinct) == min(rows, 7)


def test_a_text_the_engine_writes_a_number_as_is_the_number():
    """PostgreSQL's Arrow gives a numeric as its digits, and its rows a decimal; each column is
    read by its place among them."""
    from provisa.federation.pg_runtime import postgres_rows

    table = pa.table({"name": ["1", "x"], "exact": ["1.50", None], "whole": [1, 2]})
    result = ArrowResult(
        table, to_rows=functools.partial(postgres_rows, oids=[25, 1700, 20], zone="UTC")
    )
    held = columnar._whole(result).held()
    columns = columnar.Columns(list(held), 2, held)
    assert columns.values("name") == ["1", "x"]
    assert columns.values("exact") == [Decimal("1.50"), None]
    assert columns.values("whole") == [1, 2]


def test_a_walk_cut_at_the_depth_limit_is_refused_by_column_too():
    whole = QueryResult(rows=[(1, 0), (2, None)], column_names=["id", CUT_COLUMN.upper()])
    assert columnar._whole(whole).held().keys() == {"id"}
    cut = QueryResult(rows=[(1, 0), (2, 1)], column_names=["id", CUT_COLUMN.upper()])
    with pytest.raises(PathDepthExceeded):
        columnar._whole(cut).held()


# --- the row, and each worker's copy -------------------------------------------------------------


def _projected(name: str = "g", nodes: tuple[int, ...] = (1, 2)) -> catalog.Projection:
    graph = nx.MultiDiGraph()
    graph.add_nodes_from(nodes)
    graph.add_edge(nodes[0], nodes[1], type="R")
    return catalog.Projection(name, compiled_graph(graph), {}, {}, {"R": "NATURAL"})


def _bound(state, user="ada", *, writes=False):
    return graph_session.session_for(state, user, ["analyst"], writes=writes)


async def _add(state, user="ada", **projected) -> None:
    async with _bound(state, user):
        await catalog.add(state, _projected(**projected))


async def _nodes(state, user="ada", name="g") -> list[int]:
    async with _bound(state, user):
        return list(nodes_of((await catalog.get(state, name)).graph))


async def _spoil(state, **values) -> None:
    """The row's columns set with no word to any worker."""
    async with state.tenant_db.acquire() as conn:
        await conn.execute_core(update(graph_projections).values(**values))


def _copy(state, user="ada", name="g"):
    """Whether ``state``'s worker keeps a copy of any version."""
    before = kept.copies.size()[0]
    owner = catalog._owner(state, user)
    kept.copies.forget(owner, name)
    return kept.copies.size()[0] < before


def _until(holds, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not holds():
        assert time.monotonic() < deadline, "not so within the timeout"
        time.sleep(0.01)


async def _refused(work) -> str:
    with pytest.raises(ApiError) as caught:
        await work
    return caught.value.code


@pytest.mark.asyncio(loop_scope="session")
class TestCopies:
    async def test_a_worker_reads_the_arrays_once(self, workers):  # noqa: F811
        one, two = workers
        await _add(one)
        assert await _nodes(two) == [1, 2]
        await _spoil(one, graph=b"junk")  # nothing reads the row's arrays again
        assert await _nodes(one) == [1, 2] and await _nodes(two) == [1, 2]
        kept.copies.forget(catalog._owner(two, "ada"))
        assert await _refused(_nodes(two)) == "gds.graph_in_an_old_form"

    async def test_a_drop_on_one_worker_is_seen_by_the_other(self, workers):  # noqa: F811
        one, two = workers
        await _add(one)
        assert await _nodes(two) == [1, 2]
        async with _bound(one):
            assert await catalog.drop(one, "g") is not None
        assert await _refused(_nodes(two)) == "gds.graph_not_found"
        # The name taken again, by another graph: neither worker serves the one before.
        await _add(one, nodes=(7, 8, 9))
        assert await _nodes(two) == [7, 8, 9] and await _nodes(one) == [7, 8, 9]

    async def test_a_drop_frees_the_other_workers_copy(self, workers):  # noqa: F811
        one, two = workers
        await _add(one)
        await _nodes(two)
        copies = kept.copies.size()[0]
        async with _bound(one):
            await catalog.drop(one, "g")
        # Both workers' copies are in this process: its own at once, the other's once told.
        _until(lambda: kept.copies.size()[0] == copies - 2)

    @pytest.mark.parametrize("how", ["clear", "rights"])
    async def test_the_end_of_a_session_frees_the_other_workers_copies(self, workers, how):  # noqa: F811
        one, two = workers
        await _add(one)
        await _nodes(two)
        copies = kept.copies.size()[0]
        if how == "clear":
            await graph_session.clear(one, "ada")
        else:
            async with graph_session.session_for(one, "ada", [], writes=False):
                pass  # its rights are others now
        _until(lambda: kept.copies.size()[0] == copies - 2)

    async def test_a_property_set_on_one_worker_replaces_the_others_copy(self, workers):  # noqa: F811
        one, two = workers
        await _add(one)
        await _nodes(two)
        async with _bound(one):
            held = await catalog.get(one, "g")
            await catalog.mutate(one, "p", held, "score", *_scored({1: 0.5}))
        async with _bound(two):
            read = (await catalog.get(two, "g")).graph
        assert [of["properties"] for of in nodes_of(read).values()] == [{"score": 0.5}, {}]

    async def test_a_copy_is_its_principals_alone(self, worker):  # noqa: F811
        await _add(worker)
        await _add(worker, "bob", nodes=(3, 4))
        assert await _nodes(worker) == [1, 2] and await _nodes(worker, "bob") == [3, 4]
        assert await _refused(_nodes(worker, "cy")) == "gds.graph_not_found"

    async def test_a_failed_statements_property_is_not_served(self, worker):  # noqa: F811
        await _add(worker)
        with pytest.raises(RuntimeError):
            async with _bound(worker):
                held = await catalog.get(worker, "g")
                await catalog.mutate(worker, "p", held, "score", *_scored({1: 0.5}))
                raise RuntimeError("the statement fails")
        async with _bound(worker):
            assert not (await catalog.get(worker, "g")).graph.has_property("score")


_OLD = {"projected": {}, "configuration": {}, "orientations": {"R": "NATURAL"}}


@pytest.mark.asyncio(loop_scope="session")
class TestTheFormBeforeTheArrays:
    @pytest.fixture
    async def old(self, worker):  # noqa: F811
        """A worker whose control plane holds ada's ``g`` as compressed JSON."""
        await _add(worker)
        data = zlib.compress(json.dumps({"nodes": [[1, ["Pet"], {}]], "edges": []}).encode())
        await _spoil(worker, described=_OLD, graph=data)
        return worker

    async def test_it_is_refused_with_a_word_to_project_it_again(self, old):
        with pytest.raises(ApiError) as caught:
            await _nodes(old)
        assert (caught.value.code, caught.value.status_code) == ("gds.graph_in_an_old_form", 409)
        assert "'g'" in str(caught.value) and "project it again" in str(caught.value)

    async def test_projecting_it_again_takes_its_place(self, old):
        async with _bound(old):
            await catalog.refuse_held(old, "g")
            await catalog.add(old, _projected(nodes=(5, 6)))
        assert await _nodes(old) == [5, 6]
        assert await _refused(_add(old)) == "gds.graph_exists"

    async def test_a_failed_statement_leaves_it_as_it_was(self, old):
        with pytest.raises(RuntimeError):
            async with _bound(old):
                await catalog.add(old, _projected())
                raise RuntimeError("the statement fails")
        assert await _refused(_nodes(old)) == "gds.graph_in_an_old_form"


@pytest.mark.asyncio(loop_scope="session")
async def test_a_first_statement_longer_than_an_idle_transaction_may_be(worker):  # noqa: F811
    """A principal's first statement, and a write, holds its session's row while it runs: the
    server ends a transaction idle for a minute (REQ-2006), and a projection that took longer
    failed though it had been made. Here the server's bound is half a second."""
    engine = worker.tenant_db.engine
    engine.dispose()

    @event.listens_for(engine, "connect")
    def soon(connection, _record) -> None:
        with connection.cursor() as cursor:
            cursor.execute("SET idle_in_transaction_session_timeout = 500")
        connection.commit()

    for writes in (False, True):  # the first is the principal's first, under the lock too
        with request_deadline.within(30):
            async with _bound(worker, writes=writes) as held:
                assert held.locked
                await asyncio.sleep(1.5)
