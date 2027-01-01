# Copyright (c) 2026 Kenneth Stott
# Canary: 5b7e0c92-3f4d-4a18-9d26-c1e87a40f6b3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The list job of Conformance (functions) (REQ-2167): a dispatch naming a finished run of its
branch writes expected/functions.json and the polyfill pages from that run's merged result inside
CI and commits them to the branch, measures nothing, and refuses every other run or ref."""

# Requirements: REQ-2167, REQ-2236

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
PATH = ".github/workflows/conformance-functions.yml"
SHA = "b3c1fa6b4e50f7d4fcbe34ad462b17aeb7efb746"
LIST = "scripts/conformance/expected/functions.json"
PAGE = "docs/conformance/polyfill/index.md"


def _workflow() -> dict:
    return yaml.safe_load((REPO / PATH).read_text())


def _step(name: str) -> dict:
    return next(s for s in _workflow()["jobs"]["list"]["steps"] if s.get("name") == name)


def _bash(script: str, cwd: Path, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", script],
        cwd=cwd,
        env={**os.environ, **env},
        capture_output=True,
        text=True,
    )


def _program(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/bash\n{body}\n")
    path.chmod(0o755)


def test_a_dispatch_naming_a_run_runs_the_list_job_alone():
    jobs = _workflow()["jobs"]
    assert jobs["list"]["if"] == "${{ inputs.list_from_run != '' }}"
    assert "needs" not in jobs["list"]
    assert jobs["plan"]["if"] == "${{ inputs.list_from_run == '' }}"
    # The rest follow the plan: a skipped plan skips the legs, and the merge asks for its success.
    assert set(jobs) == {"list", "plan", "probe", "merge"}
    assert jobs["probe"]["needs"] == "plan" and "if" not in jobs["probe"]
    assert "needs.plan.result == 'success'" in jobs["merge"]["if"]


def test_a_list_dispatch_never_cancels_a_measurement_of_its_branch():
    group = _workflow()["concurrency"]["group"]
    assert group == (
        "conformance-functions-${{ inputs.list_from_run && 'list-' || '' }}${{ github.ref }}"
    )


def test_only_the_list_job_can_write_to_the_repository():
    doc = _workflow()
    assert doc["permissions"] == {"contents": "read"}
    assert doc["jobs"]["list"]["permissions"] == {"contents": "write", "actions": "read"}
    assert [n for n, job in doc["jobs"].items() if "permissions" in job] == ["list"]


def _refusal(tmp_path: Path, **given: str) -> tuple[subprocess.CompletedProcess[str], str]:
    run = {"path": PATH, "branch": "fix/x", "status": "completed"}
    run.update({k: given.pop(k) for k in tuple(run) if k in given})
    line = "\\t".join((run["path"], run["branch"], run["status"], SHA))
    _program(tmp_path / "bin" / "gh", f"printf '{line}\\n'")
    out = tmp_path / "output"
    out.touch()
    env = {
        "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
        "GITHUB_REPOSITORY": "o/r",
        "GITHUB_REF": "refs/heads/fix/x",
        "GITHUB_REF_NAME": "fix/x",
        "GITHUB_OUTPUT": str(out),
        "RUN": "51759680003",
        "JOB": "R522-LASTVAL",
        **given,
    }
    done = _bash(_step("Refuse a run this branch cannot list")["run"], tmp_path, **env)
    return done, out.read_text()


def test_a_finished_run_of_the_branch_is_taken_with_the_commit_it_tested(tmp_path):
    done, out = _refusal(tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    assert out == f"sha={SHA}\n"


@pytest.mark.parametrize(
    ("given", "said"),
    [
        ({"GITHUB_REF": "refs/heads/main", "GITHUB_REF_NAME": "main", "branch": "main"}, "main"),
        (
            {
                "GITHUB_REF": "refs/heads/release/v1",
                "GITHUB_REF_NAME": "release/v1",
                "branch": "release/v1",
            },
            "release/v1 takes no list commit",
        ),
        ({"GITHUB_REF": "refs/tags/v1", "GITHUB_REF_NAME": "v1", "branch": "v1"}, "not a branch"),
        ({"branch": "fix/other"}, "is of branch fix/other, not of fix/x"),
        ({"status": "queued"}, "is queued, not finished"),
        ({"status": "in_progress"}, "is in_progress, not finished"),
        ({"path": ".github/workflows/unit-tests.yml"}, "not of this workflow"),
        ({"RUN": "1; true"}, "is not a run id"),
        ({"JOB": ""}, "list_job is empty"),
    ],
    ids=["main", "release", "tag", "other branch", "queued", "running", "workflow", "id", "job"],
)
def test_a_run_the_branch_cannot_list_is_refused_by_name(tmp_path, given, said):
    done, out = _refusal(tmp_path, **given)
    assert done.returncode == 1
    assert "::error::" in done.stdout and said in done.stdout
    assert out == ""


def test_the_list_is_written_from_the_named_runs_result_and_then_the_pages(tmp_path):
    steps = _workflow()["jobs"]["list"]["steps"]
    names = [s.get("name", s.get("uses")) for s in steps]
    assert names == [
        "Refuse a run this branch cannot list",
        "actions/checkout@v4",
        "Set up Python",
        "Take the run's merged result",
        "Write the list and the pages that name its run",
        "Commit them to the branch",
    ]
    taken = _step("Take the run's merged result")["with"]
    assert taken["run-id"] == "${{ inputs.list_from_run }}"
    # What the merge job uploads, at the path it uploads it from.
    upload = next(
        s
        for s in _workflow()["jobs"]["merge"]["steps"]
        if s.get("name") == "Upload the data file and the pages"
    )["with"]
    assert taken["name"] == upload["name"]
    assert "scripts/conformance/function_support.json" in upload["path"].split()

    calls = tmp_path / "calls"
    _program(tmp_path / ".venv/bin/python", f'echo "$*" >> "{calls}"')
    write = _step("Write the list and the pages that name its run")
    assert write["env"] == {"SHA": "${{ steps.run.outputs.sha }}"}
    env = {"RUNNER_TEMP": "/t", "RUN": "51759680003", "JOB": "R522-LASTVAL", "SHA": SHA}
    done = _bash(write["run"], tmp_path, **env)
    assert done.returncode == 0, done.stderr
    baseline, pages = calls.read_text().splitlines()
    assert baseline.startswith(
        "scripts/conformance/functions_baseline.py "
        "/t/run/scripts/conformance/function_support.json --job R522-LASTVAL --since 2"
    )
    assert baseline.endswith("--run 51759680003 --sha b3c1fa6b4e")
    assert pages == "scripts/gen_polyfill_docs.py"


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _write(root: Path, name: str, text: str) -> None:
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(text)


def _checkout(tmp_path: Path) -> tuple[Path, Path]:
    """A bare origin whose fix/x holds the list and a page, and a detached clone of it, as
    actions/checkout leaves one."""
    origin, work = tmp_path / "origin", tmp_path / "work"
    _git(tmp_path, "init", "-q", "--bare", str(origin))
    _git(tmp_path, "init", "-q", str(work))
    for name in (LIST, PAGE, "other.txt"):
        _write(work, name, "before")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "start")
    _git(work, "remote", "add", "origin", str(origin))
    _git(work, "push", "-q", "origin", "HEAD:refs/heads/fix/x")
    _git(work, "checkout", "-q", "--detach")
    return origin, work


def _commit(work: Path, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    env = {
        "RUN": "51759680003",
        "GITHUB_REF": "refs/heads/fix/x",
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
    }
    return _bash(_step("Commit them to the branch")["run"], work, **env)


def test_the_list_and_the_pages_and_nothing_else_are_committed_to_the_branch(tmp_path):
    origin, work = _checkout(tmp_path)
    for name in (LIST, PAGE, "other.txt"):
        _write(work, name, "after")
    done = _commit(work, tmp_path)
    assert done.returncode == 0, done.stderr
    changed = _git(origin, "show", "--name-only", "--format=%s", "fix/x").splitlines()
    assert changed[0] == "test(conformance): functions expected list to run 51759680003 (REQ-2167)"
    assert set(changed[1:]) - {""} == {LIST, PAGE}


def test_a_branch_that_moved_on_since_the_dispatch_is_not_overwritten(tmp_path):
    origin, work = _checkout(tmp_path)
    _git(work, "commit", "-q", "--allow-empty", "-m", "newer")
    _git(work, "push", "-q", "origin", "HEAD:refs/heads/fix/x")
    newer = _git(work, "rev-parse", "HEAD")
    _git(work, "checkout", "-q", "HEAD~1")
    _write(work, LIST, "after")
    assert _commit(work, tmp_path).returncode != 0
    assert _git(origin, "rev-parse", "fix/x") == newer
