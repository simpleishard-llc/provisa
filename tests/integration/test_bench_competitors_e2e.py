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
Prisma baseline come up in a compose project of their own on leased ports, from the perf demo's own compose services (its ``competitors``
profile), and the database is seeded small with the bench's own generator. An isolated Provisa
server reads the same database on the perf demo's config cut to that one source. Every GraphQL form
of demo/named/perf/bench/competitor_check.py, spelled in each product's syntax, must return the same
rows on all four, and those rows must be the ones the database itself gives for the form's SQL.
Never the perf VMs, never the maintainer's local-dev instance.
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

pytestmark = [pytest.mark.integration, pytest.mark.e2e, pytest.mark.bench]

REPO = Path(__file__).resolve().parents[2]
BENCH = REPO / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))  # the bench's modules import each other by their own names

import competitor_check as cc  # noqa: E402
import local_proof as lp  # noqa: E402

SERVICES = ("postgresql", "hasura", "postgraphile", "apollo")
COMPETITORS = SERVICES[1:]
_STACK_ENV = ("PG_HOST", "PG_PORT", "PG_USER", "PG_PASSWORD")

# Each form's rows as the database gives them, in the form's columns.
EXPECTED_SQL = {
    "point_lookup": (
        "SELECT order_id, customer_id, region, status, amount FROM orders WHERE order_id = %s",
        (cc.ORDER_ID,),
    ),
    "filtered_list": (
        "SELECT order_id, customer_id, region, status, amount FROM orders WHERE customer_id = %s",
        (cc.CUSTOMER_ID,),
    ),
    "nested_one_to_many": (
        "SELECT o.order_id, o.amount, i.item_id, i.sku, i.quantity FROM orders o "
        "LEFT JOIN order_items i ON i.order_id = o.order_id WHERE o.customer_id = %s",
        (cc.CUSTOMER_ID,),
    ),
    "aggregate": ("SELECT count(*), sum(amount) FROM orders", ()),
}


def services_file(ports: dict[str, int], tmp: Path) -> Path:
    """The perf demo's services named in ``ports``, on those leased ports: the bench PostgreSQL
    small and without bind mounts (as local_proof.compose_file makes it), PostGraphile and Apollo
    Server + Prisma each built from its own directory."""
    return _write(_services(ports), tmp)


def compose_file(ports: dict[str, int], tmp: Path, dataset: str) -> Path:
    """The perf demo's postgresql, hasura, postgraphile and apollo services on leased ports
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
    for name, port in (("postgraphile", 5678), ("apollo", 4000)):
        if name not in services:
            continue
        built = services[name]
        built["ports"] = [f"127.0.0.1:{ports[name]}:{port}"]
        built["build"] = {"context": str(lp.PERF / built["build"]["context"])}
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


def seed(port: int) -> None:
    env = {
        **os.environ,
        "PROVISA_BENCH_POSTGRESQL_HOST": "localhost",
        "PROVISA_BENCH_POSTGRESQL_PORT": str(port),
    }
    lp.run(
        [
            sys.executable,
            str(lp.PERF / "generate_postgres.py"),
            "--orders",
            str(lp.ORDERS),
            "--items-per-order",
            str(lp.ITEMS_PER_ORDER),
        ],
        env=env,
        cwd=str(lp.PERF),
    )


@dataclass
class Stack:
    endpoints: cc.Endpoints
    pg_port: int


def start_provisa(port: int, tmp: Path) -> Any:
    config = tmp / "provisa-competitors.yaml"
    perf = yaml.safe_load((lp.PERF / "config.yaml").read_text())
    config.write_text(yaml.safe_dump(cc.provisa_config(perf), sort_keys=False))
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
    compose = ["docker", "compose", "-p", project, "-f", str(compose_file(ports, tmp, "orders"))]
    saved = {k: os.environ.get(k) for k in _STACK_ENV}
    server = None
    try:
        lp.run([*compose, "up", "-d", "--wait", "postgresql"])
        seed(ports["postgresql"])
        # PostGraphile and Prisma read the schema once, at start: the tables exist first.
        lp.run([*compose, "up", "-d", "--build", "--wait", *COMPETITORS])
        hasura = f"http://127.0.0.1:{ports['hasura']}"
        cc.apply_hasura_metadata(hasura)
        lp.control_plane_on_stack({"bench-postgresql": ports["postgresql"]})
        server = start_provisa(ports["postgresql"], tmp)
        yield Stack(
            cc.Endpoints(
                server.base_url,
                hasura,
                f"http://127.0.0.1:{ports['postgraphile']}",
                f"http://127.0.0.1:{ports['apollo']}",
            ),
            ports["postgresql"],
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
    return {o.form: o for o in cc.check(stack.endpoints)}


def database_rows(port: int, form: cc.Form) -> Counter[cc.Row]:
    sql, params = EXPECTED_SQL[form.id]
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


@pytest.mark.parametrize("form", cc.FORMS, ids=[f.id for f in cc.FORMS])
def test_every_product_returns_the_same_rows(
    form: cc.Form, outcomes: dict[str, cc.Outcome]
) -> None:
    outcome = outcomes[form.id]
    assert outcome.equal, outcome.describe()


@pytest.mark.parametrize("form", cc.FORMS, ids=[f.id for f in cc.FORMS])
def test_the_rows_are_the_databases(
    form: cc.Form, stack: Stack, outcomes: dict[str, cc.Outcome]
) -> None:
    expected = database_rows(stack.pg_port, form)
    assert expected, f"{form.id}: the seeded database has no rows for the form"
    assert outcomes[form.id].rows["provisa"] == expected
