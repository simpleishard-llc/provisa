# Copyright (c) 2026 Kenneth Stott
# Canary: e991f93c-52e5-4401-be59-11b12fbbfe92
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: a Provisa node dies mid-query and the fleet keeps answering (REQ-057).

Two Provisa nodes (DuckDB engine, server processes on the runner) share one control plane and sit
behind an HAProxy load balancer that health-checks each node's ``/health``. Two PostgreSQL
sources, each in its own container: ``src_a`` holds ``orders`` and ``slow_orders`` (a view that
takes seconds to answer), ``src_b`` holds ``customers``. Every table is read live, so every query
reaches its source.

* Both nodes, and the balancer, answer the same query identically.
* A read of ``slow_orders`` is in flight on one node when that node is killed (SIGKILL): the
  in-flight query errors, the same query sent again through the balancer returns the whole answer
  from the other node, and the health check takes the dead node out of rotation.
* With ``src_b`` stopped, a query on ``customers`` fails while a query on ``orders`` (``src_a``
  alone) keeps answering.

Everything here is the ``test`` instance: a compose project of the test's own on leased ports,
and isolated servers on a control plane of their own.
"""

# Requirements: REQ-057

from __future__ import annotations

import csv
import io
import os
import subprocess
import tempfile
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import psycopg
import pytest
import yaml

from tests import source_login

if TYPE_CHECKING:
    from tests.integration.isolated_server import IsolatedServer

pytestmark = [pytest.mark.integration]

_ROLE = "org_admin"
_COMPOSE_FILE = (
    Path(__file__).parents[1] / "fixtures" / "node_failover" / "docker-compose.node-failover.yml"
)
_SUPERUSER_PASSWORD = "provisa"
# How long the slow view holds its read open: long enough to see it in flight and kill the node
# serving it, short enough that the retry's answer comes back quickly.
_SLOW_SECONDS = 8
_ORDERS = [{"id": i, "amount": i * 10} for i in range(1, 6)]
_CUSTOMERS = [{"id": i, "name": f"customer {i}"} for i in range(1, 4)]
_ORDERS_SQL = "SELECT id, amount FROM shop.orders ORDER BY id"
_SLOW_SQL = "SELECT id, amount FROM shop.slow_orders ORDER BY id"
_CUSTOMERS_SQL = "SELECT id, name FROM crm.customers ORDER BY id"
_NODES = ("node_a", "node_b")
_COMPOSE_ENV = ("NODE_FAILOVER_SRC_A_PORT", "NODE_FAILOVER_SRC_B_PORT", "NODE_FAILOVER_HAPROXY_CFG")


def _src_url(port: int, database: str) -> str:
    return f"postgresql://postgres:{_SUPERUSER_PASSWORD}@127.0.0.1:{port}/{database}"


def _await_postgres(url: str) -> None:
    """The source answers three connections in a row: the image restarts its server once after
    initdb, so one answer does not yet mean it stays up."""
    deadline, answered = time.monotonic() + 90, 0
    while answered < 3:
        try:
            psycopg.connect(url, connect_timeout=2).close()
            answered += 1
        except psycopg.OperationalError:
            answered = 0
            if time.monotonic() > deadline:
                raise
        time.sleep(1)


def _seed(src_a_port: int, src_b_port: int) -> None:
    shop = _src_url(src_a_port, "shop")
    crm = _src_url(src_b_port, "crm")
    _await_postgres(shop)
    _await_postgres(crm)
    with psycopg.connect(shop, autocommit=True) as conn:
        conn.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, amount INTEGER NOT NULL)")
        conn.execute("INSERT INTO orders SELECT i, i * 10 FROM generate_series(1, 5) i")
        # The gate sleeps once per read: an uncorrelated scalar subquery is an InitPlan.
        conn.execute(
            "CREATE FUNCTION slow_gate(seconds double precision) RETURNS boolean "
            "VOLATILE LANGUAGE plpgsql AS $$ BEGIN PERFORM pg_sleep(seconds); RETURN true; END $$"
        )
        conn.execute(
            "CREATE VIEW slow_orders AS SELECT id, amount FROM orders "
            f"WHERE (SELECT slow_gate({_SLOW_SECONDS}))"
        )
        for statement in source_login.create_statements("shop", "public"):
            conn.execute(statement)
    with psycopg.connect(crm, autocommit=True) as conn:
        conn.execute("CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT NOT NULL)")
        conn.execute(
            "INSERT INTO customers SELECT i, 'customer ' || i FROM generate_series(1, 3) i"
        )
        for statement in source_login.create_statements("crm", "public"):
            conn.execute(statement)


def _config(src_a_port: int, src_b_port: int) -> dict:
    def source(sid: str, port: int, database: str) -> dict:
        return {
            "id": sid,
            "type": "postgresql",
            "host": "127.0.0.1",
            "port": port,
            "database": database,
            # REQ-2387: the source signs in as the source login, not as a superuser.
            "username": source_login.USER,
            "password": "${env:" + source_login.PASSWORD_ENV + "}",
        }

    def column(name: str, data_type: str, *, key: bool = False) -> dict:
        found = {"name": name, "data_type": data_type, "visible_to": [_ROLE]}
        if key:
            found["is_primary_key"] = True
        return found

    def table(sid: str, domain: str, name: str, columns: list[dict]) -> dict:
        # Live (-1): no replica, so every read of the table reaches its source.
        return {
            "source_id": sid,
            "domain_id": domain,
            "schema": "public",
            "table": name,
            "alias": name,
            "replicate": -1,
            "columns": columns,
        }

    amounts = [column("id", "integer", key=True), column("amount", "integer")]
    return {
        "federation_engine": "duckdb",
        "auth": {
            "provider": "none",
            "assignments_source": "provisa",
            "default_assignments": [{"domain_id": "*", "role_id": _ROLE}],
        },
        "naming": {"domain_prefix": False, "rules": []},
        "cache": {"enabled": False},
        "domains": [
            {"id": "shop", "description": "Orders, on src_a"},
            {"id": "crm", "description": "Customers, on src_b"},
        ],
        "roles": [],
        "sources": [
            source("src_a", src_a_port, "shop"),
            source("src_b", src_b_port, "crm"),
        ],
        "tables": [
            table("src_a", "shop", "orders", amounts),
            table("src_a", "shop", "slow_orders", amounts),
            table(
                "src_b",
                "crm",
                "customers",
                [column("id", "integer", key=True), column("name", "varchar")],
            ),
        ],
        "relationships": [],
        "rls_rules": [],
        "functions": [],
        "webhooks": [],
    }


def _haproxy_cfg(lb_port: int, stats_port: int, node_ports: dict[str, int]) -> str:
    """Round robin over both nodes, each checked on /health every second and out of rotation
    after two failed checks. A request the balancer cannot connect to a node with is sent to the
    other one (``option redispatch``); a request a node dies while answering is not retried."""
    servers = "\n".join(
        f"  server {name} 127.0.0.1:{port} check" for name, port in node_ports.items()
    )
    return f"""global
  log stdout format raw local0

defaults
  mode http
  log global
  timeout connect 2s
  timeout client 180s
  timeout server 180s
  retries 3
  option redispatch

frontend fleet
  bind 127.0.0.1:{lb_port}
  default_backend nodes

backend nodes
  balance roundrobin
  option httpchk GET /health
  http-check expect status 200
  default-server inter 1s fall 2 rise 2
{servers}

listen stats
  bind 127.0.0.1:{stats_port}
  stats enable
  stats uri /stats
"""


@dataclass
class Fleet:
    nodes: dict[str, IsolatedServer]
    lb_url: str
    stats_url: str
    compose: list[str]
    src_a_port: int

    def node_stats(self) -> dict[str, dict[str, str]]:
        """HAProxy's own view of each node: its status (UP / DOWN ...), current sessions (scur)
        and sessions served (stot)."""
        response = httpx.get(f"{self.stats_url}/stats;csv", timeout=10)
        response.raise_for_status()
        rows = csv.DictReader(io.StringIO(response.text.lstrip("# ")))
        return {
            row["svname"]: row
            for row in rows
            if row["pxname"] == "nodes" and row["svname"] in _NODES
        }


def _compose(compose: list[str], *args: str) -> None:
    done = subprocess.run([*compose, *args], capture_output=True, text=True)
    assert done.returncode == 0, f"{' '.join(args)}:\n{done.stdout}\n{done.stderr}"


def _await(condition, *, seconds: float, what: str):
    deadline = time.monotonic() + seconds
    while True:
        got = condition()
        if got:
            return got
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.25)


@pytest.fixture(scope="module")
def fleet() -> Iterator[Fleet]:
    from provisa.core.port_lease import lease_ports
    from tests.integration.isolated_server import IsolatedServer

    src_a_port, src_b_port, lb_port, stats_port = lease_ports(4)
    work = Path(tempfile.mkdtemp(prefix="node-failover-"))
    config = work / "config.yaml"
    config.write_text(yaml.safe_dump(_config(src_a_port, src_b_port)))
    project = f"provisa-node-failover-{os.getpid()}"
    compose = ["docker", "compose", "-p", project, "-f", str(_COMPOSE_FILE)]
    cfg = work / "haproxy.cfg"
    saved = {k: os.environ.get(k) for k in _COMPOSE_ENV}
    os.environ["NODE_FAILOVER_SRC_A_PORT"] = str(src_a_port)
    os.environ["NODE_FAILOVER_SRC_B_PORT"] = str(src_b_port)
    os.environ["NODE_FAILOVER_HAPROXY_CFG"] = str(cfg)
    nodes: dict[str, IsolatedServer] = {}
    try:
        _compose(compose, "up", "-d", "--wait", "src_a", "src_b")
        _seed(src_a_port, src_b_port)
        first = IsolatedServer(
            "node_failover", engine="duckdb", config=str(config), control_plane="own"
        )
        nodes["node_a"] = first
        first.start()
        assert first.plane is not None
        # The second node is another instance of the same deployment: the first one's control
        # plane, the same configuration.
        second = IsolatedServer(
            "node_failover", engine="duckdb", config=str(config), control_plane=first.plane
        )
        nodes["node_b"] = second
        second.start()
        cfg.write_text(
            _haproxy_cfg(lb_port, stats_port, {n: s.http_port for n, s in nodes.items()})
        )
        cfg.chmod(0o644)  # the image runs HAProxy as its own user
        _compose(compose, "up", "-d", "lb")
        built = Fleet(
            nodes=dict(nodes),
            lb_url=f"http://127.0.0.1:{lb_port}",
            stats_url=f"http://127.0.0.1:{stats_port}",
            compose=compose,
            src_a_port=src_a_port,
        )

        def both_up():
            try:
                stats = built.node_stats()
            except httpx.TransportError:
                return False
            return all(stats.get(n, {}).get("status") == "UP" for n in _NODES)

        _await(both_up, seconds=60, what="the balancer to see both nodes up")
        yield built
    finally:
        # The second node first: the first one owns the control plane both run on.
        for name in ("node_b", "node_a"):
            if name in nodes:
                nodes[name].stop_process()
        subprocess.run([*compose, "logs", "lb"], check=False)
        subprocess.run([*compose, "down", "-v", "--remove-orphans"], check=False)
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _sql(base_url: str, sql: str, *, timeout: float = 120) -> httpx.Response:
    return httpx.post(
        f"{base_url}/data/sql",
        json={"sql": sql},
        headers={"X-Provisa-Role": _ROLE},
        timeout=timeout,
    )


def _answer(response: httpx.Response) -> list[dict]:
    assert response.status_code == 200, response.text
    body = response.json()
    assert "errors" not in body, response.text
    return body["data"]["sql"]


def _slow_read_in_flight(src_a_port: int) -> bool:
    """A read of slow_orders is running on src_a now."""
    with psycopg.connect(_src_url(src_a_port, "shop"), autocommit=True) as conn:
        found = conn.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE state = 'active' "
            "AND query ILIKE '%slow_orders%' AND pid <> pg_backend_pid()"
        ).fetchone()
    return found is not None and found[0] > 0


def test_every_node_and_the_balancer_answer_alike(fleet: Fleet):
    answers = {
        name: _answer(_sql(node.base_url, _ORDERS_SQL)) for name, node in fleet.nodes.items()
    }
    answers["balancer"] = _answer(_sql(fleet.lb_url, _ORDERS_SQL))
    assert answers == {name: _ORDERS for name in answers}


def test_a_source_offline_fails_only_the_queries_that_touch_it(fleet: Fleet):
    assert _answer(_sql(fleet.lb_url, _CUSTOMERS_SQL)) == _CUSTOMERS
    _compose(fleet.compose, "stop", "src_b")
    try:
        failed = _sql(fleet.lb_url, _CUSTOMERS_SQL)
        assert failed.status_code != 200 or "errors" in failed.json(), (
            f"a query on the stopped source answered: {failed.text}"
        )
        # A query on the other source alone keeps answering, on every node still up.
        assert _answer(_sql(fleet.lb_url, _ORDERS_SQL)) == _ORDERS
        assert _answer(_sql(fleet.lb_url, _ORDERS_SQL)) == _ORDERS
    finally:
        _compose(fleet.compose, "up", "-d", "--wait", "src_b")


def test_a_node_killed_mid_query_fails_over_to_the_other(fleet: Fleet):
    outcome: dict[str, object] = {}

    def in_flight() -> None:
        try:
            outcome["response"] = _sql(fleet.lb_url, _SLOW_SQL)
        except httpx.TransportError as exc:
            outcome["error"] = exc

    reader = threading.Thread(target=in_flight)
    reader.start()
    _await(
        lambda: _slow_read_in_flight(fleet.src_a_port),
        seconds=60,
        what="the slow read to reach src_a",
    )
    # The node answering it is the one the balancer holds a session open to.
    stats = fleet.node_stats()
    serving = [name for name in _NODES if int(stats[name]["scur"]) > 0]
    assert len(serving) == 1, stats
    dead = serving[0]
    survivor = next(name for name in _NODES if name != dead)
    served_before = int(stats[survivor]["stot"])

    process = fleet.nodes[dead]._proc  # noqa: SLF001 - the test kills the node outright
    assert process is not None
    process.kill()
    process.wait(timeout=30)
    reader.join(timeout=60)
    assert not reader.is_alive(), "the in-flight query never returned after its node was killed"

    # The in-flight query errors: the balancer answers 502 for a node that died before it
    # answered, or the connection drops mid-answer.
    if "response" in outcome:
        response = outcome["response"]
        assert isinstance(response, httpx.Response)
        assert response.status_code != 200, f"the killed node's query answered: {response.text}"
    else:
        assert isinstance(outcome.get("error"), httpx.TransportError), outcome

    # The same query, sent again through the balancer, returns the whole answer from the other
    # node.
    assert _answer(_sql(fleet.lb_url, _SLOW_SQL)) == _ORDERS
    assert int(fleet.node_stats()[survivor]["stot"]) > served_before

    # The health check takes the dead node out of rotation, and every query keeps answering.
    _await(
        lambda: fleet.node_stats()[dead]["status"].startswith("DOWN"),
        seconds=30,
        what=f"the balancer to take {dead} out of rotation",
    )
    assert fleet.node_stats()[survivor]["status"] == "UP"
    for _ in range(4):
        assert _answer(_sql(fleet.lb_url, _ORDERS_SQL)) == _ORDERS
