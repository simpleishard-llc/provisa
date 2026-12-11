# Copyright (c) 2026 Kenneth Stott
# Canary: 9b90c46d-e688-4a53-a79f-8cc9b19db832
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The setup-effort comparison, end to end (REQ-2396, claim 4).

A bench PostgreSQL container comes up on a docker network of its own and a leased port, and the
first 100,000 trips of the pinned January 2024 TLC file and the taxi-zone lookup are loaded into it
with demo/named/perf/bench/tlc.py. Each of Provisa, Hasura v2, PostGraphile v5 and Apollo Server +
Prisma then gets a database cloned from that one and a fresh working directory, and
demo/named/perf/bench/setup-effort/setup_effort.py carries out its manifest step by step: the
install (timed on its own), the files the user writes, the edits, the console actions (replayed as
the calls the console makes) and the start. Every form, the restricted role's included, must come
back with the rows the database gives. The timings and the generated-line counts are recorded on
the test (record_property, in the lane's junit). Never the perf VMs, never the maintainer's
local-dev instance.
"""

# Requirements: REQ-2396

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import psycopg2
import pytest

pytestmark = [pytest.mark.integration, pytest.mark.e2e, pytest.mark.bench]

REPO = Path(__file__).resolve().parents[2]
BENCH = REPO / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))  # the bench's modules import each other by their own names
sys.path.insert(0, str(BENCH / "setup-effort"))

import local_proof as lp  # noqa: E402
import setup_effort as se  # noqa: E402
import tlc  # noqa: E402

MONTH = "2024-01"
TRIPS = 100_000
USER = PASSWORD = "provisa"
DATABASE = "provisa_bench"


@dataclass
class Bench:
    network: str
    pg_container: str
    pg_port: int
    tmp: Path
    probe: se.Probe
    expected: dict[str, list[se.Row]]


def _docker(*args: str) -> None:
    subprocess.run(["docker", *args], check=True)


def _dsn(port: int, database: str) -> str:
    return f"postgresql://{USER}:{PASSWORD}@127.0.0.1:{port}/{database}"


def _wait_for_postgres(port: int, deadline: float) -> None:
    while True:
        try:
            psycopg2.connect(_dsn(port, DATABASE)).close()
            return
        except psycopg2.OperationalError:
            if time.monotonic() > deadline:
                raise
            time.sleep(1.0)


@pytest.fixture(scope="module")
def bench() -> Iterator[Bench]:
    from provisa.core.port_lease import lease_ports

    [pg_port] = lease_ports(1)
    tag = f"se-{os.getpid()}"
    network, pg_container = tag, f"{tag}-pg"
    tmp = Path(tempfile.mkdtemp(prefix="setup-effort-"))
    saved = {k: os.environ.get(k) for k in ("PG_HOST", "PG_PORT", "PG_USER", "PG_PASSWORD")}
    _docker("network", "create", network)
    try:
        _docker(
            "run",
            "-d",
            "--name",
            pg_container,
            "--network",
            network,
            "--shm-size",
            "464m",
            "-p",
            f"127.0.0.1:{pg_port}:5432",
            "-e",
            f"POSTGRES_USER={USER}",
            "-e",
            f"POSTGRES_PASSWORD={PASSWORD}",
            "-e",
            f"POSTGRES_DB={DATABASE}",
            lp.CONTROL_PLANE_PG_IMAGE,
            "postgres",
            "-c",
            "max_connections=200",
        )
        _wait_for_postgres(pg_port, time.monotonic() + 120)
        tlc.load(_dsn(pg_port, DATABASE), tmp / "tlc-cache", [MONTH], TRIPS)
        # Node.js is a prerequisite of PostGraphile and Apollo, as Docker is of Hasura and Python
        # of Provisa: its image is on the machine before any product's clock starts.
        _docker("pull", "-q", se.NODE_IMAGE)
        # Provisa's control plane is a database of its own on this PostgreSQL (tests/pg_control_plane).
        lp.control_plane_on_stack({"bench-postgresql": pg_port})
        dsn = _dsn(pg_port, DATABASE)
        probe = se.choose_probe(dsn)
        yield Bench(network, pg_container, pg_port, tmp, probe, se.expected_rows(dsn, probe))
    finally:
        subprocess.run(["docker", "rm", "-f", pg_container], check=False)
        subprocess.run(["docker", "network", "rm", network], check=False)
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _clone(bench: Bench, product: str) -> str:
    """A database of the product's own, cloned from the loaded one: each starts from the same
    untouched tables (PostGraphile's row-level security reaches no other product)."""
    name = f"tlc_{product}"
    conn = psycopg2.connect(_dsn(bench.pg_port, "postgres"))
    try:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(f'CREATE DATABASE "{name}" TEMPLATE "{DATABASE}"')
    finally:
        conn.close()
    return name


def _provisa_starter(stack: se.Stack) -> tuple[str, Callable[[], None]]:
    """``provisa run`` on the user's provisa.yaml, as the checkout under test on an isolated
    control plane (setup-effort/provisa/steps.yaml)."""
    server = lp._proof_server_class()(  # noqa: SLF001
        f"setupeffort{os.getpid()}",
        engine="duckdb",
        control_plane="own",
        config=str(stack.workdir / "provisa.yaml"),
        env={
            "TLC_PG_HOST": "127.0.0.1",
            "TLC_PG_PORT": str(stack.pg_port),
            "TLC_PG_DATABASE": stack.database,
            "TLC_PG_USER": stack.user,
            "TLC_PG_PASSWORD": stack.password,
        },
    )
    server.start(timeout=600)
    return server.base_url, server.stop_process


@pytest.mark.parametrize("product", se.PRODUCTS)
def test_product_reaches_the_served_api_from_its_documented_steps(
    bench: Bench, product: str, record_property: Any
) -> None:
    from provisa.core.port_lease import lease_ports

    [port] = lease_ports(1)
    stack = se.Stack(
        workdir=bench.tmp / product,
        network=bench.network,
        pg_container=bench.pg_container,
        pg_port=bench.pg_port,
        database=_clone(bench, product),
        user=USER,
        password=PASSWORD,
        port=port,
        name=f"{bench.network}-{product}",
    )
    result, stop = se.run_product(
        se.load_manifest(product),
        stack,
        bench.probe,
        bench.expected,
        starters={"provisa": _provisa_starter},
    )
    try:
        record = {k: v for k, v in asdict(result).items() if k not in ("answers", "log")}
        record_property("setup_effort", json.dumps(record))
        print(json.dumps(record))
        assert result.served, "\n".join(
            [*se.wrong_answers(result, bench.expected), *result.log[-6:]]
        )
        assert result.install_seconds > 0
        if product != "provisa":
            assert result.generated, f"{product} generated nothing the run counted"
    finally:
        stop()
