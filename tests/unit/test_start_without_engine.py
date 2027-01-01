# Copyright (c) 2026 Kenneth Stott
# Canary: 0d8e47a2-5c19-4b73-8f60-c3a91e7d2b54
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1619: the site starts, reports ready and shows its pages with an engine that never comes.

2026-12-13: cloud.provisa.dev stayed unready for hours because its engine shard could not get a
machine. The boot had started the wake without waiting for it (maintainer 2026-11-28), but a later
step of the same start, seating the platform administrators in the sandbox org, built that org's
runtime, and the build waited for the shard. Here a whole deployment is started, in a process of
its own, against a cluster that takes the order and never delivers."""

# Requirements: REQ-1619, REQ-1448

from __future__ import annotations

import itertools
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from tests.pg_control_plane import _admin

_ROOT = Path(__file__).resolve().parents[2]
_serial = itertools.count()


@pytest.fixture
def plane(embedded_postgres):
    """A control plane no process has laid out."""
    name = f"no_engine_{os.getpid()}_{next(_serial)}"
    _admin(embedded_postgres, f'CREATE DATABASE "{name}"')
    yield embedded_postgres.url(name)
    _admin(embedded_postgres, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def _free_port() -> str:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return str(sock.getsockname()[1])


def _environment(plane: str, home: Path) -> dict[str, str]:
    kept = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("PROVISA_", "TRINO_", "GRAPHQL_DEMO_"))
    }
    config = home / "provisa.yaml"
    config.write_text("sources: []\ndomains: []\nroles: []\ntables: []\n", encoding="utf-8")
    return {
        **kept,
        "PYTHONPATH": str(_ROOT),
        "ORG_ID": "default",
        "PROVISA_CONFIG": str(config),
        "PROVISA_DATA_DIR": str(home / "data"),
        "PROVISA_TELEMETRY_DIR": str(home / "telemetry"),
        "PLATFORM_DATABASE_URL": plane,
        "TENANT_DATABASE_URL": plane,
        "PROVISA_MATERIALIZE_URL": plane,
        "PROVISA_REQUEST_TIMEOUT": "15",
        "PROVISA_ENGINE": "trino",
        "PROVISA_ENGINE_SHARD": "trino-shared-1",
        "PROVISA_ENGINE_CLUSTER_PROJECT": "none",
        "PROVISA_ENGINE_CLUSTER_LOCATION": "none",
        "PROVISA_ENGINE_CLUSTER_NAME": "none",
        "PROVISA_ENGINE_CLUSTER_ZONE": "none",
        "PROVISA_ENGINE_IMAGE": "none",
        "PROVISA_ZAYCHIK_IMAGE": "none",
        "GRPC_PORT": _free_port(),
        "FLIGHT_PORT": _free_port(),
        "PROVISA_PGWIRE_PORT": "0",
        "PROVISA_BOLT_PORT": "0",
        "PROVISA_AIRPORT_PORT": "0",
        "PROVISA_MCP_PORT": "0",
    }


def test_the_site_serves_while_its_engine_never_comes(plane, tmp_path):
    ran = subprocess.run(  # noqa: S603 - this repository's own driver
        [sys.executable, str(Path(__file__).with_name("start_without_engine_driver.py"))],
        env=_environment(plane, tmp_path),
        cwd=_ROOT,
        capture_output=True,
        text=True,
        timeout=420,
        check=False,
    )
    said = [line for line in ran.stdout.splitlines() if line.startswith("OUTCOME ")]
    assert said, f"the driver died:\n{ran.stdout[-3000:]}\n{ran.stderr[-6000:]}"
    outcome = json.loads(said[-1].removeprefix("OUTCOME "))
    log = ran.stderr[-6000:]
    assert outcome["started"], f"the start waited for the engine: {outcome}\n{log}"
    assert outcome["health"] == 200
    assert outcome["ready"] == 200, f"{outcome}\n{log}"
    assert (outcome["pages"], outcome["pages_errors"]) == (200, None), outcome
    # The sandbox org was built and its administrator seated, with no engine.
    assert outcome["sandbox_built"] and outcome["seats"] == ["sandbox"], outcome
    # REQ-1882: each org's audit log has its writer from the build of its runtime, engine or not.
    assert outcome["writes_audit_log"] and outcome["sandbox_writes_audit_log"], outcome
    # A query waits for the engine, and is refused naming it once its time is up.
    status, body = outcome["query"]
    assert (status, body.get("code")) == (503, "query.engine_starting"), outcome
    assert body["params"] == {"engine": "trino-shared-1"}
    # Nothing was dropped: each step that reads through the engine is kept until it serves.
    assert {
        "engine background loops",
        "engine catalogs of sandbox",
        "engine warm-up",
        "hot tables",
        "warm data query",
    } <= set(outcome["waiting"]), outcome
