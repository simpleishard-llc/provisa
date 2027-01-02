# Copyright (c) 2026 Kenneth Stott
# Canary: 0493742f-b846-4f7e-882d-ae679c51ff3e
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The unit and vitest suites run in shards, and every test in exactly one of them
(scripts/ci/unit_shard.py, unit-tests.yml, ui-unit-tests.yml)."""

from __future__ import annotations

import importlib.util
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO / ".github" / "workflows"


def _shard():
    spec = importlib.util.spec_from_file_location(
        "unit_shard", REPO / "scripts" / "ci" / "unit_shard.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _matrix() -> list[int]:
    return _jobs("unit-tests.yml")["shard"]["strategy"]["matrix"]["shard"]


def test_the_shards_partition_the_unit_test_files():
    shard = _shard()
    every = shard.test_files()
    assert "tests/unit/test_ci_unit_shard.py" in every
    total = len(_matrix())
    for seconds in ({}, {f: float(len(f)) for f in every[::2]}):
        parts = [shard.files(f"{i}/{total}", seconds) for i in range(1, total + 1)]
        assert sorted(f for part in parts for f in part) == every
        assert all(parts)


def test_files_are_dealt_out_by_time_and_an_unrecorded_one_counts_as_the_mean():
    shard = _shard()
    seconds = {"a.py": 10.0, "b.py": 9.0, "c.py": 5.0, "d.py": 5.0, "e.py": 1.0}
    placed = shard.assign(["a.py", "b.py", "c.py", "d.py", "e.py", "new.py"], seconds, 2)
    assert placed["a.py"] == 1 and placed["b.py"] == 2
    cost = {**seconds, "new.py": 6.0}
    load = {1: 0.0, 2: 0.0}
    for f, s in cost.items():
        load[placed[f]] += s
    # new.py went out third, as a file of six seconds: after a and b, before c and d.
    assert placed["new.py"] == 2 and placed["c.py"] == 1
    assert abs(load[1] - load[2]) <= 5.0


def test_files_whose_tests_take_no_time_are_spread_and_not_dealt_to_one_shard():
    """The split by test seconds alone gave one shard 1,285 files of 2,453, and 8:36 of collection."""
    shard = _shard()
    paths = ["long.py"] + [f"quick_{i:03d}.py" for i in range(400)]
    seconds = {p: 0.0 for p in paths} | {"long.py": 30.0}
    placed = shard.assign(paths, seconds, 4)
    counts = [sum(1 for s in placed.values() if s == k) for k in (1, 2, 3, 4)]
    assert max(counts[1:]) - min(counts[1:]) <= 1
    assert sum(counts) == 401 and counts[0] < min(counts[1:])


def test_the_real_files_split_evenly_with_no_recorded_time_at_all():
    shard = _shard()
    total = len(_matrix())
    counts = [len(shard.files(f"{i}/{total}", {})) for i in range(1, total + 1)]
    assert max(counts) - min(counts) <= 1


_ITSELF = "tests/unit/test_ci_unit_shard.py"


def _blob(path: str) -> str:
    return subprocess.run(
        ["git", "hash-object", "--no-filters", path],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _tree(run: Path, blob: str | None = None) -> None:
    """The run's listing of its commit's tests/unit, as unit_seconds.sh writes it: this file, as it
    is here unless ``blob`` is given."""
    (run / "tree.tsv").write_text(f"{blob or _blob(_ITSELF)}\t{_ITSELF}\n")


def test_timings_sum_a_junit_by_the_file_its_classname_names(tmp_path):
    shard = _shard()
    junit = tmp_path / "7" / "unit-junit-1" / "unit-junit.xml"
    junit.parent.mkdir(parents=True)
    junit.write_text(
        "<testsuites><testsuite>"
        '<testcase classname="tests.unit.test_ci_unit_shard" name="a" time="1.5"/>'
        '<testcase classname="tests.unit.test_ci_unit_shard.TestX" name="b" time="2"/>'
        '<testcase classname="tests.unit.test_a_file_another_commit_had.TestY" name="c" time="9"/>'
        "</testsuite></testsuites>"
    )
    _tree(tmp_path / "7")
    assert shard.run_seconds(tmp_path / "7") == ({"tests/unit/test_ci_unit_shard.py": 3.5}, 1)
    out = tmp_path / "seconds.json"
    assert shard.main(["timings", str(out), str(tmp_path / "7")]) == 0
    assert json.loads(out.read_text()) == {"tests/unit/test_ci_unit_shard.py": 3.5}


def test_a_files_time_is_its_median_over_the_runs_that_have_it():
    """One run's time for a file is one machine's: the same shard took 10:26 and 15:24 in two runs
    (51506489200, 51501351673). A file only some of the runs have is the median over those."""
    shard = _shard()
    here = {"a.py": "a", "b.py": "b", "new.py": "n"}
    runs = [
        shard.Run({"a.py": 10.0, "b.py": 2.0}, here),
        shard.Run({"a.py": 90.0, "b.py": 2.0}, here),
        shard.Run({"a.py": 12.0, "new.py": 7.0}, here),
    ]
    assert shard.medians(runs, here) == {"a.py": 12.0, "b.py": 2.0, "new.py": 7.0}


def test_a_changed_files_time_is_that_of_the_runs_that_had_its_text():
    """test_hops_from_a_held_masked_node.py took about 50 s until a branch added 652 tests to it, and
    1,011 s in the one run since; the median of the five was 55 s, and its shard, dealt an average
    load, took 21:55 (run 53283399702)."""
    shard = _shard()
    runs = [shard.Run({"hops.py": 1011.0}, {"hops.py": "grown"})] + [
        shard.Run({"hops.py": s}, {"hops.py": "before"}) for s in (43.0, 55.0, 55.0, 67.0)
    ]
    assert shard.medians(runs, {"hops.py": "grown"}) == {"hops.py": 1011.0}
    # A branch that still has the text from before is dealt its time, whatever the others took.
    assert shard.medians(runs, {"hops.py": "before"}) == {"hops.py": 55.0}
    # No run had this text: the times of its other texts are the only ones there are.
    assert shard.medians(runs, {"hops.py": "third"}) == {"hops.py": 55.0}


def test_the_plan_names_the_files_no_run_had_the_text_of(tmp_path, capsys):
    shard = _shard()
    junit = tmp_path / "1" / "unit-junit-1" / "unit-junit.xml"
    junit.parent.mkdir(parents=True)
    junit.write_text(
        "<testsuite><testcase classname='tests.unit.test_ci_unit_shard' name='a' time='5'/>"
        "</testsuite>"
    )
    said = f"5 s, of another text of it: {_ITSELF}"
    args = ["timings", str(tmp_path / "seconds.json"), str(tmp_path / "1")]
    _tree(tmp_path / "1")
    assert shard.main(args) == 0
    assert said not in capsys.readouterr().out
    _tree(tmp_path / "1", blob="0" * 40)
    assert shard.main(args) == 0
    assert said in capsys.readouterr().out


def test_the_plan_names_the_files_whose_times_differ_most_between_the_runs(tmp_path, capsys):
    shard = _shard()
    for run, seconds in (("1", 5), ("2", 65)):
        junit = tmp_path / run / "unit-junit-1" / "unit-junit.xml"
        junit.parent.mkdir(parents=True)
        junit.write_text(
            f"<testsuite><testcase classname='tests.unit.test_ci_unit_shard' name='a' time='{seconds}'/>"
            "</testsuite>"
        )
        _tree(tmp_path / run)
    out = tmp_path / "seconds.json"
    assert shard.main(["timings", str(out), str(tmp_path / "1"), str(tmp_path / "2")]) == 0
    assert json.loads(out.read_text()) == {"tests/unit/test_ci_unit_shard.py": 35.0}
    assert "5 to 65 s, taken as 35: tests/unit/test_ci_unit_shard.py" in capsys.readouterr().out


def test_the_plugin_leaves_out_the_other_shards_files_and_nothing_else(tmp_path, monkeypatch):
    shard = _shard()
    every = shard.test_files()
    seconds = tmp_path / "seconds.json"
    seconds.write_text(json.dumps({every[0]: 4.0}))
    # In CI this test runs inside a shard, whose own setting is in the environment.
    monkeypatch.delenv(shard.SHARD_ENV, raising=False)
    assert shard.pytest_ignore_collect(REPO / every[0], None) is None
    monkeypatch.setenv(shard.SHARD_ENV, "2/3")
    monkeypatch.setenv(shard.SECONDS_ENV, str(seconds))
    mine = set(shard.files("2/3", {every[0]: 4.0}))
    left_out = {f for f in every if shard.pytest_ignore_collect(REPO / f, None)}
    assert left_out == set(every) - mine and mine
    assert shard.pytest_ignore_collect(REPO / "tests/unit/conftest.py", None) is None
    assert shard.pytest_ignore_collect(REPO / "tests/unit", None) is None
    assert shard.pytest_ignore_collect(REPO / "tests/integration/test_x.py", None) is None


def test_a_shard_over_its_budget_fails_by_name_and_one_over_its_target_warns(capsys):
    shard = _shard()
    assert shard.TARGET_SECONDS < shard.BUDGET_SECONDS
    assert shard.main(["budget", str(shard.TARGET_SECONDS)]) == 0
    assert "::" not in capsys.readouterr().out
    assert shard.main(["budget", str(shard.TARGET_SECONDS + 1)]) == 0
    assert capsys.readouterr().out.startswith("::warning::this shard's tests took 15:01")
    assert shard.main(["budget", str(shard.BUDGET_SECONDS + 1)]) == 1
    out = capsys.readouterr().out
    assert (
        out.startswith("::error::this shard's tests took 20:01") and "add one to the matrix" in out
    )


def test_the_check_names_a_test_missing_run_twice_or_unknown(tmp_path):
    shard = _shard()
    full = tmp_path / "full.txt"
    full.write_text("a::t1\na::t2\nb::t3\n")
    one, two = tmp_path / "1.txt", tmp_path / "2.txt"
    one.write_text("a::t1\na::t2\n")
    two.write_text("b::t3\n")
    assert shard.check(full, [one, two]) == []
    two.write_text("a::t2\nc::t4\n")
    assert shard.check(full, [one, two]) == [
        "missing from every shard: b::t3",
        "run by 2 shards: a::t2",
        "not in the full collection: c::t4",
    ]
    assert shard.main(["check", str(full), str(one), str(two)]) == 1


def test_the_vitest_check_names_a_file_in_no_shard_or_two(tmp_path):
    shard = _shard()
    full = tmp_path / "files.json"
    full.write_text(json.dumps([{"file": f"/w/provisa/provisa-ui/src/{n}.test.ts"} for n in "abc"]))

    def results(path: Path, *names: str) -> Path:
        reports = [{"name": f"/r/provisa/provisa-ui/src/{n}.test.ts"} for n in names]
        path.write_text(json.dumps({"testResults": reports}))
        return path

    one, two = results(tmp_path / "1.json", "a", "b"), results(tmp_path / "2.json", "c")
    assert shard.check_vitest(full, [one, two]) == (3, [])
    two = results(tmp_path / "2.json", "b")
    assert shard.check_vitest(full, [one, two]) == (
        3,
        ["in no shard: src/c.test.ts", "in 2 shards: src/b.test.ts"],
    )


def _jobs(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text())["jobs"]


def test_the_unit_workflow_shards_checks_and_keeps_its_verdicts_name():
    jobs = _jobs("unit-tests.yml")
    matrix = jobs["shard"]["strategy"]["matrix"]["shard"]
    assert matrix == list(range(1, len(matrix) + 1)) and len(matrix) >= 2
    run = next(s for s in jobs["shard"]["steps"] if s.get("name") == "Run unit tests")
    assert "pytest -p unit_shard tests/unit " in run["run"] and "-n auto" in run["run"]
    # The count is stated once, in the matrix: the job's name and the plugin take it from there.
    assert run["env"]["PROVISA_UNIT_SHARD"] == "${{ matrix.shard }}/${{ strategy.job-total }}"
    assert jobs["shard"]["name"].endswith("${{ matrix.shard }}/${{ strategy.job-total }}")
    assert jobs["check"]["needs"] == ["shard", "collect"]
    assert "ids/unit-ids-[0-9]*/ids.txt" in str(jobs["check"]["steps"])
    collect = str(jobs["collect"]["steps"])
    assert "--collect-only" in collect and "PROVISA_UNIT_SHARD" not in collect
    assert jobs["unit"]["name"] == "pytest tests/unit"
    assert jobs["unit"]["needs"] == ["shard", "check"]
    # After a red shard too, and not in a cancelled run (unit_due.sh ends one with nothing to test).
    assert jobs["unit"]["if"] == jobs["check"]["if"] == "${{ !cancelled() }}"


def test_a_shard_spreads_consecutive_slow_tests_over_its_workers(tmp_path):
    """Shard 4 was dealt an average load (1,090 s) and still took 20:21, 20:01 and 20:32 (runs
    51725024350, 51726204125, 51725375921): xdist's default hands a worker consecutive tests and
    never takes them back, so one worker ran slow neighbours for 7 to 11 minutes while the others
    had nothing left. The shard's own xdist options, over a file whose slow tests are neighbours."""
    steps = _jobs("unit-tests.yml")["shard"]["steps"]
    run = next(s["run"] for s in steps if s.get("name") == "Run unit tests")
    words = shlex.split(next(line for line in run.splitlines() if "uv run pytest" in line))
    dist = [w for i, w in enumerate(words) if w == "--dist" or words[i - 1] == "--dist"]
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    (tmp_path / "test_neighbours.py").write_text(
        "import os, pathlib, time, pytest\n"
        "HERE = pathlib.Path(__file__).parent\n"
        "@pytest.mark.parametrize('n', range(8))\n"
        "def test_slow(n):\n"
        "    (HERE / f'slow-{n}').write_text(os.environ['PYTEST_XDIST_WORKER'])\n"
        "    time.sleep(0.5)\n"
        "@pytest.mark.parametrize('n', range(200))\n"
        "def test_quick(n):\n"
        "    pass\n"
    )
    # This test runs in a shard: the shard's own settings and worker are in the environment.
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST_", "PROVISA_"))}
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-n", "2", *dist, "test_neighbours.py"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    ran_on = [(tmp_path / f"slow-{n}").read_text() for n in range(8)]
    assert set(ran_on) == {"gw0", "gw1"}, ran_on


def test_the_shards_split_by_the_times_of_the_newest_finished_runs():
    workflow = yaml.safe_load((WORKFLOWS / "unit-tests.yml").read_text())
    jobs = workflow["jobs"]
    assert workflow["permissions"] == {"contents": "read", "actions": "read"}
    assert jobs["plan"]["steps"][1]["run"] == "scripts/ci/unit_seconds.sh unit-seconds.json"
    # Every workflow that splits tests/unit takes the times the same way.
    for name, job in (
        ("nightly-main.yml", "coverage-map-plan"),
        ("nixos.yml", "unit-plan"),
        ("compiled-build.yml", "plan"),
    ):
        runs = [s.get("run") for s in _jobs(name)[job]["steps"]]
        assert "scripts/ci/unit_seconds.sh unit-seconds.json" in runs, name
    assert jobs["shard"]["needs"] == ["plan", "rust-toolchain"]
    steps = jobs["shard"]["steps"]
    names = [s.get("name") or s.get("uses") for s in steps]
    assert names.index("actions/download-artifact@v4") < names.index("Run unit tests")
    assert sum(
        1 for s in steps if s.get("with", {}).get("name") == "unit-junit-${{ matrix.shard }}"
    )
    # No times are kept in the repo for branches to edit.
    assert not (REPO / "scripts" / "ci" / "unit_file_seconds.json").exists()


_GH = """#!/usr/bin/env bash
# gh over a fixed list of runs, newest first: `run list` filters by --branch, --status and --limit
# and answers its -q query; `api .../runs/ID/artifacts` counts the run's junit artifacts;
# `api .../git/trees/SHA` answers its -q query over the run's commit, which has one test file;
# `run download` writes the named run's junit, whose test took the run's own seconds.
set -euo pipefail
echo "$*" >> "$GH_CALLS"
if [ "$1 $2" = "run download" ]; then
  run=$3
  while [ "$1" != --dir ]; do shift; done
  mkdir -p "$2/unit-junit-1"
  seconds=$(jq -r --argjson r "$run" '.[] | select(.databaseId == $r).seconds' "$GH_RUNS")
  echo "<testsuite><testcase classname='tests.unit.test_ci_unit_shard' name='a' time='$seconds'/></testsuite>" \
    > "$2/unit-junit-1/unit-junit.xml"
  exit 0
fi
if [ "$1" = api ] && [[ "$2" == */git/trees/* ]]; then
  sha=${2#*/git/trees/}
  jq --arg s "${sha%%[?]*}" '.[] | select(.headSha == $s) | {truncated, tree: [
    {type: "blob", sha: .blob, path: "tests/unit/test_ci_unit_shard.py"},
    {type: "blob", sha: "1", path: "README.md"}]}' "$GH_RUNS" | jq -r "$4"
  exit 0
fi
if [ "$1" = api ]; then
  run=${2#*/runs/}
  jq -r --argjson r "${run%%/*}" '.[] | select(.databaseId == $r).junits' "$GH_RUNS"
  exit 0
fi
branch="" status="" limit=20 query=.
while [ $# -gt 0 ]; do
  case "$1" in --branch) branch=$2 ;; --status) status=$2 ;; --limit) limit=$2 ;; -q) query=$2 ;; esac
  shift
done
jq --arg b "$branch" --arg s "$status" --argjson n "$limit" \
  '[.[] | select($b == "" or .headBranch == $b)
    | select($s == "" or .conclusion == $s or ($s == "completed" and .conclusion != ""))][:$n]' \
  "$GH_RUNS" | jq -r "$query"
"""


def _unit_seconds(tmp_path: Path, runs: list[dict]):
    """unit_seconds.sh over ``runs``, newest first, and the file it writes. A run is a finished red
    dispatch of a branch with its junit unless it says otherwise."""
    gh = tmp_path / "bin" / "gh"
    gh.parent.mkdir()
    gh.write_text(_GH)
    gh.chmod(0o755)
    usual = {
        "event": "workflow_dispatch",
        "headBranch": "fix/x",
        "conclusion": "failure",
        "junits": 1,
        "blob": _blob(_ITSELF),
        "truncated": False,
    }
    listed = [usual | {"headSha": f"c{run['databaseId']}"} | run for run in runs]
    (tmp_path / "runs.json").write_text(json.dumps(listed))
    out = tmp_path / "seconds.json"
    env = {
        **os.environ,
        "PATH": f"{gh.parent}{os.pathsep}{os.environ['PATH']}",
        "GITHUB_REPOSITORY": "o/r",
        "GH_RUNS": str(tmp_path / "runs.json"),
        "GH_CALLS": str(tmp_path / "calls.txt"),
    }
    done = subprocess.run(
        [str(REPO / "scripts" / "ci" / "unit_seconds.sh"), str(out)],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
    )
    return done, out


def test_the_times_are_the_newest_finished_runs_red_ones_too_and_not_an_older_green_one(tmp_path):
    """Waiting for a green run kept the times of a run fourteen hours old while every later run was
    red, one of them only for a shard over its budget (run 51506489200): the times that had put too
    much in the shard stayed. A red run's shards write the same junit. A run still going or cancelled
    has only some shards; a pull request and a release line may be far from main."""
    done, out = _unit_seconds(
        tmp_path,
        [
            {"databaseId": 90, "seconds": 900, "conclusion": ""},
            {"databaseId": 80, "seconds": 900, "conclusion": "cancelled"},
            {"databaseId": 75, "seconds": 900, "event": "pull_request"},
            {"databaseId": 70, "seconds": 900, "headBranch": "release/v0.1.0-alpha.518"},
            {"databaseId": 65, "seconds": 900, "junits": 0},
            {"databaseId": 60, "seconds": 20},
            {"databaseId": 50, "seconds": 22, "headBranch": "main", "event": "push"},
            {"databaseId": 40, "seconds": 90, "conclusion": "success"},
            {"databaseId": 30, "seconds": 21},
            {"databaseId": 20, "seconds": 23},
            {"databaseId": 10, "seconds": 900, "conclusion": "success"},
        ],
    )
    assert done.returncode == 0, done.stderr
    assert "times from runs 60 50 40 30 20" in done.stdout
    assert json.loads(out.read_text()) == {"tests/unit/test_ci_unit_shard.py": 22.0}


def test_the_times_of_a_changed_file_are_those_of_the_runs_at_its_text(tmp_path):
    runs = [{"databaseId": 50, "seconds": 1011}] + [
        {"databaseId": n, "seconds": n, "blob": "0" * 40} for n in (40, 30, 20, 10)
    ]
    done, out = _unit_seconds(tmp_path, runs)
    assert done.returncode == 0, done.stderr
    assert json.loads(out.read_text()) == {_ITSELF: 1011.0}


def test_a_listing_github_cut_short_fails_the_plan(tmp_path):
    done, out = _unit_seconds(tmp_path, [{"databaseId": 50, "seconds": 5, "truncated": True}])
    assert done.returncode != 0
    assert "cut short" in done.stdout + done.stderr
    assert not out.exists()


def test_no_finished_run_to_take_the_times_from_fails_by_name(tmp_path):
    done, out = _unit_seconds(
        tmp_path, [{"databaseId": 40, "seconds": 1, "headBranch": "release/v0.1.0-alpha.518"}]
    )
    assert done.returncode == 1
    assert "::error::no finished Unit Tests run" in done.stdout
    assert not out.exists()


def test_a_shard_fails_on_its_budget_well_before_the_jobs_limit():
    shard = _shard()
    job = _jobs("unit-tests.yml")["shard"]
    steps = job["steps"]
    names = [s.get("name") for s in steps]
    budget = steps[names.index("Shard within its time budget")]
    assert names.index("Shard within its time budget") == names.index("Run unit tests") + 1
    assert "unit_shard.py budget" in budget["run"] and "if" not in budget
    assert budget["env"]["TAKEN"] == "${{ steps.tests.outputs.seconds }}"
    assert steps[names.index("Run unit tests")]["id"] == "tests"
    # Four minutes pass before pytest starts; the budget leaves five more under the limit.
    assert shard.BUDGET_SECONDS + 9 * 60 <= job["timeout-minutes"] * 60


def test_the_ui_workflow_shards_vitest_beside_tsc_and_lint_and_checks():
    jobs = _jobs("ui-unit-tests.yml")
    assert jobs["vitest"]["strategy"]["matrix"]["shard"] == [1, 2, 3]
    assert "--shard=" in str(jobs["vitest"]["steps"])
    static = [s.get("run", "") for s in jobs["static"]["steps"]]
    assert "npx tsc -b --noEmit" in static and "npx eslint ." in static
    assert "vitest" not in jobs["static"].get("needs", "")
    assert jobs["ui"]["name"] == "tsc + vitest"
    assert jobs["ui"]["needs"] == ["static", "vitest", "check"]
