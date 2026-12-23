# Copyright (c) 2026 Kenneth Stott
# Canary: fca1fce5-f73a-45f7-9d73-e8adf08b195c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The container suite's runs queue behind each other, and only a branch's own push replaces its run.

Two runs at once (one per branch) need more runners than the account's concurrent-job limit, and
left each other's lanes waiting for hours. integration-suite.yml therefore holds two concurrency
groups, at the two levels GitHub offers: per ref on the workflow (a newer push replaces that
ref's run) and suite-wide on the one job that calls the lanes (runs wait, none is cancelled).

A run of the live warehouse lane alone (the nightly, or a dispatch of that lane and no other) is
one job at a time for about 3 hours, so it takes a turn of its own: on 2026-12-23 the nightly held
the suite-wide turn while release 520's full run waited for it."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"


def _caller() -> dict:
    return yaml.safe_load((WORKFLOWS / "integration-suite.yml").read_text())


def test_a_newer_push_replaces_only_its_own_refs_run():
    concurrency = _caller()["concurrency"]
    assert "github.ref" in concurrency["group"]
    assert concurrency["cancel-in-progress"] is True


def test_the_whole_run_is_one_job_in_one_queue():
    jobs = _caller()["jobs"]
    # Besides the lanes, only the step that turns a dispatched short SHA into the full one
    # (actions/checkout fetches no short SHA): one API call, nothing checked out, no lane run,
    # done before the lanes job, which needs it, starts.
    assert list(jobs) == ["resolve-ref", "lanes"], (
        "a job outside the queue would run beside another run's lanes"
    )
    resolver = jobs["resolve-ref"]
    assert [s.get("uses") for s in resolver["steps"]] == [None]
    assert jobs["lanes"]["needs"] == "resolve-ref"
    lanes = jobs["lanes"]
    assert lanes["uses"] == "./.github/workflows/integration-suite-lanes.yml"


_FULL = "integration-suite"
_WAREHOUSE = "integration-suite-warehouse"
_LIVE = ("warehouse", "salesforce", "athena", "servicenow", "microsoft_365", "google_workspace")


def _queue(event: str, ref: str = "refs/heads/main", **chosen: object) -> str:
    """The turn a run takes: the lanes job's group expression, evaluated as GitHub does for a run
    of ``event`` on ``ref``. A dispatch fills every input it does not choose with its declared
    default; a scheduled run has no inputs, and each reads as null."""
    inputs: dict[str, object] = {}
    if event == "workflow_dispatch":
        declared = _caller()[True]["workflow_dispatch"]["inputs"]
        inputs = {name: spec["default"] for name, spec in declared.items()}
        assert set(chosen) <= set(inputs)
        inputs.update(chosen)
    group = _caller()["jobs"]["lanes"]["concurrency"]["group"]
    body = re.fullmatch(r"\$\{\{(.*)\}\}", group.strip(), re.S)
    assert body, group
    # `a && b || c` picks a value by the same rule as Python's `a and b or c`.
    code = body[1].replace("&&", " and ").replace("||", " or ")
    code = re.sub(r"!(?!=)", " not ", code)
    code = re.sub(r"\binputs\.(\w+)", r"inputs.get('\1')", code)
    code = code.replace("github.event_name", "event").replace("github.ref", "ref")
    names = {"inputs": inputs, "event": event, "ref": ref, "format": str.format}
    return eval(" ".join(code.split()), {"__builtins__": {}}, names)  # noqa: S307 -- the repo's own workflow


def test_a_full_run_takes_the_suite_wide_turn_whatever_its_branch():
    for ref in ("refs/heads/main", "refs/heads/release/v1"):
        assert _queue("workflow_dispatch", ref) == _FULL
        assert _queue("workflow_dispatch", ref, include_warehouse=True) == _FULL


def test_the_nightly_and_a_dispatched_warehouse_lane_alone_share_a_turn_of_their_own():
    """Never the full runs' turn, so neither waits for the other; one turn for every ref, so
    warehouse runs go one at a time."""
    assert _queue("schedule") == _WAREHOUSE
    for ref in ("refs/heads/main", "refs/heads/fix/x"):
        alone = _queue("workflow_dispatch", ref, lanes="warehouse", include_warehouse=True)
        assert alone == _WAREHOUSE


@pytest.mark.parametrize("other", [lane for lane in _LIVE if lane != "warehouse"])
def test_the_warehouse_lane_beside_another_live_lane_is_not_alone(other):
    chosen = {"lanes": "warehouse", "include_warehouse": True, f"include_{other}": True}
    assert _queue("workflow_dispatch", **chosen) == _FULL


def test_the_warehouse_lane_beside_a_suite_lane_is_not_alone():
    chosen = {"lanes": "warehouse,core", "include_warehouse": True}
    assert _queue("workflow_dispatch", **chosen) == _FULL


def test_the_live_lanes_the_turn_weighs_are_every_live_lane_a_dispatch_can_include():
    declared = _caller()[True]["workflow_dispatch"]["inputs"]
    assert {name for name in declared if name.startswith("include_")} == {
        f"include_{lane}" for lane in _LIVE
    }


def test_a_targeted_run_takes_its_own_refs_turn():
    ref = "refs/heads/fix/x"
    for chosen in (
        {},
        {"include_warehouse": True},
        {"lanes": "warehouse", "include_warehouse": True},
    ):
        taken = _queue("workflow_dispatch", ref, tests="tests/integration/test_x.py", **chosen)
        assert taken == f"integration-suite-targeted-{ref}"


def test_a_targeted_warehouse_ui_run_takes_the_suite_wide_turn():
    spec = "e2e/source-to-query-special-cases.spec.ts"
    assert _queue("workflow_dispatch", ui_specs=spec) == _FULL


def test_a_waiting_run_is_never_cancelled_by_another_branchs_run():
    """The default queue keeps ONE waiting run per group and cancels the rest, so a third push
    would cancel the other branch's waiting run. `queue: max` keeps them all; it cannot be
    combined with cancel-in-progress, which is the workflow-level group's job."""
    concurrency = _caller()["jobs"]["lanes"]["concurrency"]
    assert concurrency["queue"] == "max"
    assert "cancel-in-progress" not in concurrency


def test_the_suite_runs_nightly_and_on_demand_and_never_on_a_push():
    # REQ-1989: the full suites run on a dispatch on a release branch; no push starts them.
    triggers = _caller()[True]  # YAML reads the key `on` as a boolean
    assert "push" not in triggers
    assert "schedule" in triggers and "workflow_dispatch" in triggers


def test_a_short_sha_is_resolved_to_the_full_commit_the_lanes_check_out():
    jobs = _caller()["jobs"]
    (step,) = jobs["resolve-ref"]["steps"]
    assert "gh api" in step["run"] and "{7,39}" in step["run"]
    assert jobs["lanes"]["with"]["ref"] == "${{ needs.resolve-ref.outputs.ref }}"


def test_the_dispatchers_choices_reach_the_lanes():
    passed = _caller()["jobs"]["lanes"]["with"]
    called = yaml.safe_load((WORKFLOWS / "integration-suite-lanes.yml").read_text())
    assert set(passed) == set(called[True]["workflow_call"]["inputs"])
    # Every secret the lanes workflow declares is passed, each by its own name; none is inherited.
    secrets = _caller()["jobs"]["lanes"]["secrets"]
    declared = called[True]["workflow_call"]["secrets"]
    assert secrets == {name: f"${{{{ secrets.{name} }}}}" for name in declared}
    # 78: the four M365_* of the microsoft_365 lane (cf4435301e) in, the three standing FABRIC_*
    # out now that each run makes its own workspace (25f7cfe1a6); 81: the three GWS_* of the
    # on-demand google_workspace lane (REQ-2280); 82: PROVISA_SAP_SANDBOX_API_KEY;
    # 81: PROVISA_E2E_PURVIEW_ENDPOINT out, no real-service Purview testing in any lane (REQ-2119);
    # 79: SPLUNKBASE_USERNAME and SPLUNKBASE_PASSWORD out, the Splunk CIM add-on is pulled from
    # the pinned ghcr image with the job's own token (scripts/fetch-splunk-cim.sh).
    assert len(declared) == 79


def _pipelines_without_pipefail(script: str) -> list[str]:
    """The lines of a bash step that pipe a command that can fail into another."""
    import re

    found = []
    joined = script.replace("\\\n", " ")  # a pipeline continued over lines is one line
    for line in joined.splitlines():
        code = line.split(" #")[0]
        if (
            code.lstrip().startswith("#")
            or "=~" in code
            or re.search(r"\bcase\b|\)\s*;;|^\s*[^ ]+\)", code)
        ):
            continue  # a comment, a regex match, a case pattern: their bars are not pipes
        code = re.sub(r"\$\((?:[^()]|\([^()]*\))*\)", "", code)  # $(...) has its own status
        code = re.sub(r"'[^']*'|\"[^\"]*\"", "", code).replace("||", "")
        stages = [stage.strip() for stage in code.split("|")]
        # A stage that only prints (echo, printf) cannot fail; anything else can.
        if any(stage and not re.match(r"(echo|printf)\b", stage) for stage in stages[:-1]):
            found.append(line.strip())
    return found


def test_no_workflow_step_hides_a_failing_command_behind_a_pipe():
    """A step's shell is `bash -e {0}` unless the workflow names one: with no pipefail, the
    status of `a | b` is b's. A BDD job piped pytest into `tail`, collected nothing, and was
    green for as long as it existed; a dependency export piped into `grep` could hand the CVE
    audit an empty file; a failed `docker save` piped into gzip could ship a truncated image.
    Every step that pipes a command that can fail sets pipefail, or runs under a named
    `shell: bash` (which GitHub runs with pipefail)."""
    import yaml

    hidden = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        workflow = yaml.safe_load(path.read_text())
        default_shell = ((workflow.get("defaults") or {}).get("run") or {}).get("shell")
        for job_name, job in (workflow.get("jobs") or {}).items():
            job_shell = ((job.get("defaults") or {}).get("run") or {}).get("shell")
            for step in job.get("steps") or []:
                script = step.get("run")
                shell = step.get("shell") or job_shell or default_shell
                if not script or shell == "bash" or "pipefail" in script:
                    continue
                if shell and not shell.startswith("bash"):
                    continue  # pwsh, python: not this rule's
                for line in _pipelines_without_pipefail(script):
                    hidden.append(f"{path.name}: {job_name}: {step.get('name')}: {line[:90]}")
    assert hidden == []


def test_the_pipeline_rule_tells_pipes_from_other_bars():
    assert _pipelines_without_pipefail("uv run pytest tests | tail -20") != []
    assert _pipelines_without_pipefail("docker save img | gzip -9 > x.tar.gz") != []
    assert _pipelines_without_pipefail("uv export \\\n  | grep -v x > out.txt") != []
    assert _pipelines_without_pipefail('printf "%s" "$SECRET" | base64 -d > key') == []
    assert _pipelines_without_pipefail('if [[ "$TAG" =~ -rc(\\.|$) ]]; then') == []
    assert _pipelines_without_pipefail("case x in *,all,*|*,cluster,*) c=true;; esac") == []
    assert _pipelines_without_pipefail("v=$(echo x | sed s/a/b/)") == []
    assert _pipelines_without_pipefail("cmd || true") == []
