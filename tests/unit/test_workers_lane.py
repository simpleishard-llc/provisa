# Copyright (c) 2026 Kenneth Stott
# Canary: 337fa837-a8d6-4849-9a0f-a155114fb647
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Workers lane (.github/workflows/workers.yml): every Cloudflare Worker package under
workers/ is type checked and its vitest suite run on the repository's Node, on a push to main
that changes workers/ and on a dispatch naming packages. Before it, a package under workers/ had
no CI run and could not land."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
_WORKFLOW = REPO / ".github" / "workflows" / "workers.yml"
_SETUP_UI = REPO / ".github" / "actions" / "setup-ui" / "action.yml"
_LISTER = REPO / "scripts" / "ci" / "workers_packages.py"


def _workflow() -> dict:
    return yaml.safe_load(_WORKFLOW.read_text())


def _lister():
    spec = importlib.util.spec_from_file_location("workers_packages", _LISTER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _packages_on_disk() -> list[str]:
    return sorted(p.parent.name for p in (REPO / "workers").glob("*/package.json"))


def test_a_push_to_main_or_a_ci_branch_that_changes_workers_starts_the_lane():
    on = _workflow()[True]  # YAML reads the bare key `on` as true
    # ci/**: a proving branch for a change to the lane itself, which a dispatch cannot reach
    # before the workflow is on main.
    assert on["push"]["branches"] == ["main", "ci/**"]
    assert "workers/**" in on["push"]["paths"]
    assert ".github/workflows/workers.yml" in on["push"]["paths"]


def test_the_lane_is_dispatchable_with_a_package_input():
    dispatch = _workflow()[True]["workflow_dispatch"]
    assert set(dispatch["inputs"]) == {"package"}
    assert dispatch["inputs"]["package"]["default"] == ""


def test_a_newer_push_never_cancels_a_run_on_main_or_a_release_branch():
    concurrency = _workflow()["concurrency"]
    assert concurrency["group"] == "workers-${{ github.ref }}"
    assert concurrency["cancel-in-progress"] == (
        "${{ github.ref != 'refs/heads/main' && !startsWith(github.ref, 'refs/heads/release/') }}"
    )


def test_each_package_installs_type_checks_and_runs_vitest_in_its_own_directory():
    jobs = _workflow()["jobs"]
    job = jobs["package"]
    assert job["needs"] == "list"
    assert job["strategy"]["matrix"]["package"] == "${{ fromJSON(needs.list.outputs.packages) }}"
    assert job["strategy"]["fail-fast"] is False
    assert job["defaults"]["run"]["working-directory"] == "workers/${{ matrix.package }}"
    steps = job["steps"]
    setup = next(s for s in steps if s.get("uses") == "./.github/actions/setup-ui")
    assert setup["with"] == {"install": "false", "workers-package": "${{ matrix.package }}"}
    runs = [s["run"] for s in steps if "run" in s]
    assert runs == ["npx tsc --noEmit", "npx vitest run"]


def test_setup_ui_installs_a_workers_package_from_its_lockfile_on_the_repository_node():
    action = yaml.safe_load(_SETUP_UI.read_text())
    assert "workers-package" in action["inputs"]
    node = next(
        s for s in action["runs"]["steps"] if s.get("uses", "").startswith("actions/setup-node@")
    )
    assert node["with"]["node-version-file"] == ".nvmrc"
    assert "workers/*/package-lock.json" in node["with"]["cache-dependency-path"]
    (install,) = [s for s in action["runs"]["steps"] if "workers-package" in str(s.get("if", ""))]
    assert install["working-directory"] == "workers/${{ inputs.workers-package }}"
    assert install["run"] == "npm ci"
    # Wrangler 4 and the Workers vitest pool need Node 22 or newer.
    assert int((REPO / ".nvmrc").read_text().strip().split(".")[0]) >= 22


def test_the_list_job_runs_the_lister_on_the_dispatched_input():
    job = _workflow()["jobs"]["list"]
    assert job["outputs"]["packages"] == "${{ steps.list.outputs.packages }}"
    (step,) = [s for s in job["steps"] if s.get("id") == "list"]
    assert step["env"]["PACKAGE"] == "${{ inputs.package }}"
    assert "scripts/ci/workers_packages.py" in step["run"]


def test_every_package_on_disk_is_listed_when_none_is_named():
    on_disk = _packages_on_disk()
    assert on_disk, "no package under workers/"
    assert _lister().packages(REPO, "") == on_disk


@pytest.mark.parametrize("named", ["stripe-hooks", "workers/stripe-hooks", " stripe-hooks  "])
def test_a_named_package_is_listed_alone(named):
    assert _lister().packages(REPO, named) == ["stripe-hooks"]


def test_a_package_that_is_not_there_fails_the_list(tmp_path):
    (tmp_path / "workers" / "a").mkdir(parents=True)
    (tmp_path / "workers" / "a" / "package.json").write_text("{}")
    with pytest.raises(SystemExit) as raised:
        _lister().packages(tmp_path, "a nope")
    assert "nope" in str(raised.value)


def test_no_package_at_all_fails_the_list(tmp_path):
    (tmp_path / "workers").mkdir()
    with pytest.raises(SystemExit) as raised:
        _lister().packages(tmp_path, "")
    assert "no package" in str(raised.value)


def test_the_lister_prints_json_for_the_matrix():
    out = subprocess.run(
        [sys.executable, str(_LISTER), "stripe-hooks"],
        cwd=REPO,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert json.loads(out) == ["stripe-hooks"]
