# Copyright (c) 2026 Kenneth Stott
# Canary: 62f6c4c3-ddb7-456d-99f0-862c9eeb58f6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The competitor comparison's data (REQ-2396): the NYC Taxi and Limousine Commission yellow-cab trip
records and the taxi-zone lookup, downloaded from the TLC site at bench setup and loaded into the
bench PostgreSQL database as ``taxi_zones`` and ``taxi_trips``. A trip's pickup zone is its
``pickup_zone_id``, so a zone has many trips. Nothing is generated.

The files are pinned: each has its URL, SHA-256 and row count here, and a download whose checksum
differs is refused, so every bench run reads the same bytes. ``trip_id`` is the row's position in the
pinned list (1 for the first row of the first file), so any prefix of the data has the same ids.

Usage (the DSN names the bench PostgreSQL database; the cache directory keeps the downloads)::

    python tlc.py load --dsn postgresql://provisa:provisa@127.0.0.1:25632/provisa_bench \\
        --cache-dir ~/.cache/provisa-bench-tlc [--files 2024-01 2024-02]
"""

from __future__ import annotations

import argparse
import hashlib
import io
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import psycopg2
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as pacsv
import pyarrow.parquet as pq

TLC_HOST = "https://d37ci6vzurychx.cloudfront.net"
BATCH_ROWS = 500_000

ZONES_TABLE = "taxi_zones"
TRIPS_TABLE = "taxi_trips"
ZONE_KEY = "location_id"
TRIP_KEY = "trip_id"
TRIP_ZONE = "pickup_zone_id"


@dataclass(frozen=True)
class PinnedFile:
    name: str
    url: str
    sha256: str
    rows: int


ZONES_FILE = PinnedFile(
    "taxi_zone_lookup.csv",
    f"{TLC_HOST}/misc/taxi_zone_lookup.csv",
    "1a99e105092230f8620f301edcca7f80d3080642ff404d28ed957d3fa222c8ed",
    265,
)


def _trip_file(month: str, sha256: str, rows: int) -> PinnedFile:
    name = f"yellow_tripdata_{month}.parquet"
    return PinnedFile(name, f"{TLC_HOST}/trip-data/{name}", sha256, rows)


# Six months of 2024: about 20 million trips, enough for the limits probe to pass a gigabyte response.
TRIP_FILES = (
    _trip_file(
        "2024-01", "c4d59da7bbc8abaeeeb1727947ee93d9891a71acb42854bd80db1571b2030510", 2_964_624
    ),
    _trip_file(
        "2024-02", "c76c43c18c6c6664080dd920baab4928988d5786a6b65980792ca7cd796f9f20", 3_007_526
    ),
    _trip_file(
        "2024-03", "2d4cdc8fb96726cdd3803b13b02d2e61e71d45720aff0ebc693a8bdd1f249823", 3_582_628
    ),
    _trip_file(
        "2024-04", "ce37f736c7cf9e92164c850ef2b502a8f7bb590fc1804b6edbcb80293da01b89", 3_514_289
    ),
    _trip_file(
        "2024-05", "1974230be2b5a3ea92e47b5eb77f32dbf1de896d81ad8df4ab6faba52749ad23", 3_723_833
    ),
    _trip_file(
        "2024-06", "677cf14c8347f745b583f012fbdba072334c6c4efa17bfd6a64369f2ba30329c", 3_539_193
    ),
    # 2024-07 to 2024-09: the limits probe asks for a flat trips list past 2 GiB of GraphQL JSON,
    # more rows than the first six months hold at some products' bytes a row.
    _trip_file(
        "2024-07", "af12d6b04daeb78550799ae99933d495b27d715b6dbb0fad9bb750a4537d3070", 3_076_903
    ),
    _trip_file(
        "2024-08", "7315643dd16bafc03e27d9903edbfd35404c2550a695d0da0a3e73852d940cfb", 2_979_183
    ),
    _trip_file(
        "2024-09", "2f42e4a383a6635de803001462848d0aee2b47f6ce899126805d2d05361fb843", 3_633_030
    ),
)


@dataclass(frozen=True)
class Column:
    """One column: its PostgreSQL type, its name in the TLC parquet file (None for a column the
    loader makes) and the data type the Provisa config declares for it."""

    name: str
    pg_type: str
    parquet: str | None
    provisa_type: str


ZONE_COLUMNS = (
    Column(ZONE_KEY, "integer", None, "integer"),
    Column("borough", "text", None, "varchar"),
    Column("zone", "text", None, "varchar"),
    Column("service_zone", "text", None, "varchar"),
)

_MONEY = "numeric(10,2)"
TRIP_COLUMNS = (
    Column(TRIP_KEY, "integer", None, "integer"),
    Column("vendor_id", "integer", "VendorID", "integer"),
    Column("pickup_datetime", "timestamp", "tpep_pickup_datetime", "timestamp"),
    Column("dropoff_datetime", "timestamp", "tpep_dropoff_datetime", "timestamp"),
    Column("passenger_count", "integer", "passenger_count", "integer"),
    Column("trip_distance", _MONEY, "trip_distance", _MONEY),
    Column("ratecode_id", "integer", "RatecodeID", "integer"),
    Column("store_and_fwd_flag", "text", "store_and_fwd_flag", "varchar"),
    Column(TRIP_ZONE, "integer", "PULocationID", "integer"),
    Column("dropoff_zone_id", "integer", "DOLocationID", "integer"),
    Column("payment_type", "integer", "payment_type", "integer"),
    Column("fare_amount", _MONEY, "fare_amount", _MONEY),
    Column("extra", _MONEY, "extra", _MONEY),
    Column("mta_tax", _MONEY, "mta_tax", _MONEY),
    Column("tip_amount", _MONEY, "tip_amount", _MONEY),
    Column("tolls_amount", _MONEY, "tolls_amount", _MONEY),
    Column("improvement_surcharge", _MONEY, "improvement_surcharge", _MONEY),
    Column("total_amount", _MONEY, "total_amount", _MONEY),
    Column("congestion_surcharge", _MONEY, "congestion_surcharge", _MONEY),
    Column("airport_fee", _MONEY, "Airport_fee", _MONEY),
)


class ChecksumMismatch(RuntimeError):
    """A download is not the pinned file."""


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def download(pinned: PinnedFile, cache_dir: Path, client: httpx.Client) -> Path:
    """The pinned file in ``cache_dir``: kept as it is when it already has the pinned checksum,
    otherwise downloaded. A download with another checksum is deleted and refused."""
    path = cache_dir / pinned.name
    if path.exists() and sha256_of(path) == pinned.sha256:
        return path
    cache_dir.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(path.suffix + ".part")
    with client.stream("GET", pinned.url, follow_redirects=True) as resp:
        resp.raise_for_status()
        with part.open("wb") as f:
            for block in resp.iter_bytes(1 << 20):
                f.write(block)
    got = sha256_of(part)
    if got != pinned.sha256:
        part.unlink()
        raise ChecksumMismatch(f"{pinned.url}: sha256 {got}, pinned {pinned.sha256}")
    part.replace(path)
    return path


def select_files(months: Sequence[str] | None) -> tuple[PinnedFile, ...]:
    """The pinned trip files for the named months (``2024-01``), in the pinned order; all of them
    when none is named. A month that is not pinned is refused."""
    if months is None:
        return TRIP_FILES
    by_month = {
        f.name.removeprefix("yellow_tripdata_").removesuffix(".parquet"): f for f in TRIP_FILES
    }
    unknown = [m for m in months if m not in by_month]
    if unknown:
        raise ValueError(f"not pinned: {unknown}; pinned months: {sorted(by_month)}")
    return tuple(f for m, f in by_month.items() if m in months)


def ddl() -> str:
    def table(name: str, columns: Sequence[Column]) -> str:
        body = ", ".join(f"{c.name} {c.pg_type}" for c in columns)
        return f"CREATE TABLE {name} ({body})"

    return "; ".join(
        (
            f"DROP TABLE IF EXISTS {TRIPS_TABLE}, {ZONES_TABLE}",
            table(ZONES_TABLE, ZONE_COLUMNS),
            table(TRIPS_TABLE, TRIP_COLUMNS),
        )
    )


def trip_batches(path: Path, first_id: int, limit: int | None) -> Iterator[pa.Table]:
    """The file's trips as tables of ``TRIP_COLUMNS``, ``trip_id`` counting from ``first_id``; at
    most ``limit`` rows in all. A NaN in a number column is refused: the files hold nulls."""
    parquet_columns = [c.parquet for c in TRIP_COLUMNS if c.parquet is not None]
    taken = 0
    for batch in pq.ParquetFile(path).iter_batches(BATCH_ROWS, columns=parquet_columns):
        table = pa.Table.from_batches([batch])
        if limit is not None:
            table = table.slice(0, limit - taken)
        if table.num_rows == 0:
            return
        arrays = {
            TRIP_KEY: pa.array(
                range(first_id + taken, first_id + taken + table.num_rows), pa.int32()
            )
        }
        for c in TRIP_COLUMNS:
            if c.parquet is None:
                continue
            column = table[c.parquet]
            if pa.types.is_floating(column.type) and pc.any(pc.is_nan(column)).as_py():
                raise ValueError(f"{path.name}: NaN in {c.parquet}")
            arrays[c.name] = column
        taken += table.num_rows
        yield pa.table({c.name: arrays[c.name] for c in TRIP_COLUMNS})
        if limit is not None and taken >= limit:
            return


def _copy(
    cur: Any, table: str, columns: Sequence[Column], data: bytes | io.BufferedReader, header: bool
) -> None:
    names = ", ".join(c.name for c in columns)
    cur.copy_expert(
        f"COPY {table} ({names}) FROM STDIN WITH (FORMAT csv, HEADER {'true' if header else 'false'})",
        data if not isinstance(data, bytes) else io.BytesIO(data),
    )


def load(
    dsn: str,
    cache_dir: Path,
    months: Sequence[str] | None = None,
    max_rows: int | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Download the pinned files (checksums verified), create ``taxi_zones`` and ``taxi_trips`` in
    the database ``dsn`` names, replacing any, and load them. ``max_rows`` keeps the first rows of
    the pinned list only. Refuses a load whose row counts are not the pinned ones."""
    files = select_files(months)
    own_client = client is None
    http = client or httpx.Client(timeout=httpx.Timeout(600.0))
    try:
        zones = download(ZONES_FILE, cache_dir, http)
        trips = [download(f, cache_dir, http) for f in files]
    finally:
        if own_client:
            http.close()
    pinned_rows = sum(f.rows for f in files)
    expected = pinned_rows if max_rows is None else min(max_rows, pinned_rows)
    conn = psycopg2.connect(dsn)
    try:
        with conn, conn.cursor() as cur:
            cur.execute(ddl())
            with zones.open("rb") as f:
                _copy(cur, ZONES_TABLE, ZONE_COLUMNS, f, header=True)
            next_id = 1
            for file, path in zip(files, trips, strict=True):
                file_rows = 0
                remaining = None if max_rows is None else max_rows - (next_id - 1)
                if remaining is not None and remaining <= 0:
                    break
                for table in trip_batches(path, next_id, remaining):
                    sink = io.BytesIO()
                    pacsv.write_csv(table, sink, pacsv.WriteOptions(include_header=False))
                    _copy(cur, TRIPS_TABLE, TRIP_COLUMNS, sink.getvalue(), header=False)
                    file_rows += table.num_rows
                    next_id += table.num_rows
                if max_rows is None and file_rows != file.rows:
                    raise RuntimeError(f"{file.name}: loaded {file_rows} rows, pinned {file.rows}")
            cur.execute(f"ALTER TABLE {ZONES_TABLE} ADD PRIMARY KEY ({ZONE_KEY})")
            cur.execute(f"ALTER TABLE {TRIPS_TABLE} ADD PRIMARY KEY ({TRIP_KEY})")
            cur.execute(f"CREATE INDEX ON {TRIPS_TABLE} ({TRIP_ZONE})")
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(f"ANALYZE {ZONES_TABLE}")
            cur.execute(f"ANALYZE {TRIPS_TABLE}")
            cur.execute(f"SELECT count(*) FROM {ZONES_TABLE}")
            zone_rows = cur.fetchone()[0]
            cur.execute(f"SELECT count(*) FROM {TRIPS_TABLE}")
            trip_rows = cur.fetchone()[0]
    finally:
        conn.close()
    if zone_rows != ZONES_FILE.rows or trip_rows != expected:
        raise RuntimeError(
            f"loaded {zone_rows} zones and {trip_rows} trips; pinned {ZONES_FILE.rows} and {expected}"
        )
    return {"zones": zone_rows, "trips": trip_rows, "files": [f.name for f in files]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    loader = sub.add_parser("load", help="download the pinned TLC files and load them")
    loader.add_argument("--dsn", required=True)
    loader.add_argument("--cache-dir", required=True, type=Path)
    loader.add_argument("--files", nargs="+", metavar="YYYY-MM", help="only these pinned months")
    loader.add_argument("--max-rows", type=int, help="only the first rows of the pinned list")
    args = parser.parse_args(argv)
    report = load(args.dsn, args.cache_dir.expanduser(), args.files, args.max_rows)
    print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
