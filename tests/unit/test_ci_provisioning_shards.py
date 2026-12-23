# Copyright (c) 2026 Kenneth Stott
# Canary: e65eb7c8-6bd6-41c7-a8c0-802ec653d948
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The core UI lane's provisioning specs run in two shards, packed from measured file times.

As one job the core-provisioning project took 5189 s of its 7500 s Playwright bound (run
51126095508, release 520), and a runner about 1.37 times slower ran out of it. Playwright's own
--shard deals files by test count, so scripts/ci/lanes/provisioning_shards.py packs the measured
seconds of each spec file (provisioning-file-seconds.json) into the shards and hands each its
files as a Playwright test list."""

from __future__ import annotations

import fnmatch
import importlib.util
import re
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
UI = REPO / "provisa-ui"
CONFIG = (UI / "playwright.config.ts").read_text()
WORKFLOW = REPO / ".github" / "workflows" / "ui-e2e-core.yml"
SHARDS = 2
# What run 51126095508 measured: the slow runner took about 1.37 times as long, and Vite's
# warm-up there took up to 56 s before the first test.
SLOW_RUNNER = 1.37
WARM_UP_S = 56


@pytest.fixture(scope="module")
def shards():
    path = REPO / "scripts" / "ci" / "lanes" / "provisioning_shards.py"
    spec = importlib.util.spec_from_file_location("provisioning_shards", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["provisioning_shards"] = module
    spec.loader.exec_module(module)
    return module


def _globs(name: str) -> list[str]:
    body = re.search(rf"const {name} = \[(.*?)\];", CONFIG, re.S)
    assert body, name
    return [g.rsplit("/", 1)[-1] for g in re.findall(r'"([^"]+)"', body.group(1))]


def _project_files() -> set[str]:
    """Every spec file the core-provisioning project matches (playwright.config.ts testMatch)."""
    body = CONFIG[CONFIG.index('name: "core-provisioning",') :]
    match = re.search(r"testMatch: \[(.*?)\]", body)
    assert match
    names = re.findall(r"\.\.\.(\w+)", match.group(1))
    assert names == ["PROVISIONING_SPECS", "ASKAMERICA_SPECS", "ASKAMERICA_TITLE_SPECS"]
    globs = [g for name in names for g in _globs(name)]
    return {
        spec.name
        for spec in (UI / "e2e").glob("*.spec.ts")
        if any(fnmatch.fnmatch(spec.name, g) for g in globs)
    }


def _provisioning_job() -> dict:
    return yaml.safe_load(WORKFLOW.read_text())["jobs"]["provisioning"]


def test_every_spec_of_the_project_is_measured(shards):
    """A spec added to the project without a time would be packed blind; the last shard still
    runs it (test list inverted), but the balance would no longer be measured."""
    assert set(shards.measured()) == _project_files()


def test_every_spec_of_the_project_is_in_exactly_one_shard(shards):
    planned = shards.plan(SHARDS)
    ran = sorted(f for files in planned for f in files)
    assert ran == sorted(_project_files())
    assert all(planned)


def test_each_shard_fits_the_bound_on_a_slow_runner(shards):
    seconds = shards.measured()
    bound_ms = int(re.search(r"--global-timeout=(\d+)", _provisioning_job()["with"]["run"])[1])
    assert bound_ms == 7_500_000  # no limit raised
    bound_s = bound_ms / 1000
    loads = [sum(seconds[f] for f in files) for files in shards.plan(SHARDS)]
    assert max(loads) * SLOW_RUNNER + WARM_UP_S <= bound_s / 2, loads
    # Balanced: neither shard holds more than a tenth over the even split.
    assert max(loads) <= 1.1 * sum(seconds.values()) / SHARDS, loads


def test_the_last_shard_runs_every_test_the_others_do_not(shards):
    first = shards.test_list(1, SHARDS)
    last = shards.test_list(SHARDS, SHARDS)
    assert first == ("--test-list", shards.plan(SHARDS)[0])
    assert last == ("--test-list-invert", sorted(shards.plan(SHARDS)[0]))
    with pytest.raises(ValueError):
        shards.test_list(3, SHARDS)
    with pytest.raises(ValueError):
        shards.test_list(1, 1)


def test_a_test_list_names_files_as_playwright_reads_them(shards, tmp_path, capsys):
    """Each line is relative to the config's testDir (e2e/): one starting e2e/ matches nothing,
    and a test list that matches nothing passes with nothing run."""
    assert re.search(r'testDir: "\./e2e"', CONFIG)
    out = tmp_path / "shard.txt"
    assert shards.main(["1/2", str(out)]) == 0
    assert capsys.readouterr().out.strip() == f"--test-list={out}"
    lines = out.read_text().splitlines()
    assert lines == shards.plan(SHARDS)[0]
    for line in lines:
        assert "/" not in line and (UI / "e2e" / line).is_file(), line
    assert shards.main(["2/2", str(out)]) == 0
    assert capsys.readouterr().out.strip() == f"--test-list-invert={out}"


def test_the_workflow_runs_the_project_in_the_planned_shards():
    job = _provisioning_job()
    assert job["strategy"] == {"fail-fast": False, "matrix": {"shard": [1, 2]}}
    given = job["with"]
    env = dict(line.split("=", 1) for line in given["env"].splitlines() if line)
    assert env["PROVISA_E2E_SHARD"] == "${{ matrix.shard }}/2"
    assert given["name"] == "ui-core-provisioning ${{ matrix.shard }}/2"
    assert job["name"] == "Playwright core lane, provisioning specs ${{ matrix.shard }}/2"
    assert given["timeout"] == 150
    run = given["run"]
    assert (
        "PROVISA_E2E_TEST_LIST=$(../.venv/bin/python ../scripts/ci/lanes/provisioning_shards.py "
        "$PROVISA_E2E_SHARD provisioning-shard.txt) || exit 1;" in run
    )
    # The shard's list, then the dispatch's named specs, which narrow it; no positional shard
    # files (e2e/resolve-needed-sources.ts would start each one's demo sources) and no --shard.
    assert (
        "--project=core-provisioning --workers=1 --global-timeout=7500000 "
        "--reporter=line,html,json $PROVISA_E2E_TEST_LIST $PROVISA_E2E_SPECS "
        "${PROVISA_E2E_SPECS:+--pass-with-no-tests}" in run
    )
    assert "--shard" not in run and ".spec.ts" not in run
