# Copyright (c) 2026 Kenneth Stott
# Canary: 9dd3151f-dd07-445f-86f9-a9bc35c482e0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2421: a release reaches cloud.provisa.dev blue/green, on new instances (deploy-cloud.sh release).

The 518 cloud deploy failed four times patching the live node in place. A release now creates a new
coordinator and sandbox VM from the release's published assets and images, tests them on their
private addresses with the deploy's verify steps, moves the coordinator's data disks to them,
switches the front door to the new coordinator in one step, keeps the old pair stopped for a
rollback window (two hours by default; release-rollback switches back) and then deletes it, reading
back that it is gone.

The order is what these tests hold: no cutover before every verify has passed, no switch before the
new coordinator answers on its private address, no delete before the window has passed. The steps
run here as the script writes them, with GCE, terraform and the nodes stood in for.
"""

# Requirements: REQ-2421

from __future__ import annotations

import json
import re
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO / "scripts" / "deploy-cloud.sh"
_LIB = _REPO / "scripts" / "cloud-node-lib.sh"
_TF = _REPO / "terraform" / "gcp-saas"
_TAG = "v0.1.0-alpha.519"
_SLOT = "v0-1-0-alpha-519"
#: The new slot as the slots file keeps it once it is live.
_NEW_SLOT = {"provisa_version": _TAG, "engine_namespace": f"provisa-engines-{_SLOT}"}


def _source() -> str:
    return _LIB.read_text() + _SCRIPT.read_text()


def _function(name: str) -> str:
    found = re.search(
        rf"^{name}\(\) \{{\n.*?^\}}\n|^{name}\(\) \{{ [^\n]*\}}$", _source(), re.S | re.M
    )
    assert found is not None, f"no {name}"
    return found.group(0)


def _assignment(name: str) -> str:
    found = re.search(rf'^{name}="[^"]*"$', _source(), re.M)
    assert found is not None, f"no {name}="
    return found.group(0)


def _arm(target: str) -> str:
    arms = _SCRIPT.read_text().rsplit('case "$TARGET" in', 1)[1]
    found = re.search(rf"^  {target}\)\n(.*?);;$", arms, re.M | re.S)
    assert found is not None, target
    return "\n".join(
        line for line in found.group(1).splitlines() if not line.strip().startswith("#")
    )


def _calls(text: str) -> list[str]:
    """The commands a body runs, in order: the first word of each simple command."""
    joined = re.sub(r"[{}|&;]|\bthen\b|\belse\b|\bdo\b", "\n", text)
    calls = []
    for line in joined.splitlines():
        words = line.split()
        if words and re.fullmatch(r"[a-z_][a-z0-9_]*", words[0]):
            calls.append(words[0])
    return calls


def _first(calls: list[str], name: str) -> int:
    assert name in calls, (name, calls)
    return calls.index(name)


# ---- the order ----


def test_the_release_arm_verifies_before_the_cutover_and_waits_the_window_before_deleting():
    calls = _calls(_arm("release"))
    order = [
        _first(calls, step)
        for step in (
            "release_preflight",
            "release_begin",
            "release_create",
            "release_configure",
            "release_verify",
            "release_cutover",
            "release_verify_live",
            "release_record",
            "release_wait_window",
            "release_finish",
        )
    ]
    assert order == sorted(order), calls


def test_the_site_is_verified_through_the_front_door_before_the_release_is_recorded():
    calls = _calls(_function("release_verify_live"))
    order = [_first(calls, step) for step in ("verify", "verify_api", "verify_sandbox_demos")]
    assert order == sorted(order), calls
    assert "open_private_site" not in calls
    body = _function("release_verify_live")
    assert body.index("verify_sandbox_demos") < body.index("release_set PHASE live")


def test_every_verify_step_runs_against_the_private_address_before_the_phase_that_allows_the_cutover():
    calls = _calls(_function("release_verify"))
    verifies = [
        _first(calls, step)
        for step in (
            "verify",
            "verify_api",
            "verify_engine",
            "verify_org_base",
            "verify_commerce",
            "verify_sandbox_demos",
        )
    ]
    assert verifies == sorted(verifies), calls
    assert _first(calls, "open_private_site") < verifies[0]
    body = _function("release_verify")
    assert body.index("verify_sandbox_demos") < body.index("release_set PHASE verified")


def test_the_cutover_closes_the_front_door_moves_the_disks_and_switches_only_once_the_new_coordinator_answers():
    body = _function("release_cutover")
    calls = _calls(body)
    order = [
        _first(calls, "front_door_close"),
        _first(calls, "coordinator_disks_cutover"),
        _first(calls, "open_private_site"),
        _first(calls, "verify_api"),
        _first(calls, "front_door_switch"),
    ]
    assert order == sorted(order), calls
    assert body.index("front_door_switch") < body.index("release_set PHASE switched")
    # The old pair is stopped and kept: nothing in the cutover deletes an instance.
    assert "delete" not in body
    assert body.startswith("release_cutover() {\n  phase_reached switched && return 0\n")


def test_a_rollback_switches_back_only_once_the_old_coordinator_answers_on_the_disks():
    calls = _calls(_function("release_rollback"))
    order = [
        _first(calls, "front_door_close"),
        _first(calls, "coordinator_disks_back"),
        _first(calls, "open_private_site"),
        _first(calls, "verify_api"),
        _first(calls, "front_door_switch"),
    ]
    assert order == sorted(order), calls


@pytest.mark.parametrize(
    "step, sandbox",
    [("release_cutover", '"$new_s"'), ("release_rollback", '"$old_s"')],
)
def test_the_sandbox_vm_is_started_only_once_its_coordinator_answers(step, sandbox):
    """521, after the cutover: the new sandbox VM started before its coordinator answered, so its
    tier was unhealthy at the stack's start, compose gave up and provisa.service failed; the walk's
    systemctl start then stopped the release with the live demos down."""
    body = _function(step)
    start = f"gce_zonal instances start {sandbox}"
    assert body.count(start) == 1, body
    assert body.index("verify_api") < body.index(start) < body.index("front_door_switch"), body


# ---- the arm, run with its steps stood in for ----

_VERIFIES = (
    "verify",
    "verify_api",
    "verify_engine",
    "verify_org_base",
    "verify_commerce",
    "verify_sandbox_demos",
)


def _run_release_arm(tmp_path: Path, fail: str) -> tuple[subprocess.CompletedProcess, list[str]]:
    """The release arm as written, with release_verify and the phase record real and every other
    step a stand-in recording its name; ``fail``: the step that fails."""
    log = tmp_path / "log"
    log.write_text("")
    stand_ins = [
        "release_preflight",
        "release_begin",
        "wake_and_hold",
        "release_create",
        "release_wake_slot",
        "release_configure",
        "release_site_env",
        "release_cutover",
        "release_verify_live",
        "release_record",
        "release_wait_window",
        "release_finish",
        "open_private_site",
        "close_private_site",
        "release_start_demo_stores",
        "release_reset_demo_tier",
        *_VERIFIES,
        "release_engines_apart",
        "mail_key",
        "verify_engine_namespace",
    ]
    script = "\n".join(
        [
            "set -Eeuo pipefail",
            *(
                f'{name}() {{ echo {name} >> "$LOG"; [ "$FAIL" != {name} ] || return 7; }}'
                for name in stand_ins
            ),
            "slot_coordinator() { echo coordinator-$1; }",
            "slot_sandbox() { echo sandbox-$1; }",
            # release_verify reads the new coordinator's private address (a GCE read) before it
            # opens the site there; its failure stops the run, so the read is stood in for too.
            _function("slot_coordinator_address"),
            'slot_address() { echo "slot_address $1" >> "$LOG"; echo 10.128.0.9; }',
            _assignment("RELEASE_KEYS"),
            _assignment("RELEASE_PHASES"),
            f'RELEASE_DIR="{tmp_path}" RELEASE_STATE="{tmp_path}/state"',
            f"TAG={_TAG} SLOT={_SLOT} OLD_SLOT=base OLD_NAMESPACE=provisa-engines CTL_COPY='' OBJ_COPY='' HAS_SANDBOX=1 PHASE=created CUTOVER_AT='' TIER_RESET=''",
            "SITE_CONNECT=''",
            _function("phase_index"),
            _function("phase_reached"),
            _function("release_set"),
            _function("release_verify"),
            _arm("release"),
        ]
    )
    done = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": "/usr/bin:/bin", "LOG": str(log), "FAIL": fail},
    )
    return done, log.read_text().splitlines()


@pytest.mark.parametrize("failing", _VERIFIES)
def test_no_cutover_when_any_verify_fails(tmp_path, failing):
    done, log = _run_release_arm(tmp_path, failing)
    assert done.returncode == 7, done.stderr
    assert failing in log
    assert "release_cutover" not in log
    assert "release_finish" not in log
    # The phase that allows the cutover is never recorded.
    assert not (tmp_path / "state").exists()


def test_every_verify_passed_reaches_the_cutover(tmp_path):
    done, log = _run_release_arm(tmp_path, "")
    assert done.returncode == 0, done.stderr
    # The demo stores are up before a demo is opened on them.
    assert log.index("release_start_demo_stores") < log.index("verify_sandbox_demos")
    assert log.index("verify_sandbox_demos") < log.index("release_cutover")
    # The new pair is woken and held once it exists, before configure's first ssh.
    assert (
        log.index("release_create")
        < log.index("release_wake_slot")
        < log.index("release_configure")
    )
    # The site opens on the new slot's coordinator address, read first.
    read = f"slot_address provisa-saas-coordinator-internal-{_SLOT}"
    assert log.index(read) < log.index("open_private_site") < log.index("verify")
    assert "PHASE=verified" in (tmp_path / "state").read_text()


# ---- release-finish: never before the window ----


def _run_finish(
    tmp_path: Path,
    phase: str,
    cutover_ago: int,
    *,
    disks_on: str = "provisa-saas-coordinator-v0-1-0-alpha-519",
) -> tuple[subprocess.CompletedProcess, list[str]]:
    """release_finish as written, after a cutover ``cutover_ago`` seconds back, with terraform, GCE
    and the slots file stood in for."""
    log = tmp_path / "log"
    log.write_text("")
    slots = tmp_path / "slots.json"
    slots.write_text(
        json.dumps(
            {
                "coordinator_slots": {"base": {}, _SLOT: _NEW_SLOT},
                "active_slot": "base" if phase == "rolled-back" else _SLOT,
            }
        )
    )
    now = int(time.time())
    script = "\n".join(
        [
            "set -Eeuo pipefail",
            f'SLOTS_FILE="{slots}" ZONE=us-central1-a PROJECT=p',
            "CONTROL_DB_DISK=provisa-saas-control-db OBJECT_STORE_DISK=provisa-saas-coordinator-data",
            "ROLLBACK_WINDOW_SECONDS=7200",
            _assignment("RELEASE_KEYS"),
            f'RELEASE_DIR="{tmp_path}" RELEASE_STATE="{tmp_path}/state"',
            f"TAG={_TAG} SLOT={_SLOT} OLD_SLOT=base OLD_NAMESPACE=provisa-engines HAS_SANDBOX=1 PHASE={phase}",
            "CTL_COPY=provisa-saas-control-db-test-1 OBJ_COPY=provisa-saas-coordinator-data-test-1",
            f"CUTOVER_AT={now - cutover_ago} TIER_RESET=live",
            _function("clock_time"),
            _function("release_set"),
            _function("slots_json"),
            _function("slot_coordinator"),
            _function("slot_sandbox"),
            _function("slot_coordinator_address"),
            _function("slot_sandbox_address"),
            _function("slot_actions"),
            _function("slot_namespace"),
            _function("engine_actions"),
            _function("old_namespace_recorded"),
            _function("test_copy_snapshot"),
            f'disk_user() {{ echo "disk_user $1" >> "$LOG"; echo {disks_on}; }}',
            'release_module() { [ "$1" = "$TAG" ]; }',
            "release_variables_set() { :; }",
            'release_apply() { echo "tf_apply $*" >> "$LOG"; }',
            'require_gone() { echo "require_gone $*" >> "$LOG"; }',
            'require_namespace_gone() { echo "namespace_gone $*" >> "$LOG"; }',
            'delete_test_copy() { echo "delete_test_copy $*" >> "$LOG"; }',
            _function("release_finish"),
            "release_finish",
        ]
    )
    done = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": "/usr/bin:/bin", "LOG": str(log)},
    )
    return done, log.read_text().splitlines()


def test_nothing_is_deleted_inside_the_rollback_window(tmp_path):
    done, log = _run_finish(tmp_path, "recorded", cutover_ago=60)
    assert done.returncode == 1
    assert "the rollback window lasts until" in done.stderr
    assert "nothing deleted" in done.stderr
    assert log == []
    assert _SLOT in json.loads((tmp_path / "slots.json").read_text())["coordinator_slots"]


def test_after_the_window_the_old_pair_is_deleted_and_read_back_gone(tmp_path):
    done, log = _run_finish(tmp_path, "recorded", cutover_ago=7201)
    assert done.returncode == 0, done.stderr
    applies = [line for line in log if line.startswith("tf_apply ")]
    assert len(applies) == 1
    # Only the old slot's resources may be deleted.
    assert '\\["base"\\] delete$' in applies[0]
    assert 'google_compute_instance.coordinator["base"]' in applies[0]
    assert 'google_compute_instance.sandbox["base"]' in applies[0]
    gone = [line for line in log if line.startswith("require_gone ")]
    assert gone == [
        "require_gone instances provisa-saas-coordinator --zone us-central1-a",
        "require_gone disks provisa-saas-coordinator --zone us-central1-a",
        "require_gone addresses provisa-saas-coordinator-internal --region us-central1",
        "require_gone instances provisa-saas-sandbox --zone us-central1-a",
        "require_gone disks provisa-saas-sandbox --zone us-central1-a",
        "require_gone addresses provisa-saas-sandbox-internal --region us-central1",
    ]
    assert log.index(applies[0]) < log.index(gone[0])
    assert "namespace_gone provisa-engines" in log
    # The disks were read on the active coordinator before anything was deleted.
    assert log[0].startswith("disk_user ")
    assert json.loads((tmp_path / "slots.json").read_text())["coordinator_slots"] == {
        _SLOT: _NEW_SLOT
    }
    assert "PHASE=finished" in (tmp_path / "state").read_text()


def test_nothing_is_deleted_while_a_disk_is_not_on_the_coordinator_that_stays(tmp_path):
    done, log = _run_finish(
        tmp_path, "recorded", cutover_ago=7201, disks_on="provisa-saas-coordinator"
    )
    assert done.returncode == 1
    assert "nothing deleted" in done.stderr
    assert not [line for line in log if line.startswith(("tf_apply", "require_gone"))]


@pytest.mark.parametrize(
    "phase", ["created", "configured", "verified", "closed", "switched", "live"]
)
def test_a_release_still_going_has_nothing_to_finish(tmp_path, phase):
    done, log = _run_finish(tmp_path, phase, cutover_ago=99999)
    assert done.returncode == 1
    assert "nothing to finish" in done.stderr
    assert log == []


def test_after_a_rollback_the_new_pair_and_its_test_copies_are_deleted(tmp_path):
    done, log = _run_finish(
        tmp_path, "rolled-back", cutover_ago=10, disks_on="provisa-saas-coordinator"
    )
    assert done.returncode == 0, done.stderr
    apply = next(line for line in log if line.startswith("tf_apply "))
    assert f'\\["{_SLOT}"\\] delete$' in apply
    assert f"require_gone instances provisa-saas-coordinator-{_SLOT} --zone us-central1-a" in log
    assert "delete_test_copy provisa-saas-control-db-test-1 provisa-saas-control-db-1" in log, log
    assert (
        "delete_test_copy provisa-saas-coordinator-data-test-1 provisa-saas-coordinator-data-1"
        in log
    ), log


# ---- the window ----


def test_the_window_defaults_to_two_hours():
    assert re.search(
        r'^ROLLBACK_WINDOW_SECONDS="\$\{ROLLBACK_WINDOW_SECONDS:-7200\}"$',
        _SCRIPT.read_text(),
        re.M,
    )


def test_the_arm_deletes_only_after_waiting_out_a_window_no_rollback_ended():
    arm = _arm("release")
    assert re.search(
        r'release_wait_window\n\s*\[ "\$PHASE" != recorded \] \|\| release_finish', arm
    ), arm


# ---- terraform: only what the step allows ----


def _run_tf_apply(tmp_path: Path, changes: list[tuple], allowed: str):
    log = tmp_path / "log"
    log.write_text("")
    tf_dir = tmp_path / "tf"
    tf_dir.mkdir()
    (tf_dir / "terraform.tfstate").write_text("{}")
    plan = {
        "resource_changes": [
            {
                "address": c[0],
                "change": {"actions": c[1].split(","), **(c[2] if len(c) > 2 else {})},
            }
            for c in changes
        ]
    }
    (tmp_path / "plan.json").write_text(json.dumps(plan))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "terraform").write_text(
        f"""#!/usr/bin/env bash
echo "terraform $*" >> {log}
case "$1" in
  show) cat {tmp_path / "plan.json"} ;;
esac
"""
    )
    (bin_dir / "terraform").chmod(0o755)
    script = "\n".join(
        [
            "set -Eeuo pipefail",
            f"PATH={bin_dir}:$PATH",
            f'CLOUD_TF_DIR="{tf_dir}" STAGE="{tmp_path}"',
            _function("slot_actions"),
            'TF_MODULE_DIR=""',
            _function("tf_apply"),
            f'tf_apply "{allowed}" google_compute_instance.coordinator google_compute_instance.sandbox',
        ]
    )
    done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60)
    return done, log.read_text().splitlines()


def test_a_plan_that_creates_only_the_new_slot_is_applied(tmp_path):
    done, log = _run_tf_apply(
        tmp_path,
        [
            ('google_compute_instance.coordinator["base"]', "no-op"),
            (f'google_compute_instance.coordinator["{_SLOT}"]', "create"),
            (f'google_compute_instance.sandbox["{_SLOT}"]', "create"),
            ("data.google_client_config.current", "read"),
        ],
        allowed=f"$(slot_actions {_SLOT} create)",
    )
    assert done.returncode == 0, done.stderr
    assert log[0].startswith("terraform plan -input=false -no-color -out=") and log[0].endswith(
        "-target=google_compute_instance.coordinator -target=google_compute_instance.sandbox"
    )
    assert [line.split()[1] for line in log] == ["plan", "show", "apply"]


@pytest.mark.parametrize(
    "extra",
    [
        ('google_compute_instance.coordinator["base"]', "update"),
        ('google_compute_instance.coordinator["base"]', "delete,create"),
        ("google_compute_disk.control_db", "delete"),
        ('google_compute_instance.coordinator["v0-1-0-alpha-518"]', "create"),
    ],
)
def test_a_plan_that_would_change_anything_else_is_refused_before_it_is_applied(tmp_path, extra):
    done, log = _run_tf_apply(
        tmp_path,
        [(f'google_compute_instance.coordinator["{_SLOT}"]', "create"), extra],
        allowed=f"$(slot_actions {_SLOT} create)",
    )
    assert done.returncode == 1
    assert "refused, nothing applied" in done.stderr
    assert extra[0] in done.stderr
    assert "apply" not in [line.split()[1] for line in log]


def test_a_refused_update_names_each_attribute_it_would_change(tmp_path):
    """The 519 move's plan would have changed the running base coordinator's machine_type (a stale
    terraform.tfvars); the refusal says which attribute, live value first."""
    before = {"machine_type": "e2-standard-4", "name": "provisa-saas-coordinator", "tags": ["n"]}
    after = {**before, "machine_type": "e2-standard-2"}
    done, log = _run_tf_apply(
        tmp_path,
        [
            ("google_compute_disk.control_db", "no-op"),
            (
                'google_compute_instance.coordinator["base"]',
                "update",
                {"before": before, "after": after},
            ),
        ],
        allowed="^google_compute_disk\\.control_db create$",
    )
    assert done.returncode == 1
    assert 'google_compute_instance.coordinator["base"] update' in done.stderr
    assert 'machine_type: "e2-standard-4" -> "e2-standard-2"' in done.stderr
    assert "name:" not in done.stderr and "tags:" not in done.stderr
    assert "apply" not in [line.split()[1] for line in log]


# ---- the slots file ----


def _slots(tmp_path: Path, *ops: str) -> subprocess.CompletedProcess:
    script = "\n".join(
        [
            "set -Eeuo pipefail",
            f'SLOTS_FILE="{tmp_path / "slots.json"}"',
            _function("slots_json"),
            *(f"slots_json {op}" for op in ops),
        ]
    )
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60)


def test_with_no_slots_file_the_base_slot_is_active(tmp_path):
    done = _slots(tmp_path, "active")
    assert done.returncode == 0, done.stderr
    assert done.stdout == "base\n"
    assert not (tmp_path / "slots.json").exists()


def test_a_release_slot_is_added_on_its_copies_and_activated_on_the_disks(tmp_path):
    done = _slots(tmp_path, f"add {_SLOT} {_TAG} ctl-copy obj-copy provisa-engines-{_SLOT}")
    assert done.returncode == 0, done.stderr
    data = json.loads((tmp_path / "slots.json").read_text())
    assert data == {
        "active_slot": "base",
        "coordinator_slots": {
            "base": {},
            _SLOT: {
                **_NEW_SLOT,
                "control_db_disk": "ctl-copy",
                "object_store_disk": "obj-copy",
            },
        },
    }
    done = _slots(tmp_path, f"activate {_SLOT}", "remove base", "active")
    assert done.returncode == 0, done.stderr
    assert done.stdout == f"{_SLOT}\n"
    data = json.loads((tmp_path / "slots.json").read_text())
    assert data == {"active_slot": _SLOT, "coordinator_slots": {_SLOT: _NEW_SLOT}}


def test_the_active_slot_is_never_removed(tmp_path):
    done = _slots(tmp_path, "remove base")
    assert done.returncode != 0
    assert "base is the active slot" in done.stderr


def test_the_slots_file_holds_the_variables_terraform_declares():
    variables = (_TF / "variables.tf").read_text()
    assert 'variable "coordinator_slots"' in variables
    assert 'variable "active_slot"' in variables
    for field in ("provisa_version", "control_db_disk", "object_store_disk", "engine_namespace"):
        assert re.search(rf"^\s+{field}\s+= optional\(string\)$", variables, re.M), field
    assert re.search(
        r'^SLOTS_FILE="\$CLOUD_TF_DIR/blue-green\.auto\.tfvars\.json"$', _SCRIPT.read_text(), re.M
    )


# ---- names: the script's are terraform's ----


def _bash(call: str) -> str:
    script = "\n".join(
        [
            "set -Eeuo pipefail",
            _function("release_slot"),
            _function("slot_coordinator"),
            _function("slot_sandbox"),
            _function("slot_coordinator_address"),
            _function("slot_sandbox_address"),
            call,
        ]
    )
    done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def test_a_tags_slot_is_its_tag_with_dashes_for_dots():
    assert _bash(f"release_slot {_TAG}") == _SLOT
    assert _bash("release_slot v1.2.3") == "v1-2-3"


@pytest.mark.parametrize("tag", ["0.1.0", "v0.1", "v0.1.0-Alpha.1", "v0.1.0+x", "latest"])
def test_anything_but_a_release_tag_is_refused(tag):
    script = _function("release_slot") + f"\nrelease_slot '{tag}'"
    done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)
    assert done.returncode == 2
    assert "is not a release tag" in done.stderr


def test_the_instance_and_address_names_are_terraforms():
    slots = (_TF / "slots.tf").read_text()
    main = (_TF / "main.tf").read_text()
    sandbox = (_TF / "sandbox.tf").read_text()
    assert 'k == "base" ? "provisa-saas-coordinator" : "provisa-saas-coordinator-${k}"' in slots
    assert 'k == "base" ? "provisa-saas-sandbox" : "provisa-saas-sandbox-${k}"' in slots
    assert (
        'each.key == "base" ? "provisa-saas-coordinator-internal" : "provisa-saas-coordinator-internal-${each.key}"'
        in main
    )
    assert (
        'each.key == "base" ? "provisa-saas-sandbox-internal" : "provisa-saas-sandbox-internal-${each.key}"'
        in sandbox
    )
    assert _bash("slot_coordinator base") == "provisa-saas-coordinator"
    assert _bash(f"slot_coordinator {_SLOT}") == f"provisa-saas-coordinator-{_SLOT}"
    assert _bash("slot_sandbox base") == "provisa-saas-sandbox"
    assert _bash(f"slot_sandbox {_SLOT}") == f"provisa-saas-sandbox-{_SLOT}"
    assert _bash("slot_coordinator_address base") == "provisa-saas-coordinator-internal"
    assert (
        _bash(f"slot_coordinator_address {_SLOT}") == f"provisa-saas-coordinator-internal-{_SLOT}"
    )
    assert _bash("slot_sandbox_address base") == "provisa-saas-sandbox-internal"
    assert _bash(f"slot_sandbox_address {_SLOT}") == f"provisa-saas-sandbox-internal-{_SLOT}"
    # GCE names are at most 63 characters.
    assert len(f"provisa-saas-coordinator-internal-{_SLOT}") <= 63


# ---- the phases ----


@pytest.mark.parametrize(
    "phase, reached",
    [
        ("", []),
        ("rolled-back", []),
        ("created", ["created"]),
        ("verified", ["created", "configured", "verified"]),
        (
            "recorded",
            ["created", "configured", "verified", "closed", "switched", "live", "recorded"],
        ),
    ],
)
def test_a_phase_is_reached_once_the_record_is_at_it_or_past_it(phase, reached):
    script = "\n".join(
        [
            _assignment("RELEASE_PHASES"),
            f"PHASE='{phase}'",
            _function("phase_index"),
            _function("phase_reached"),
            "for p in $RELEASE_PHASES; do if phase_reached $p; then echo $p; fi; done",
        ]
    )
    done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == reached


# ---- the front door's one switch ----


def _switch(tmp_path: Path, door: dict, guard: dict, *args: str) -> subprocess.CompletedProcess:
    script = tmp_path / "switch.py"
    done = subprocess.run(
        ["bash", "-c", _function("front_door_switch_script") + "\nfront_door_switch_script"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert done.returncode == 0, done.stderr
    script.write_text(done.stdout)
    (tmp_path / "config.json").write_text(json.dumps(door))
    (tmp_path / "cost-guard.json").write_text(json.dumps(guard))
    return subprocess.run(
        [
            "python3",
            str(script),
            str(tmp_path / "config.json"),
            str(tmp_path / "cost-guard.json"),
            *args,
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )


_DOOR = {
    "project": "p",
    "instance": "provisa-saas-coordinator",
    "sandbox_instance": "provisa-saas-sandbox",
    "backend_host": "10.10.0.4",
    "ports": {"443": {"wake_style": "html"}},
}
_GUARD = {
    "front_door": "provisa-saas-front-door",
    "coordinator": "provisa-saas-coordinator",
    "engine_namespace": "provisa-engines",
    "daily_max_hours": {"provisa-saas-coordinator": 8, "provisa-saas-sandbox": 6},
    "other_max_hours": 4,
}


def test_the_switch_moves_the_front_door_and_the_cost_guard_to_the_new_pair_together(tmp_path):
    new_c, new_s = f"provisa-saas-coordinator-{_SLOT}", f"provisa-saas-sandbox-{_SLOT}"
    done = _switch(
        tmp_path, _DOOR, _GUARD, new_c, "10.10.0.9", new_s, _NEW_SLOT["engine_namespace"]
    )
    assert done.returncode == 0, done.stderr
    door = json.loads((tmp_path / "config.json").read_text())
    guard = json.loads((tmp_path / "cost-guard.json").read_text())
    assert door == {
        **_DOOR,
        "instance": new_c,
        "sandbox_instance": new_s,
        "backend_host": "10.10.0.9",
    }
    assert guard == {
        **_GUARD,
        "coordinator": new_c,
        "engine_namespace": _NEW_SLOT["engine_namespace"],
        "daily_max_hours": {new_c: 8, new_s: 6},
    }
    assert not list(tmp_path.glob("*.new"))


def test_the_switch_writes_the_fields_terraform_renders_from_the_active_slot():
    main = (_TF / "main.tf").read_text()
    assert "    instance = local.active_coordinator_name\n" in main
    assert (
        '    sandbox_instance = var.sandbox_vm ? local.sandbox_name[var.active_slot] : ""\n' in main
    )
    assert "    backend_host = local.active_coordinator_address\n" in main
    assert "    coordinator      = local.active_coordinator_name\n" in main
    assert "{ (local.active_coordinator_name) = var.coordinator_daily_max_hours }" in main
    assert (
        "var.sandbox_vm ? { (local.sandbox_name[var.active_slot]) = var.sandbox_daily_max_hours } : {}"
        in main
    )


def test_a_switch_that_disagrees_about_the_sandbox_vm_changes_nothing(tmp_path):
    done = _switch(tmp_path, _DOOR, _GUARD, "provisa-saas-coordinator-x", "10.10.0.9", "", "ns")
    assert done.returncode != 0
    assert "its sandbox VM is" in done.stderr
    assert json.loads((tmp_path / "config.json").read_text()) == _DOOR
    assert json.loads((tmp_path / "cost-guard.json").read_text()) == _GUARD


def test_the_front_door_is_closed_and_opened_with_its_cost_guard():
    close = _function("front_door_close")
    assert "systemctl stop provisa-cost-guard.timer provisa-front-door" in close
    switch = _function("front_door_switch")
    assert switch.index("python3 -") < switch.index(
        "systemctl start provisa-front-door provisa-cost-guard.timer"
    )
    main = (_TF / "main.tf").read_text()
    assert "provisa-front-door.service" in main and "provisa-cost-guard.timer" in main
    lib = _LIB.read_text()
    assert 'FRONT_DOOR_CONFIG="/etc/provisa-front-door/config.json"' in lib
    assert 'COST_GUARD_CONFIG="/etc/provisa-front-door/cost-guard.json"' in lib
    assert "/etc/provisa-front-door/config.json" in main
    assert "/etc/provisa-front-door/cost-guard.json" in main


# ---- the private address ----


def test_the_site_checks_go_to_the_private_address_while_a_tunnel_is_open():
    for name in ("verify", "await_health"):
        body = _function(name)
        assert "site_curl -s" in body and "$(curl " not in body, name
    # Both waits for /health are await_health's: the coordinator's too.
    for name in ("verify_api", "ensure_coordinator"):
        assert "await_health" in _function(name), name
    walk = _function("verify_sandbox_demos")
    assert '${SITE_CONNECT:+--connect "$SITE_CONNECT"}' in walk
    curl = _function("site_curl")
    assert 'curl --connect-to "$(site_host):443:$SITE_CONNECT" "$@"' in curl


def test_the_walk_connects_to_the_given_address_under_the_sites_name(monkeypatch):
    from scripts import demo_walk

    monkeypatch.setattr(socket, "getaddrinfo", socket.getaddrinfo)
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    accepted: list[bool] = []
    waiter = threading.Thread(target=lambda: accepted.append(bool(server.accept())), daemon=True)
    waiter.start()
    demo_walk.connect_through("cloud.example.invalid", f"127.0.0.1:{port}")
    with socket.create_connection(("cloud.example.invalid", 443), timeout=5):
        pass
    waiter.join(timeout=5)
    server.close()
    assert accepted == [True]
