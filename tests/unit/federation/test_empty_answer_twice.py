# Copyright (c) 2026 Kenneth Stott
# Canary: 4eafb1ae-5954-4d9d-93b5-f7940e111549
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-926, amended 2026-12-12: an empty answer is believed the second time.

A source that answers a refresh without an error and with no rows, while its copy holds some, does
not empty the copy at once: the copy is kept and the refresh says so. The next refresh answered
with no rows empties it; one with rows in between starts the count again; an operator's refresh
believes the first; a read that fails never counts. The same for a whole copy and for a delta.

Each refresh runs as the runner runs it: the record read from a real control plane, the rule
asked (``replica_state.believes_no_rows``), the copy built into a real DuckDB store from a real
DuckDB source, and the outcome recorded with ``record_completed`` or ``record_failed``. Every
refresh reads the record afresh on its own connection, as a worker after a restart does."""

# Requirements: REQ-926

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import duckdb
import pytest

from provisa.core.ir_arrow import arrow_schema, rows_to_batch
from provisa.core.models import DeltaConfig
from provisa.executor.result import QueryResult
from provisa.federation import delta, replica_state, store_writer
from provisa.federation.data_replicator import (
    SOURCE_ANSWERED_NO_ROWS,
    BuildOutcome,
    EngineCaps,
    GroupPart,
    ReplicaGroupJob,
    SourceCaps,
    SourceRead,
    data_replicator,
    kept_on_no_rows,
)
from provisa.federation.key_compare import SourceAnsweredNoRows
from provisa.federation.materialize_broker import get_broker
from provisa.federation.replica_address import replica_schema
from provisa.federation.replica_source import CursorSource
from provisa.federation.replica_target import DuckDBStoreTarget
from tests.bound_statements import Binds

KEY = ("src", "main", "orders")
STORE = "store-a"
SCHEMA = replica_schema("o1")
TABLE = "src__main__orders"
COLUMNS = [("id", "integer"), ("note", "text"), ("updated_at", "integer")]
ROWS = [(1, "a", 1), (2, "b", 2), (3, "c", 3)]


class _Source:
    """A DuckDB table the copy is made from. ``fail`` makes every read of it fail."""

    def __init__(self, *rows: tuple) -> None:
        self.con = duckdb.connect(":memory:")
        self.con.execute("CREATE TABLE orders (id INTEGER, note TEXT, updated_at INTEGER)")
        self.fill(*rows)
        self.fail = False

    def fill(self, *rows: tuple) -> None:
        for row in rows:
            self.con.execute(f"INSERT INTO orders VALUES {row!r}")

    def empty(self) -> None:
        self.con.execute("DELETE FROM orders")

    def rows(self) -> list[tuple]:
        if self.fail:
            raise ConnectionError("the source is down")
        return self.con.execute("SELECT * FROM orders ORDER BY id").fetchall()

    async def execute_native(self, _pools: Any, _source_id: str, statement: Any) -> QueryResult:
        if self.fail:
            raise ConnectionError("the source is down")
        done = self.con.execute(statement.text, statement.values or None)
        return QueryResult(rows=done.fetchall(), column_names=[d[0] for d in done.description])


class _ReadsStore:
    caps = EngineCaps(False, frozenset())

    async def copy(self, prior_hash, *, keep_if_empty):
        raise AssertionError("this engine copies nothing")

    async def after_swap(self):
        return None


async def _noop(_copied: int) -> None:
    return None


class _Replica:
    """One table's copy and its record, refreshed as the runner refreshes it."""

    def __init__(self, db: Any, source: _Source, tmp_path: Any) -> None:
        self.db, self.source = db, source
        self.path = str(tmp_path / "store.duckdb")

    async def record(self) -> replica_state.ReplicaRecord:
        async with self.db.acquire() as conn:
            record = await replica_state.read(conn, KEY)
        assert record is not None
        return record

    async def refresh(self, *, operator: bool = False) -> BuildOutcome | None:
        """One refresh: requested by an operator, or one that falls due (no request). None when
        it failed."""
        async with self.db.acquire() as conn:
            if operator:
                assert await replica_state.request_build(conn, KEY, replica_state.REASON_OPERATOR)
            record = await replica_state.read(conn, KEY)
        believed = replica_state.believes_no_rows(record, STORE)
        try:
            outcome = await self.build(record, keep_if_empty=not believed)
        except ConnectionError as down:
            async with self.db.acquire() as conn:
                await replica_state.record_failed(conn, KEY, error=str(down), now=datetime.now(UTC))
            return None
        async with self.db.acquire() as conn:
            await replica_state.record_completed(
                conn,
                KEY,
                rows_copied=outcome.rows_copied,
                method=outcome.method,
                content_hash=outcome.content_hash,
                store=STORE,
                next_refresh_at=None,
                now=datetime.now(UTC) + timedelta(microseconds=1),
                definition_hash="definition",
                built_columns=[list(c) for c in COLUMNS],
                notes=outcome.notes,
                source_token=outcome.source_token,
                kept_for_good=False,
            )
        return outcome

    async def build(self, record: Any, *, keep_if_empty: bool) -> BuildOutcome:
        raise NotImplementedError

    async def held(self) -> list[tuple]:
        raise NotImplementedError


class _WholeCopy(_Replica):
    """Copied whole each time, streamed into a build table and swapped in."""

    async def build(self, record: Any, *, keep_if_empty: bool) -> BuildOutcome:
        names = [name for name, _ in COLUMNS]

        async def batches(_batch_rows: int):
            yield [dict(zip(names, row, strict=True)) for row in self.source.rows()]

        target = DuckDBStoreTarget(
            get_broker(self.path), schema=SCHEMA, table=TABLE, columns=COLUMNS
        )
        job = data_replicator(
            CursorSource(batches, COLUMNS),
            target,
            _ReadsStore(),
            batch_rows=100,
            prior_hash=record.content_hash if record is not None else None,
            keep_if_empty=keep_if_empty,
        )
        return await job.run(_noop)

    async def held(self) -> list[tuple]:
        con = duckdb.connect(self.path, read_only=True)
        try:
            return con.execute(f'SELECT * FROM "{SCHEMA}"."{TABLE}" ORDER BY id').fetchall()
        finally:
            con.close()


class _Delta(_Replica):
    """Refreshed by its delta past the stored cursor; copied whole when it has none."""

    @property
    def dsn(self) -> str:
        return f"duckdb:///{self.path}"

    async def build(self, record: Any, *, keep_if_empty: bool) -> BuildOutcome:
        if record is None or record.delta_cursor is None:
            return await self._whole(keep_if_empty=keep_if_empty)
        table = SimpleNamespace(
            table_name="orders",
            schema_name="main",
            delta=DeltaConfig(),
            landing_filter=None,
            watermark_column="updated_at",
        )
        try:
            applied, cursor = await delta.apply_sql_delta(
                SimpleNamespace(source_pools=Binds("duckdb")),
                self.source,
                SimpleNamespace(id="src"),
                table,
                SimpleNamespace(columns=COLUMNS, pk_columns=["id"]),
                SimpleNamespace(schema=SCHEMA, table=TABLE),
                json.loads(record.delta_cursor),
                self.dsn,
                believe_no_rows=not keep_if_empty,
            )
        except SourceAnsweredNoRows:
            return kept_on_no_rows(replica_state.DELTA_METHOD)
        async with self.db.acquire() as conn:
            await replica_state.record_delta_applied(conn, KEY, cursor=cursor)
        return BuildOutcome(rows_copied=applied, method=replica_state.DELTA_METHOD)

    async def _whole(self, *, keep_if_empty: bool) -> BuildOutcome:
        rows = self.source.rows()
        if not rows and keep_if_empty:
            return kept_on_no_rows("stream_batches")
        names = [name for name, _ in COLUMNS]
        await store_writer.land(
            self.dsn,
            schema=SCHEMA,
            table=TABLE,
            columns=COLUMNS,
            rows=[dict(zip(names, r, strict=True)) for r in rows],
            pk_columns=["id"],
            shape="replace",
        )
        async with self.db.acquire() as conn:
            await replica_state.record_whole_rebuild(
                conn,
                KEY,
                skipped=delta.SKIP_FIRST_BUILD,
                cursor=max((r[2] for r in rows), default=None),
            )
        return BuildOutcome(rows_copied=len(rows), method="stream_batches")

    async def held(self) -> list[tuple]:
        async with store_writer.store_connection(self.dsn) as conn:
            return sorted(tuple(r) for r in await conn.fetch(f'SELECT * FROM "{SCHEMA}"."{TABLE}"'))


@pytest.fixture(params=[_WholeCopy, _Delta], ids=["whole_copy", "delta"])
async def replica(request, control_plane, tmp_path, monkeypatch) -> _Replica:
    async def rows_changed(_state, _key, _rows):
        return None

    monkeypatch.setattr("provisa.vector.text_runtime.rows_changed", rows_changed)
    db = control_plane.org()
    async with db.acquire() as conn:
        await replica_state.request_build(conn, KEY, replica_state.REASON_MODEL)
    made = request.param(db, _Source(*ROWS), tmp_path)
    assert await made.refresh() is not None  # the first build
    assert await made.held() == ROWS
    return made


def _noted(record: replica_state.ReplicaRecord) -> bool:
    return [n["code"] for n in record.build_notes] == [SOURCE_ANSWERED_NO_ROWS]


async def test_the_first_empty_answer_keeps_the_copy_and_says_so(replica):
    before = await replica.record()
    replica.source.empty()
    outcome = await replica.refresh()
    assert outcome is not None and outcome.no_rows_kept and outcome.changed is False
    assert await replica.held() == ROWS
    after = await replica.record()
    assert _noted(after) and after.build_state == replica_state.IDLE
    # The copy that stands is still described by what it was built from.
    assert (after.content_hash, after.completed_rows, after.delta_cursor) == (
        before.content_hash,
        before.completed_rows,
        before.delta_cursor,
    )


async def test_the_second_empty_answer_in_a_row_empties_the_copy(replica):
    replica.source.empty()
    await replica.refresh()
    outcome = await replica.refresh()
    assert outcome is not None and not outcome.no_rows_kept
    assert await replica.held() == []
    record = await replica.record()
    assert record.build_notes == [] and record.delta_cursor is None


async def test_an_answer_with_rows_in_between_starts_the_count_again(replica):
    replica.source.empty()
    await replica.refresh()
    replica.source.fill((4, "d", 4))
    assert not (await replica.refresh()).no_rows_kept
    assert await replica.held() == [(4, "d", 4)]
    replica.source.empty()
    assert (await replica.refresh()).no_rows_kept
    assert await replica.held() == [(4, "d", 4)]


async def test_a_failed_read_never_counts_as_an_empty_answer(replica):
    replica.source.empty()
    replica.source.fail = True
    assert await replica.refresh() is None
    assert await replica.refresh() is None
    assert await replica.held() == ROWS  # two failures empty nothing
    replica.source.fail = False
    assert (await replica.refresh()).no_rows_kept  # the first empty answer
    assert await replica.held() == ROWS


async def test_a_failure_between_two_empty_answers_does_not_start_the_count_again(replica):
    replica.source.empty()
    await replica.refresh()
    replica.source.fail = True
    assert await replica.refresh() is None
    assert _noted(await replica.record())
    replica.source.fail = False
    await replica.refresh()
    assert await replica.held() == []


async def test_an_operators_refresh_believes_the_first_empty_answer(replica):
    replica.source.empty()
    outcome = await replica.refresh(operator=True)
    assert outcome is not None and not outcome.no_rows_kept
    assert await replica.held() == []


async def test_a_refresh_due_after_an_operators_is_not_taken_for_the_operators(replica):
    """The operator's reason stays on the record after its build: a refresh that falls due later
    keeps the copy on the first empty answer."""
    assert not (await replica.refresh(operator=True)).no_rows_kept
    assert (await replica.record()).requested_reason == replica_state.REASON_OPERATOR
    replica.source.empty()
    assert (await replica.refresh()).no_rows_kept
    assert await replica.held() == ROWS


async def test_a_copy_emptied_is_filled_again_from_rows_older_than_its_cursor(replica):
    replica.source.empty()
    await replica.refresh()
    await replica.refresh()
    replica.source.fill((1, "back", 1))
    await replica.refresh()
    assert await replica.held() == [(1, "back", 1)]


async def test_a_source_that_answers_no_rows_to_an_empty_copy_has_nothing_kept(replica):
    replica.source.empty()
    await replica.refresh(operator=True)
    outcome = await replica.refresh()
    assert outcome is not None and not outcome.no_rows_kept
    assert (await replica.record()).build_notes == []


async def test_a_whole_copy_empty_answer_then_a_delta_one_empties_it(
    control_plane, tmp_path, monkeypatch
):
    """The count is the table's, whichever path answered: a whole copy's kept empty answer and the
    delta's that follows it are two in a row."""

    async def rows_changed(_state, _key, _rows):
        return None

    monkeypatch.setattr("provisa.vector.text_runtime.rows_changed", rows_changed)
    db = control_plane.org()
    async with db.acquire() as conn:
        await replica_state.request_build(conn, KEY, replica_state.REASON_MODEL)
    source = _Source(*ROWS)
    as_delta = _Delta(db, source, tmp_path)
    await as_delta.refresh()  # the first build: whole, with a cursor
    assert await as_delta.held() == ROWS
    # A whole rebuild of it (its rebuild interval, say) is answered with no rows: kept.
    source.empty()
    async with db.acquire() as conn:
        record = await replica_state.read(conn, KEY)
    assert not replica_state.believes_no_rows(record, STORE)
    kept = kept_on_no_rows("stream_batches")
    async with db.acquire() as conn:
        await replica_state.record_completed(
            conn,
            KEY,
            rows_copied=0,
            method=kept.method,
            content_hash=None,
            store=STORE,
            next_refresh_at=None,
            now=datetime.now(UTC) + timedelta(seconds=1),
            notes=kept.notes,
            kept_for_good=False,
        )
    assert await as_delta.held() == ROWS
    # The delta that follows is the second empty answer in a row.
    assert not (await as_delta.refresh()).no_rows_kept
    assert await as_delta.held() == []


def test_the_rule_believes_an_empty_answer_when_there_is_no_copy_to_keep():
    assert replica_state.believes_no_rows(None, STORE)
    built_elsewhere = replica_state.ReplicaRecord(
        **{
            **{f: None for f in replica_state.ReplicaRecord.__dataclass_fields__},
            "key": KEY,
            "build_state": replica_state.IDLE,
            "completed_at": datetime.now(UTC),
            "built_store": "another-store",
            "build_notes": [],
            "failed_attempts": 0,
        }
    )
    assert replica_state.believes_no_rows(built_elsewhere, STORE)


# -- a group build: several tables from one read, each judged on its own ------------------------


class _GroupSource:
    caps = SourceCaps(frozenset({SourceRead.CURSOR}))

    def __init__(self, given: dict[str, list[dict]]) -> None:
        self._given = given

    async def batches(self, _batch_rows: int):
        for table, rows in self._given.items():
            if rows:
                yield table, rows_to_batch(rows, COLUMNS, arrow_schema(COLUMNS))


async def test_a_group_read_that_gives_one_table_no_rows_keeps_that_tables_copy(tmp_path):
    path = str(tmp_path / "store.duckdb")
    broker = get_broker(path)
    names = [name for name, _ in COLUMNS]
    rows = [dict(zip(names, r, strict=True)) for r in ROWS]

    def part(table: str, keep: bool) -> GroupPart:
        target = DuckDBStoreTarget(broker, schema=SCHEMA, table=table, columns=COLUMNS)
        return GroupPart(target, _ReadsStore(), keep_if_empty=keep)

    await ReplicaGroupJob(
        _GroupSource({"a": rows, "b": rows}),
        {"a": part("a", False), "b": part("b", False)},
        batch_rows=100,
    ).run(lambda _t, _n: _noop(0))
    built = await ReplicaGroupJob(
        _GroupSource({"a": rows, "b": []}),
        {"a": part("a", True), "b": part("b", True)},
        batch_rows=100,
    ).run(lambda _t, _n: _noop(0))
    assert not built["a"].no_rows_kept and built["b"].no_rows_kept
    assert _counts(path) == {"a": 3, "b": 3}
    emptied = await ReplicaGroupJob(
        _GroupSource({"a": rows, "b": []}),
        {"a": part("a", False), "b": part("b", False)},
        batch_rows=100,
    ).run(lambda _t, _n: _noop(0))
    assert not emptied["b"].no_rows_kept
    assert _counts(path) == {"a": 3, "b": 0}


def _counts(path: str) -> dict[str, int]:
    con = duckdb.connect(path, read_only=True)
    try:
        return {
            t: con.execute(f'SELECT count(*) FROM "{SCHEMA}"."{t}"').fetchone()[0]
            for t in ("a", "b")
        }
    finally:
        con.close()


async def test_a_group_read_that_kept_a_table_keeps_where_it_reached_for_none(tmp_path):
    """REQ-926: the next read must give the kept table's rows again, not the changes since."""
    broker = get_broker(str(tmp_path / "store.duckdb"))
    names = [name for name, _ in COLUMNS]
    rows = [dict(zip(names, r, strict=True)) for r in ROWS]

    async def committed() -> None:
        return None

    def part(table: str, keep: bool) -> GroupPart:
        target = DuckDBStoreTarget(broker, schema=SCHEMA, table=table, columns=COLUMNS)
        return GroupPart(target, _ReadsStore(), keep_if_empty=keep)

    async def progress(_table: str, _copied: int) -> None:
        return None

    for keep, expected in ((False, committed), (True, None)):
        read = _GroupSource({"a": rows, "b": [] if keep else rows})
        read.committed = committed
        built = await ReplicaGroupJob(
            read, {"a": part("a", keep), "b": part("b", keep)}, batch_rows=100
        ).run(progress)
        assert {t: o.committed for t, o in built.items()} == {"a": expected, "b": expected}
