# Copyright (c) 2026 Kenneth Stott
# Canary: 12117bee-8999-4fd7-9a77-b3b6e5590df7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2421: a release-rollback stopped at any step runs again from it, and release-finish takes
the state it leaves; a release puts the tag's proxy.py on the running front door.

The 521 release report's gap: a rollback that failed after the front door had switched back was
recorded rolled-back, so release-rollback refused to run again ("nothing to roll back") and
release-finish could refuse too, the slots file still naming the new slot active. Every stage of a
rollback is now recorded as the release's stages are (ROLLBACK_PHASES).

And the release's record applied only the front door's metadata, whose proxy.py the VM wrote at its
next boot: the record now runs the front door's startup script again, reads its proxy.py back as the
tag's, and waits until the front door answers.

The steps run here as the scripts write them, with GCE, terraform and the nodes stood in for.
"""

# Requirements: REQ-2421

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO / "scripts" / "deploy-cloud.sh"
_LIB = _REPO / "scripts" / "cloud-node-lib.sh"
_TAG = "v0.1.0-alpha.521"
_SLOT = "v0-1-0-alpha-521"
_NEW_C = f"provisa-saas-coordinator-{_SLOT}"
_CTL_COPY = "provisa-saas-control-db-test-1"
_OBJ_COPY = "provisa-saas-coordinator-data-test-1"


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


def _state(tmp_path: Path) -> dict[str, str]:
    lines = (tmp_path / "state").read_text().splitlines()
    return dict(line.split("=", 1) for line in lines)


def _active(tmp_path: Path) -> str:
    return json.loads((tmp_path / "slots.json").read_text())["active_slot"]


def _deployment(tmp_path: Path, phase: str) -> None:
    """A release of _TAG recorded at ``phase``, its slot active once it was recorded."""
    (tmp_path / "state").write_text(
        "\n".join(
            [
                f"TAG={_TAG}",
                f"SLOT={_SLOT}",
                "OLD_SLOT=base",
                "OLD_NAMESPACE=provisa-engines",
                f"CTL_COPY={_CTL_COPY}",
                f"OBJ_COPY={_OBJ_COPY}",
                "HAS_SANDBOX=1",
                f"PHASE={phase}",
                f"CUTOVER_AT={int(time.time()) - 60}",
                "TIER_RESET=live",
            ]
        )
        + "\n"
    )
    (tmp_path / "slots.json").write_text(
        json.dumps(
            {
                "coordinator_slots": {
                    "base": {},
                    _SLOT: {
                        "provisa_version": _TAG,
                        "engine_namespace": f"provisa-engines-{_SLOT}",
                    },
                },
                "active_slot": _SLOT if phase == "recorded" else "base",
            }
        )
    )


def _preamble(tmp_path: Path) -> list[str]:
    return [
        "set -Eeuo pipefail",
        f'SLOTS_FILE="{tmp_path}/slots.json" ZONE=us-central1-a PROJECT=p',
        "SITE=https://cloud.example.test TF_MODULE_DIR=/module",
        "CONTROL_DB_DISK=provisa-saas-control-db OBJECT_STORE_DISK=provisa-saas-coordinator-data",
        "ROLLBACK_WINDOW_SECONDS=7200",
        _assignment("RELEASE_KEYS"),
        _assignment("RELEASE_PHASES"),
        _assignment("ROLLBACK_PHASES"),
        f'RELEASE_DIR="{tmp_path}" RELEASE_STATE="{tmp_path}/state"',
        "TAG='' SLOT='' OLD_SLOT='' OLD_NAMESPACE='' CTL_COPY='' OBJ_COPY='' HAS_SANDBOX='' PHASE='' CUTOVER_AT='' TIER_RESET=''",
        _function("clock_time"),
        _function("release_load"),
        _function("release_set"),
        _function("phase_index"),
        _function("phase_reached"),
        _function("rollback_reached"),
        _function("slots_json"),
        _function("slot_coordinator"),
        _function("slot_sandbox"),
        _function("slot_coordinator_address"),
        _function("slot_sandbox_address"),
        _function("slot_actions"),
        _function("slot_namespace"),
        _function("engine_actions"),
        _function("old_namespace_recorded"),
    ]


# Every step of a rollback that reaches the cloud, recorded in place of being run.
_ROLLBACK_STAND_INS = (
    "release_module",
    "release_variables_set",
    "release_awake",
    "close_private_site",
    "front_door_close",
    "gce_zonal",
    "coordinator_disks_back",
    "wake_vm",
    "open_private_site",
    "verify_api",
    "front_door_switch",
    "wake_and_hold",
    "verify",
    "release_apply",
    "front_door_refresh",
    "stop_slot_engines",
)


def _stand_in(name: str) -> str:
    """A step recording its call in $LOG; the FAIL'th call of it (FAIL=name:n) fails."""
    return (
        f'{name}() {{ echo "{name} $*" >> "$LOG"; n_{name}=$((${{n_{name}:-0}} + 1)); '
        f'[ "$FAIL" != "{name}:$n_{name}" ] || return 7; }}'
    )


def _rollback(tmp_path: Path, fail: str = "") -> tuple[subprocess.CompletedProcess, list[str]]:
    """release-rollback as written, in a process of its own that reads the record as the arm does."""
    log = tmp_path / "log"
    log.write_text("")
    script = "\n".join(
        [
            *_preamble(tmp_path),
            *(_stand_in(name) for name in _ROLLBACK_STAND_INS),
            "slot_address() { echo 10.128.0.3; }",
            _function("release_rollback"),
            "release_load",
            "release_rollback",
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


def _finish(tmp_path: Path) -> tuple[subprocess.CompletedProcess, list[str]]:
    """release-finish as written, in a process of its own that reads the record, the disks on the
    base coordinator, where a rollback leaves them."""
    log = tmp_path / "finish-log"
    log.write_text("")
    script = "\n".join(
        [
            *_preamble(tmp_path),
            _function("test_copy_snapshot"),
            'disk_user() { echo "disk_user $1" >> "$LOG"; echo provisa-saas-coordinator; }',
            'release_module() { [ "$1" = "$TAG" ]; }',
            "release_variables_set() { :; }",
            'release_apply() { echo "tf_apply $*" >> "$LOG"; }',
            'require_gone() { echo "require_gone $*" >> "$LOG"; }',
            'require_namespace_gone() { echo "namespace_gone $*" >> "$LOG"; }',
            'delete_test_copy() { echo "delete_test_copy $*" >> "$LOG"; }',
            _function("release_finish"),
            "release_load",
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


def _names(log: list[str]) -> list[str]:
    return [line.split()[0] for line in log]


# The step that fails in the first run, the phase it leaves, and whether the rerun moves the front
# door and the disks again.
_STOPS = [
    ("front_door_close:1", "recorded", True),
    ("coordinator_disks_back:1", "back-closed", True),
    ("wake_vm:1", "back-closed", True),
    ("verify_api:1", "back-closed", True),
    ("front_door_switch:1", "back-closed", True),
    ("wake_and_hold:1", "back-switched", False),
    ("verify:1", "back-switched", False),
    ("verify_api:2", "back-switched", False),
    ("release_apply:1", "back-live", False),
]


@pytest.mark.parametrize("fail, left, moves_again", _STOPS)
def test_a_rollback_stopped_at_any_step_runs_again_and_release_finish_takes_what_it_leaves(
    tmp_path, fail, left, moves_again
):
    _deployment(tmp_path, "recorded")
    done, log = _rollback(tmp_path, fail)
    assert done.returncode == 7, done.stderr
    assert _state(tmp_path)["PHASE"] == left
    # The slot that served before the release is recorded active only by the rollback's last step,
    # before its apply.
    assert _active(tmp_path) == ("base" if fail == "release_apply:1" else _SLOT)

    done, log = _rollback(tmp_path)
    assert done.returncode == 0, done.stderr
    names = _names(log)
    assert ("front_door_close" in names) is moves_again, names
    assert ("coordinator_disks_back" in names) is moves_again, names
    assert ("front_door_switch" in names) is moves_again, names
    # A rerun from back-live does not verify the site it already verified.
    assert ("verify" in names) is (left != "back-live"), names
    assert names[-1] == "release_apply", names
    assert _state(tmp_path)["PHASE"] == "rolled-back"
    assert _active(tmp_path) == "base"

    done, log = _finish(tmp_path)
    assert done.returncode == 0, done.stderr
    apply = next(line for line in log if line.startswith("tf_apply "))
    assert f'\\["{_SLOT}"\\] delete$' in apply
    assert f"require_gone instances {_NEW_C} --zone us-central1-a" in log
    assert f"namespace_gone provisa-engines-{_SLOT}" in log
    assert _state(tmp_path)["PHASE"] == "finished"


@pytest.mark.parametrize("phase", ["closed", "switched", "live", "recorded"])
def test_each_stage_of_a_rollback_is_recorded_in_order(tmp_path, phase):
    _deployment(tmp_path, phase)
    seen: list[str] = []
    for fail in ("coordinator_disks_back:1", "wake_and_hold:1", "release_apply:1", ""):
        done, _ = _rollback(tmp_path, fail)
        assert done.returncode == (7 if fail else 0), done.stderr
        seen.append(_state(tmp_path)["PHASE"])
    assert seen == ["back-closed", "back-switched", "back-live", "rolled-back"]


def test_the_switch_back_is_recorded_only_once_the_front_door_is_on_the_old_pair(tmp_path):
    _deployment(tmp_path, "live")
    done, log = _rollback(tmp_path, "verify:1")
    assert done.returncode == 7
    names = _names(log)
    assert names.index("front_door_close") < names.index("front_door_switch")
    assert _state(tmp_path)["PHASE"] == "back-switched"


@pytest.mark.parametrize("phase", ["back-closed", "back-switched", "back-live"])
def test_release_finish_deletes_nothing_while_a_rollback_is_part_way(tmp_path, phase):
    _deployment(tmp_path, phase)
    done, log = _finish(tmp_path)
    assert done.returncode == 1
    assert "nothing to finish" in done.stderr
    assert log == []
    assert _state(tmp_path)["PHASE"] == phase


def test_a_finished_rollback_is_not_run_again(tmp_path):
    _deployment(tmp_path, "rolled-back")
    done, log = _rollback(tmp_path)
    assert done.returncode == 1
    assert "nothing to roll back" in done.stderr
    assert log == []


# ---- the front door's proxy.py ----


def _record(tmp_path: Path, fail: str = "") -> tuple[subprocess.CompletedProcess, list[str]]:
    """release_record as written, the release at live."""
    log = tmp_path / "log"
    log.write_text("")
    script = "\n".join(
        [
            *_preamble(tmp_path),
            _stand_in("release_apply"),
            _stand_in("front_door_refresh"),
            _function("release_record"),
            "release_load",
            "release_record",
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


def test_the_record_brings_the_running_front_door_to_the_tags_proxy_before_it_is_recorded(
    tmp_path,
):
    _deployment(tmp_path, "live")
    done, log = _record(tmp_path)
    assert done.returncode == 0, done.stderr
    assert log == [
        "release_apply ^google_compute_instance\\.front_door update$ google_compute_instance.front_door",
        "front_door_refresh /module/front-door/proxy.py",
    ]
    assert _state(tmp_path)["PHASE"] == "recorded"


def test_a_front_door_that_does_not_come_back_leaves_the_release_at_live_and_a_rerun_does_it_again(
    tmp_path,
):
    _deployment(tmp_path, "live")
    done, _ = _record(tmp_path, "front_door_refresh:1")
    assert done.returncode == 7
    assert _state(tmp_path)["PHASE"] == "live"
    done, log = _record(tmp_path)
    assert done.returncode == 0, done.stderr
    assert _names(log) == ["release_apply", "front_door_refresh"]
    assert _state(tmp_path)["PHASE"] == "recorded"


def _refresh(
    tmp_path: Path, codes: list[str], *, held: str | None = None, startup_rc: int = 0
) -> tuple[subprocess.CompletedProcess, list[str]]:
    """front_door_refresh as written: ssh to the front door and curl stood in for, curl answering
    ``codes`` in turn (the last one from then on), the clock moved by sleep alone."""
    proxy = tmp_path / "proxy.py"
    proxy.write_text("print('the tag proxy')\n")
    want = hashlib.sha256(proxy.read_bytes()).hexdigest()
    log = tmp_path / "log"
    log.write_text("")
    (tmp_path / "codes").write_text("\n".join(codes) + "\n")
    script = "\n".join(
        [
            "set -Eeuo pipefail",
            "SITE=https://cloud.example.test",
            _assignment("FRONT_DOOR"),
            _assignment("FRONT_DOOR_PROXY"),
            'ssh_node() { echo "ssh $NODE $1" >> "$LOG"; case "$1" in',
            f"  *google_metadata_script_runner*) return {startup_rc} ;;",
            f"  *sha256sum*) printf '%s  %s\\r\\n' {held or want} /opt/provisa-front-door/proxy.py ;;",
            "esac; }",
            # Each call answers the next code; a 000 is curl's refused connection, which fails.
            'curl() { local c; c="$(head -n 1 "$CODES")"; [ "$(wc -l < "$CODES")" -le 1 ] '
            '|| sed -i.bak 1d "$CODES"; echo "curl $*" >> "$LOG"; printf %s "$c"; [ "$c" != 000 ] || return 7; }',
            "sleep() { SECONDS=$((SECONDS + $1)); }",
            _function("front_door_refresh"),
            f"front_door_refresh {proxy}",
        ]
    )
    done = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": "/usr/bin:/bin", "LOG": str(log), "CODES": str(tmp_path / "codes")},
    )
    return done, log.read_text().splitlines()


def test_the_front_door_runs_its_startup_script_again_and_answers_on_the_tags_proxy(tmp_path):
    done, log = _refresh(tmp_path, ["000", "000", "503"])
    assert done.returncode == 0, done.stderr
    assert log[0] == "ssh provisa-saas-front-door sudo google_metadata_script_runner startup"
    assert log[1] == "ssh provisa-saas-front-door sudo sha256sum /opt/provisa-front-door/proxy.py"
    curls = log[2:]
    assert len(curls) == 3, log
    assert all(
        c.startswith("curl ") and c.endswith(" https://cloud.example.test/health") for c in curls
    )
    assert "the front door answers (https://cloud.example.test/health -> 503)" in done.stdout


def test_a_front_door_whose_proxy_is_not_the_tags_is_refused_before_it_is_asked(tmp_path):
    done, log = _refresh(tmp_path, ["200"], held="0" * 64)
    assert done.returncode == 1
    assert "is not the module's proxy.py" in done.stderr
    assert not [line for line in log if line.startswith("curl ")]


def test_a_startup_script_that_fails_stops_the_record(tmp_path):
    done, log = _refresh(tmp_path, ["200"], startup_rc=1)
    assert done.returncode == 1
    assert "its startup script failed" in done.stderr
    assert len(log) == 1


def test_a_front_door_that_never_answers_stops_the_record(tmp_path):
    done, log = _refresh(tmp_path, ["000"])
    assert done.returncode == 1
    assert "got no answer in 120s" in done.stderr
    assert 50 <= len([line for line in log if line.startswith("curl ")]) <= 60
