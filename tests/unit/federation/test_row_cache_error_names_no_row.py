# Copyright (c) 2026 Kenneth Stott
# Canary: 3f0a4c51-6d0e-4b0e-9a53-5f7c5d0c2b1e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An error met as a row-level table's fetched rows are put in its row cache names no value of a row
(REQ-2087): no rule of the reader has read them. The store is a real SQLite file, and the value is
text in a date's column."""

# Requirements: REQ-2087, REQ-1865, REQ-1915

from __future__ import annotations

import traceback
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pyarrow as pa
import pytest
import sqlglot

from provisa.compiler.pk_bounds import FilterBound, PkBound
from provisa.federation import query_residency, row_filter
from tests.unit.federation.test_ensure_rows_resident import (  # noqa: F401  # fixtures
    _FakeEngine,
    _FakeLoader,
    _source,
    patched_registry,
    sqlite_dsn,
)
from tests.unit.federation.test_row_filter import _Pools

_TEXT = "zqsecret"
_AT = datetime(2026, 10, 5, 12, tzinfo=UTC)
_COLUMNS = [("id", "integer"), ("status", "date")]
_ROWS = [{"id": 1, "status": _TEXT}]
_WHERE = sqlglot.parse_one('"id" > 0', read="postgres")


def _names_no_value(raised: BaseException) -> None:
    assert _TEXT not in "".join(traceback.format_exception(raised))
    led: BaseException | None = raised
    while led is not None:
        assert _TEXT not in repr(led) and _TEXT not in repr(vars(led))
        led = led.__cause__ or led.__context__


@pytest.fixture
async def cached(sqlite_dsn):  # noqa: F811
    """The engine, its state, and the row cache table ``main.orders`` in its store."""
    engine = _FakeEngine(sqlite_dsn)
    state = SimpleNamespace(
        federation_engine=engine, source_pools=_Pools(), source_dialects={"pg1": "postgres"}
    )
    table = await query_residency._ensure_row_cache_table(
        engine, engine.engine.backend, state, "main", "orders", _COLUMNS
    )
    return engine, engine.engine.backend, state, table


async def test_rows_fetched_by_key_that_do_not_land_name_no_value(cached):
    engine, backend, state, table = cached
    with pytest.raises(Exception) as raised:
        await query_residency._land_row_cache(
            engine, backend, state, "main", "orders", table, ["id"], _COLUMNS, _ROWS, 60, _AT
        )
    _names_no_value(raised.value)


async def test_an_upsert_of_fetched_rows_that_fails_names_no_value(cached, sqlite_dsn):  # noqa: F811
    from provisa.federation import store_writer

    table = cached[-1]
    async with store_writer.store_connection(sqlite_dsn) as conn:
        with pytest.raises(Exception) as raised:
            await query_residency._land_unless_newer(
                conn, table, ["id"], _ROWS, fetched_at=_AT, reap_horizon=60
            )
    _names_no_value(raised.value)


async def test_rows_of_a_filter_that_do_not_land_name_no_value(cached, tmp_path):
    engine, backend, state, table = cached
    path = str(tmp_path / "spool.arrow")
    batch = pa.RecordBatch.from_pylist(_ROWS)
    with pa.ipc.new_file(path, batch.schema) as writer:
        writer.write_batch(batch)
    with pytest.raises(Exception) as raised:
        await row_filter.replace_filtered_rows(
            state,
            backend,
            engine,
            schema="main",
            table="orders",
            cache_table=table,
            columns=_COLUMNS,
            pk_columns=["id"],
            where=_WHERE,
            spool_path=path,
            refetched=[],
            asked=[],
            fetched_at=_AT,
            reap=60,
        )
    _names_no_value(raised.value)


async def test_rows_of_a_join_that_do_not_land_name_no_value():
    async def land(_refetched: list[Any], _asked: list[Any]) -> list[Any]:
        pa.array([1, _TEXT])
        return []

    with pytest.raises(pa.ArrowInvalid) as raised:
        await query_residency.land_whole(
            SimpleNamespace(), None, _source(), None, ["id"], land, asked=[]
        )
    _names_no_value(raised.value)


async def test_rows_fetched_as_arrow_of_two_types_name_no_value(monkeypatch):
    from provisa.events.source_loader import SourceRowLoader

    async def load_keys(*_args: Any, **_kwargs: Any) -> list[dict]:
        return [{"id": 1}, {"id": _TEXT}]

    loader = SourceRowLoader(SimpleNamespace())  # type: ignore[arg-type]
    monkeypatch.setattr(loader, "load_keys", load_keys)
    with pytest.raises(pa.ArrowInvalid) as raised:
        await loader.load_keys_arrow(_source(), None, ["id"], [(1,)])
    _names_no_value(raised.value)


def _registered(registry: Any, rows: dict[tuple, dict]) -> None:
    from provisa.core.models import Column, Table

    registry.table = Table(
        source_id="pg1",
        domain_id="dom1",
        schema_name="public",
        table_name="orders",
        columns=[
            Column(name="id", visible_to=["public"], data_type="integer", is_primary_key=True),
            Column(name="status", visible_to=["public"], data_type="date"),
        ],
        row_materialize=True,
        cache_ttl=60,
    )
    registry.source = _source()
    registry.loader = _FakeLoader(rows)


async def test_a_read_by_key_whose_rows_do_not_land_names_no_value(cached, patched_registry):  # noqa: F811
    _registered(patched_registry, {(1,): _ROWS[0]})
    bound = PkBound("pg1", "public", "orders", ("id",), ((1,),))
    with pytest.raises(Exception) as raised:
        await query_residency.ensure_rows_resident(cached[2], [bound], reader_role=None)
    assert patched_registry.loader.calls == [[(1,)]]
    _names_no_value(raised.value)


@pytest.mark.parametrize("value", [_TEXT, [_TEXT], {"a": _TEXT}])
@pytest.mark.parametrize("held", ["read", "landed"])
async def test_a_read_by_a_filter_whose_rows_fail_names_no_value(
    cached,
    patched_registry,  # noqa: F811
    monkeypatch,
    held,
    value,
):
    """A batch of the source that is not of its columns' types, and one that the store refuses."""
    _registered(patched_registry, {})
    read: list[int] = []

    class Reader:
        def __init__(self, _open_stream: Any, _columns: Any) -> None:
            pass

        async def batches(self, _batch_rows: int) -> Any:
            read.append(1)
            types = [pa.int32(), pa.date32()] if held == "read" else None
            if types is None:
                yield pa.RecordBatch.from_pylist([{"id": 1, "status": str(value)}])
                return
            yield pa.RecordBatch.from_arrays(
                [pa.array([1], types[0]), pa.array([value], types[1])], names=["id", "status"]
            )

    monkeypatch.setattr("provisa.federation.replica_source.DirectTableSource", Reader)
    bound = FilterBound("pg1", "public", "orders", ("id",), _WHERE)
    with pytest.raises(Exception) as raised:
        await row_filter.ensure_filtered_rows_resident(cached[2], [bound], reader_role=None)
    assert read
    _names_no_value(raised.value)
