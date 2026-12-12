# Copyright (c) 2026 Kenneth Stott
# Canary: 4d379a2f-215e-44d5-9455-8f8aa247cbb9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2399: the Redis the chart, docker-compose.core.yml and the control-plane node's compose
(packaging/linux/first-launch.sh) start has a maxmemory below its container's memory limit.

``cache.parts`` reads maxmemory before each batch it writes: at 0 it sees no limit, and an answer
larger than the container gets Redis killed for memory instead of streaming uncached. The maxmemory
is derived from the limit, so raising one raises the other, and the policy is ``noeviction``: one
answer never evicts the rest.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
CHART = REPO / "helm" / "provisa"
_REQUIRED = ["encryption.existingSecret=k", "credentials.existingSecret=c", "auth.provider=none"]
MI = 1024**2
GI = 1024**3


def _helm(*sets: str) -> subprocess.CompletedProcess[str]:
    helm = shutil.which("helm")
    assert helm is not None, "the helm CLI is required to verify the chart"
    cmd = [helm, "template", "rel", str(CHART)]
    for s in (*_REQUIRED, *sets):
        cmd += ["--set", s]
    return subprocess.run(cmd, capture_output=True, text=True)


def _chart_redis(*sets: str) -> dict:
    r = _helm(*sets)
    assert r.returncode == 0, r.stderr
    (redis,) = [
        d
        for d in yaml.safe_load_all(r.stdout)
        if d and d["kind"] == "StatefulSet" and d["metadata"]["name"] == "rel-redis"
    ]
    (container,) = redis["spec"]["template"]["spec"]["containers"]
    return container


def _option(command: list[str], name: str) -> str:
    assert command.count(name) == 1, command
    return command[command.index(name) + 1]


# -- the chart -------------------------------------------------------------------------------------


def test_the_chart_s_redis_is_bounded_below_its_container_limit():
    redis = _chart_redis()
    assert redis["resources"]["limits"]["memory"] == "512Mi"
    assert int(_option(redis["command"], "--maxmemory")) == 384 * MI


def test_the_chart_s_redis_evicts_nothing():
    assert _option(_chart_redis()["command"], "--maxmemory-policy") == "noeviction"


@pytest.mark.parametrize(
    ("limit", "maxmemory"),
    [
        ("4Gi", 3 * GI),
        ("1.5Gi", GI * 9 // 8),
        ("2G", 1_500_000_000),
        ("800M", 600_000_000),
        ("1048576Ki", 768 * MI),
        ("1073741824", 768 * MI),
    ],
)
def test_the_chart_s_maxmemory_follows_the_limit(limit, maxmemory):
    redis = _chart_redis(f"redis.resources.limits.memory={limit}")
    assert str(redis["resources"]["limits"]["memory"]) == limit
    assert int(_option(redis["command"], "--maxmemory")) == maxmemory


def test_the_chart_s_share_of_the_limit_is_a_value():
    redis = _chart_redis("redis.resources.limits.memory=4Gi", "redis.maxmemoryPercent=50")
    assert int(_option(redis["command"], "--maxmemory")) == 2 * GI


@pytest.mark.parametrize(
    ("value", "named"),
    [
        ("redis.resources.limits.memory=null", "redis.resources.limits.memory"),
        ("redis.resources.limits.memory=lots", "redis.resources.limits.memory"),
        ("redis.maxmemoryPercent=100", "redis.maxmemoryPercent"),
        ("redis.maxmemoryPercent=0", "redis.maxmemoryPercent"),
    ],
)
def test_the_chart_refuses_a_redis_with_no_bound_below_its_limit(value, named):
    r = _helm(value)
    assert r.returncode != 0
    assert named in r.stderr


def test_an_external_redis_needs_no_bound_from_the_chart():
    r = _helm("redis.host=redis.example.com", "redis.resources.limits.memory=null")
    assert r.returncode == 0, r.stderr


# -- the compose files: docker-compose.core.yml (macOS, Windows, the AppImage, a primary node) and
#    the one first-launch.sh writes on a control-plane node ------------------------------------------


def _core(tmp_path: Path) -> dict:
    return yaml.safe_load((REPO / "docker-compose.core.yml").read_text())


def _control_plane(tmp_path: Path) -> dict:
    """The file first-launch.sh writes, written by its own function."""
    script = (REPO / "packaging" / "linux" / "first-launch.sh").read_text()
    start = script.index("write_control_plane_compose() {")
    body = script[start : script.index("\n}\n", start) + 3]
    prelude = 'set -e; ok() { :; }; ROLE=control-plane; PROVISA_HOME="$1"; CERT_DIR=/certs\n'
    subprocess.run(
        ["bash", "-c", f"{prelude}{body}write_control_plane_compose", "_", str(tmp_path)],
        check=True,
    )
    return yaml.safe_load((tmp_path / "compose-control-plane.yml").read_text())


_COMPOSE = pytest.mark.parametrize(
    "compose", [_core, _control_plane], ids=["core", "control-plane"]
)


def test_no_other_packaged_file_starts_a_redis():
    """Every other install runs one of the two below, or Redis embedded in the process."""
    files = [
        *REPO.glob("docker-compose*.yml"),
        *(p for p in (REPO / "packaging").rglob("*") if p.suffix in {".sh", ".yml", ".ps1"}),
    ]
    starts = {
        str(p.relative_to(REPO))
        for p in files
        if re.search(r"^\s*image: *\"?redis[:/]", p.read_text(), re.MULTILINE)
    }
    assert starts == {"docker-compose.core.yml", "packaging/linux/first-launch.sh"}


def _interpolated(value: str, env: dict[str, str]) -> str:
    """``value`` as Docker Compose reads it: ``${VAR:-default}`` and ``${VAR:?message}`` filled
    in, and ``$$`` as a literal ``$``."""

    def fill(m: re.Match[str]) -> str:
        if m[0] == "$$":
            return "$"
        return env.get(m["name"], m["arg"]) if m["op"] == "-" else env[m["name"]]

    return re.sub(r"\$\$|\$\{(?P<name>\w+):(?P<op>[-?])(?P<arg>[^}]*)\}", fill, value)


def _compose_redis(
    compose: Callable[[Path], dict], tmp_path: Path, **env: str
) -> tuple[int, list[str]]:
    """The compose file's Redis: its memory limit in bytes, and the arguments its entrypoint
    hands the image's own (a stub here, which prints them)."""
    redis = compose(tmp_path)["services"]["redis"]
    env = {"PROVISA_REDIS_PASSWORD": "pw", **env}
    stub = tmp_path / "docker-entrypoint.sh"
    stub.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
    stub.chmod(0o755)
    argv = [_interpolated(a, env) for a in (*redis["entrypoint"], *redis["command"])]
    started = subprocess.run(
        argv,
        env={
            "PATH": f"{tmp_path}{os.pathsep}/usr/bin:/bin",
            **{k: _interpolated(v, env) for k, v in redis["environment"].items()},
        },
        capture_output=True,
        text=True,
        check=True,
    )
    limit = re.fullmatch(r"(\d+)m", _interpolated(redis["mem_limit"], env))
    assert limit is not None, redis["mem_limit"]
    return int(limit[1]) * MI, started.stdout.splitlines()


def _mb(value: str) -> int:
    m = re.fullmatch(r"(\d+)mb", value)
    assert m is not None, value
    return int(m[1]) * MI


@_COMPOSE
def test_the_compose_redis_is_bounded_below_its_container_limit(compose, tmp_path):
    limit, command = _compose_redis(compose, tmp_path)
    assert limit == GI
    assert _mb(_option(command, "--maxmemory")) == 768 * MI


@_COMPOSE
def test_the_compose_maxmemory_follows_the_limit(compose, tmp_path):
    limit, command = _compose_redis(compose, tmp_path, PROVISA_REDIS_MEMORY_MB="8192")
    assert limit == 8 * GI
    assert _mb(_option(command, "--maxmemory")) == 6 * GI


@_COMPOSE
def test_the_compose_redis_evicts_nothing_and_keeps_its_password(compose, tmp_path):
    _, command = _compose_redis(compose, tmp_path)
    # The image's entrypoint drops root only for a command that starts with redis-server.
    assert command[0] == "redis-server"
    assert _option(command, "--requirepass") == "pw"
    assert _option(command, "--maxmemory-policy") == "noeviction"
