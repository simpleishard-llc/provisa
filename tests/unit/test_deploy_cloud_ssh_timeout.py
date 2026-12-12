# Copyright (c) 2026 Kenneth Stott
# Canary: 3f9a2e14-6b87-4c51-d02f-8e5c1b7a9d43
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""ssh_node and scp_node carry SSH timeout options; hold_awake starts before the ssh wait in wake_vm.

cloud patch 5 (2026-12-05): `deploy-cloud.sh patch` hung in `wake_vm` because:
- `ssh_node` had no ConnectTimeout or ServerAlive options, so the IAP probe never returned.
- `hold_awake` started only AFTER `wake_vm` returned; the front door saw no /health traffic
  during the ssh wait and suspended the coordinator again at 21:12 ET.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
_LIB = _REPO / "scripts" / "cloud-node-lib.sh"


def _lib_text() -> str:
    return _LIB.read_text()


# ---------------------------------------------------------------------------
# ssh_node / scp_node: timeout flags
# ---------------------------------------------------------------------------


def test_ssh_node_carries_connect_timeout():
    """ssh_node must pass ConnectTimeout so a hung IAP probe is not infinite."""
    text = _lib_text()
    fn_start = text.index("ssh_node()")
    fn_end = text.index("\n", fn_start)
    line = text[fn_start:fn_end]
    assert "ConnectTimeout" in line, (
        "ssh_node does not set ConnectTimeout; a stalled IAP connection hangs forever"
    )


def test_ssh_node_carries_server_alive_options():
    """ssh_node must pass ServerAliveInterval and ServerAliveCountMax."""
    text = _lib_text()
    fn_start = text.index("ssh_node()")
    fn_end = text.index("\n", fn_start)
    line = text[fn_start:fn_end]
    assert "ServerAliveInterval" in line, "ssh_node is missing ServerAliveInterval"
    assert "ServerAliveCountMax" in line, "ssh_node is missing ServerAliveCountMax"


# gcloud as far as the two node functions use it: `compute ssh` takes --ssh-flag, `compute scp`
# --scp-flag. An --ssh-flag given to `compute scp` reaches scp itself, which refuses it: that is
# how every push of the 2026-12-11 deploy failed.
_GCLOUD = r"""#!/bin/bash
verb="$2"; shift 2
for arg in "$@"; do
  case "$verb:$arg" in
    scp:--ssh-flag*) echo "scp: illegal option -- -" >&2; exit 1 ;;
    ssh:--scp-flag*) echo "unrecognized arguments: $arg" >&2; exit 2 ;;
  esac
  printf '%s\n' "$arg"
done
"""


def _called(tmp_path: Path, call: str) -> list[str]:
    """The arguments gcloud accepted from one call of the library's function."""
    stub = tmp_path / "gcloud"
    stub.write_text(_GCLOUD)
    stub.chmod(0o755)
    done = subprocess.run(
        ["bash", "-c", f"set -euo pipefail; REPO={_REPO}; . {_LIB}; {call}"],
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": f"{tmp_path}:/usr/bin:/bin", "NODE": "n", "ZONE": "z", "PROJECT": "p"},
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.splitlines()


def _timeouts(flag: str) -> list[str]:
    return [
        f"{flag}=-o ConnectTimeout=20",
        f"{flag}=-o ServerAliveInterval=15",
        f"{flag}=-o ServerAliveCountMax=3",
    ]


def test_scp_node_carries_connect_timeout(tmp_path):
    """A stalled copy ends, by an option gcloud's scp accepts."""
    args = _called(tmp_path, "scp_node /local/a.tgz /tmp/a.tgz")
    assert "--scp-flag=-o ConnectTimeout=20" in args, args
    assert args[3:5] == ["/local/a.tgz", "n:/tmp/a.tgz"]


def test_scp_node_carries_server_alive_options(tmp_path):
    args = _called(tmp_path, "scp_node /local/a.tgz /tmp/a.tgz")
    assert [arg for arg in args if "flag" in arg] == _timeouts("--scp-flag")


def test_ssh_node_runs_with_its_timeouts_in_options_ssh_accepts(tmp_path):
    args = _called(tmp_path, "ssh_node true")
    assert [arg for arg in args if "flag" in arg] == _timeouts("--ssh-flag")
    assert args[-2:] == ["--command", "true"]


# ---------------------------------------------------------------------------
# hold_awake precedes the ssh wait inside wake_vm
# ---------------------------------------------------------------------------


def _wake_vm_body(text: str) -> str:
    """Extract the body of wake_vm() from the library text."""
    start = text.index("wake_vm() {")
    end = text.index("\n}\n", start) + 3
    return text[start:end]


def test_hold_awake_precedes_ssh_wait_in_wake_vm():
    """hold_awake must be called before the ssh wait loop in wake_vm.

    The node resumed at 20:51 ET; the first IAP ssh probe, 1 s later, never returned.
    hold_awake had not yet started (it ran only after wake_vm returned), so the front door
    saw no /health traffic and suspended the coordinator again at 21:12 ET.
    """
    body = _wake_vm_body(_lib_text())
    assert "hold_awake" in body, (
        "wake_vm does not call hold_awake; the node can be re-suspended during the ssh wait"
    )
    # The ssh wait loop uses `ssh_node true` as its probe.
    assert "ssh_node true" in body, "wake_vm ssh wait pattern changed; update this test"
    hold_pos = body.index("hold_awake")
    ssh_wait_pos = body.index("ssh_node true")
    assert hold_pos < ssh_wait_pos, (
        f"hold_awake (pos {hold_pos}) must precede ssh_node true (pos {ssh_wait_pos}) in wake_vm"
    )


def test_wake_and_hold_passes_url_to_wake_vm():
    """wake_and_hold must derive the hold URL and pass it to wake_vm (not call hold_awake itself).

    After the fix, wake_vm starts the hold internally before its ssh wait, so wake_and_hold
    must pass the URL in rather than calling hold_awake after wake_vm returns.
    """
    text = _lib_text()
    fn_start = text.index("wake_and_hold() {")
    fn_end = text.index("\n}\n", fn_start) + 3
    body = text[fn_start:fn_end]
    # wake_and_hold derives the URL with hold_url then passes it to wake_vm
    assert "hold_url" in body, "wake_and_hold must derive the hold URL with hold_url()"
    assert "wake_vm" in body, "wake_and_hold must call wake_vm"
    # It should NOT call hold_awake itself — that is now wake_vm's job
    assert "hold_awake" not in body, (
        "wake_and_hold must not call hold_awake directly; wake_vm now calls it before the ssh wait"
    )
