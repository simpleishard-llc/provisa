# Copyright (c) 2026 Kenneth Stott
# Canary: 0ce586e2-937b-4e2a-acdb-97055d37eab8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The competitor comparison over the NYC TLC trips, end to end (REQ-2396).

The bench PostgreSQL database, Hasura v2 Community Edition, PostGraphile v5, Constellation and the Apollo Server +
Prisma baseline come up in a compose project of their own on leased ports. The pinned January 2024 TLC trip file and the taxi-zone lookup
are downloaded (checksums verified) and loaded with demo/named/perf/bench/tlc.py, and an isolated
Provisa server reads the same tables on the perf demo's config cut to the TLC tables. Every volume
form of competitor_volume.py, 1 to 100,000 rows, must return the same rows on all five products;
the timing pass reports the cached figure NA for the products without a response cache; and the
limits probe runs against all five to a ceiling past 100,000 rows. Never the perf VMs, never the
maintainer's local-dev instance.
"""

# Requirements: REQ-2396

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg2
import pyarrow.parquet as pq
import pytest
import yaml

from tests.integration.test_bench_competitors_e2e import (
    COMPETITORS,
    SERVICES,
    compose_file,
    endpoints_of,
)

pytestmark = [pytest.mark.integration, pytest.mark.e2e, pytest.mark.bench]

REPO = Path(__file__).resolve().parents[2]
BENCH = REPO / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))  # the bench's modules import each other by their own names

import competitor_check as cc  # noqa: E402
import competitor_stack as cs  # noqa: E402
import competitor_volume as cv  # noqa: E402
import local_proof as lp  # noqa: E402
import tlc  # noqa: E402

MONTH = "2024-01"
PROBE_CEILING = 2 * cv.PROBE_START


@dataclass
class Stack:
    endpoints: cc.Endpoints
    dsn: str
    zone_id: int
    cache_dir: Path


def start_provisa(port: int, tmp: Path) -> Any:
    config = tmp / "provisa-competitors-tlc.yaml"
    perf = yaml.safe_load((lp.PERF / "config.yaml").read_text())
    config.write_text(yaml.safe_dump(cv.provisa_tlc_config(perf), sort_keys=False))
    server = lp._proof_server_class()(  # noqa: SLF001
        f"benchtlc{os.getpid()}",
        engine="duckdb",
        control_plane="own",
        config=str(config),
        env={
            "PROVISA_BENCH_POSTGRESQL_HOST": "localhost",
            "PROVISA_BENCH_POSTGRESQL_PORT": str(port),
        },
    )
    server.start(timeout=600)
    return server


@pytest.fixture(scope="module")
def stack() -> Iterator[Stack]:
    from provisa.core.port_lease import lease_ports

    leased = lease_ports(len(SERVICES))
    ports = dict(zip(SERVICES, leased, strict=True))
    project = f"provisa-benchtlc-{os.getpid()}"
    tmp = Path(tempfile.mkdtemp(prefix="benchtlc-"))
    compose = ["docker", "compose", "-p", project, "-f", str(compose_file(ports, tmp, "tlc"))]
    saved = {k: os.environ.get(k) for k in ("PG_HOST", "PG_PORT", "PG_USER", "PG_PASSWORD")}
    server = None
    try:
        lp.run([*compose, "up", "-d", "--wait", "postgresql"])
        dsn = f"postgresql://provisa:provisa@127.0.0.1:{ports['postgresql']}/provisa_bench"
        tlc.load(dsn, tmp / "tlc", months=[MONTH])
        # PostGraphile and Prisma read the schema once, at start: the tables exist first.
        lp.run([*compose, "up", "-d", "--build", "--wait", *COMPETITORS])
        hasura = f"http://127.0.0.1:{ports['hasura']}"
        cc.apply_hasura_metadata(
            hasura, metadata_file=cc.COMPETITORS / "hasura" / "metadata_tlc.json"
        )
        lp.control_plane_on_stack({"bench-postgresql": ports["postgresql"]})
        server = start_provisa(ports["postgresql"], tmp)
        endpoints = endpoints_of(server.base_url, ports)
        cs.wait_answers(endpoints.url("constellation"), cc.headers_for("constellation"))
        yield Stack(
            endpoints,
            dsn,
            cv.busiest_zone(dsn, max(cv.SIZES)),
            tmp / "tlc",
        )
    finally:
        if server is not None:
            server.stop_process()
        subprocess.run([*compose, "logs", "--no-color", *COMPETITORS], check=False)
        subprocess.run([*compose, "down", "-v", "--remove-orphans"], check=False)
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


@pytest.fixture(scope="module")
def outcomes(stack: Stack) -> dict[str, cv.VolumeOutcome]:
    return {
        o.outcome.form: o for o in cv.check_volumes(stack.endpoints, stack.zone_id, timeout=900.0)
    }


def scalar(dsn: str, sql: str) -> Any:
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
            return cur.fetchone()
    finally:
        conn.close()


def test_the_pinned_files_are_loaded_whole(stack: Stack) -> None:
    pinned = tlc.select_files([MONTH])[0]
    assert scalar(stack.dsn, f"SELECT count(*) FROM {tlc.ZONES_TABLE}") == (tlc.ZONES_FILE.rows,)
    assert scalar(
        stack.dsn, f"SELECT count(*), min(trip_id), max(trip_id) FROM {tlc.TRIPS_TABLE}"
    ) == (
        pinned.rows,
        1,
        pinned.rows,
    )
    assert tlc.sha256_of(stack.cache_dir / pinned.name) == pinned.sha256


def test_the_first_trip_is_the_files_first_row(stack: Stack) -> None:
    pinned = tlc.select_files([MONTH])[0]
    first = (
        pq.ParquetFile(stack.cache_dir / pinned.name).read_row_group(0).slice(0, 1).to_pylist()[0]
    )
    got = scalar(
        stack.dsn,
        "SELECT vendor_id, pickup_zone_id, dropoff_zone_id, fare_amount, total_amount "
        "FROM taxi_trips WHERE trip_id = 1",
    )
    assert got[:3] == (first["VendorID"], first["PULocationID"], first["DOLocationID"])
    assert float(got[3]) == pytest.approx(first["fare_amount"])
    assert float(got[4]) == pytest.approx(first["total_amount"])


@pytest.mark.parametrize("form", [f.id for f in cv.volume_forms(0)])
def test_every_product_returns_the_same_rows_at_every_volume(
    form: str, outcomes: dict[str, cv.VolumeOutcome]
) -> None:
    outcome = outcomes[form]
    assert outcome.served, outcome.describe()


def test_the_timing_pass_reports_na_where_there_is_no_response_cache(stack: Stack) -> None:
    sizes = (1, 10, 100)
    results = cv.time_volumes(
        stack.endpoints, stack.zone_id, sizes, {n: 3 for n in sizes}, timeout=900.0
    )
    assert len(results) == len(sizes) * 2 * len(cc.PRODUCTS) * len(cv.MODES)
    for r in results:
        cached_without_cache = r["mode"] == "cached" and not cv.RESPONSE_CACHE[r["product"]]
        assert r["status"] == ("NA" if cached_without_cache else "measured"), r
    cached_provisa = [r for r in results if r["product"] == "provisa" and r["mode"] == "cached"]
    assert all(r["n"] == 3 and r["p50_ms"] > 0 for r in cached_provisa)


@pytest.mark.parametrize("product", cc.PRODUCTS)
def test_the_limits_probe_serves_past_100000_rows_to_its_ceiling(
    stack: Stack, product: str
) -> None:
    got = cv.probe(
        stack.endpoints,
        product,
        cv.trip_rows(stack.dsn),
        start=cv.PROBE_START,
        ceiling=PROBE_CEILING,
    )
    assert got.outcome == "ceiling", got
    assert got.largest_served == PROBE_CEILING
    assert got.largest_served_bytes > PROBE_CEILING  # more than a byte a row
