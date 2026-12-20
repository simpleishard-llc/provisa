# Copyright (c) 2026 Kenneth Stott
# Canary: c0bae738-796d-4115-8a5f-b64d14dda2bd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every cloud deploy wakes the VMs it touches and holds them awake until it exits (REQ-2006).

The coordinator (its front door) and the sandbox VM (its own idle job) suspend when idle, so a
deploy finds either suspended as a matter of course; a patch once failed on an IAP ssh 4003
"failed to connect to backend" because the coordinator was suspended. A deploy talks over ssh,
which neither idle clock sees, so it also holds them awake while it runs.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_LIB = _REPO / "scripts" / "cloud-node-lib.sh"
_HOTPATCH = _REPO / "scripts" / "deploy-cloud.sh"

_ARMS = {
    "ui",
    "api",
    "cfg",
    "all",
    "reset",
    "patch",
    "sandbox",
    "sandbox-reset",
    "verify-demos",
    "commerce",
}
_SANDBOX_ARMS = {"api", "cfg", "all", "patch", "sandbox", "sandbox-reset"}
# verify-demos deploys nothing, but walks the demos the sandbox VM serves: it holds that VM too.
_HOLDS_SANDBOX = _SANDBOX_ARMS | {"verify-demos"}
# REQ-2421: the release arms wake the pairs they reach themselves (deploy-cloud.sh release_*): which
# coordinator is the old one is known only from the release's record.
_RELEASE_ARMS = {"release", "release-rollback", "release-finish"}

# gcloud, as the wake sees it: describe answers the next status of $STATUSES (the last one
# repeats), resume/start answer $VERB_RC (on success the instance is RUNNING; on a refusal with
# $RACE set, someone else woke it first), and ssh answers the next code of $SSH (the last repeats),
# saying an IAP refusal when it fails.
_GCLOUD = r"""#!/bin/bash
pop() { local v; v="$(head -1 "$1")"; [ "$(wc -l < "$1")" -gt 1 ] && sed -i.bak 1d "$1"; echo "$v"; }
echo "$*" >> "$LOG"
case "$2 $3" in
  "instances describe") pop "$STATUSES" ;;
  "instances resume"|"instances start")
    if [ "${VERB_RC:-0}" = 0 ]; then echo RUNNING > "$STATUSES"; exit 0; fi
    [ -z "${RACE:-}" ] || echo RUNNING > "$STATUSES"
    echo "ERROR: (gcloud.compute.instances.$3) the instance is not in a state to $3" >&2
    exit 1 ;;
  ssh*)
    rc="$(pop "$SSH")"
    [ "$rc" = 0 ] || echo "ERROR: (gcloud.compute.start-iap-tunnel) Error while connecting [4003: 'failed to connect to backend']." >&2
    exit "$rc" ;;
  *) echo "unexpected gcloud $*" >&2; exit 9 ;;
esac
"""


def _wake(
    tmp_path: Path,
    statuses: list[str],
    ssh: list[int],
    *,
    verb_rc: int = 0,
    race: bool = False,
    describe_fails: bool = False,
) -> tuple[subprocess.CompletedProcess, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gcloud = bin_dir / "gcloud"
    gcloud.write_text("#!/bin/bash\nexit 1\n" if describe_fails else _GCLOUD)
    gcloud.chmod(0o755)
    (tmp_path / "statuses").write_text("\n".join(statuses) + "\n")
    (tmp_path / "ssh").write_text("\n".join(map(str, ssh)) + "\n")
    log = tmp_path / "log"
    log.touch()
    script = "\n".join(
        [
            "set -euo pipefail",
            f'REPO="{_REPO}"',
            f'STAGE="{tmp_path}"',
            f'. "{_LIB}"',
            "sleep() { :; }",
            "wake_vm n",
        ]
    )
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "LOG": str(log),
        "STATUSES": str(tmp_path / "statuses"),
        "SSH": str(tmp_path / "ssh"),
        "VERB_RC": str(verb_rc),
    }
    if race:
        env["RACE"] = "1"
    done = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=60, env=env
    )
    return done, log.read_text()


def test_a_suspended_vm_is_resumed_then_awaited_until_ssh_answers(tmp_path):
    done, log = _wake(tmp_path, ["SUSPENDED"], [255, 255, 0])
    assert done.returncode == 0, done.stderr
    assert "compute instances resume n" in log
    assert "instances start" not in log  # GCE refuses to start a suspended VM
    assert log.count("compute ssh n") == 3
    assert "n RUNNING, ssh answers after 10s" in done.stdout


@pytest.mark.parametrize("status", ["TERMINATED", "STOPPED"])
def test_a_stopped_vm_is_started(tmp_path, status):
    done, log = _wake(tmp_path, [status], [0])
    assert done.returncode == 0, done.stderr
    assert "compute instances start n" in log
    assert "instances resume" not in log


def test_a_running_vm_is_left_alone_and_only_its_ssh_awaited(tmp_path):
    done, log = _wake(tmp_path, ["RUNNING"], [0])
    assert done.returncode == 0, done.stderr
    assert "resume" not in log and "instances start" not in log


def test_a_vm_mid_suspend_is_awaited_then_resumed(tmp_path):
    done, log = _wake(tmp_path, ["SUSPENDING", "SUSPENDING", "SUSPENDED"], [0])
    assert done.returncode == 0, done.stderr
    assert log.count("instances describe n") == 4  # three to settle, one to see RUNNING
    assert "compute instances resume n" in log


def test_a_refused_resume_that_found_the_vm_woken_elsewhere_goes_on(tmp_path):
    # The front door (or the UI server) resumed it between the describe and the resume.
    done, log = _wake(tmp_path, ["SUSPENDED"], [0], verb_rc=1, race=True)
    assert done.returncode == 0, done.stderr
    assert "ssh answers" in done.stdout


def test_a_refused_resume_of_a_vm_still_suspended_fails_by_name(tmp_path):
    done, _ = _wake(tmp_path, ["SUSPENDED"], [0], verb_rc=1)
    assert done.returncode == 1
    assert "wake: resume n (SUSPENDED) failed:" in done.stderr
    assert "not in a state to resume" in done.stderr


def test_ssh_that_never_answers_is_refused_with_its_last_error(tmp_path):
    done, log = _wake(tmp_path, ["RUNNING"], [255])
    assert done.returncode == 1
    assert "wake: n is RUNNING but ssh did not answer in 300s" in done.stderr
    assert "4003: 'failed to connect to backend'" in done.stderr
    assert log.count("compute ssh n") == 60


def test_a_vm_that_never_settles_is_refused_by_name(tmp_path):
    done, _ = _wake(tmp_path, ["STOPPING"], [0])
    assert done.returncode == 1
    assert "wake: n still STOPPING after 600s" in done.stderr


def test_a_vm_that_cannot_be_described_is_refused_by_name(tmp_path):
    done, _ = _wake(tmp_path, ["RUNNING"], [0], describe_fails=True)
    assert done.returncode == 1
    assert "wake: cannot describe n" in done.stderr


def _hold_script(tmp_path: Path, body: str) -> subprocess.CompletedProcess:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    curl = bin_dir / "curl"
    curl.write_text('#!/bin/bash\necho "${@: -1}" >> "$CURLS"\n')
    curl.chmod(0o755)
    (tmp_path / "curls").touch()
    script = "\n".join(
        [
            "set -euo pipefail",
            f'REPO="{_REPO}"',
            f'STAGE="{tmp_path}"',
            f'. "{_LIB}"',
            "SITE=https://site.test",
            body,
        ]
    )
    return subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "CURLS": str(tmp_path / "curls")},
    )


def _wait_for_first_ask(tmp_path: Path) -> list[str]:
    curls = tmp_path / "curls"
    deadline = time.monotonic() + 10
    while not curls.read_text() and time.monotonic() < deadline:
        time.sleep(0.05)
    return curls.read_text().split()


def _gone(pid: int) -> bool:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


def test_the_hold_asks_through_the_front_door_until_released(tmp_path):
    done = _hold_script(
        tmp_path,
        'hold_awake https://site.test/health\necho "$KEEPALIVE_PID"\n'
        'for _ in $(seq 1 200); do [ -s "$CURLS" ] && break; sleep 0.05; done\n'
        'release_awake\necho "released:${KEEPALIVE_PID}:"',
    )
    assert done.returncode == 0, done.stderr
    pid = int(done.stdout.split()[0])
    assert "released::" in done.stdout
    assert _wait_for_first_ask(tmp_path)[0] == "https://site.test/health"
    assert _gone(pid)


def test_the_hold_is_released_when_the_deploy_fails(tmp_path):
    # As every deploy installs it: the EXIT trap releases the hold, a failure's exit included.
    done = _hold_script(
        tmp_path,
        "trap 'release_awake' EXIT\nhold_awake https://site.test/health\n"
        'echo "$KEEPALIVE_PID"\nfalse\necho unreachable',
    )
    assert done.returncode == 1
    assert "unreachable" not in done.stdout
    assert _gone(int(done.stdout.split()[0]))


def test_a_new_hold_replaces_the_one_before(tmp_path):
    done = _hold_script(
        tmp_path,
        "trap 'release_awake' EXIT\nhold_awake https://site.test/health\n"
        'echo "$KEEPALIVE_PID"\nhold_awake https://site.test/other\necho "$KEEPALIVE_PID"',
    )
    assert done.returncode == 0, done.stderr
    first, second = map(int, done.stdout.split())
    assert first != second
    assert _gone(first) and _gone(second)


def test_the_sandbox_vms_hold_is_a_request_its_tier_counts_as_use(tmp_path):
    done = _hold_script(tmp_path, 'hold_url "$NODE"; hold_url "$SANDBOX_NODE"')
    assert done.returncode == 0, done.stderr
    demo = (
        (_REPO / "packaging/linux/demo-stores/sandbox-tier-bundles")
        .read_text()
        .strip()
        .split(",")[0]
    )
    assert done.stdout.split() == [
        "https://site.test/health",
        f"https://site.test/public/demos/{demo}/status",
    ]
    # That path is the tier's status probe, and the probe marks the tier in use before anything
    # else (stop_idle_sandbox_vm counts from the last use), whatever the demo.
    router = (_REPO / "provisa/api/demo_sandbox_router.py").read_text()
    assert 'APIRouter(prefix="/public/demos"' in router
    assert '@router.get("/{name}/status")' in router
    status = (_REPO / "provisa/api/demo_sandbox.py").read_text()
    body = status[status.index("async def demo_status(") :]
    body = body[: body.index("\n\n\n")]
    assert body.index("used()") < body.index("published_demo(name)")


def _top_level(text: str) -> str:
    """What runs after the script's last function definition."""
    return text[text.rindex("\n}\n") + 3 :]


def _case_arms(block: str) -> dict[str, str]:
    arms: dict[str, str] = {}
    for labels, body in re.findall(r"^  ([a-z| -]+)\)\n?(.*?);;$", block, re.M | re.S):
        for label in labels.split("|"):
            arms[label.strip()] = body
    return arms


def test_every_hot_patch_arm_wakes_and_holds_its_vms_before_its_first_ssh():
    tail = _top_level(_HOTPATCH.read_text())
    # Only comments stand between the last function and the wake: nothing before it reaches a VM.
    lead = tail[: tail.index('case "$TARGET" in')]
    assert all(not line.strip() or line.lstrip().startswith("#") for line in lead.splitlines()), (
        lead
    )
    wake_block = tail[: tail.index("esac")]
    dispatch = tail[tail.index("esac") :]
    assert 'case "$TARGET" in' in dispatch, "the arms run after the wake"
    wake = _case_arms(wake_block)
    assert set(wake) == _ARMS
    for arm, body in wake.items():
        if arm in _HOLDS_SANDBOX:
            assert (
                'if sandbox_on_own_vm; then wake_and_hold "$NODE" "$SANDBOX_NODE"; '
                'else wake_and_hold "$NODE"; fi' in body
            ), arm
        else:
            assert body.strip() == 'wake_and_hold "$NODE"', arm
    assert set(_case_arms(dispatch[: dispatch.index("\nesac")])) == _ARMS | _RELEASE_ARMS
    # The arms that reach the sandbox VM are exactly those that deploy to it.
    for arm, body in _case_arms(dispatch[: dispatch.index("\nesac")]).items():
        if arm in _RELEASE_ARMS:
            continue
        assert ("deploy_sandbox_vm" in body) == (arm in _SANDBOX_ARMS), arm


def test_the_hot_patch_wakes_nothing_itself():
    text = _HOTPATCH.read_text()
    assert not re.search(r"gcloud compute instances (resume|start)", text)
    assert "wake_instance" not in text
    body = text[text.index("deploy_sandbox_vm() {") :]
    body = body[: body.index("\n}\n")]
    assert "wake" not in body.replace("wake_and_hold", "")


def test_every_exit_trap_releases_the_hold():
    text = _HOTPATCH.read_text()
    traps = re.findall(r"^\s*trap (.*) EXIT$", text, re.M)
    assert traps
    for trap in traps:
        assert "release_awake" in trap, trap
    # Installed after the library that defines release_awake is sourced.
    assert text.index('. "$REPO/scripts/cloud-node-lib.sh"') < text.index("trap 'release_awake")


def _release_step(text: str, name: str) -> str:
    body = text[text.index(f"\n{name}() {{") :]
    return body[: body.index("\n}\n")]


def test_the_release_wakes_the_sandbox_vm_with_the_shared_wake_after_it_moves_the_disks():
    # REQ-2421: a release stops and starts the pairs it swaps; the sandbox VM is held with the
    # shared wake only once its coordinator runs on the disks, and every hold is let go before a
    # stop, so the UI server does not start a VM the step stops.
    text = _HOTPATCH.read_text()
    assert "wake_sandbox" not in text and "sandbox_status" not in text
    live = _release_step(text, "release_verify_live")
    assert 'wake_and_hold "$NODE" "$SANDBOX_NODE"' in live
    for step, moves in (
        ("release_cutover", "coordinator_disks_cutover"),
        ("release_rollback", "coordinator_disks_back"),
    ):
        body = _release_step(text, step)
        assert body.index("release_awake") < body.index("instances stop") < body.index(moves), step
    rollback = _release_step(text, "release_rollback")
    assert rollback.index("coordinator_disks_back") < rollback.index(
        'wake_and_hold "$old_c" "$old_s"'
    )


def test_the_hot_patch_header_describes_the_node_it_deploys_to():
    text = _HOTPATCH.read_text()
    header = text[: text.index("set -Eeuo pipefail")]
    assert "Cloud SQL" not in header and "control-db" in header
    assert "Cloud SQL" not in _LIB.read_text()
