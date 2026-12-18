# Copyright (c) 2026 Kenneth Stott
# Canary: 0b7d8f43-5d4e-4c0e-8a8e-6b2f3a1c9e57
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A bench server is given the source login, and the bench's control plane creates it (REQ-2387)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[3]
BENCH = REPO / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import local_proof as lp  # noqa: E402
import source_login  # noqa: E402
import three_device as td  # noqa: E402

PASSWORD_ENV = "PROVISA_SOURCE_PG_PASSWORD"
SECRET = "bench-source-secret"


@pytest.fixture(autouse=True)
def _password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PASSWORD_ENV, SECRET)


def _three_device_env() -> dict[str, str]:
    return td.server_env(
        engine="pg",
        telemetry="off",
        backends_host="10.0.0.4",
        workers=2,
        config_path="/x.yaml",
    )


def test_the_three_device_server_is_given_the_source_login_password() -> None:
    assert _three_device_env()[PASSWORD_ENV] == SECRET


def test_the_proof_server_is_given_the_source_login_password() -> None:
    ports = {
        "bench-postgresql": 1,
        "bench-clickhouse": 2,
        "bench-mongodb": 3,
        "neo4j-http": 4,
        "neo4j-bolt": 5,
        "mcp": 6,
        "bench-clickhouse-native": 7,
    }
    assert lp._server_env(ports)[PASSWORD_ENV] == SECRET  # noqa: SLF001


def test_a_run_without_the_password_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(PASSWORD_ENV)
    with pytest.raises(RuntimeError, match=PASSWORD_ENV):
        _three_device_env()
    with pytest.raises(RuntimeError, match=PASSWORD_ENV):
        source_login.password()


def test_the_three_device_control_plane_creates_the_login_after_init() -> None:
    compose = yaml.safe_load((REPO / "demo" / "named" / "perf" / "docker-compose.yml").read_text())
    cp = compose["services"]["control-plane"]
    assert cp["environment"]["PROVISA_SOURCE_PG_PASSWORD"] == "${PROVISA_SOURCE_PG_PASSWORD}"
    assert cp["environment"]["PROVISA_SOURCE_LOGIN_SCHEMAS"] == source_login.SCHEMAS_VAR
    mounts = {
        v.split(":")[1]: v.split(":")[0]
        for v in cp["volumes"]
        if "initdb.d" in v or "/source_login.sql" in v
    }
    assert mounts["/docker-entrypoint-initdb.d/init.sql"].endswith("db/init.sql")
    assert mounts["/docker-entrypoint-initdb.d/source_login.sh"].endswith(
        "db/source_login_initdb.sh"
    )
    assert mounts["/source_login.sql"].endswith("db/source_login.sql")
    # the entrypoint runs the files in name order: the login after the schema it grants on
    assert "init.sql" < "source_login.sh"


def test_the_proof_stack_creates_the_login_as_the_install_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []
    monkeypatch.setattr(lp, "run", lambda cmd, **kw: calls.append((cmd, kw)))
    lp.provision_source_login(["docker", "compose", "-p", "p"])
    applied = [(c, kw) for c, kw in calls if kw.get("input")]
    assert [kw["input"] for _, kw in applied] == [
        (REPO / "db" / "init.sql").read_text(),
        (REPO / "db" / "source_login.sql").read_text(),
    ]
    login_cmd = applied[1][0]
    assert f"{PASSWORD_ENV}={SECRET}" in login_cmd
    assert source_login.SCHEMAS_VAR in login_cmd
