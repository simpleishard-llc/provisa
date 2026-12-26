# Copyright (c) 2026 Kenneth Stott
# Canary: a1be2557-84ff-4986-a760-d538a364aed9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-1989 (PUBLISH ONLY WHAT PASSED; amended 2026-12-17, A PACKAGING ERROR THAT NEEDS NO CODE
FIX IS RESOLVED SURGICALLY): a release build's legs may be built alone (build-dmg.yml's legs
input), each named leg reading the legs it needs from the latest green build on its commit, and a
release publishes earlier runs' builds (publish_from_run) only once every leg and the install test
have a green build in them, each leg taken from its latest green build and the prebuilt inputs and
packages from the run the install test installed. scripts/ci/publish_from_run.py."""

from __future__ import annotations

import importlib.util
import json
import subprocess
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

VERSION = "v0.1.0-alpha.518"
RUN = {
    "path": ".github/workflows/build-dmg.yml",
    "head_branch": VERSION,
    "status": "completed",
    "head_sha": "b648098c01bacb17891219d3319bc31d385f123a",
}
SHA = RUN["head_sha"]
#: The dry run on the release branch, at the commit the cut tags.
DRY_RUN = {
    **RUN,
    "head_branch": f"release/{VERSION}",
    "display_title": f"Build Provisa Packages {VERSION}",
}
#: build-pg-extensions.yml's dry run on the release branch, at the commit the cut tags.
PG_EXT_RUN = {
    "path": ".github/workflows/build-pg-extensions.yml",
    "head_branch": f"release/{VERSION}",
    "status": "completed",
    "head_sha": SHA,
    "display_title": "Build PG Extensions",
}
#: A release run as 518's dry run ended: every leg green but the macOS installers (the Core and
#: Container DMG heap limit), its publications skipped or failed.
JOBS = [
    {"name": "The version is a release tag and the legs are known", "conclusion": "success"},
    {"name": "provisa-python-runtime wheels / Build", "conclusion": "success"},
    {"name": "Prebuilt inputs / UI dist", "conclusion": "success"},
    {"name": "Prebuilt inputs / DuckDB extension wheels / Publish duckdb", "conclusion": "skipped"},
    {"name": "Packages / provisa wheel", "conclusion": "success"},
    {"name": "macOS installers / Build macOS Core DMG", "conclusion": "failure"},
    {"name": "macOS installers / Notarize", "conclusion": "skipped"},
    {"name": "Windows installers / Build Windows Core installer", "conclusion": "success"},
    {"name": "Linux AppImage / Build Linux AppImage", "conclusion": "success"},
    {"name": "Install on a Linux host / The run's own wheels", "conclusion": "success"},
    {"name": "Install on a Linux host / install-host.sh", "conclusion": "success"},
    {"name": "The release's full set, green on its commit", "conclusion": "success"},
    {"name": "Publish client, notebook, SDK to PyPI", "conclusion": "skipped"},
    {"name": "Attach and publish", "conclusion": "skipped"},
]
#: The same commit's run with legs=macos: only the macOS installers built, the rest skipped.
MACOS_ALONE = [
    {"name": "provisa-python-runtime wheels", "conclusion": "skipped"},
    {"name": "Prebuilt inputs", "conclusion": "skipped"},
    {"name": "Packages", "conclusion": "skipped"},
    {"name": "macOS installers / Build macOS Core DMG", "conclusion": "success"},
    {"name": "macOS installers / Notarize", "conclusion": "success"},
    {"name": "Windows installers", "conclusion": "skipped"},
    {"name": "Linux AppImage", "conclusion": "skipped"},
    {"name": "Install on a Linux host", "conclusion": "skipped"},
]


def _fixed(jobs: list[dict]) -> list[dict]:
    """``jobs`` with the macOS installers green."""
    return [
        {**job, "conclusion": "success"} if job["name"].startswith("macOS") else job for job in jobs
    ]


def test_one_run_with_every_leg_green_supplies_every_leg():
    chosen, problems = source.sources({100: (RUN, _fixed(JOBS))}, VERSION, SHA)
    assert problems == []
    assert chosen == dict.fromkeys(source.LEGS, 100)


def test_a_leg_with_no_green_build_is_refused_naming_it():
    chosen, problems = source.sources({100: (RUN, JOBS)}, VERSION, SHA)
    assert problems == ["macos (macOS installers) has no green build in runs 100"]
    assert "macos" not in chosen


def test_a_leg_built_again_alone_is_published_beside_the_other_runs_legs():
    """518's case: the macOS installers built again alone on the same commit."""
    chosen, problems = source.sources({100: (RUN, JOBS), 101: (RUN, MACOS_ALONE)}, VERSION, SHA)
    assert problems == []
    assert chosen == {**dict.fromkeys(source.LEGS, 100), "macos": 101}


def test_each_leg_comes_from_its_latest_green_build():
    chosen, _ = source.sources({100: (RUN, _fixed(JOBS)), 102: (RUN, _fixed(JOBS))}, VERSION, SHA)
    assert set(chosen.values()) == {102}


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"path": ".github/workflows/ci.yml"}, "not a run of"),
        ({"head_branch": "release/v0.1.0-alpha.517"}, "not this version"),
        ({"head_branch": "nightly/main"}, "not this version"),
        ({"status": "in_progress"}, "not finished"),
    ],
)
def test_a_run_of_another_workflow_version_or_still_running_supplies_nothing(change, message):
    chosen, problems = source.sources(
        {100: (RUN, JOBS), 101: ({**RUN, **change}, MACOS_ALONE)}, VERSION, SHA
    )
    assert problems[0].startswith("run 101: ") and message in problems[0], problems
    assert problems[1:] == ["macos (macOS installers) has no green build in runs 100 101"]
    assert "macos" not in chosen


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", None])
def test_a_leg_with_a_job_that_did_not_pass_is_not_green(conclusion):
    jobs = [*_fixed(JOBS), {"name": "Windows installers / Sign", "conclusion": conclusion}]
    _, problems = source.sources({100: (RUN, jobs)}, VERSION, SHA)
    assert problems == ["windows (Windows installers) has no green build in runs 100"]


def test_a_leg_skipped_whole_is_not_green():
    assert not source.green("macos", [{"name": "macOS installers", "conclusion": "skipped"}])


def test_an_install_test_not_green_or_absent_is_refused():
    skipped = [
        {**job, "conclusion": "skipped"} if job["name"].endswith("install-host.sh") else job
        for job in _fixed(JOBS)
    ]
    absent = [job for job in _fixed(JOBS) if not job["name"].startswith("Install on a Linux host")]
    for jobs in (skipped, absent):
        _, problems = source.sources({100: (RUN, jobs)}, VERSION, SHA)
        assert problems == [
            "install-host (Install on a Linux host) has no green build in runs 100"
        ], problems


def test_the_published_prebuilt_and_packages_are_the_ones_the_install_test_installed():
    """An install test run again alone (a stale smoke expectation) installs an earlier run's
    prebuilt inputs and packages, and names that run: those are what is published, even beside a
    later green build of them that no install test installed."""
    retest = [
        {
            "name": "Install on a Linux host (run 100) / The run's own wheels",
            "conclusion": "success",
        },
        {"name": "Install on a Linux host (run 100) / install-host.sh", "conclusion": "success"},
    ]
    rebuilt = [j for j in _fixed(JOBS) if not j["name"].startswith("Install on a Linux host")]
    failed_install = [
        {**job, "conclusion": "failure"} if job["name"].endswith("install-host.sh") else job
        for job in _fixed(JOBS)
    ]
    chosen, problems = source.sources(
        {100: (RUN, failed_install), 101: (RUN, rebuilt), 102: (RUN, retest)}, VERSION, SHA
    )
    assert problems == []
    assert chosen["install-host"] == 102
    assert chosen["prebuilt"] == chosen["packages"] == 100
    assert chosen["macos"] == 101
    # The installed run must be one of those given, with the legs it installed green.
    _, problems = source.sources({101: (RUN, rebuilt), 102: (RUN, retest)}, VERSION, SHA)
    assert problems == [
        "prebuilt (Prebuilt inputs): the install test in run 102 installed run 100's, which is "
        "not one of runs 101 102",
        "packages (Packages): the install test in run 102 installed run 100's, which is not one "
        "of runs 101 102",
    ]


@pytest.mark.parametrize(
    ("given", "named"),
    [
        ("", list(source.LEGS)),
        ("macos", ["macos"]),
        ("linux, macos", ["macos", "linux"]),
        ("install-host  prebuilt,packages", ["prebuilt", "packages", "install-host"]),
    ],
)
def test_the_legs_input_names_legs_comma_or_space_separated_empty_is_all(given, named):
    assert source.parse_legs(given) == named


def test_an_unknown_leg_is_refused_naming_the_legs():
    with pytest.raises(ValueError, match="unknown legs mac: the legs are python-runtime, "):
        source.parse_legs("mac linux")


def test_a_leg_built_alone_reads_the_legs_it_needs_from_their_latest_green_build():
    candidates = [(100, JOBS), (99, _fixed(JOBS)), (101, MACOS_ALONE)]
    assert source.leg_inputs(["macos"], candidates) == (
        {"prebuilt_run": "100", "python_runtime_run": "", "install_run": ""},
        [],
    )
    assert source.leg_inputs(["windows"], candidates)[0] == {
        "prebuilt_run": "100",
        "python_runtime_run": "100",
        "install_run": "",
    }
    # A leg it needs named beside it is this run's.
    assert source.leg_inputs(["prebuilt", "linux"], candidates)[0] == {
        "prebuilt_run": "",
        "python_runtime_run": "",
        "install_run": "",
    }
    # Every leg: all this run's, nothing looked up.
    assert source.leg_inputs(list(source.LEGS), []) == (
        {"prebuilt_run": "", "python_runtime_run": "", "install_run": ""},
        [],
    )


def test_the_install_test_alone_installs_one_runs_prebuilt_inputs_and_packages():
    only_prebuilt = [j for j in _fixed(JOBS) if not j["name"].startswith("Packages")]
    candidates = [(102, only_prebuilt), (100, JOBS)]
    assert source.leg_inputs(["install-host"], candidates) == (
        {"prebuilt_run": "", "python_runtime_run": "", "install_run": "100"},
        [],
    )
    outputs, problems = source.leg_inputs(["prebuilt", "install-host"], candidates)
    assert problems == [
        "the install test installs the prebuilt inputs and the packages of one run: name both "
        "or neither with it, not prebuilt alone"
    ]


def test_a_leg_built_alone_with_no_green_build_of_what_it_reads_is_refused():
    _, problems = source.leg_inputs(["linux"], [(101, MACOS_ALONE)])
    assert problems == [
        "no finished run on this commit has a green build of prebuilt: name it in legs too"
    ]


@pytest.mark.parametrize(
    ("run", "version", "built"),
    [
        ({"head_branch": VERSION}, VERSION, True),
        (
            {
                "head_branch": "release/v0.1.0-alpha.518",
                "display_title": "Build Provisa Packages v0.1.0-alpha.518 (legs: macos)",
            },
            VERSION,
            True,
        ),
        (
            {"head_branch": "main", "display_title": "Build Provisa Packages v0.1.0-alpha.518"},
            VERSION,
            True,
        ),
        (
            {"head_branch": "main", "display_title": "Build Provisa Packages v0.1.0-alpha.5180"},
            VERSION,
            False,
        ),
        ({"head_branch": "main", "display_title": "Build Provisa Packages"}, VERSION, False),
    ],
)
def test_a_run_built_a_version_named_by_its_tag_or_its_title(run, version, built):
    assert source.for_version(run, version) is built


# -- the dry run of the tagged commit ---------------------------------------------------------------


def test_the_dry_run_of_the_tagged_commit_supplies_every_leg():
    """521 was built twice, three hours each: its dry run had passed on the same code."""
    chosen, problems = source.sources({100: (DRY_RUN, _fixed(JOBS))}, VERSION, SHA)
    assert problems == []
    assert chosen == dict.fromkeys(source.LEGS, 100)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"head_sha": "0" * 40}, f"not the tagged commit {SHA}"),
        ({"display_title": "Build Provisa Packages v0.1.0-alpha.5180"}, "not this version"),
        ({"status": "in_progress"}, "not finished"),
        ({"path": ".github/workflows/ci.yml"}, "not a run of"),
    ],
)
def test_a_dry_run_of_another_commit_or_version_or_still_running_is_refused(change, message):
    [problem] = source.judge_run({**DRY_RUN, **change}, VERSION, SHA)
    assert message in problem


class _GitHub:
    """gh api's answers for the runs of one commit, {id: (run, jobs)}."""

    def __init__(self, runs: dict[int, tuple[dict, list[dict]]]) -> None:
        self.runs = runs

    def __call__(self, *args: str) -> str:
        url = next(a for a in args if a.startswith("repos/"))
        if "/runs?" in url and "/workflows/" in url:
            assert f"head_sha={SHA}&status=completed" in url
            workflow = url.split("/workflows/")[1].split("/")[0]
            return "\n".join(
                json.dumps({"id": i, **run})
                for i, (run, _) in self.runs.items()
                if run["path"] == f".github/workflows/{workflow}"
            )
        run_id = int(url.split("/runs/")[1].split("/")[0])
        run, jobs = self.runs[run_id]
        if "/jobs?" in url:
            return "\n".join(json.dumps(job) for job in jobs)
        return json.dumps(run)


def _run(monkeypatch, capsys, runs, *args: str) -> tuple[int, str, str]:
    monkeypatch.setattr(source, "_gh", _GitHub(runs))
    code = source.main([*args, "--version", VERSION, "--repo", "o/r", "--sha", SHA])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_the_cut_finds_the_dry_run_of_its_commit(monkeypatch, capsys):
    nightly = {**DRY_RUN, "head_branch": "nightly/main"}
    other = {**DRY_RUN, "display_title": "Build Provisa Packages v0.1.0-alpha.519"}
    runs = {
        100: (DRY_RUN, _fixed(JOBS)),
        101: (nightly, _fixed(JOBS)),
        102: (other, _fixed(JOBS)),
        200: PG_EXT,
    }
    assert _run(monkeypatch, capsys, runs, "dry-runs")[:2] == (0, "runs=100\npg_ext_run=200\n")


def test_the_cut_names_the_run_that_built_a_failed_leg_again_beside_the_dry_run(
    monkeypatch, capsys
):
    runs = {100: (DRY_RUN, JOBS), 101: (DRY_RUN, MACOS_ALONE), 200: PG_EXT}
    assert _run(monkeypatch, capsys, runs, "dry-runs")[:2] == (
        0,
        "runs=100 101\npg_ext_run=200\n",
    )


def test_the_cut_stops_when_no_dry_run_of_its_commit_holds_every_leg(monkeypatch, capsys):
    code, out, err = _run(monkeypatch, capsys, {200: PG_EXT}, "dry-runs")
    assert (code, out) == (1, "")
    assert f"no finished dry run of {VERSION} on release/{VERSION} at {SHA}" in err
    code, out, err = _run(monkeypatch, capsys, {100: (DRY_RUN, JOBS), 200: PG_EXT}, "dry-runs")
    assert (code, out) == (1, "")
    assert "macos (macOS installers) has no green build in runs 100" in err


@pytest.mark.parametrize(("run", "dry"), [(DRY_RUN, "true"), (RUN, "false")])
def test_the_release_publishes_the_run_and_says_whether_it_was_a_dry_run(
    run, dry, monkeypatch, capsys
):
    contained = subprocess.CompletedProcess([], 0)
    monkeypatch.setattr(source.subprocess, "run", lambda *a, **k: contained)
    runs = {100: (run, _fixed(JOBS)), 200: PG_EXT}
    code, out, _ = _run(
        monkeypatch, capsys, runs, "publish", "--runs", "100", "--pg-ext-run", "200"
    )
    assert code == 0
    outputs = dict(line.split("=") for line in out.splitlines())
    assert outputs.pop("packages_dry_run") == dry
    assert outputs.pop("pg_ext") == "200"
    assert outputs == {leg.replace("-", "_"): "100" for leg in source.LEGS}


# -- the extension wheels: build-pg-extensions.yml's dry run of the tagged commit -------------------
#
# 521's follow-up: the cut started build-pg-extensions.yml on the tag and the attach job, minutes
# later, filled the pg-ext wheels it lacked from the previous release, so a bumped pg-ext version
# could go out with the old wheels. "Release: package" builds them in a dry run on the notes
# commit beside build-dmg.yml's, and the release publishes that run's wheels.

#: That dry run as a run of a release would end: an extra and the Windows bundle red, which leave
#: the bundles and the wheels to publish (the wheel job needs only the Unix bundles).
PG_EXT_JOBS = [
    {"name": "extra parquet_fdw linux-x64", "conclusion": "failure"},
    {"name": "pg-ext linux-x64", "conclusion": "success"},
    {"name": "pg-ext windows-x64", "conclusion": "failure"},
    {"name": "Build + publish provisa-pg-ext wheels", "conclusion": "success"},
    {"name": "verify attached darwin-arm64", "conclusion": "success"},
    {"name": "verify attached linux-x64", "conclusion": "success"},
    {"name": "The release's full set, green on its commit", "conclusion": "skipped"},
    {"name": "Publish provisa-pg-ext to PyPI", "conclusion": "skipped"},
]
PG_EXT = (PG_EXT_RUN, PG_EXT_JOBS)


def test_a_pg_ext_run_whose_wheels_were_built_and_installed_is_green():
    assert source.pg_ext_green(PG_EXT_JOBS)


@pytest.mark.parametrize(
    "jobs",
    [
        [
            {**j, "conclusion": "failure"} if j["name"].startswith("Build +") else j
            for j in PG_EXT_JOBS
        ],
        [
            {**j, "conclusion": "skipped"} if j["name"].endswith("linux-x64") else j
            for j in PG_EXT_JOBS
        ],
        [j for j in PG_EXT_JOBS if not j["name"].startswith("verify attached")],
    ],
    ids=["wheels-red", "an-install-skipped", "never-installed"],
)
def test_a_pg_ext_run_whose_wheels_were_not_built_and_installed_is_not_green(jobs):
    assert not source.pg_ext_green(jobs)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"head_sha": "0" * 40}, f"not the tagged commit {SHA}"),
        ({"head_branch": "release/v0.1.0-alpha.517"}, f"not this version {VERSION}"),
        ({"status": "in_progress"}, "not finished"),
        ({"path": ".github/workflows/build-dmg.yml"}, "not a run of"),
    ],
)
def test_a_pg_ext_run_of_another_commit_or_version_or_still_running_is_refused(change, message):
    assert source.judge_pg_ext_run(PG_EXT_RUN, VERSION, SHA) == []
    [problem] = source.judge_pg_ext_run({**PG_EXT_RUN, **change}, VERSION, SHA)
    assert message in problem


def test_the_cut_stops_when_no_pg_ext_dry_run_of_its_commit_built_and_installed_its_wheels(
    monkeypatch, capsys
):
    red = [
        {**j, "conclusion": "failure"} if j["name"].startswith("verify") else j for j in PG_EXT_JOBS
    ]
    for runs in (
        {100: (DRY_RUN, _fixed(JOBS))},
        {100: (DRY_RUN, _fixed(JOBS)), 200: (PG_EXT_RUN, red)},
    ):
        code, out, err = _run(monkeypatch, capsys, runs, "dry-runs")
        assert (code, out) == (1, "")
        assert (
            f"no finished run of build-pg-extensions.yml on release/{VERSION} at {SHA} "
            "with its wheels built and installed"
        ) in err


def test_the_cut_takes_the_newest_green_pg_ext_dry_run(monkeypatch, capsys):
    runs = {100: (DRY_RUN, _fixed(JOBS)), 200: PG_EXT, 201: PG_EXT, 202: (PG_EXT_RUN, [])}
    assert _run(monkeypatch, capsys, runs, "dry-runs")[:2] == (0, "runs=100\npg_ext_run=201\n")


def test_the_release_refuses_a_pg_ext_run_of_another_commit(monkeypatch, capsys):
    contained = subprocess.CompletedProcess([], 0)
    monkeypatch.setattr(source.subprocess, "run", lambda *a, **k: contained)
    other = ({**PG_EXT_RUN, "head_sha": "0" * 40}, PG_EXT_JOBS)
    runs = {100: (DRY_RUN, _fixed(JOBS)), 200: other}
    code, out, err = _run(
        monkeypatch, capsys, runs, "publish", "--runs", "100", "--pg-ext-run", "200"
    )
    assert (code, out) == (1, "")
    assert f"run 200: the dry run built {'0' * 40}, not the tagged commit {SHA}" in err


@pytest.mark.parametrize(
    ("run", "code"),
    [
        (PG_EXT, 0),
        ((PG_EXT_RUN, PG_EXT_JOBS[:3]), 1),
        (({**PG_EXT_RUN, "status": "queued"}, PG_EXT_JOBS), 1),
    ],
)
def test_the_pg_ext_release_publishes_only_a_green_dry_run_of_its_commit(
    run, code, monkeypatch, capsys
):
    """build-pg-extensions.yml on the tag, given the dry run, uploads that run's wheels to PyPI."""
    result = _run(monkeypatch, capsys, {200: run}, "pg-ext", "--run", "200")
    assert result[0] == code, result
    assert result[1] == ("pg_ext=200\n" if code == 0 else "")
