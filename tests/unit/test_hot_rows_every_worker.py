# Copyright (c) 2026 Kenneth Stott
# Canary: 98a390c6-1c35-49e3-ae4b-0bf1d5744cc4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-231: hot rows are answered from only while no write, on any worker, has followed them, and
no worker's rows outlive the refresh interval. Two managers stand for two workers here; two real
processes are in ``tests/integration/test_hot_rows_two_workers_e2e.py``."""

# Requirements: REQ-231, REQ-236, REQ-1366

from __future__ import annotations

from types import SimpleNamespace

import pytest
import sqlglot
from redis.exceptions import ConnectionError as RedisGone

from provisa.api.data import materialization
from provisa.cache import hot_tables
from provisa.cache.hot_tables import HotTableCandidate, HotTableEntry, HotTableManager, answering
from provisa.cache.write_marks import ControlPlaneMarks, RedisMarks, shared_marks
from provisa.executor.result import QueryResult
from provisa.federation.replica_address import ReplicaRoutes
from provisa.transpiler.bind_style import BoundStatement
from tests.hot_rows import reloads, settled

REGIONS = 11
ELSEWHERE = 12


class _Source:
    """The source ``regions`` is read from, through the engine of either worker."""

    def __init__(self) -> None:
        self.engine = SimpleNamespace(
            dialect="duckdb", connectors={"postgresql": SimpleNamespace(reads_in_place=True)}
        )
        self.rows: list[tuple] = [(1, "north")]
        self.on_load = None
        self.fails = False

    def engine_physical(self, tree) -> str:
        return tree.sql(dialect="postgres")

    def bound(self, physical: str, values) -> BoundStatement:
        return BoundStatement(physical, tuple(values), None)

    async def execute_engine(self, statement, *_args, **_kwargs):
        if self.fails:
            raise RuntimeError("source unreachable")
        if "COUNT(" in statement.text:
            return QueryResult(rows=[(len(self.rows),)], column_names=["count"])
        answer = QueryResult(rows=list(self.rows), column_names=["id", "name"])
        if self.on_load is not None:
            on_load, self.on_load = self.on_load, None
            await on_load()
        return answer


class _Model:
    """The model the worker running now holds: its place and stamp."""

    place = "acme"
    stamp = 7


@pytest.fixture
def model(monkeypatch) -> _Model:
    held = _Model()
    monkeypatch.setattr(hot_tables, "_scope_parts", lambda: (held.place, held.stamp))
    return held


@pytest.fixture
def source() -> _Source:
    return _Source()


@pytest.fixture
async def background(monkeypatch):
    started = reloads(monkeypatch)
    monkeypatch.setattr(materialization, "spawn_background", hot_tables.spawn_background)
    yield started
    await settled(started)  # no load of a test outlives it


@pytest.fixture(params=["redis", "control-plane"])
async def marks(request, tmp_path):
    if request.param == "redis":
        made = RedisMarks(None)
        await made._redis().flushall()
        yield made
        await made._redis().flushall()
        return
    from provisa.core.database import Database, create_engine_from_url
    from provisa.core.schema_org import table_write_marks

    engine = create_engine_from_url(f"sqlite:///{tmp_path}/plane.db")
    table_write_marks.create(engine)
    db = Database(engine, "org-model", holds="model")
    yield ControlPlaneMarks(lambda: db)
    engine.dispose()


def _worker(marks) -> HotTableManager:
    manager = HotTableManager(redis_url=None, auto_threshold=100, max_rows=1000, marks=marks)
    manager.register_candidate(HotTableCandidate(REGIONS, "regions", "id", "pg", "public", {}))
    return manager


async def _names(worker: HotTableManager, source: _Source) -> list[str] | None:
    """What a statement on ``worker`` is answered from memory; None: it reads the source."""
    given = await worker.confirm(source, (REGIONS,))
    with answering(given):
        held = worker.entries_for((REGIONS,))
    return [row["name"] for row in held[REGIONS].rows] if held else None


async def test_a_write_on_one_worker_is_seen_by_the_next_read_on_the_other(
    model, source, marks, background
):
    writer, reader = _worker(marks), _worker(marks)
    await reader.promote_on_read(source, REGIONS)
    assert await _names(reader, source) == ["north"]
    source.rows = [(1, "written")]
    await writer.refresh_after_write(source, REGIONS)  # the writer holds nothing of it
    assert await _names(reader, source) is None
    await settled(background)
    assert await _names(reader, source) == ["written"]


async def test_the_writer_and_the_reader_may_hold_different_models(
    model, source, marks, background
):
    writer, reader = _worker(marks), _worker(marks)
    await reader.promote_on_read(source, REGIONS)
    model.stamp = 8
    await writer.refresh_after_write(source, REGIONS)
    model.stamp = 7
    assert await _names(reader, source) is None


async def test_rows_read_before_a_write_elsewhere_are_not_answered_from(
    model, source, marks, background
):
    """The write lands while the other worker's load is under way."""
    writer, reader = _worker(marks), _worker(marks)

    async def write():
        source.rows = [(1, "written")]
        await writer.refresh_after_write(source, REGIONS)

    source.on_load = write
    await reader.promote_on_read(source, REGIONS)
    assert await _names(reader, source) is None
    await settled(background)
    assert await _names(reader, source) == ["written"]


async def test_rows_made_hot_after_a_statement_asked_are_not_given_to_it(model, source, marks):
    """Nothing says they are not from before the write that statement is to see."""
    reader = _worker(marks)
    given = await reader.confirm(source, (REGIONS,))
    await reader.promote_on_read(source, REGIONS)
    with answering(given):
        assert reader.entries_for((REGIONS,)) == {}
        concluded_under = reader.generation
    assert reader.generation != concluded_under  # so nothing kept of it is taken for now
    assert await _names(reader, source) == ["north"]


async def test_marks_that_cannot_be_read_leave_the_table_read_live(
    model, source, background, monkeypatch
):
    reader = _worker(RedisMarks(None))
    await reader.promote_on_read(source, REGIONS)

    async def gone(*_args):
        raise RedisGone("no server")

    monkeypatch.setattr(reader._marks, "standing", gone)
    assert await _names(reader, source) is None


async def test_a_write_whose_mark_cannot_be_made_fails(model, source, monkeypatch):
    writer = _worker(RedisMarks(None))

    async def gone(*_args):
        raise RedisGone("no server")

    monkeypatch.setattr(writer._marks, "written", gone)
    with pytest.raises(RedisGone):
        await writer.refresh_after_write(source, REGIONS)


async def test_the_refresh_reads_every_worker_s_own_rows_again(model, source, marks):
    one, other = _worker(marks), _worker(marks)
    for worker in (one, other):
        await worker.promote_on_read(source, REGIONS)
    source.rows = [(1, "changed at the source")]
    for worker in (one, other):
        assert await _names(worker, source) == ["north"]
        await worker.refresh(source)
        assert await _names(worker, source) == ["changed at the source"]


@pytest.mark.parametrize("why", ["unreachable", "too many rows", "too many bytes"])
async def test_rows_that_cannot_be_refreshed_stop_being_hot(model, source, marks, why):
    worker = _worker(marks)
    await worker.promote_on_read(source, REGIONS)
    if why == "unreachable":
        source.fails = True
    elif why == "too many rows":
        source.rows = [(i, "x") for i in range(1001)]
    else:
        worker._max_bytes = 5
    await worker.refresh(source)
    assert await _names(worker, source) is None


async def test_rows_a_statement_fetched_are_dropped_at_the_interval(model, source, marks):
    worker = _worker(marks)
    entry = HotTableEntry(
        REGIONS, "regions", "cache", "api", "id", [{"name": "fetched"}], ["name"], is_api=True
    )
    worker.hold(entry, await worker.reading(REGIONS))
    assert await _names(worker, source) == ["fetched"]
    await worker.refresh(source)
    assert await _names(worker, source) is None


async def test_another_org_s_rows_are_dropped_at_the_interval(model, source, marks):
    worker = _worker(marks)
    await worker.promote_on_read(source, REGIONS)
    model.place = "other"
    await worker.refresh(source)
    model.place = "acme"
    assert await _names(worker, source) is None


async def test_rows_of_a_model_no_longer_in_force_are_not_made_hot(model, source, marks):
    worker = _worker(marks)

    async def moves():
        model.stamp = 8

    source.on_load = moves
    await worker.promote_on_read(source, REGIONS)
    assert not worker.is_hot(REGIONS)


async def test_a_table_there_was_no_room_for_is_promoted_by_a_later_read(
    model, source, monkeypatch
):
    """REQ-2399: a full Redis takes no write mark, which says nothing of the table's size."""
    worker = _worker(RedisMarks(None))
    make = worker._marks.before_reading

    async def full(*_args):
        return None

    monkeypatch.setattr(worker._marks, "before_reading", full)
    await worker.promote_on_read(source, REGIONS)
    assert not worker.is_hot(REGIONS)
    monkeypatch.setattr(worker._marks, "before_reading", make)
    await worker.promote_on_read(source, REGIONS)
    assert await _names(worker, source) == ["north"]


async def test_a_table_is_promoted_again_once_the_model_stamp_moved(
    model, source, marks, background
):
    """The stamp empties the hot tier."""
    worker = _worker(marks)
    await worker.promote_on_read(source, REGIONS)
    state = SimpleNamespace(
        tables=[
            {
                "id": REGIONS,
                "source_id": "pg",
                "schema_name": "public",
                "table_name": "regions",
                "columns": [],
            }
        ],
        hot_manager=worker,
        federation_engine=source,
        source_types={"pg": "postgresql"},
        replica_routes=ReplicaRoutes(),
    )
    model.stamp = 8
    assert await _names(worker, source) is None
    read = sqlglot.parse_one("SELECT * FROM pg.public.regions", read="postgres")
    materialization.promote_on_read(state, read, (REGIONS, ELSEWHERE), by_engine=True)
    await settled(background)
    assert await _names(worker, source) == ["north"]


@pytest.mark.parametrize(
    ("url", "regions", "kept_in"),
    [
        ("redis://shared", (), RedisMarks),
        ("redis://shared", ("eu",), RedisMarks),
        ("redis://eu", ("eu", "us"), ControlPlaneMarks),
        (None, (), ControlPlaneMarks),
        (None, ("eu", "us"), ControlPlaneMarks),
    ],
)
def test_the_marks_are_kept_where_every_worker_of_every_region_reads_them(
    monkeypatch, url, regions, kept_in
):
    """Each region has its own Redis: a mark moved in one is not read in another."""
    monkeypatch.setattr("provisa.core.redis_location.redis_url", lambda: url)
    monkeypatch.setattr("provisa.core.process_region.platform_regions", lambda: regions)
    assert type(shared_marks()) is kept_in
