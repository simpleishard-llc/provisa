# Copyright (c) 2026 Kenneth Stott
# Canary: 5ddf693a-fc44-4ef1-a609-9a6d908e0f4a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a restart compares with the last completed launch to skip the once-per-launch boot work
(REQ-1900, amended 2026-12-11; REQ-2403)."""

# Requirements: REQ-1900, REQ-2403

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from provisa.api import boot_inputs
from provisa.core import commerce, env_repo
from provisa.core.environments import PROD

pytestmark = pytest.mark.unit

_ENV = (
    "PROVISA_DEMO",
    "GRAPHQL_DEMO_ENABLED",
    "PROVISA_SANDBOX_TIER",
    "PROVISA_IDP",
    "PROVISA_REGION",
    "PROVISA_LOCAL_ADDRESS",
    "PROVISA_NAMED_DEMO_DIR",
    "TRINO_HOST",
)


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    """``inputs(launch)``: what the deployment in ``tmp_path`` boots from."""
    for name in _ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PROVISA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("TENANT_DATABASE_URL", "postgresql+psycopg://u:p@db:5432/cp")
    monkeypatch.setattr(commerce, "enabled", lambda: False)
    config = tmp_path / "provisa.yaml"
    config.write_text("server: {hostname: a}\n")
    monkeypatch.setenv("PROVISA_CONFIG", str(config))
    org = tmp_path / "data" / "orgs" / "default"
    org.mkdir(parents=True)
    env_repo.commit_files(
        env_repo.ensure_repo("default"), PROD, {"a.yaml": "a: 1\n"}, "provisioned", None
    )
    state = SimpleNamespace(org_id="default", federation_engine=SimpleNamespace(name="duckdb"))
    return lambda launch: boot_inputs.generation_inputs(state, launch, config)


def test_a_restart_of_an_unchanged_deployment_has_the_same_inputs(inputs):
    assert inputs("l1") == inputs("l2")


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("PROVISA_REGION", "eu"),
        ("PROVISA_IDP", "firebase"),
        ("PROVISA_LOCAL_ADDRESS", "http://localhost:8000"),
        ("TRINO_HOST", "elsewhere"),
        ("TENANT_DATABASE_URL", "postgresql+psycopg://u:p@other:5432/cp"),
    ],
)
def test_what_the_work_reads_from_the_environment_is_an_input(inputs, monkeypatch, name, value):
    before = inputs("l1")
    monkeypatch.setenv(name, value)
    assert inputs("l1") != before


def test_the_config_and_the_secrets_beside_it_are_inputs(inputs, tmp_path):
    first = inputs("l1")
    (tmp_path / "secrets.yaml").write_text("secrets: {K: v}\n")
    second = inputs("l1")
    (tmp_path / "provisa.yaml").write_text("server: {hostname: b}\n")
    third = inputs("l1")
    assert first != second != third


def test_no_password_of_the_control_plane_is_an_input(inputs):
    assert inputs("l1")["control_plane"] == ("db", 5432, "cp", "u")


def test_a_node_without_the_orgs_history_starts_it_again(inputs, tmp_path):
    """REQ-1543: the history is on the node's disk; the record of the work is not."""
    (tmp_path / "data" / "orgs" / "default" / "repo.git").rename(tmp_path / "gone")
    assert inputs("l1") == inputs("l1")  # the launch's other workers still find the work done
    assert inputs("l1") != inputs("l2")


@pytest.mark.parametrize("name", ["PROVISA_DEMO", "GRAPHQL_DEMO_ENABLED", "PROVISA_SANDBOX_TIER"])
def test_a_deployment_rebuilt_at_every_launch_shares_no_inputs_between_launches(
    inputs, monkeypatch, name
):
    monkeypatch.setenv(name, "true")
    assert inputs("l1") == inputs("l1")
    assert inputs("l1") != inputs("l2")


def test_the_package_fingerprint_follows_the_packages_files(tmp_path, monkeypatch):
    package = tmp_path / "provisa"
    (package / "__pycache__").mkdir(parents=True)
    (package / "__init__.py").write_text("")
    monkeypatch.setattr(boot_inputs.provisa, "__file__", str(package / "__init__.py"))

    def _now() -> str:
        return boot_inputs.package_fingerprint.__wrapped__()

    first = _now()
    (package / "__pycache__" / "x.pyc").write_bytes(b"compiled")
    assert _now() == first
    (package / "schema.sql").write_text("CREATE TABLE t ();")
    assert _now() != first


def test_the_engine_start_is_asked_once_and_a_silent_engine_has_none(monkeypatch):
    from provisa.federation import k8s_provisioner, trino_lifecycle
    from provisa.federation.backend import EngineBackend, TrinoBackend

    assert EngineBackend.answering_start(SimpleNamespace(), None) == ""  # type: ignore[arg-type]

    monkeypatch.setattr(k8s_provisioner, "provisioning_available", lambda: False)
    monkeypatch.setattr(trino_lifecycle, "terminal_conn_kwargs", lambda _state: {"host": "t"})
    waits: list[float] = []

    def _answers(_kwargs, timeout, *, fresh):
        waits.append(timeout)
        return "t:8080/abc"

    def _silent(_kwargs, timeout, *, fresh):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(trino_lifecycle, "coordinator_start", _answers)
    assert TrinoBackend.answering_start(SimpleNamespace(), None) == "t:8080/abc"  # type: ignore[arg-type]
    assert waits == [0]
    monkeypatch.setattr(trino_lifecycle, "coordinator_start", _silent)
    assert TrinoBackend.answering_start(SimpleNamespace(), None) is None  # type: ignore[arg-type]
