# Copyright (c) 2026 Kenneth Stott
# Canary: c0bae738-796d-4115-8a5f-b64d14dda2bd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without artificial written
# permission from the copyright holder.

"""ssh_node and scp_node carry SSH timeout options; hold_awake starts before the ssh wait in wake_vm.

cloud patch 5 (2026-12-05): `deploy-cloud.sh patch` hung in `wake_vm` because:
- `ssh_node` had no ConnectTimeout or ServerAlive options, so the IAP probe never returned.
- `hold_awake` started only AFTER `wake_vm` returned; the front door saw no /health traffic
  during the ssh wait and suspended the coordinator again at 21:12 ET.
"""

from __future__ import annotations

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


def test_scp_node_carries_connect_timeout():
    """scp_node must pass ConnectTimeout."""
    text = _lib_text()
    fn_start = text.index("scp_node()")
    fn_end = text.index("\n", fn_start)
    line = text[fn_start:fn_end]
    assert "ConnectTimeout" in line, (
        "scp_node does not set ConnectTimeout; a stalled transfer hangs forever"
    )


def test_scp_node_carries_server_alive_options():
    """scp_node must pass ServerAliveInterval and ServerAliveCountMax."""
    text = _lib_text()
    fn_start = text.index("scp_node()")
    fn_end = text.index("\n", fn_start)
    line = text[fn_start:fn_end]
    assert "ServerAliveInterval" in line, "scp_node is missing ServerAliveInterval"
    assert "ServerAliveCountMax" in line, "scp_node is missing ServerAliveCountMax"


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
