# Copyright (c) 2026 Kenneth Stott
# Canary: 3e1f7c52-9a4d-4b86-b0e2-7d5c1a8f6e93
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The core lanes run the JDBC driver's `mvn verify` from a Maven repository the run filled once.

tests/integration/test_jdbc_driver_e2e.py runs Maven with ~/.m2/repository as its read-only tail.
The core lanes once restored setup-java's `cache: maven` entry there, which the unit job
`mvn test jdbc-driver` saves under the same key: it holds no package- or verify-phase plugin, and
a lane never saves over an exact hit, so every run fetched maven-jar, maven-shade and failsafe's
JUnit provider from Maven Central beside the other lanes and was refused with HTTP 429 (release 520
run 51126072038). These guards hold the fix: one job fills the repository by running `verify` as
the test runs it, and each core lane needs that job and restores exactly its entry, failing on a
miss instead of asking Maven Central."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO / ".github" / "workflows"
_M2 = "~/.m2/repository"


def _load(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text())


def _cache_steps(steps: list[dict], action: str) -> list[dict]:
    return [
        step
        for step in steps
        if str(step.get("uses", "")).startswith(f"actions/cache/{action}@")
        and (step.get("with") or {}).get("path") == _M2
    ]


def _prime() -> dict:
    return _load("integration-suite-lanes.yml")["jobs"]["jdbc-driver-maven"]


def _lane_steps() -> list[dict]:
    return _load("lane.yml")["jobs"]["lane"]["steps"]


def test_the_suite_lanes_need_the_job_that_fills_the_repository():
    suite = _load("integration-suite-lanes.yml")["jobs"]["suite"]
    assert "jdbc-driver-maven" in suite["needs"]
    # The lanes that run the JDBC test (the core lanes, which get Java) restore it.
    assert suite["with"]["jdbc-driver-maven"] == suite["with"]["java"]


def test_the_fill_runs_verify_as_the_test_does_and_saves_under_the_pom_hash():
    steps = _prime()["steps"]
    restores = _cache_steps(steps, "restore")
    saves = _cache_steps(steps, "save")
    assert len(restores) == 1 and len(saves) == 1
    key = restores[0]["with"]["key"]
    assert key == saves[0]["with"]["key"]
    assert "hashFiles('jdbc-driver/pom.xml')" in key
    runs = " ".join(str(step.get("run", "")) for step in steps)
    assert re.search(r"\bmvn\b.*-f jdbc-driver/pom\.xml verify\b", runs), runs
    # Into ~/.m2/repository itself, which is what the cache saves.
    assert "maven.repo.local" not in runs
    # failsafe's provider is resolved only when an IT runs: the filter names one that exists.
    it = re.search(r"-Dit\.test=(\w+)#(\w+)", runs)
    assert it, runs
    source = REPO / "jdbc-driver" / "src" / "test" / "java" / "io" / "provisa" / "jdbc"
    assert f"void {it.group(2)}(" in (source / f"{it.group(1)}.java").read_text()


def test_a_lane_restores_exactly_that_entry_and_fails_on_a_miss():
    restores = _cache_steps(_lane_steps(), "restore")
    assert len(restores) == 1
    step = restores[0]
    assert step["if"] == "inputs.jdbc-driver-maven"
    assert step["with"]["key"] == _cache_steps(_prime()["steps"], "restore")[0]["with"]["key"]
    assert step["with"]["fail-on-cache-miss"] is True


def test_a_lane_restores_no_setup_java_maven_cache():
    """That entry is the unit job's `mvn test` set; restored over ~/.m2/repository it would
    stand in for the full one."""
    for step in _lane_steps():
        if str(step.get("uses", "")).startswith("actions/setup-java@"):
            assert "cache" not in (step.get("with") or {}), step
