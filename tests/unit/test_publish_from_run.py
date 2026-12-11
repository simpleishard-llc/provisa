# Copyright (c) 2026 Kenneth Stott
# Canary: a1be2557-84ff-4986-a760-d538a364aed9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-1989 (PUBLISH ONLY WHAT PASSED): a release may publish the builds of an earlier run of
build-dmg.yml (its publish_from_run input) only when that run built this version and every one of
its build legs and its install test passed. scripts/ci/publish_from_run.py."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]


def _module():
    spec = importlib.util.spec_from_file_location(
        "publish_from_run", REPO / "scripts" / "ci" / "publish_from_run.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


source = _module()

VERSION = "v0.1.0-alpha.516"
RUN = {
    "path": ".github/workflows/build-dmg.yml",
    "head_branch": VERSION,
    "status": "completed",
    "head_sha": "b648098c01bacb17891219d3319bc31d385f123a",
}
# Release 516's run 48795516364, as it ended: every build leg green, the PyPI uploads red.
JOBS = [
    {"name": "The version is a release tag", "conclusion": "success"},
    {"name": "Platform connector block / Build", "conclusion": "success"},
    {"name": "Prebuilt inputs / DuckDB extension wheels / Publish duckdb", "conclusion": "skipped"},
    {"name": "macOS installers / Notarize", "conclusion": "success"},
    {"name": "Install on a Linux host / The run's own wheels", "conclusion": "success"},
    {"name": "Install on a Linux host / install-host.sh", "conclusion": "success"},
    {"name": "The release's full set, green on its commit", "conclusion": "success"},
    {"name": "Publish client, notebook, SDK to PyPI", "conclusion": "failure"},
    {"name": "Publish spaCy model to PyPI", "conclusion": "failure"},
    {"name": "Publish provisa to PyPI", "conclusion": "skipped"},
    {"name": "Attach and publish", "conclusion": "skipped"},
]


def test_release_516s_run_is_a_source_its_publications_failing_aside():
    assert source.judge(RUN, JOBS, VERSION) == []


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"path": ".github/workflows/ci.yml"}, "not a run of"),
        ({"head_branch": "release/v0.1.0-alpha.516"}, "not this version"),
        ({"status": "in_progress"}, "not finished"),
    ],
)
def test_a_run_of_another_workflow_version_or_still_running_is_refused(change, message):
    problems = source.judge({**RUN, **change}, JOBS, VERSION)
    assert len(problems) == 1 and message in problems[0], problems


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", None])
def test_a_build_leg_that_did_not_pass_is_refused(conclusion):
    jobs = [*JOBS, {"name": "Windows installers / Sign", "conclusion": conclusion}]
    problems = source.judge(RUN, jobs, VERSION)
    assert problems == [f"Windows installers / Sign: {conclusion}, not success"], problems


def test_an_install_test_not_green_or_absent_is_refused():
    failed = [
        {**job, "conclusion": "skipped"} if job["name"].endswith("install-host.sh") else job
        for job in JOBS
    ]
    assert source.judge(RUN, failed, VERSION) == [
        "Install on a Linux host / install-host.sh: skipped: the install test did not pass"
    ]
    absent = [job for job in JOBS if not job["name"].startswith("Install on a Linux host")]
    assert source.judge(RUN, absent, VERSION) == [
        "the run has no install test (Install on a Linux host)"
    ]
