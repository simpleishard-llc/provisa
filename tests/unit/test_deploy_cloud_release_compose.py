# Copyright (c) 2026 Kenneth Stott
# Canary: 122f4bc2-a225-49d7-94bf-bfd119819357
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2421: a release slot runs the checkout's control-plane compose, not only its AppImage's.

The 519 blue/green coordinator was created from the 519 AppImage, whose first-launch.sh named
quay.io MinIO images that deny anonymous pulls: provisa.service failed inside the node's startup
script, and the release stopped at its wait on that script. The fix (bitnamilegacy MinIO) is in
first-launch.sh on main, and the release step now carries it to the slot without a new AppImage:
release_configure renders the checkout's control-plane compose (push_cp_compose) and pushes it to
the new coordinator before it restarts provisa.service there. A startup script that stopped exactly
at that service's start (first-launch wrote the compose, then the stack would not come up) is
accepted for either node of the new pair, and once the stack is up its run is recorded as the
script's last line records it, so a later boot does not rerun first-launch over the pushed compose.
The sandbox VM's stack, which reads the coordinator's control DB and failed with it, is started
again once the coordinator answers. Any other stop of the startup script still ends the release
with its journal.
"""

# Requirements: REQ-2421

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO / "scripts" / "deploy-cloud.sh"
_LIB = _REPO / "scripts" / "cloud-node-lib.sh"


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


# ---- wait_for_startup: which ends of the node's startup script the release goes on from ----

# What the poll's ssh prints: the unit's state, its start time, and whether its run was recorded.
_ENDED_UNRECORDED = "inactive\n123456\nrunning\n"
_COMPLETE = "inactive\n123456\ncomplete\n"


def _wait(
    tmp_path: Path, poll: str, at_stack: bool, mode: str
) -> tuple[subprocess.CompletedProcess, list[str]]:
    """wait_for_startup as written, ssh_node stood in for: the poll prints ``poll``; the check of
    where the run stopped succeeds when ``at_stack``."""
    log = tmp_path / "log"
    log.write_text("")
    script = "\n".join(
        [
            "set -Eeuo pipefail",
            _assignment("CP_HOME"),
            _assignment("CP_YML"),
            _assignment("STARTUP_DONE"),
            "ssh_node() {",
            '  echo "ssh $NODE: $1" >> "$LOG"',
            '  case "$1" in',
            '    *"-n 60"*) echo journal ;;',
            '    *compose-control-plane.yml*journalctl*) [ "$AT_STACK" = 1 ] && echo "$FAILED" || echo started ;;',
            "    *journalctl*) echo journal ;;",
            '    *ActiveState*) printf "$POLL" ;;',
            "    *) return 9 ;;",
            "  esac",
            "}",
            "sleep() { :; }",
            "STARTUP_AT_STACK=''",
            _function("startup_stopped_at_stack"),
            _function("wait_for_startup"),
            f"wait_for_startup node-1 {mode}",
            'echo "at-stack=$STARTUP_AT_STACK"',
        ]
    )
    done = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        env={
            "PATH": "/usr/bin:/bin",
            "LOG": str(log),
            "POLL": poll,
            "AT_STACK": "1" if at_stack else "0",
            "FAILED": "Job for provisa.service failed because the control process exited",
        },
    )
    return done, log.read_text().splitlines()


def test_a_coordinator_whose_startup_stopped_at_the_stack_start_goes_on(tmp_path):
    done, log = _wait(tmp_path, _ENDED_UNRECORDED, at_stack=True, mode="stack")
    assert done.returncode == 0, done.stderr
    assert "at-stack= node-1" in done.stdout
    # Where it stopped is read from the node: the compose first-launch wrote, and the start that failed.
    check = [line for line in log if "compose-control-plane.yml" in line]
    assert check and "journalctl -u google-startup-scripts.service -b" in check[0]


def test_a_startup_that_stopped_anywhere_else_still_ends_the_release_with_its_journal(tmp_path):
    done, log = _wait(tmp_path, _ENDED_UNRECORDED, at_stack=False, mode="stack")
    assert done.returncode == 1
    assert "without recording its run" in done.stderr
    assert any("journalctl" in line and "-n 60" in line for line in log)


def test_without_the_stack_mode_an_unrecorded_end_is_refused_as_before(tmp_path):
    # The sandbox VM's wait, and any wait that does not push the compose after it.
    done, log = _wait(tmp_path, _ENDED_UNRECORDED, at_stack=True, mode="")
    assert done.returncode == 1
    assert not any("compose-control-plane.yml" in line for line in log)


def test_a_recorded_run_is_complete_and_needs_no_repair(tmp_path):
    done, _ = _wait(tmp_path, _COMPLETE, at_stack=True, mode="stack")
    assert done.returncode == 0, done.stderr
    assert "at-stack=\n" in done.stdout


def test_the_run_is_recorded_where_the_startup_script_and_the_wait_read_it():
    main_tf = (_REPO / "terraform" / "gcp-saas" / "main.tf").read_text()
    done_path = re.search(r"^\s*startup_done=(\S+)$", main_tf, re.M)
    assert done_path is not None
    assert _assignment("STARTUP_DONE") == f'STARTUP_DONE="{done_path.group(1)}"'
    assert "$STARTUP_DONE" in _function("wait_for_startup")
    assert "$STARTUP_DONE" in _function("record_startup_run")


# ---- release_configure: the checkout's compose reaches the slot before its stack is restarted ----

_STAND_INS = [
    "convert_control_db",
    "wait_for_startup",
    "preflight_plugin",
    "push_engine_env",
    "push_commerce_env",
    "push_cp_compose",
    "open_private_site",
    "verify_api",
    "preflight_engine",
    "stage_commerce_compose",
    "preflight_commerce",
    "push_plugin_mount",
    "record_startup_run",
]


def _configure(
    tmp_path: Path, at_stack: str, fail: str = ""
) -> tuple[subprocess.CompletedProcess, list[str]]:
    """release_configure as written, every step a stand-in recording its name; ``at_stack``: the
    nodes (space-separated) whose startup script stopped at the stack's start."""
    log = tmp_path / "log"
    log.write_text("")
    stand_ins = "\n".join(
        f'{name}() {{ echo "{name} $*" >> "$LOG"; [ "$FAIL" != {name} ] || return 7; }}'
        for name in _STAND_INS
        if name != "wait_for_startup"
    )
    script = "\n".join(
        [
            "set -Eeuo pipefail",
            stand_ins,
            # The wait adds a node to STARTUP_AT_STACK as the real one does.
            'wait_for_startup() { echo "wait_for_startup $*" >> "$LOG"; '
            'if [ "${2:-}" = stack ] && [[ " $AT_STACK " == *" $1 "* ]]; then '
            'STARTUP_AT_STACK="$STARTUP_AT_STACK $1"; fi; }',
            'ssh_node() { echo "ssh_node $NODE $1" >> "$LOG"; [ "$FAIL" != "ssh $NODE" ] || return 5; }',
            _function("startup_at_stack"),
            "node_containers() { echo compose-provisa-1; }",
            "slot_address() { echo 10.128.0.9; }",
            _function("slot_coordinator_address"),
            _assignment("RELEASE_KEYS"),
            _assignment("RELEASE_PHASES"),
            f'RELEASE_DIR="{tmp_path}" RELEASE_STATE="{tmp_path}/state"',
            "TAG=v0.1.0-alpha.519 SLOT=v0-1-0-alpha-519 OLD_SLOT=base OLD_NAMESPACE=provisa-engines CTL_COPY='' OBJ_COPY='' "
            "HAS_SANDBOX=1 PHASE=created CUTOVER_AT='' TIER_RESET=''",
            "NODE=coord SANDBOX_NODE=sandbox STARTUP_AT_STACK=''",
            _function("phase_index"),
            _function("phase_reached"),
            _function("release_set"),
            _assignment("STRIPE_SECRETS"),
            _function("release_configure"),
            "release_configure",
        ]
    )
    done = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        env={
            "PATH": "/usr/bin:/bin",
            "LOG": str(log),
            "AT_STACK": at_stack,
            "FAIL": fail,
        },
    )
    return done, log.read_text().splitlines()


def _at(log: list[str], prefix: str) -> int:
    found = [i for i, line in enumerate(log) if line.startswith(prefix)]
    assert found, (prefix, log)
    return found[0]


def test_the_checkout_compose_is_pushed_after_the_startup_and_before_the_stack_restart(tmp_path):
    done, log = _configure(tmp_path, at_stack="")
    assert done.returncode == 0, done.stderr
    assert "wait_for_startup coord stack" in log
    assert "wait_for_startup sandbox stack" in log
    restart = _at(log, "ssh_node coord sudo systemctl restart provisa")
    assert _at(log, "wait_for_startup coord") < _at(log, "push_cp_compose") < restart
    # After the environment the compose interpolates is written, as every deploy arm orders them.
    assert _at(log, "push_engine_env") < _at(log, "push_cp_compose")
    assert _at(log, "push_commerce_env") < _at(log, "push_cp_compose")
    # A run recorded by the node itself is not recorded again, and its stack is not started again.
    assert not any(line.startswith("record_startup_run") for line in log)
    assert not any(line.startswith("ssh_node sandbox") for line in log)
    assert "PHASE=configured" in (tmp_path / "state").read_text()


def test_the_plugin_is_mounted_before_the_stack_is_recreated_and_never_copied_in(tmp_path):
    # 519: the plugin copied into the containers after the recreate (push_plugins, then a docker
    # restart) was gone at release_site_env's recreate, and verify_commerce stopped the release.
    done, log = _configure(tmp_path, at_stack="")
    assert done.returncode == 0, done.stderr
    restart = _at(log, "ssh_node coord sudo systemctl restart provisa")
    assert _at(log, "preflight_plugin") < _at(log, "push_plugin_mount") < restart
    assert not any(line.startswith("push_plugins") for line in log), log
    assert not any("docker restart" in line for line in log), log


def test_a_startup_stopped_at_the_stack_is_recorded_once_the_stack_answers(tmp_path):
    done, log = _configure(tmp_path, at_stack="coord")
    assert done.returncode == 0, done.stderr
    assert _at(log, "push_cp_compose") < _at(log, "ssh_node coord sudo systemctl restart provisa")
    assert _at(log, "verify_api") < _at(log, "record_startup_run coord")
    assert not any(line.startswith("record_startup_run sandbox") for line in log)


def test_the_sandbox_stack_stopped_with_the_coordinator_is_started_once_the_coordinator_answers(
    tmp_path,
):
    # The 519 sandbox VM's stack failed at its start because it reads the coordinator's control DB.
    done, log = _configure(tmp_path, at_stack="coord sandbox")
    assert done.returncode == 0, done.stderr
    start = _at(log, "ssh_node sandbox sudo systemctl restart provisa")
    assert _at(log, "record_startup_run coord") < start < _at(log, "record_startup_run sandbox")
    assert "PHASE=configured" in (tmp_path / "state").read_text()


def test_a_sandbox_stack_that_will_not_start_is_not_recorded(tmp_path):
    done, log = _configure(tmp_path, at_stack="coord sandbox", fail="ssh sandbox")
    assert done.returncode == 1
    assert "systemctl restart provisa failed on sandbox" in done.stderr
    assert not any(line.startswith("record_startup_run sandbox") for line in log)
    assert not (tmp_path / "state").exists()


def test_no_run_is_recorded_when_the_restarted_stack_does_not_answer(tmp_path):
    done, log = _configure(tmp_path, at_stack="coord sandbox", fail="verify_api")
    assert done.returncode == 7
    assert not any(line.startswith("record_startup_run") for line in log)
    assert not (tmp_path / "state").exists()


def test_record_startup_run_writes_the_metadata_scripts_sha_on_the_node(tmp_path):
    log = tmp_path / "log"
    script = "\n".join(
        [
            "set -Eeuo pipefail",
            _assignment("STARTUP_DONE"),
            'ssh_node() { echo "$NODE: $1" >> "$LOG"; }',
            _function("record_startup_run"),
            "record_startup_run coord-519",
        ]
    )
    done = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
        env={"PATH": "/usr/bin:/bin", "LOG": str(log)},
    )
    assert done.returncode == 0, done.stderr
    call = log.read_text()
    assert call.startswith("coord-519: ")
    assert "attributes/startup-script" in call and "sha256sum" in call
    assert "/var/lib/provisa-startup.sha256" in call
