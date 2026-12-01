# Copyright (c) 2026 Kenneth Stott
# Canary: 3c8f2b1a-6e7d-4a90-bf12-9d4e5c6a7b80
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

import os
import socket
import subprocess
import time

import pytest

from tests import store_credentials
from tests._noauth_config import pin_no_auth_config
from tests.itest_stack import E2E_PROJECT, acquire_stack_slot, reap_orphaned_projects
from provisa.core.port_lease import lease_ports

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# MinIO (S3) lives in observability.yml, not core.yml, but Trino's `otel` Iceberg
# catalog is S3-backed and is exercised on every app startup by _seed_ops_trino
# (CREATE SCHEMA otel.signals). Without MinIO that DDL blocks forever on the
# missing S3 endpoint (a hang, not an error), so the server never finishes
# starting. Provision both files and bring up only the services e2e needs
# (avoids grafana/tempo/prometheus/otel).
_COMPOSE_ARGS = [
    "-f",
    "docker-compose.core.yml",
    # The test stack's host mounts (#201). Its three paths are set, per session, by
    # tests/itest_stack.py, which tests/conftest.py imports before this stack starts.
    "-f",
    "docker-compose.e2e-mounts.yml",
    "-f",
    "docker-compose.observability.yml",
    "-f",
    "docker-compose.e2e.yml",
]
# kafka backs the kafka-source query (REQ-147) and kafka/debezium live-delivery
# strategies that Provisa consumes; producer-side messages are written by tests.
_SERVICES = ["postgres", "trino", "redis", "pgbouncer", "zaychik", "minio", "kafka"]

# The root `_wait_for_trino` session fixture pre-flights a shared, already-
# configured Trino (SHOW SCHEMAS FROM sales_pg) before any app runs. The e2e
# suite provisions its OWN fresh, isolated stack (see docker_stack below) whose
# Trino catalogs are configured by each in-process app on startup, so that pre-
# flight can never pass at session start. Readiness for e2e is established by
# docker_stack's `--wait` (container health) plus per-test app startup. Skip the
# shared-stack pre-flight for e2e sessions only (this conftest loads only when
# tests/e2e is collected; integration runs are unaffected).
os.environ.setdefault("PROVISA_SKIP_TRINO_WAIT", "1")

# The Bolt server (Cypher over Bolt, REQ-802) only starts when PROVISA_BOLT_PORT
# is set (app.py defaults it to "0" = off). test_bolt_cypher connects to :5251,
# so enable it here — the provisa_server subprocess inherits os.environ and the
# test client reads the same PROVISA_BOLT_PORT default (5251).
os.environ.setdefault("PROVISA_BOLT_PORT", "5251")
# Point PROVISA_CONFIG at the sales-analytics fixture config at IMPORT time (not
# only inside the _disable_auth_for_e2e fixture): the session-scoped
# provisa_server subprocess captures os.environ at Popen time, which can precede
# that fixture's body. Without this the subprocess loads the default config (no
# kafka_sources), so the kafka `tickets` topic is never registered and its
# semantic→physical name map (tickets→support_tickets) is empty — graph queries
# then emit kafka_support.default.tickets (TABLE_NOT_FOUND). setdefault so an
# explicit outer PROVISA_CONFIG still wins.
os.environ.setdefault(
    "PROVISA_CONFIG",
    os.path.join(_REPO_ROOT, "tests", "fixtures", "sample_config.yaml"),
)
# Provision the e2e core stack under a DEDICATED compose project, isolated from
# the default `provisa` project used by the dev stack / installer. Without this
# the fixture's teardown (`down`) would tear down the developer's running stack,
# and conversely a dev-side restart would tear down the e2e stack mid-run — they
# would share containers, network, and lifecycle. A distinct project gives the
# e2e stack its own containers and network so its lifecycle is self-contained.
#
# The name is also per-SESSION (PID-suffixed, see tests/itest_stack.py): a fixed name has the
# same defect one level down — two concurrent e2e sessions would share one project, and the
# second one's `down` would SIGTERM the first one's containers mid-run.
_PROJECT = E2E_PROJECT

__all__ = ["docker_stack", "_disable_auth_for_e2e"]


# Ports for the isolated e2e stack are allocated dynamically so it never collides
# with the developer's running dev stack (default 5432/6379/8080/8480/9000/9092)
# or a parallel worktree. The compose files read each ${*_PORT} at `up` time; the
# in-process app and test clients read the same env vars, so both ends agree on
# the ephemeral port. Container-to-container traffic uses fixed internal service
# names (postgres:5432, kafka:29092, minio:9000) and is unaffected.
_PORT_ENV = [
    "PG_PORT",
    "TRINO_PORT",
    "REDIS_PORT",
    "MINIO_PORT",
    "MINIO_CONSOLE_PORT",
    "ZAYCHIK_PORT",
    "KAFKA_HOST_PORT",
]


def _allocate_stack_ports() -> None:
    """Assign every ${*_PORT} env var to a distinct leased host port.

    Leased (provisa/core/port_lease.py), so nothing else can take a port between this call and
    `docker compose up`. Runs at IMPORT time, so the session `provisa_server` subprocess
    captures the final values in os.environ at Popen and the compose files interpolate the
    same ones.
    """
    ports = lease_ports(len(_PORT_ENV))
    for name, port in zip(_PORT_ENV, ports):
        os.environ[name] = str(port)
    # Host-side clients that address a service by URL rather than a bare port:
    os.environ["REDIS_URL"] = store_credentials.redis_url(os.environ["REDIS_PORT"])
    # In-process app writes/reads Parquet results + the otel Iceberg catalog via
    # boto3 to the e2e MinIO (Trino reaches the same bucket by service name).
    os.environ["PROVISA_OTEL_S3_ENDPOINT"] = f"http://localhost:{os.environ['MINIO_PORT']}"


if not os.environ.get("PROVISA_E2E_EXTERNAL_STACK"):
    _allocate_stack_ports()


def _wait_for_port(host: str, port: int, timeout: float = 120.0) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            with socket.create_connection((host, port), timeout=1):
                return
        except OSError:
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    f"Service at {host}:{port} did not become reachable within {timeout}s"
                )
            time.sleep(1)


@pytest.fixture(scope="session", autouse=True)
def docker_stack():
    """Spin up the core Docker Compose stack for e2e tests.

    If PROVISA_E2E_EXTERNAL_STACK is set, assume an external stack is already
    running and skip spin-up/teardown.
    """
    if os.environ.get("PROVISA_E2E_EXTERNAL_STACK"):
        yield
        return

    # Sessions killed before their own teardown leave a PID-named project behind; clear those
    # (and only those) so containers/volumes are not leaked forever. A live sibling session's
    # project is never touched — that is the whole point of the per-session name.
    reap_orphaned_projects()

    # This stack draws on the same Docker VM memory as every other session's; where the VM holds
    # only one, this blocks until the other session finishes rather than provisioning into memory
    # that is not there. No-op when tests/conftest.py already took this session's slot — a session
    # that provisions both stacks must not wait on itself.
    acquire_stack_slot()

    # Remove any volumes left by a crashed prior run before bringing the stack up:
    # a lingering pg_data would freeze the schema (see teardown note) since `up`
    # reuses an existing volume rather than reprovisioning it.
    subprocess.run(
        ["docker", "compose", "-p", _PROJECT, *_COMPOSE_ARGS, "down", "-v"],
        cwd=_REPO_ROOT,
        check=False,
    )

    # --wait blocks until every service with a healthcheck (postgres, redis,
    # trino, zaychik) reports healthy, so tests never start against a Trino that
    # is up but not yet query-ready. -p isolates the stack in its own project.
    #
    # One attempt. The host ports are leased (provisa/core/port_lease.py), so a bind conflict here is
    # not a race to retry past — it means something took a port this session owns, and that has
    # to surface.
    _proc = subprocess.run(
        ["docker", "compose", "-p", _PROJECT, *_COMPOSE_ARGS, "up", "-d", "--wait", *_SERVICES],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
    )
    if _proc.returncode != 0:
        raise RuntimeError(f"e2e docker stack failed to start:\n{_proc.stderr}")

    pg_host = os.environ.get("PG_HOST", "localhost")
    pg_port = int(os.environ.get("PG_PORT", "5432"))
    trino_host = os.environ.get("TRINO_HOST", "localhost")
    trino_port = int(os.environ.get("TRINO_PORT", "8080"))

    _wait_for_port(pg_host, pg_port)
    _wait_for_port(trino_host, trino_port)

    yield

    # `down -v` removes the project's named volumes (pg_data, kafka_e2e_data, …) so
    # the isolated e2e stack is truly ephemeral. A persisted pg_data volume freezes
    # the schema at whatever `CREATE TABLE IF NOT EXISTS` first ran (e.g. rls_rules.
    # filter_expr TEXT before REQ-686 made it BYTEA), and no migration reconciles it
    # on later runs. Ephemeral volumes guarantee every run provisions the current
    # schema.sql from scratch.
    subprocess.run(
        ["docker", "compose", "-p", _PROJECT, *_COMPOSE_ARGS, "down", "-v"],
        cwd=_REPO_ROOT,
        check=True,
    )


@pytest.fixture(scope="session", autouse=True)
def _seed_kafka(docker_stack):  # pyright: ignore
    """Produce a few messages to the kafka-support topic so the kafka-backed
    tickets table exists and has data for federated queries.

    Provisa is only the consumer (REQ-147); this stands in for the external
    producer (Debezium/app) — no Debezium image. Host-side producer uses the
    broker's HOST listener (localhost:9092); Trino reads via kafka:29092.
    """
    import asyncio
    import json

    async def _produce() -> None:
        from aiokafka import AIOKafkaProducer

        kafka_host_port = os.environ.get("KAFKA_HOST_PORT", "9092")
        producer = AIOKafkaProducer(bootstrap_servers=f"localhost:{kafka_host_port}")
        await producer.start()
        try:
            for i in range(3):
                msg = {
                    "ticket_id": f"T{i + 1}",
                    "subject": f"Support request {i + 1}",
                    "status": "open" if i % 2 == 0 else "closed",
                }
                await producer.send_and_wait("support.tickets", json.dumps(msg).encode())
        finally:
            await producer.stop()

    try:
        asyncio.run(_produce())
    except Exception as exc:  # best-effort seed — surfaced, not fatal
        print(f"[e2e] kafka seed skipped: {exc}")
    yield


@pytest.fixture(autouse=True, scope="module")
def _each_boot_seeds_its_own_deployment(request: pytest.FixtureRequest):
    """REQ-1919: see ``tests.boot_seeds_its_own_deployment``."""
    from tests.boot_seeds_its_own_deployment import each_boot_seeds_its_own_deployment

    yield from each_boot_seeds_its_own_deployment(request)


@pytest.fixture(scope="session", autouse=True)
def _disable_auth_for_e2e(tmp_path_factory):  # pyright: ignore
    """E2E tests build the in-process app (create_app) and call it with a `role`
    but no bearer token; force auth off so AuthMiddleware is not installed and
    requests are not rejected with HTTP 401.

    Also points PROVISA_CONFIG at the sales-analytics test fixture config so
    all e2e tests see the expected sa__ schema, and sets PROVISA_CONFIG_REPLACE=1
    so the first create_app() call loads that config into the DB."""
    sample_cfg = os.path.join(_REPO_ROOT, "tests", "fixtures", "sample_config.yaml")
    prev_config = os.environ.get("PROVISA_CONFIG")
    os.environ["PROVISA_CONFIG"] = sample_cfg
    try:
        yield from pin_no_auth_config(tmp_path_factory.mktemp("noauth-cfg"))
    finally:
        if prev_config is None:
            os.environ.pop("PROVISA_CONFIG", None)
        else:
            os.environ["PROVISA_CONFIG"] = prev_config
