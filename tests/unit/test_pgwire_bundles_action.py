# Copyright (c) 2026 SimpleIsHard LLC
# Canary: eccc98b3-5272-4c80-a2bc-94cfaeb63da7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every job reads the pgwire bundles from the copy .github/actions/pgwire-bundles keeps (REQ-294).

Four live lanes restored that copy into ~/.cache/provisa/runtime_deps and then staged into a
directory of their own (PROVISA_RUNTIME_DEPS_CACHE), which held none of it: each asked Maven Central
for pgwire-shared and was refused with HTTP 429 (runs 49395077507 and 49397925592).
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
ACTION = REPO / ".github/actions/pgwire-bundles"
USES = "./.github/actions/pgwire-bundles"
ROOT_ENV = "PROVISA_RUNTIME_DEPS_CACHE"
#: A command that fetches a bundle the cache root lacks.
_FETCHERS = re.compile(r"stage_pgwire_bundles|download_maven_bundle")


def _jobs() -> list[tuple[str, dict, dict, dict]]:
    """(where, the job, its workflow's jobs, its workflow) for every job of every workflow."""
    found = []
    for path in sorted((REPO / ".github/workflows").glob("*.yml")):
        doc = yaml.safe_load(path.read_text())
        jobs = doc.get("jobs") or {}
        found += [(f"{path.name}:{name}", job, jobs, doc) for name, job in jobs.items()]
    return found


def _phases(job: dict) -> list[str]:
    return [s["with"]["phase"] for s in job.get("steps") or [] if s.get("uses") == USES]


_USING = [found for found in _jobs() if _phases(found[1])]


def test_the_live_lanes_are_among_the_jobs_checked():
    lanes = "integration-suite-lanes.yml"
    assert {
        f"{lanes}:salesforce",
        f"{lanes}:athena",
        f"{lanes}:servicenow",
        f"{lanes}:microsoft_365",
        f"{lanes}:google_workspace",
        f"{lanes}:warehouse",
        "lane.yml:lane",
        "nixos.yml:host",
        "nixos.yml:lane",
    } <= {where for where, *_ in _USING}


@pytest.mark.parametrize(
    "job, doc", [(job, doc) for _, job, _, doc in _USING], ids=[where for where, *_ in _USING]
)
def test_no_job_that_takes_the_kept_bundles_reads_them_elsewhere(job, doc):
    steps = job["steps"]
    for env in (doc.get("env"), job.get("env"), *(s.get("env") for s in steps)):
        assert ROOT_ENV not in (env or {})
    for step in steps:
        run = step.get("run") or ""
        # A NixOS guest has a filesystem of its own, which its job copies the bundles into.
        if ROOT_ENV in run:
            assert "packaging/nixos/vm-run" in run and '"$PROVISA_PGWIRE_BUNDLES"' in run, run


@pytest.mark.parametrize(
    "job, jobs",
    [(job, jobs) for _, job, jobs, _ in _USING if "restore" in _phases(job)],
    ids=[where for where, job, *_ in _USING if "restore" in _phases(job)],
)
def test_a_restoring_job_waits_for_the_priming_job(job, jobs):
    if "prime" in _phases(job):  # ci-leaf-check.yml primes, removes the copy and restores it
        assert _phases(job).index("prime") < _phases(job).index("restore")
        return
    if "pgwire-bundles" not in jobs:
        # lane.yml: its caller primes (test_parallel_jobs_restore_the_pgwire_bundles_one_job_staged)
        assert list(jobs) == ["lane"]
        return
    needs = job["needs"]
    assert "pgwire-bundles" in ([needs] if isinstance(needs, str) else needs)
    assert _phases(jobs["pgwire-bundles"]) == ["prime"]


def test_no_workflow_step_fetches_a_bundle():
    """The action's own staging, on a priming miss, is the one fetch. The NixOS lane's guest runs
    the Ubuntu lanes' staging line, over the bundles its job copied in."""
    fetching = [
        (where, step.get("name"))
        for where, job, *_ in _jobs()
        for step in job.get("steps") or []
        if _FETCHERS.search(step.get("run") or "")
    ]
    assert fetching == [("nixos.yml:lane", "Stage DuckDB extensions and connector bundles")]


def _check_root(cache: str | None, kept: str) -> subprocess.CompletedProcess[str]:
    steps = yaml.safe_load((ACTION / "action.yml").read_text())["runs"]["steps"]
    [step] = [s for s in steps if s.get("id") == "root"]
    env = {k: v for k, v in os.environ.items() if k != ROOT_ENV} | {"DIR": kept}
    if cache is not None:
        env[ROOT_ENV] = cache
    return subprocess.run(
        ["bash", "-eo", "pipefail", "-c", step["run"]], env=env, capture_output=True, text=True
    )


def test_a_job_that_reads_its_bundles_elsewhere_is_refused():
    refused = _check_root("/work/.runtime-deps", "/home/runner/.cache/provisa/runtime_deps")
    assert refused.returncode == 1
    assert "/work/.runtime-deps" in refused.stdout
    assert "/home/runner/.cache/provisa/runtime_deps" in refused.stdout


@pytest.mark.parametrize("cache", [None, "/kept"])
def test_a_job_that_reads_the_kept_bundles_goes_on(cache):
    assert _check_root(cache, "/kept").returncode == 0


def test_the_root_is_checked_before_anything_is_restored_or_staged():
    steps = yaml.safe_load((ACTION / "action.yml").read_text())["runs"]["steps"]
    ids = [s.get("id") for s in steps]
    assert ids.index("pins") < ids.index("root") < ids.index("restore")
    assert "if" not in steps[ids.index("root")]


def _own(tmp_path: Path, script: Path, args: list[str], ref: str, gh_body: str | None, cwd: Path):
    """Run an own.sh as its action step does; ``gh`` answers every call with ``gh_body``, or refuses
    every call when it is None: main and release/* ask nobody."""
    gh = tmp_path / "bin/gh"
    gh.parent.mkdir(exist_ok=True)
    if gh_body is None:
        gh.write_text("#!/usr/bin/env bash\nexit 1\n")
    else:
        body = tmp_path / "gh-body"
        body.write_text(gh_body)
        gh.write_text(f"#!/usr/bin/env bash\ncat '{body}'\n")
    gh.chmod(0o755)
    output = tmp_path / "output"
    subprocess.run(
        ["bash", str(script), *args],
        cwd=cwd,
        env={
            "PATH": f"{gh.parent}:{os.environ['PATH']}",
            "GITHUB_REF": ref,
            "GITHUB_REPOSITORY": "o/r",
            "GITHUB_OUTPUT": str(output),
            "RUNNER_TEMP": str(tmp_path),
        },
        check=True,
        capture_output=True,
    )
    return output.read_text()


_PINS = REPO / "provisa/runtime_deps/pgwire_bundles.py"


def _key(pin_file: str) -> str:
    out = subprocess.run(
        ["python3", str(ACTION / "pins.py")],
        input=pin_file,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    [key] = [line for line in out.splitlines() if line.startswith("key=")]
    return key


@pytest.mark.parametrize(
    "ref, mains_changed, saved",
    [
        ("refs/heads/main", None, "true"),
        ("refs/heads/release/v0.1.0-alpha.999", None, "true"),
        # No other ref can read a tag's entry, whatever its pins: it asks nobody and saves none.
        ("refs/tags/v0.1.0-alpha.999", None, "false"),
        ("refs/heads/fix/x", False, "false"),
        ("refs/heads/fix/x", True, "true"),
    ],
    ids=["main", "release", "tag", "branch-with-mains-pins", "branch-with-its-own-pins"],
)
def test_main_and_a_release_save_the_bundles_a_branch_only_with_pins_of_its_own(
    tmp_path, ref, mains_changed, saved
):
    """UI e2e (core lane) run 50922134576 on release/v0.1.0-alpha.520: main's kept entry had been
    evicted since its keep run four hours earlier, the release's pins were main's so it saved no
    copy of its own, and every release lane run asked Maven Central again (HTTP 429). A release,
    like main, keeps what it staged; a feature or fix branch still saves only pins main lacks."""
    pins = _PINS.read_text()
    mains = None if mains_changed is None else pins
    if mains_changed:
        tag = re.search(r'^RELEASE_TAG = "([^"]+)"', pins, re.M)
        assert tag, "pgwire_bundles.py names its RELEASE_TAG"
        mains = pins.replace(f'"{tag.group(1)}"', f'"{tag.group(1)}-other"', 1)
    out = _own(
        tmp_path,
        ACTION / "own.sh",
        ["provisa/runtime_deps/pgwire_bundles.py", str(ACTION / "pins.py"), _key(pins)],
        ref,
        mains,
        REPO,
    )
    assert out == f"save={saved}\n"


@pytest.mark.parametrize(
    "ref, mains_same, saved",
    [
        ("refs/heads/main", None, "true"),
        ("refs/heads/release/v0.1.0-alpha.999", None, "true"),
        # No other ref can read a tag's entry, whatever its pins: it asks nobody and saves none.
        ("refs/tags/v0.1.0-alpha.999", None, "false"),
        ("refs/heads/fix/x", True, "false"),
        ("refs/heads/fix/x", False, "true"),
    ],
    ids=["main", "release", "tag", "branch-with-mains-file", "branch-with-its-own-file"],
)
def test_main_and_a_release_save_the_maven_jars_a_branch_only_with_a_file_of_its_own(
    tmp_path, ref, mains_same, saved
):
    """The same rule for the maven-jars and python-runtime-wheels entries (maven-jars/own.sh): main
    held none of them at run 50922134576, so a release that saved none asked Maven Central again."""
    script = "tests/maven_jars.py"
    ours = subprocess.run(
        ["git", "-C", str(REPO), "rev-parse", f"HEAD:{script}"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    mains = None if mains_same is None else (ours if mains_same else "0" * 40) + "\n"
    out = _own(tmp_path, REPO / ".github/actions/maven-jars/own.sh", [script], ref, mains, REPO)
    assert out == f"save={saved}\n"
