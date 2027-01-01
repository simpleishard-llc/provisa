#!/usr/bin/env python3
# Copyright (c) 2026 Kenneth Stott
# Canary: 15099565-ba41-47b7-a21e-9c6d2580fc4f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Where each leg of a release build comes from (REQ-1989, PUBLISH ONLY WHAT PASSED; amended
2026-12-17, A PACKAGING ERROR THAT NEEDS NO CODE FIX IS RESOLVED SURGICALLY).

build-dmg.yml builds a release in legs (LEGS). Its ``legs`` input builds only the named legs, so a
leg that failed for a reason needing no product change is built again alone; its
``publish_from_run`` input names the earlier runs whose builds a release publishes without
building again. This script answers both questions, and "Release: cut" asks it which runs those are.

  publish_from_run.py inputs --legs "<legs>" --version <tag> --repo <owner/name> --sha <commit>

    For a run building only the named legs: the run each named leg takes the artifacts of a leg it
    reads and that is not named (INPUTS) from -- the latest finished run of build-dmg.yml on this
    commit for this version with that leg green. The install test reads the prebuilt inputs and
    the packages of one run. Prints ``<output>=<run id or empty>`` lines (empty: this run).

  publish_from_run.py publish --runs "<id> <id>..." --version <tag> --repo <owner/name> --sha <commit>

    For a release publishing earlier runs' builds: every leg must have a green build in one of
    those runs, each a finished run of build-dmg.yml for this version: its dry run, on
    release/<version> at the tagged commit itself, or a run on the tag, from a commit this
    release's tag contains. Each leg is taken from the latest run with it green; the prebuilt
    inputs and the packages are the ones the latest green install test installed (PUBLISH ONLY
    WHAT PASSED), from the run that test names. Prints ``<output>=<run id>`` lines, and
    ``packages_dry_run=<true or false>``: whether the packages come from a dry run, which attached
    nothing to a draft.

    ``--pg-ext-run`` names the run of build-pg-extensions.yml whose provisa-pg-ext wheels the
    release attaches, judged as ``pg-ext`` judges it; prints ``pg_ext=<run id>``.

  publish_from_run.py dry-runs --version <tag> --repo <owner/name> --sha <commit>

    For the cut, before it makes the tag: the finished dry runs on release/<version> at this very
    commit that hold a green build of every leg, judged as ``publish`` judges them, and the newest
    finished run of build-pg-extensions.yml there with its wheels built and installed (PG_EXT_GREEN).
    Prints ``runs=<id> <id>...`` (one run, or that run and those that built a failed leg again
    alone) and ``pg_ext_run=<id>``.

  publish_from_run.py pg-ext --run <id> --version <tag> --repo <owner/name> --sha <commit>

    For build-pg-extensions.yml on the tag, which builds nothing and uploads to PyPI the wheels of
    its dry run: that run is a finished run of build-pg-extensions.yml on release/<version> at the
    tagged commit, or on the tag, with its wheels built and installed. Prints ``pg_ext=<run id>``.

Prints each problem as a GitHub error and fails.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess  # nosec B404 - gh and git, fixed argv
import sys

WORKFLOW = ".github/workflows/build-dmg.yml"
TITLE = "Build Provisa Packages"
#: Each leg of build-dmg.yml (its job id) and the name its job carries, which every job of the
#: leg's reusable workflow is listed under ("<name> / <job>").
LEGS = {
    "python-runtime": "provisa-python-runtime wheels",
    "prebuilt": "Prebuilt inputs",
    "packages": "Packages",
    "macos": "macOS installers",
    "windows": "Windows installers",
    "linux": "Linux AppImage",
    "install-host": "Install on a Linux host",
}
#: The install test: every job of it must succeed, none skipped.
INSTALL_TEST = "install-host"
#: The legs each leg reads the artifacts of (its needs among the legs).
INPUTS = {
    "macos": ("prebuilt",),
    "windows": ("prebuilt", "python-runtime"),
    "linux": ("prebuilt",),
    "install-host": ("prebuilt", "packages"),
}
#: build-pg-extensions.yml, which builds the provisa-pg-ext wheels: a dry run of it on the notes
#: commit beside build-dmg.yml's ("Release: package"), whose wheels the release publishes.
PG_EXT_WORKFLOW = ".github/workflows/build-pg-extensions.yml"
#: Its jobs a run of it needs green for its wheels to be published: the wheel job, and every install
#: of those wheels into a clean virtualenv ("verify attached <platform>"). A red extra or Windows
#: bundle leaves the Unix bundles' wheels to publish (the wheel job needs only those).
PG_EXT_WHEELS = "Build + publish provisa-pg-ext wheels"
PG_EXT_INSTALLED = "verify attached "
#: The install test's job name when its inputs are another run's: "<name> (run <id>)".
_INSTALLED_FROM = re.compile(r"^" + re.escape(LEGS[INSTALL_TEST]) + r" \(run (\d+)\)")


def parse_legs(text: str) -> list[str]:
    """The legs ``text`` names, comma or space separated, in LEGS order; every leg when empty."""
    named = [part for part in re.split(r"[\s,]+", text) if part]
    unknown = sorted(set(named) - set(LEGS))
    if unknown:
        raise ValueError(f"unknown legs {', '.join(unknown)}: the legs are {', '.join(LEGS)}")
    return [leg for leg in LEGS if leg in named] if named else list(LEGS)


def _jobs_of(leg: str, jobs: list[dict]) -> list[dict]:
    name = LEGS[leg]
    return [j for j in jobs if j["name"] == name or j["name"].startswith(f"{name} ")]


def green(leg: str, jobs: list[dict]) -> bool:
    """Whether ``jobs`` (one run's) hold a green build of ``leg``: a job of it succeeded and none
    did otherwise -- the install test's jobs all succeeded, another leg's may be skipped (a step
    that only publishes, on a dry run)."""
    mine = _jobs_of(leg, jobs)
    passed = ("success",) if leg == INSTALL_TEST else ("success", "skipped")
    return any(j["conclusion"] == "success" for j in mine) and all(
        j["conclusion"] in passed for j in mine
    )


def installed_from(run_id: int, jobs: list[dict]) -> int:
    """The run whose prebuilt inputs and packages this run's install test installed."""
    for job in _jobs_of(INSTALL_TEST, jobs):
        given = _INSTALLED_FROM.match(job["name"])
        if given:
            return int(given.group(1))
    return run_id


def for_version(run: dict, version: str) -> bool:
    """Whether ``run`` built ``version``: started on its tag, or titled with it (run-name)."""
    title = run.get("display_title") or ""
    named = f"{TITLE} {version}"
    return run["head_branch"] == version or title == named or title.startswith(f"{named} ")


def judge_run(run: dict, version: str, sha: str) -> list[str]:
    """Every reason ``run`` may not supply a leg to the release of ``version`` tagged at ``sha``.
    A run on the version's tag may; so may its dry run, on its release branch, when the commit it
    built is the tagged commit itself (REQ-1989: the commit that passed is the commit tagged)."""
    problems = []
    if run["path"] != WORKFLOW:
        problems.append(f"the run is {run['path']}, not a run of {WORKFLOW}")
    if run["head_branch"] == f"release/{version}":
        if not for_version(run, version):
            problems.append(f"the run is {run.get('display_title')!r}, not this version {version}")
        if run["head_sha"] != sha:
            problems.append(f"the dry run built {run['head_sha']}, not the tagged commit {sha}")
    elif run["head_branch"] != version:
        problems.append(f"the run built {run['head_branch']}, not this version {version}")
    if run["status"] != "completed":
        problems.append(f"the run is {run['status']}, not finished")
    return problems


def pg_ext_green(jobs: list[dict]) -> bool:
    """Whether a run of build-pg-extensions.yml built its wheels and installed each of them."""
    built = [j for j in jobs if j["name"] == PG_EXT_WHEELS]
    installed = [j for j in jobs if j["name"].startswith(PG_EXT_INSTALLED)]
    return (
        bool(built)
        and bool(installed)
        and all(j["conclusion"] == "success" for j in [*built, *installed])
    )


def judge_pg_ext_run(run: dict, version: str, sha: str) -> list[str]:
    """Every reason a run of build-pg-extensions.yml may not supply the provisa-pg-ext wheels of
    the release of ``version`` tagged at ``sha``: it must be its dry run on release/<version> at
    that very commit, or a run on the tag, and finished."""
    problems = []
    if run["path"] != PG_EXT_WORKFLOW:
        problems.append(f"the run is {run['path']}, not a run of {PG_EXT_WORKFLOW}")
    if run["head_branch"] not in (f"release/{version}", version):
        problems.append(f"the run built {run['head_branch']}, not this version {version}")
    elif run["head_sha"] != sha:
        problems.append(f"the dry run built {run['head_sha']}, not the tagged commit {sha}")
    if run["status"] != "completed":
        problems.append(f"the run is {run['status']}, not finished")
    return problems


def pg_ext_problems(run_id: int, run: dict, jobs: list[dict], version: str, sha: str) -> list[str]:
    """Every reason run ``run_id`` of build-pg-extensions.yml may not supply the release's wheels."""
    problems = [f"run {run_id}: {problem}" for problem in judge_pg_ext_run(run, version, sha)]
    if not pg_ext_green(jobs):
        problems.append(
            f"run {run_id}: {PG_EXT_WHEELS!r} and every {PG_EXT_INSTALLED.strip()!r} job did not "
            "all succeed"
        )
    return problems


def sources(
    runs: dict[int, tuple[dict, list[dict]]], version: str, sha: str
) -> tuple[dict, list[str]]:
    """{leg: run id} for a release of ``version`` at ``sha`` publishing ``runs`` ({id: (run,
    jobs)}), and every problem. Each leg comes from the latest run with it green; the prebuilt inputs and the
    packages from the run the latest green install test installed."""
    problems: list[str] = []
    usable = {}
    for run_id, (run, jobs) in runs.items():
        refused = judge_run(run, version, sha)
        problems.extend(f"run {run_id}: {problem}" for problem in refused)
        if not refused:
            usable[run_id] = jobs
    chosen: dict[str, int] = {}
    for leg in LEGS:
        if leg in INPUTS[INSTALL_TEST]:
            continue
        built = [run_id for run_id, jobs in usable.items() if green(leg, jobs)]
        if built:
            chosen[leg] = max(built)
        else:
            problems.append(f"{leg} ({LEGS[leg]}) has no green build in runs {_ids(runs)}")
    if INSTALL_TEST in chosen:
        tested = installed_from(chosen[INSTALL_TEST], usable[chosen[INSTALL_TEST]])
        for leg in INPUTS[INSTALL_TEST]:
            if tested not in usable:
                problems.append(
                    f"{leg} ({LEGS[leg]}): the install test in run {chosen[INSTALL_TEST]} "
                    f"installed run {tested}'s, which is not one of runs {_ids(runs)}"
                )
            elif not green(leg, usable[tested]):
                problems.append(
                    f"{leg} ({LEGS[leg]}): the install test in run {chosen[INSTALL_TEST]} "
                    f"installed run {tested}'s, which has no green build of it"
                )
            else:
                chosen[leg] = tested
    return chosen, problems


def _ids(runs: dict) -> str:
    return " ".join(str(run_id) for run_id in sorted(runs))


def leg_inputs(
    named: list[str], candidates: list[tuple[int, list[dict]]]
) -> tuple[dict[str, str], list[str]]:
    """{output: run id or ''} for a run building ``named``: where each named leg takes the
    artifacts of a leg it reads (INPUTS) that is not named, from ``candidates`` ([(run id, jobs)],
    the finished runs of this version on this commit). '' is this run."""
    outputs = {"prebuilt_run": "", "python_runtime_run": "", "install_run": ""}
    problems: list[str] = []
    newest_first = sorted(candidates, key=lambda c: c[0], reverse=True)

    def latest(legs: tuple[str, ...]) -> str:
        for run_id, jobs in newest_first:
            if all(green(leg, jobs) for leg in legs):
                return str(run_id)
        problems.append(
            f"no finished run on this commit has a green build of {' and '.join(legs)}: "
            "name it in legs too"
        )
        return ""

    # The install test's inputs come from one run (install_run); every other leg's one by one.
    reads = {i for leg in named if leg != INSTALL_TEST for i in INPUTS.get(leg, ())} - set(named)
    if INSTALL_TEST in named:
        given = [leg for leg in INPUTS[INSTALL_TEST] if leg in named]
        if given and len(given) != len(INPUTS[INSTALL_TEST]):
            problems.append(
                f"the install test installs the prebuilt inputs and the packages of one run: "
                f"name both or neither with it, not {given[0]} alone"
            )
        elif not given:
            outputs["install_run"] = latest(INPUTS[INSTALL_TEST])
    if "prebuilt" in reads:
        outputs["prebuilt_run"] = latest(("prebuilt",))
    if "python-runtime" in reads:
        outputs["python_runtime_run"] = latest(("python-runtime",))
    return outputs, problems


def _gh(*args: str) -> str:
    return subprocess.run(  # nosec B603 B607 - gh, fixed argv
        ["gh", "api", *args], capture_output=True, text=True, check=True
    ).stdout


def _jobs(repo: str, run_id: int) -> list[dict]:
    return [
        json.loads(line)
        for line in _gh(
            "--paginate",
            f"repos/{repo}/actions/runs/{run_id}/jobs?per_page=100",
            "--jq",
            ".jobs[] | {name, conclusion}",
        ).splitlines()
        if line.strip()
    ]


def _finished_runs(repo: str, sha: str, workflow: str = WORKFLOW) -> list[dict]:
    """Every finished run of ``workflow`` (build-dmg.yml unless named) on this commit, from any
    ref."""
    return [
        json.loads(line)
        for line in _gh(
            "--paginate",
            f"repos/{repo}/actions/workflows/{workflow.rsplit('/', 1)[-1]}/runs"
            f"?head_sha={sha}&status=completed&per_page=100",
            "--jq",
            ".workflow_runs[] | {id, path, head_branch, head_sha, status, display_title}",
        ).splitlines()
        if line.strip()
    ]


def _inputs(args: argparse.Namespace) -> list[str]:
    try:
        named = parse_legs(args.legs)
    except ValueError as err:
        return [str(err)]
    candidates: list[tuple[int, list[dict]]] = []
    if any(set(INPUTS.get(leg, ())) - set(named) for leg in named):
        candidates = [
            (run["id"], _jobs(args.repo, run["id"]))
            for run in _finished_runs(args.repo, args.sha)
            if run["path"] == WORKFLOW and for_version(run, args.version)
        ]
    outputs, problems = leg_inputs(named, candidates)
    for output, value in outputs.items():
        print(f"{output}={value}")
    return problems


def _publish(args: argparse.Namespace) -> list[str]:
    ids = [int(part) for part in re.split(r"[\s,]+", args.runs) if part]
    if not ids:
        return ["publish_from_run names no run"]
    runs = {
        run_id: (
            json.loads(_gh(f"repos/{args.repo}/actions/runs/{run_id}")),
            _jobs(args.repo, run_id),
        )
        for run_id in ids
    }
    chosen, problems = sources(runs, args.version, args.sha)
    pg_ext, refused = _pg_ext_run(args, args.pg_ext_run)
    problems.extend(refused)
    for run_id in sorted(set(chosen.values())):
        sha = runs[run_id][0]["head_sha"]
        contained = subprocess.run(  # nosec B603 B607 - git, fixed argv
            ["git", "merge-base", "--is-ancestor", sha, args.sha], check=False
        )
        if contained.returncode != 0:
            problems.append(f"run {run_id} built {sha}, which {args.sha} does not contain")
    if problems:
        return problems
    for leg, run_id in chosen.items():
        print(f"{leg.replace('-', '_')}={run_id}")
        print(f"{leg} ({LEGS[leg]}): run {run_id}", file=sys.stderr)
    dry_run = runs[chosen["packages"]][0]["head_branch"] != args.version
    print(f"packages_dry_run={str(dry_run).lower()}")
    print(f"pg_ext={pg_ext}")
    return []


def _pg_ext_run(args: argparse.Namespace, given: str) -> tuple[int, list[str]]:
    """The run of build-pg-extensions.yml ``given`` names, and every reason it may not supply the
    release's wheels."""
    if not given.strip().isdigit():
        return 0, [f"the build-pg-extensions.yml run is {given!r}, not one run id"]
    run_id = int(given)
    run = json.loads(_gh(f"repos/{args.repo}/actions/runs/{run_id}"))
    return run_id, pg_ext_problems(run_id, run, _jobs(args.repo, run_id), args.version, args.sha)


def _pg_ext(args: argparse.Namespace) -> list[str]:
    run_id, problems = _pg_ext_run(args, args.run)
    if not problems:
        print(f"pg_ext={run_id}")
    return problems


def _dry_runs(args: argparse.Namespace) -> list[str]:
    branch = f"release/{args.version}"
    runs = {
        run["id"]: (run, _jobs(args.repo, run["id"]))
        for run in _finished_runs(args.repo, args.sha)
        if run["head_branch"] == branch and not judge_run(run, args.version, args.sha)
    }
    problems: list[str] = []
    chosen: dict[str, int] = {}
    if runs:
        chosen, problems = sources(runs, args.version, args.sha)
    else:
        problems.append(f"no finished dry run of {args.version} on {branch} at {args.sha}")
    pg_ext = [
        run["id"]
        for run in _finished_runs(args.repo, args.sha, PG_EXT_WORKFLOW)
        if run["head_branch"] == branch
        and not judge_pg_ext_run(run, args.version, args.sha)
        and pg_ext_green(_jobs(args.repo, run["id"]))
    ]
    if not pg_ext:
        problems.append(
            f"no finished run of {PG_EXT_WORKFLOW.rsplit('/', 1)[-1]} on {branch} at {args.sha} "
            "with its wheels built and installed"
        )
    if problems:
        return problems
    print(f"runs={' '.join(str(run_id) for run_id in sorted(set(chosen.values())))}")
    print(f"pg_ext_run={max(pg_ext)}")
    return []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    commands = {"inputs": _inputs, "publish": _publish, "dry-runs": _dry_runs, "pg-ext": _pg_ext}
    for command in commands:
        each = sub.add_parser(command)
        if command == "inputs":
            each.add_argument("--legs", required=True)
        elif command == "publish":
            each.add_argument("--runs", required=True)
            each.add_argument("--pg-ext-run", required=True)
        elif command == "pg-ext":
            each.add_argument("--run", required=True)
        each.add_argument("--version", required=True)
        each.add_argument("--repo", required=True)
        each.add_argument("--sha", required=True)
    args = parser.parse_args(argv)
    problems = commands[args.command](args)
    for problem in problems:
        print(f"::error::{problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
