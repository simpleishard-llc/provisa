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
run 51126072038). These guards hold the fix (.github/actions/jdbc-driver-maven): one job of a run
fills the repository by running `verify` as the test runs it, and each core lane needs that job and
takes its artifact. Only main saves the cache entry, where every branch reads it: each branch once
saved its own, and a run whose copy was evicted downloaded the whole repository again and was
refused (run 51467634294: HTTP 429 for maven-failsafe-plugin)."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO / ".github" / "workflows"
_M2 = "~/.m2/repository"


_ACTION = "./.github/actions/jdbc-driver-maven"


def _load(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text())


def _action_steps() -> dict[str, dict]:
    action = yaml.safe_load((REPO / _ACTION / "action.yml").read_text())
    return {step["name"]: step for step in action["runs"]["steps"]}


def _phases(job: dict) -> list[str]:
    return [s["with"]["phase"] for s in job["steps"] if s.get("uses") == _ACTION]


def _lane_steps() -> list[dict]:
    return _load("lane.yml")["jobs"]["lane"]["steps"]


def test_the_suite_lanes_need_the_job_that_fills_the_repository():
    jobs = _load("integration-suite-lanes.yml")["jobs"]
    assert _phases(jobs["jdbc-driver-maven"]) == ["prime"]
    assert "jdbc-driver-maven" in jobs["suite"]["needs"]
    # The lanes that run the JDBC test (the core lanes, which get Java) restore it.
    assert jobs["suite"]["with"]["jdbc-driver-maven"] == jobs["suite"]["with"]["java"]


def test_the_fill_runs_verify_as_the_test_does_only_when_mains_entry_is_not_there():
    fill = _action_steps()["Resolve what the JDBC driver's verify needs"]
    assert fill["if"] == ("inputs.phase != 'restore' && steps.restore.outputs.cache-hit != 'true'")
    # A refused fetch fails the job: nothing stands in for it.
    assert "continue-on-error" not in fill
    assert re.search(r"\bmvn\b.*-f jdbc-driver/pom\.xml verify\b", fill["run"]), fill["run"]
    # Into ~/.m2/repository itself, which is what the cache and the artifact hold.
    assert "maven.repo.local" not in fill["run"]
    # failsafe's provider is resolved only when an IT runs: the filter names one that exists.
    it = re.search(r"-Dit\.test=(\w+)#(\w+)", fill["run"])
    assert it, fill["run"]
    source = REPO / "jdbc-driver" / "src" / "test" / "java" / "io" / "provisa" / "jdbc"
    assert f"void {it.group(2)}(" in (source / f"{it.group(1)}.java").read_text()


def test_only_main_saves_the_entry_every_branch_restores():
    steps = _action_steps()
    restore = steps["Restore the JDBC driver's Maven repository"]
    save = steps["Cache the JDBC driver's Maven repository"]
    assert restore["with"]["path"] == save["with"]["path"] == _M2
    assert restore["with"]["key"] == save["with"]["key"]
    assert "hashFiles('jdbc-driver/pom.xml')" in save["with"]["key"]
    # A pom main does not have starts from main's newest entry.
    assert save["with"]["key"].startswith(restore["with"]["restore-keys"])
    assert "github.ref == 'refs/heads/main'" in save["if"].split(" && ")
    keeper = _load("pgwire-bundle-cache.yml")
    assert _phases(keeper["jobs"]["keep-jdbc-driver-maven"]) == ["keep"]
    assert {"jdbc-driver/pom.xml", ".github/actions/jdbc-driver-maven/**"} <= set(
        keeper[True]["push"]["paths"]
    )


def test_a_lane_takes_the_repository_from_the_runs_artifact_and_looks_in_no_cache():
    (lane,) = [s for s in _lane_steps() if s.get("uses") == _ACTION]
    assert lane["if"] == "inputs.jdbc-driver-maven"
    assert lane["with"] == {"phase": "restore"}
    steps = _action_steps()
    for step in steps.values():
        if str(step.get("uses", "")).startswith("actions/cache"):
            assert "inputs.phase != 'restore'" in step["if"].split(" && "), step["name"]
    upload = steps["Upload the run's JDBC driver Maven repository"]
    download = steps["Download the run's JDBC driver Maven repository"]
    assert upload["if"] == "inputs.phase == 'prime'"
    assert download["if"] == "inputs.phase == 'restore'"
    assert upload["with"]["name"] == download["with"]["name"]
    assert upload["with"]["if-no-files-found"] == "error"


def test_a_lane_restores_no_setup_java_maven_cache():
    """That entry is the unit job's `mvn test` set; restored over ~/.m2/repository it would
    stand in for the full one."""
    for step in _lane_steps():
        if str(step.get("uses", "")).startswith("actions/setup-java@"):
            assert "cache" not in (step.get("with") or {}), step
