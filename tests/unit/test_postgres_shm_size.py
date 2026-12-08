# Copyright (c) 2026 Kenneth Stott
# Canary: 09d0b2be-9353-42e0-9a81-3516472bcd5b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every PostgreSQL container Provisa's compose files run has a /dev/shm sized for its connections.

Docker gives a container 64 MiB of /dev/shm. PostgreSQL's dynamic shared memory (the images'
dynamic_shared_memory_type=posix) lives there: a parallel query's segments, each backend's. The
cloud control-db (max_connections=800) ran it to 92% and a sandbox open failed with
"could not resize shared memory segment ... to 2044960 bytes: No space left on device".

The size: shm_size >= 64 MiB + 2 MiB x max_connections, max_connections being the one the
service's command sets, or the server's default of 100. 64 MiB is Docker's default, what the
server's own segments run in at idle; 2 MiB a backend is the segment the failure asked for.
shared_buffers does not enter it: the server maps it anonymously (shared_memory_type=mmap), not in
/dev/shm. An overlay that raises max_connections on a service of another file declares the size
for it too, since the base's was sized for the base's connections.
"""

# Requirements: REQ-2006

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.unit.test_control_plane_compose import _compose

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_TFTPL = "terraform/gcp-saas/control-db.compose.yml.tftpl"
_FIRST_LAUNCH = "packaging/linux/first-launch.sh"
_MIB = 1024 * 1024
_DEFAULT_MAX_CONNECTIONS = 100
_PG_IMAGES = {"postgres", "pgvector", "postgis", "timescaledb", "timescaledb-ha"}


def _required_bytes(max_connections: int) -> int:
    return 64 * _MIB + 2 * _MIB * max_connections


def _shm_bytes(value: object) -> int:
    if isinstance(value, int):
        return value
    found = re.fullmatch(r"(\d+)\s*([bkmg]?)b?", str(value).strip().lower())
    assert found is not None, f"unreadable shm_size {value!r}"
    scale = {"": 1, "b": 1, "k": 1024, "m": _MIB, "g": 1024 * _MIB}[found.group(2)]
    return int(found.group(1)) * scale


def _is_postgres(image: str) -> bool:
    name = re.split(r"[:@]", image.rsplit("/", 1)[-1], maxsplit=1)[0]
    return name in _PG_IMAGES


def _command_text(service: dict) -> str:
    command = service.get("command") or ""
    return " ".join(command) if isinstance(command, list) else str(command)


def _tracked_compose_files() -> list[str]:
    listed = subprocess.run(
        ["git", "-C", str(_REPO), "ls-files"], capture_output=True, text=True, check=True
    ).stdout.splitlines()
    return [p for p in listed if re.search(r"(^|/)[^/]*compose[^/]*\.ya?ml$", p)]


def _documents(tmp_path_factory: pytest.TempPathFactory) -> dict[str, dict]:
    docs = {p: yaml.safe_load((_REPO / p).read_text()) or {} for p in _tracked_compose_files()}
    rendered = re.sub(r"\$\$\{", "${", (_REPO / _TFTPL).read_text())
    rendered = rendered.replace("${coordinator_internal_address}", "10.128.0.5")
    docs[_TFTPL] = yaml.safe_load(rendered)
    docs[_FIRST_LAUNCH] = _compose(tmp_path_factory.mktemp("first-launch"))
    return docs


def _runs_the_client_alone(service: dict) -> bool:
    """A service of a PostgreSQL image whose command is psql runs no server, so no shared memory
    (docker-compose.core.yml's postgres-source-login, REQ-2387)."""
    command = service.get("command")
    return isinstance(command, list) and bool(command) and command[0] == "psql"


@pytest.fixture(scope="module")
def postgres_services(tmp_path_factory) -> dict[str, dict]:
    """Every service that runs PostgreSQL, or raises a PostgreSQL service's connections."""
    found = {}
    for path, doc in _documents(tmp_path_factory).items():
        for name, service in (doc.get("services") or {}).items():
            service = service or {}
            if _runs_the_client_alone(service):
                continue
            if _is_postgres(str(service.get("image") or "")) or (
                "max_connections=" in _command_text(service)
            ):
                found[f"{path}::{name}"] = service
    return found


def test_the_deployments_postgres_services_are_all_found(postgres_services):
    assert {
        f"{_TFTPL}::control-db",
        f"{_FIRST_LAUNCH}::region-pg-eu",
        f"{_FIRST_LAUNCH}::region-pg-us",
        "packaging/linux/demo-stores/docker-compose.shared.yml::postgres",
        "docker-compose.core.yml::postgres",
        "docker-compose.test.yml::postgres",
    } <= set(postgres_services)


def test_every_postgres_service_has_shm_for_its_connections(postgres_services):
    short = []
    for key, service in sorted(postgres_services.items()):
        found = re.search(r"max_connections=(\d+)", _command_text(service))
        connections = int(found.group(1)) if found else _DEFAULT_MAX_CONNECTIONS
        need = _required_bytes(connections)
        declared = service.get("shm_size")
        have = _shm_bytes(declared) if declared is not None else 0
        if have < need:
            short.append(f"{key}: shm_size {declared!r} < {need // _MIB}m ({connections} conns)")
    assert not short, "\n".join(short)


def test_the_cloud_control_db_has_its_2000_connections_shm(postgres_services):
    """2000: the sandbox tier's 1728 (48 processes at the pool floor, sandbox_pg_budget) and the
    coordinator's and regions tier's processes (tests/unit/test_sandbox_supervisor_deploy.py)."""
    service = postgres_services[f"{_TFTPL}::control-db"]
    assert "max_connections=2000" in _command_text(service)
    assert _shm_bytes(service["shm_size"]) >= _required_bytes(2000)


# --- PostgreSQL run outside compose: the Helm chart, CI service containers, the perf bench ---

_CHART = "helm/provisa"
_WORKFLOWS = ".github/workflows"


def _render_chart(*sets: str) -> list[dict]:
    import shutil

    helm = shutil.which("helm")
    assert helm is not None, "the helm CLI is required to verify the chart"
    cmd = [
        helm,
        "template",
        "rel",
        str(_REPO / _CHART),
        "--set",
        "encryption.existingSecret=provisa-master-key",
        "--set",
        "credentials.existingSecret=provisa-credentials",
        "--set",
        "auth.provider=none",
    ]
    for s in sets:
        cmd += ["--set", s]
    done = subprocess.run(cmd, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return [d for d in yaml.safe_load_all(done.stdout) if isinstance(d, dict)]


def _chart_postgres_pod(*sets: str) -> dict:
    stateful = next(
        d
        for d in _render_chart(*sets)
        if d["kind"] == "StatefulSet" and d["metadata"]["name"] == "rel-postgresql"
    )
    return stateful["spec"]["template"]["spec"]


@pytest.mark.parametrize("connections", [100, 400])
def test_the_helm_postgres_pod_has_dev_shm_for_its_connections(connections):
    """Kubernetes gives a pod 64 MiB of /dev/shm: an in-memory emptyDir at /dev/shm replaces it."""
    pod = _chart_postgres_pod(f"postgresql.maxConnections={connections}")
    container = pod["containers"][0]
    assert f"max_connections={connections}" in " ".join(container["args"])
    mount = next(m for m in container["volumeMounts"] if m["mountPath"] == "/dev/shm")
    volume = next(v for v in pod["volumes"] if v["name"] == mount["name"])
    assert volume["emptyDir"]["medium"] == "Memory"
    limit = volume["emptyDir"]["sizeLimit"]
    assert limit.endswith("Mi")
    assert int(limit[:-2]) * _MIB >= _required_bytes(connections)


def test_every_ci_postgres_service_container_has_shm_for_its_connections():
    short = []
    found = 0
    for path in sorted((_REPO / _WORKFLOWS).glob("*.y*ml")):
        doc = yaml.safe_load(path.read_text()) or {}
        for job_name, job in (doc.get("jobs") or {}).items():
            for name, service in ((job or {}).get("services") or {}).items():
                if not _is_postgres(str((service or {}).get("image") or "")):
                    continue
                found += 1
                options = str(service.get("options") or "")
                size = re.search(r"--shm-size[= ](\S+)", options)
                have = _shm_bytes(size.group(1)) if size else 0
                need = _required_bytes(_DEFAULT_MAX_CONNECTIONS)
                if have < need:
                    short.append(f"{path.name}::{job_name}::{name}: --shm-size {have // _MIB}m")
    assert found >= 13
    assert not short, "\n".join(short)


def test_the_perf_bench_local_proof_postgres_has_shm_for_its_connections():
    source = (_REPO / "demo/named/perf/bench/local_proof.py").read_text()
    connections = int(re.search(r"max_connections=(\d+)", source).group(1))
    declared = re.search(r'shm_size="([^"]+)"', source).group(1)
    assert _shm_bytes(declared) >= _required_bytes(connections)
