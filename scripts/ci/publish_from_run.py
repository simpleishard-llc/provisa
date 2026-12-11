#!/usr/bin/env python3
# Copyright (c) 2026 Kenneth Stott
# Canary: 15099565-ba41-47b7-a21e-9c6d2580fc4f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Whether a release may publish an earlier run's builds (REQ-1989, PUBLISH ONLY WHAT PASSED).

build-dmg.yml's ``publish_from_run`` input names an earlier run of build-dmg.yml whose builds a
release publishes without building them again (release 516: run 48795516364 built every asset and
only its PyPI uploads failed). Its publish jobs download that run's artifacts, so that run must be
a finished run of build-dmg.yml on this version's tag, from a commit this release's tag contains,
with every build leg passed (or skipped) and its install test green. Its own publish jobs are
what this release re-runs, so their results are not judged.

  publish_from_run.py --run <id> --version <tag> --repo <owner/name> --sha <commit>

Prints each problem as a GitHub error and fails; prints the run it accepts otherwise.
"""

from __future__ import annotations

import argparse
import json
import subprocess  # nosec B404 - gh and git, fixed argv
import sys

WORKFLOW = ".github/workflows/build-dmg.yml"
#: build-dmg.yml's own publish jobs, re-run by this release: their results are not judged.
PUBLISH_JOBS = ("Publish ", "Attach and publish")
#: The install test (release-install-host.yml), every job of which must be green.
INSTALL_TEST = "Install on a Linux host"


def judge(run: dict, jobs: list[dict], version: str) -> list[str]:
    """Every reason ``run`` (and its ``jobs``) may not be published as ``version``."""
    problems = []
    if run["path"] != WORKFLOW:
        problems.append(f"the run is {run['path']}, not a run of {WORKFLOW}")
    if run["head_branch"] != version:
        problems.append(f"the run built {run['head_branch']}, not this version {version}")
    if run["status"] != "completed":
        problems.append(f"the run is {run['status']}, not finished")
    installs = 0
    for job in jobs:
        name, conclusion = job["name"], job["conclusion"]
        if name.startswith(INSTALL_TEST):
            installs += 1
            if conclusion != "success":
                problems.append(f"{name}: {conclusion}: the install test did not pass")
        elif not name.startswith(PUBLISH_JOBS) and conclusion not in ("success", "skipped"):
            problems.append(f"{name}: {conclusion}, not success")
    if not installs:
        problems.append(f"the run has no install test ({INSTALL_TEST})")
    return problems


def _gh(*args: str) -> str:
    return subprocess.run(  # nosec B603 B607 - gh, fixed argv
        ["gh", "api", *args], capture_output=True, text=True, check=True
    ).stdout


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--run", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--sha", required=True)
    args = parser.parse_args(argv)
    run = json.loads(_gh(f"repos/{args.repo}/actions/runs/{args.run}"))
    jobs = [
        json.loads(line)
        for line in _gh(
            "--paginate",
            f"repos/{args.repo}/actions/runs/{args.run}/jobs?per_page=100",
            "--jq",
            ".jobs[] | {name, conclusion}",
        ).splitlines()
        if line.strip()
    ]
    problems = judge(run, jobs, args.version)
    contained = subprocess.run(  # nosec B603 B607 - git, fixed argv
        ["git", "merge-base", "--is-ancestor", run["head_sha"], args.sha], check=False
    )
    if contained.returncode != 0:
        problems.append(f"the run built {run['head_sha']}, which {args.sha} does not contain")
    for problem in problems:
        print(f"::error::run {args.run}: {problem}")
    if problems:
        return 1
    print(f"run {args.run} built {args.version} at {run['head_sha']}: its builds are published")
    return 0


if __name__ == "__main__":
    sys.exit(main())
