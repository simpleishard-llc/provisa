# Copyright (c) 2026 Kenneth Stott
# Canary: eb3559c6-e3b9-4a7d-b828-763925b437b5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The competitor comparison's correctness gate, end to end (REQ-2396).

The bench PostgreSQL database, Hasura v2 Community Edition, PostGraphile v5 and the Apollo Server +
Prisma baseline come up in a compose project of their own on leased ports, from the perf demo's own
compose services (its ``competitors`` profile). The pinned January 2024 NYC TLC trip file and the
taxi-zone lookup are downloaded (checksums verified) and loaded with demo/named/perf/bench/tlc.py:
no data is generated. An isolated Provisa server reads the same tables on the perf demo's config cut
to the TLC tables. Every GraphQL form of demo/named/perf/bench/competitor_check.py, spelled in each
product's syntax, must return the same rows on all four, and those rows must be the ones the
database itself gives for the form's SQL. Never the perf VMs, never the maintainer's local-dev
instance.
"""

# Requirements: REQ-2396

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg2
import pytest
import yaml

from provisa.core.sync_pool import SOURCE_POOL_MAX

pytestmark = [pytest.mark.integration, pytest.mark.e2e, pytest.mark.bench]

REPO = Path(__file__).resolve().parents[2]
BENCH = REPO / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))  # the bench's modules import each other by their own names

import competitor_check as cc  # noqa: E402
import competitor_limits as cl  # noqa: E402
import competitor_stack as cs  # noqa: E402
import competitor_volume as cv  # noqa: E402
import local_proof as lp  # noqa: E402
import tlc  # noqa: E402

MONTH = "2024-01"

SERVICES = ("postgresql", "hasura", "postgraphile", "constellation", "apollo")
COMPETITORS = SERVICES[1:]
_STACK_ENV = ("PG_HOST", "PG_PORT", "PG_USER", "PG_PASSWORD")

_TRIP = ", ".join(cc.TRIP_COLUMNS)
_NESTED_TRIP = ", ".join(f"t.{c}" for c in cc._NESTED_TRIP_COLUMNS)  # noqa: SLF001


def expected_sql(form: str, zone_id: int) -> tuple[str, tuple[Any, ...]]:
    """Each form's rows as the database gives them, in the form's columns."""
    return {
        "point_lookup": (
            f"SELECT {_TRIP} FROM {tlc.TRIPS_TABLE} WHERE trip_id = %s",
            (cc.TRIP_ID,),
        ),
        "filtered_list": (
            f"SELECT {_TRIP} FROM {tlc.TRIPS_TABLE} WHERE pickup_zone_id = %s "
            f"ORDER BY trip_id LIMIT {cc.FILTER_LIMIT}",
            (zone_id,),
        ),
        "nested_one_to_many": (
            f"SELECT z.location_id, z.zone, {_NESTED_TRIP} FROM {tlc.ZONES_TABLE} z "
            f"LEFT JOIN (SELECT * FROM {tlc.TRIPS_TABLE} WHERE pickup_zone_id = %s "
            f"ORDER BY trip_id LIMIT {cc.NESTED_LIMIT}) t ON t.pickup_zone_id = z.location_id "
            "WHERE z.location_id = %s",
            (zone_id, zone_id),
        ),
        "aggregate": (f"SELECT count(*), sum(total_amount) FROM {tlc.TRIPS_TABLE}", ()),
    }[form]


def services_file(ports: dict[str, int], tmp: Path) -> Path:
    """The perf demo's services named in ``ports``, on those leased ports: the bench PostgreSQL
    small and without bind mounts (as local_proof.compose_file makes it), PostGraphile and Apollo
    Server + Prisma each built from its own directory."""
    return _write(_services(ports), tmp)


def compose_file(ports: dict[str, int], tmp: Path, dataset: str) -> Path:
    """The perf demo's postgresql, hasura, postgraphile, constellation and apollo services on leased ports
    (services_file). ``dataset`` is the one the database is loaded with (``orders`` or ``tlc``):
    Apollo's Prisma schema gets its relations only (relate.mjs)."""
    services = _services(ports)
    services["apollo"]["environment"]["BENCH_DATASETS"] = dataset
    return _write(services, tmp)


def _services(ports: dict[str, int]) -> dict[str, Any]:
    raw = yaml.safe_load((lp.PERF / "docker-compose.yml").read_text())
    services = {k: v for k, v in raw["services"].items() if k in ports}
    pg = services["postgresql"]
    pg.pop("build", None)
    pg.update(
        image=lp.CONTROL_PLANE_PG_IMAGE,
        volumes=[],
        shm_size="464m",
        command=["postgres", "-c", "max_connections=200"],
        ports=[f"127.0.0.1:{ports['postgresql']}:5432"],
    )
    services["hasura"]["ports"] = [f"127.0.0.1:{ports['hasura']}:8080"]
    if "constellation" in services:
        services["constellation"]["ports"] = [f"127.0.0.1:{ports['constellation']}:8000"]
        metadata = lp.PERF / cl.CONSTELLATION_METADATA
        services["constellation"]["volumes"] = [f"{metadata}:/metadata:ro"]
    for name, port in (("postgraphile", 5678), ("apollo", 4000)):
        if name not in services:
            continue
        built = services[name]
        built["ports"] = [f"127.0.0.1:{ports[name]}:{port}"]
        built["build"] = {"context": str(lp.PERF / built["build"]["context"])}
        # REQ-2396: each PM2 instance's pool is the bench's to size (start.sh refuses to start
        # without it); here each holds what one Provisa worker's source pool holds by default.
        built.setdefault("environment", {})["BENCH_POOL_MAX"] = str(SOURCE_POOL_MAX)
    for svc in services.values():
        svc.pop("restart", None)
        svc.pop("profiles", None)
        # not the perf demo's labels: this stack must never look like the maintainer's demo
        svc["labels"] = {"com.provisa.benchcompetitors": "1"}
    return services


def _write(services: dict[str, Any], tmp: Path) -> Path:
    path = tmp / "docker-compose.competitors.yml"
    path.write_text(yaml.safe_dump({"services": services}, sort_keys=False))
    return path


def endpoints_of(provisa: str, ports: dict[str, int]) -> cc.Endpoints:
    return cc.Endpoints(
        provisa=provisa, **{name: f"http://127.0.0.1:{ports[name]}" for name in COMPETITORS}
    )


@dataclass
class Stack:
    endpoints: cc.Endpoints
    pg_port: int
    zone_id: int


def start_provisa(port: int, tmp: Path) -> Any:
    config = tmp / "provisa-competitors.yaml"
    perf = yaml.safe_load((lp.PERF / "config.yaml").read_text())
    config.write_text(yaml.safe_dump(cv.provisa_tlc_config(perf), sort_keys=False))
    server = lp._proof_server_class()(  # noqa: SLF001
        f"benchcomp{os.getpid()}",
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
    project = f"provisa-benchcomp-{os.getpid()}"
    tmp = Path(tempfile.mkdtemp(prefix="benchcomp-"))
    compose = ["docker", "compose", "-p", project, "-f", str(compose_file(ports, tmp, "tlc"))]
    saved = {k: os.environ.get(k) for k in _STACK_ENV}
    server = None
    try:
        lp.run([*compose, "up", "-d", "--wait", "postgresql"])
        dsn = f"postgresql://provisa:provisa@127.0.0.1:{ports['postgresql']}/provisa_bench"
        tlc.load(dsn, tmp / "tlc", months=[MONTH])
        # PostGraphile and Prisma read the schema once, at start: the tables exist first.
        lp.run([*compose, "up", "-d", "--build", "--wait", *COMPETITORS])
        hasura = f"http://127.0.0.1:{ports['hasura']}"
        cc.apply_hasura_metadata(hasura)  # the TLC tables' metadata, cc.HASURA_METADATA
        lp.control_plane_on_stack({"bench-postgresql": ports["postgresql"]})
        server = start_provisa(ports["postgresql"], tmp)
        endpoints = endpoints_of(server.base_url, ports)
        cs.wait_answers(endpoints.url("constellation"), cc.headers_for("constellation"))
        yield Stack(
            endpoints,
            ports["postgresql"],
            cv.busiest_zone(dsn, max(cc.FILTER_LIMIT, cc.NESTED_LIMIT)),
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
def outcomes(stack: Stack) -> dict[str, cc.Outcome]:
    return {o.form: o for o in cc.check(stack.endpoints, 600.0, cc.forms(stack.zone_id))}


def database_rows(port: int, zone_id: int, form: cc.Form) -> Counter[cc.Row]:
    sql, params = expected_sql(form.id, zone_id)
    conn = psycopg2.connect(
        host="127.0.0.1",
        port=port,
        user="provisa",
        password="provisa",
        dbname="provisa_bench",
    )
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()
    finally:
        conn.close()
    return Counter(tuple(cc.norm(v) for v in row) for row in rows)


@pytest.mark.parametrize("form_id", [f.id for f in cc.forms(0)])
def test_every_product_returns_the_same_rows(form_id: str, outcomes: dict[str, cc.Outcome]) -> None:
    outcome = outcomes[form_id]
    assert outcome.equal, outcome.describe()


@pytest.mark.parametrize("form_id", [f.id for f in cc.forms(0)])
def test_the_rows_are_the_databases(
    form_id: str, stack: Stack, outcomes: dict[str, cc.Outcome]
) -> None:
    form = next(f for f in cc.forms(stack.zone_id) if f.id == form_id)
    expected = database_rows(stack.pg_port, stack.zone_id, form)
    assert expected, f"{form.id}: the loaded database has no rows for the form"
    assert outcomes[form.id].rows["provisa"] == expected
