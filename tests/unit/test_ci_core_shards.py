# Copyright (c) 2026 Kenneth Stott
# Canary: d1f97a91-2b56-49d4-a24a-df31230fdf26
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The planned lanes' shards, planned from measured file times (REQ-1989).

Core 3/6 of release 509 never finished in five full runs: every sixth file of the lane gave it
the three engine replays, about 147 minutes of tests in a 150-minute job. The shards are now
planned from scripts/ci/lane_file_seconds.json, so that none holds more than its target, and a file
no core shard can hold runs in core_long. The isolated, bench and app lanes are planned the same
way: isolated spent its 60 minutes with 228 of its 229 tests run (release 520, run 51362336062)."""

from __future__ import annotations

import importlib.util
import json
import random
import re
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
_CI = REPO / "scripts" / "ci"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, _CI / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve their module through sys.modules
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def run_lane():
    return _load("run_lane")


def _core_lanes(run_lane) -> tuple[str, ...]:
    """core, and core_long while a core file outgrows a core shard: core_long exists only then
    (run_lane.CORE_LONG), and once every such file fits a core shard it rejoins core."""
    assert ("core_long" in run_lane.LANES) == bool(run_lane.CORE_LONG)
    return ("core", "core_long") if run_lane.CORE_LONG else ("core",)


#: The planned lanes that run only marked tests.
MARKED = ("isolated", "bench", "app")


def _planned(run_lane) -> tuple[str, ...]:
    return (*_core_lanes(run_lane), *MARKED)


def _shards(run_lane, lane: str) -> list[list[str]]:
    total = run_lane.SUITE[lane][0]
    return [run_lane.targets(lane, f"{k}/{total}") for k in range(1, total + 1)]


def test_the_packing_is_deterministic(run_lane):
    files = run_lane.lane_files("core")
    seconds = run_lane.recorded_seconds("core")
    total = run_lane.SUITE["core"][0]
    planned = run_lane.pack(files, seconds, total)
    shuffled = list(files)
    random.Random(509).shuffle(shuffled)
    assert run_lane.pack(shuffled, seconds, total) == planned
    assert run_lane.pack(files, seconds, total) == planned


def test_largest_first_into_the_least_loaded_shard(run_lane):
    seconds = {"a": 50.0, "b": 40.0, "c": 30.0, "d": 20.0, "e": 10.0}
    assert run_lane.pack(list(seconds), seconds, 2) == [["a", "d", "e"], ["b", "c"]]


def test_every_core_test_file_is_in_exactly_one_shard(run_lane):
    """Of core or core_long: together they run every file under the core lane's paths once."""
    everything = run_lane.test_files(run_lane.LANES["core"].paths)
    assert len(everything) > 100
    ran = [f for lane in _core_lanes(run_lane) for s in _shards(run_lane, lane) for f in s]
    assert sorted(ran) == everything


def test_no_shard_holds_more_than_its_target_on_the_measured_times(run_lane):
    for lane in _planned(run_lane):
        seconds = run_lane.recorded_seconds(lane)
        target = run_lane.shard_target_s(lane)
        for files in _shards(run_lane, lane):
            load = run_lane.shard_load(files, seconds)
            assert load + run_lane.SESSION_START_S <= target, (lane, load / 60, files)


def test_a_marked_lanes_shards_hold_every_file_with_one_of_its_tests_once(run_lane):
    """A file whose marker the static reading missed would run in no shard. A file of the lane's
    paths that marks a test with the lane's marker and is in no shard must be one whose marker the
    reading saw: its tests carry another the lane leaves out."""
    for lane in MARKED:
        [asked] = run_lane.asked_markers(run_lane.LANES[lane].marker)
        ran = [f for s in _shards(run_lane, lane) for f in s]
        assert len(ran) == len(set(ran)) and ran
        marking = re.compile(rf"\bmark\.{asked}\b|\badd_marker\(\s*[\"']{asked}[\"']")
        paths, ignore = run_lane.LANES[lane].paths, run_lane.LANES[lane].ignore
        unread = [
            f
            for f in run_lane.test_files(paths)
            if f not in ran
            and not run_lane._under(f, ignore)
            and marking.search((REPO / f).read_text())
            and not any(asked in m for sets in run_lane.test_markers(f).values() for m in sets)
        ]
        assert not unread, (lane, unread)
        # A scenario's tag is a marker too, and the reading does not open feature files.
        tag = re.compile(rf"^\s*@.*\b{asked}\b", re.MULTILINE)
        features = (REPO / "tests" / "features").rglob("*.feature")
        assert not [f.name for f in features if tag.search(f.read_text())], lane


def test_a_marked_lane_keeps_the_budget_and_limit_it_had_as_a_fixed_one(run_lane):
    limits = {lane: (run_lane.budget_s(lane) // 60, run_lane.SUITE[lane][1]) for lane in MARKED}
    assert limits == {"isolated": (60, 90), "bench": (90, 120), "app": (90, 120)}
    assert run_lane.TEST_TIMEOUT_S == 900


def test_a_marked_lanes_file_still_fits_a_shard_on_a_run_half_again_as_slow(run_lane):
    """One run of a lane has been measured at 1.5 times another (FIXED_SHARE). A file that passes a
    shard's capacity on such a run leaves planned_shards nothing to plan, so no matrix is made for
    any lane: test_bench_features_e2e.py held 4,111 of a bench shard's 4,200 seconds."""
    for lane in MARKED:
        seconds, holds = run_lane.recorded_seconds(lane), run_lane.capacity_s(lane)
        near = {
            f: s
            for f in run_lane.lane_files(lane)
            if (s := run_lane.file_cost(f, seconds)) * 1.5 > holds
        }
        assert not near, f"{lane}: split the file; a shard holds {holds} seconds: {near}"


def test_an_isolated_lane_that_outgrows_its_budget_is_split_not_red(run_lane, monkeypatch):
    """Sixty minutes of tests in a lane with a 60-minute budget (release 520): two shards, each
    under the lane's target."""
    files = [f"tests/n{i:02}.py" for i in range(20)]
    seconds = dict.fromkeys(files, 180.0)
    monkeypatch.setattr(run_lane, "lane_files", lambda lane: files)
    monkeypatch.setattr(run_lane, "recorded_seconds", lambda lane: seconds)
    assert run_lane.planned_shards("isolated") == 2
    assert run_lane.shard_target_s("isolated") == run_lane.SHARD_TARGET_S["isolated"]


def test_the_markers_a_lane_asks_for_are_those_under_no_not(run_lane):
    asked = run_lane.asked_markers
    assert asked("isolated") == {"isolated"}
    assert asked("not a and (b or c) and not (d or e)") == {"b", "c"}


def test_the_core_shard_target_is_thirty_minutes_and_its_budget_fails_a_shard_that_outgrows_it(
    run_lane,
):
    assert run_lane.SHARD_TARGET_S["core"] == 30 * 60
    for lane in _planned(run_lane):
        target = run_lane.shard_target_s(lane)
        assert target >= run_lane.SHARD_TARGET_S[lane]
        assert run_lane.budget_s(lane) == target + run_lane.HEADROOM_S
        assert run_lane.SUITE[lane][1] == run_lane.planned_timeout(lane)


def test_the_shard_count_is_the_fewest_that_fit_or_the_lanes_runner_share(run_lane):
    total = run_lane.planned_shards("core")
    assert run_lane.SUITE["core"][0] == total
    seconds = run_lane.recorded_seconds("core")
    fewer = run_lane.pack(run_lane.lane_files("core"), seconds, total - 1)
    fits = max(run_lane.shard_load(s, seconds) for s in fewer) > run_lane.capacity_s("core")
    assert fits or total == run_lane.runner_share("core")
    assert total <= run_lane.runner_share("core")


def _only_core_is_planned(run_lane, monkeypatch) -> None:
    """The other planned lanes take their runners before core does: with them gone, core's share is
    all a full run's fixed jobs leave."""
    others = ("core_long", *MARKED)
    lanes = {k: v for k, v in run_lane.LANES.items() if k not in others}
    monkeypatch.setattr(run_lane, "LANES", lanes)


def test_a_lane_past_its_runner_share_is_packed_into_it_with_a_raised_target(run_lane, monkeypatch):
    """Forty 20-minute files want 40 core shards of 25 minutes; a full run leaves core fewer
    runners, so core takes exactly its share and its target rises to what each shard holds."""
    files = [f"tests/n{i:02}.py" for i in range(40)]
    monkeypatch.setattr(run_lane, "lane_files", lambda lane: files)
    monkeypatch.setattr(run_lane, "recorded_seconds", lambda lane: dict.fromkeys(files, 1200.0))
    _only_core_is_planned(run_lane, monkeypatch)
    share = run_lane.RUNNERS - run_lane.fixed_jobs()
    assert share < 40
    assert run_lane.runner_share("core") == share
    assert run_lane.planned_shards("core") == share
    held = max(
        run_lane.shard_load(s, dict.fromkeys(files, 1200.0))
        for s in run_lane.pack(files, dict.fromkeys(files, 1200.0), share)
    )
    assert run_lane.shard_target_s("core") == run_lane.SESSION_START_S + held
    assert run_lane.planned_timeout("core") * 60 == (
        run_lane.SESSION_START_S
        + held
        + run_lane.HEADROOM_S
        + run_lane.TEST_TIMEOUT_S
        + run_lane.JOB_STEPS_S
    )


def test_a_full_run_that_leaves_a_planned_lane_no_runner_is_refused(run_lane, monkeypatch):
    _only_core_is_planned(run_lane, monkeypatch)
    monkeypatch.setattr(run_lane, "RUNNERS", run_lane.fixed_jobs())
    with pytest.raises(ValueError, match="lane core: a full run's other jobs take all"):
        run_lane.runner_share("core")


def _over_a_core_shard(run_lane) -> list[str]:
    """Every file under core's paths that costs the planner more than a core shard holds."""
    seconds = run_lane.recorded_seconds("core")
    capacity = run_lane.capacity_s("core")
    files = run_lane.test_files(run_lane.LANES["core"].paths)
    return [f for f in files if run_lane.file_cost(f, seconds) > capacity]


def test_a_file_no_core_shard_can_hold_runs_in_core_long(run_lane):
    long = _over_a_core_shard(run_lane)
    assert tuple(long) == run_lane.CORE_LONG
    # Job R509-T put the text search replay here; cut to what conformance-functions does not
    # measure (maintainer 2026-11-20), it fits a core shard again and rejoins core.
    assert "tests/integration/test_text_search_on_engines.py" not in long
    if long:
        assert run_lane.LANES["core_long"].paths == run_lane.CORE_LONG
        assert run_lane.LANES["core_long"].marker == run_lane.LANES["core"].marker
    else:
        assert "core_long" not in run_lane.LANES
    assert not set(run_lane.lane_files("core")) & set(long)


def test_an_unmeasured_file_costs_the_default(run_lane, monkeypatch):
    seconds = {"tests/a.py": 600.0}
    assert run_lane.shard_load(["tests/a.py", "tests/new.py"], seconds) == 600.0 + 120
    assert run_lane.UNMEASURED_S == 120
    # Six unmeasured files of a 4-minute capacity: two to a shard, three shards.
    monkeypatch.setitem(run_lane.SHARD_TARGET_S, "core", run_lane.SESSION_START_S + 240)
    monkeypatch.setattr(run_lane, "lane_files", lambda lane: [f"tests/n{i}.py" for i in range(6)])
    monkeypatch.setattr(run_lane, "recorded_seconds", lambda lane: {})
    assert run_lane.planned_shards("core") == 3


def test_a_core_file_with_no_recorded_time_is_planned_at_the_default_cost(run_lane, monkeypatch):
    """A new integration file is planned, and checked against core_long, before its time is
    recorded: here the longest core file, with its entry taken out."""
    recorded = run_lane.recorded_seconds("core")
    new = max(run_lane.lane_files("core"), key=lambda f: run_lane.file_cost(f, recorded))
    unlisted = {f: s for f, s in recorded.items() if f != new}
    monkeypatch.setattr(run_lane, "recorded_seconds", lambda lane: unlisted)
    assert run_lane.file_cost(new, unlisted) == run_lane.UNMEASURED_S
    assert run_lane._long_files() == run_lane.CORE_LONG
    total = run_lane.planned_shards("core")
    shards = run_lane.pack(run_lane.lane_files("core"), unlisted, total)
    assert sum(s.count(new) for s in shards) == 1
    assert tuple(_over_a_core_shard(run_lane)) == run_lane.CORE_LONG


def test_a_file_over_a_planned_lanes_capacity_is_refused_by_name(run_lane, monkeypatch):
    monkeypatch.setattr(run_lane, "lane_files", lambda lane: ["tests/huge.py", "tests/small.py"])
    monkeypatch.setattr(
        run_lane, "recorded_seconds", lambda lane: {"tests/huge.py": 6000.0, "tests/small.py": 1.0}
    )
    with pytest.raises(ValueError, match="tests/huge.py alone hold"):
        run_lane.planned_shards("core_long")


def test_every_measured_file_exists(run_lane):
    recorded = json.loads(run_lane.DURATIONS.read_text())
    # Every lane "all" runs: core_long's files are recorded as core's.
    lanes = {run_lane.measured_as(lane) for lane in run_lane.SUITE}
    on_demand = set(run_lane.ON_DEMAND)
    assert set(recorded) - on_demand == lanes - on_demand
    missing = [f for files in recorded.values() for f in files if not (REPO / f).is_file()]
    assert not missing


def test_the_workflow_matrix_is_the_planners(run_lane):
    include = run_lane.matrix("all")["include"]
    for lane in _planned(run_lane):
        total = run_lane.planned_shards(lane)
        # A lane of one shard is not sharded (run_lane.matrix): its shard is empty.
        shards = [""] if total == 1 else [f"{k}/{total}" for k in range(1, total + 1)]
        assert [m["shard"] for m in include if m["lane"] == lane] == shards
        assert {m["timeout"] for m in include if m["lane"] == lane} == {
            run_lane.planned_timeout(lane)
        }
    lanes = (REPO / ".github" / "workflows" / "integration-suite-lanes.yml").read_text()
    suite = yaml.safe_load(lanes)["jobs"]["suite"]
    assert suite["strategy"]["matrix"] == "${{ fromJSON(needs.plan.outputs.matrix) }}"
    assert "--shard {0}" in suite["with"]["run"] and "matrix.shard" in suite["with"]["run"]
    assert "run_lane.py --matrix" in lanes


def test_naming_core_runs_core_long_too(run_lane):
    lanes = {m["lane"] for m in run_lane.matrix("core")["include"]}
    assert lanes == set(_core_lanes(run_lane))


def test_a_full_run_fits_the_accounts_concurrent_runners(run_lane):
    """Every suite lane's jobs, the own jobs and every live lane with the warehouse UI job at once:
    the account runs 40 jobs at a time."""
    jobs = len(run_lane.matrix("all")["include"]) + len(run_lane.OWN_JOBS)
    jobs += len(run_lane.LIVE) + 1  # the warehouse lane's UI job
    assert run_lane.WAREHOUSE_UI_JOBS == 1
    assert jobs <= run_lane.RUNNERS == 40


def _shard_dir(tmp_path: Path, name: str, cases: list[tuple[str, str, float]], record: dict):
    out = tmp_path / f"lane-{name}" / name
    out.mkdir(parents=True)
    body = "".join(f'<testcase classname="{c}" name="{n}" time="{t}" />' for c, n, t in cases)
    (out / "junit.xml").write_text(
        f'<testsuites><testsuite name="pytest">{body}</testsuite></testsuites>'
    )
    (out / "shard_files.json").write_text(json.dumps(record))


_GEO = "tests/integration/test_geometric_on_duckdb.py"
_HASH = "tests/integration/test_hashes_on_engines.py"
_TEXT = "tests/integration/test_text_search_on_engines.py"
_STEPS = "tests/steps/steps_aggregates.py"


def test_a_folded_run_replaces_what_it_measured(tmp_path):
    durations = _load("lane_durations")
    files = [_GEO, _HASH, _STEPS]
    _shard_dir(
        tmp_path,
        "core-1of2",
        [
            ("tests.integration.test_geometric_on_duckdb", "test_a", 100.0),
            ("tests.integration.test_geometric_on_duckdb", "test_b", 20.5),
            ("tests.steps.steps_aggregates", "test_scenario", 3.0),
            ("", "tests.integration.test_hashes_on_engines", 2.0),  # a collection error
        ],
        {"lane": "core", "files": files, "complete": True},
    )
    recorded = {"core": {_GEO: 999.0, _HASH: 999.0, _STEPS: 999.0, "tests/gone.py": 5.0}}
    folded = durations.fold(recorded, [tmp_path])
    assert folded == {"core": {_GEO: 120.5, _HASH: 2.0, _STEPS: 3.0}}


def test_a_complete_shard_records_a_file_with_no_core_test_as_zero_and_a_stopped_one_keeps_it(
    tmp_path,
):
    durations = _load("lane_durations")
    case = [("tests.integration.test_geometric_on_duckdb", "test_a", 10.0)]
    _shard_dir(
        tmp_path / "a",
        "core-1of2",
        case,
        {"lane": "core", "files": [_GEO, _HASH], "complete": True},
    )
    _shard_dir(
        tmp_path / "b",
        "core_long-1of1",
        [],
        {"lane": "core_long", "files": [_TEXT], "complete": False},
    )
    folded = durations.fold({"core": {_HASH: 50.0, _TEXT: 3000.0}}, [tmp_path])
    assert folded["core"] == {_GEO: 10.0, _HASH: 0.0, _TEXT: 3000.0}


def test_a_fold_with_no_shard_records_is_refused(tmp_path):
    with pytest.raises(ValueError, match="no shard_files.json"):
        _load("lane_durations").fold({"core": {}}, [tmp_path])


def test_a_planned_shard_writes_what_it_ran_beside_its_junit(run_lane, monkeypatch, tmp_path):
    monkeypatch.delenv("PROVISA_LANE_TESTS", raising=False)
    monkeypatch.setattr(run_lane.subprocess, "call", lambda cmd, **k: 0)
    out = tmp_path / "core-3"
    total = run_lane.SUITE["core"][0]
    assert (
        run_lane.main(["core", "--shard", f"3/{total}", "--junitxml", str(out / "junit.xml")]) == 0
    )
    record = json.loads((out / run_lane.SHARD_FILES).read_text())
    assert record == {
        "lane": "core",
        "files": run_lane.targets("core", f"3/{total}"),
        "complete": True,
    }


def test_a_lane_run_whole_writes_the_files_that_hold_its_tests(run_lane, monkeypatch, tmp_path):
    """A fixed lane is handed its directories; its record names files, so its recorded time is
    folded in and held against its budget (run_lane.overfull)."""
    monkeypatch.delenv("PROVISA_LANE_TESTS", raising=False)
    monkeypatch.setattr(run_lane.subprocess, "call", lambda cmd, **k: 0)
    assert run_lane.main(["kafka", "--junitxml", str(tmp_path / "junit.xml")]) == 0
    record = json.loads((tmp_path / run_lane.SHARD_FILES).read_text())
    assert record == {"lane": "kafka", "files": run_lane.lane_files("kafka"), "complete": True}
    assert "tests/integration/test_kafka_publish.py" in record["files"]


def test_a_fixed_lanes_run_is_folded_into_its_own_times(tmp_path):
    case = [("tests.integration.test_kafka_publish", "test_a", 7.0)]
    file = "tests/integration/test_kafka_publish.py"
    _shard_dir(tmp_path, "kafka", case, {"lane": "kafka", "files": [file], "complete": True})
    folded = _load("lane_durations").fold({"core": {file: 0.0}}, [tmp_path])
    assert folded == {"core": {file: 0.0}, "kafka": {file: 7.0}}
