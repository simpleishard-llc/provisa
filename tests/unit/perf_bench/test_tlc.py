# Copyright (c) 2026 Kenneth Stott
# Canary: b4ab141d-c816-48b6-b583-60cb17ffdcad
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The TLC loader's pieces that need no database (REQ-2396): the pinned files, their checksums,
the download refusal, the trip table the loader builds and the DDL. The load itself, into a real
PostgreSQL, is tested in tests/integration/test_bench_competitors_tlc_e2e.py."""

# Requirements: REQ-2396

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import httpx
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import tlc  # noqa: E402


def test_every_download_is_pinned_by_url_and_checksum() -> None:
    for pinned in (tlc.ZONES_FILE, *tlc.TRIP_FILES):
        assert pinned.url.startswith("https://d37ci6vzurychx.cloudfront.net/"), pinned.name
        assert pinned.url.endswith(pinned.name)
        assert len(pinned.sha256) == 64 and int(pinned.sha256, 16) >= 0
        assert pinned.rows > 0
    assert len({f.sha256 for f in tlc.TRIP_FILES}) == len(tlc.TRIP_FILES)
    assert sum(f.rows for f in tlc.TRIP_FILES) > 20_000_000


def test_select_files_keeps_the_pinned_order_and_refuses_an_unpinned_month() -> None:
    assert [f.name for f in tlc.select_files(["2024-02", "2024-01"])] == [
        "yellow_tripdata_2024-01.parquet",
        "yellow_tripdata_2024-02.parquet",
    ]
    assert tlc.select_files(None) == tlc.TRIP_FILES
    with pytest.raises(ValueError, match="2023-12"):
        tlc.select_files(["2023-12"])


def _pinned(data: bytes, name: str = "f.csv") -> tlc.PinnedFile:
    return tlc.PinnedFile(name, f"https://example.test/{name}", hashlib.sha256(data).hexdigest(), 1)


def _client(data: bytes, calls: list[str]) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, content=data)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_download_keeps_a_file_with_the_pinned_checksum(tmp_path: Path) -> None:
    data, calls = b"a,b\n1,2\n", []
    pinned = _pinned(data)
    with _client(data, calls) as client:
        path = tlc.download(pinned, tmp_path, client)
        assert path.read_bytes() == data
        tlc.download(pinned, tmp_path, client)
    assert len(calls) == 1  # the second call found the pinned bytes in the cache


def test_download_refuses_other_bytes_and_leaves_nothing(tmp_path: Path) -> None:
    pinned = _pinned(b"the pinned bytes")
    with _client(b"changed upstream", []) as client:
        with pytest.raises(tlc.ChecksumMismatch):
            tlc.download(pinned, tmp_path, client)
    assert list(tmp_path.iterdir()) == []


def test_download_replaces_a_cached_file_that_is_not_the_pinned_one(tmp_path: Path) -> None:
    data, calls = b"right", []
    pinned = _pinned(data)
    (tmp_path / pinned.name).write_bytes(b"corrupt")
    with _client(data, calls) as client:
        assert tlc.download(pinned, tmp_path, client).read_bytes() == data
    assert len(calls) == 1


def _trips_parquet(path: Path, rows: int, nan: bool = False) -> None:
    columns = {}
    for c in tlc.TRIP_COLUMNS:
        if c.parquet is None:
            continue
        if c.pg_type == "timestamp":
            columns[c.parquet] = pa.array([0] * rows, pa.timestamp("us"))
        elif c.pg_type == "text":
            columns[c.parquet] = pa.array(["N"] * rows)
        elif c.pg_type.startswith("numeric"):
            columns[c.parquet] = pa.array([float("nan") if nan else 1.5] * rows, pa.float64())
        else:
            columns[c.parquet] = pa.array([None] + [7] * (rows - 1), pa.int64())
    pq.write_table(pa.table(columns), path)


def test_trip_ids_count_from_the_given_id_across_batches_and_stop_at_the_limit(
    tmp_path: Path,
) -> None:
    path = tmp_path / "t.parquet"
    _trips_parquet(path, 10)
    tables = list(tlc.trip_batches(path, first_id=101, limit=4))
    assert sum(t.num_rows for t in tables) == 4
    table = pa.concat_tables(tables)
    assert table.column_names == [c.name for c in tlc.TRIP_COLUMNS]
    assert table["trip_id"].to_pylist() == [101, 102, 103, 104]
    assert table["passenger_count"].to_pylist()[0] is None  # a null stays a null


def test_a_nan_in_a_number_column_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "t.parquet"
    _trips_parquet(path, 3, nan=True)
    with pytest.raises(ValueError, match="NaN"):
        list(tlc.trip_batches(path, 1, None))


def test_the_ddl_creates_both_tables_with_every_column() -> None:
    sql = tlc.ddl()
    assert "DROP TABLE IF EXISTS taxi_trips, taxi_zones" in sql
    for c in (*tlc.ZONE_COLUMNS, *tlc.TRIP_COLUMNS):
        assert f"{c.name} {c.pg_type}" in sql
    assert tlc.TRIP_ZONE in [c.name for c in tlc.TRIP_COLUMNS]
