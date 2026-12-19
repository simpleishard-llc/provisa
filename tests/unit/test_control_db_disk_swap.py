# Copyright (c) 2026 Kenneth Stott
# Canary: b6104add-b8d7-4aa7-b561-8dc90cf10291
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2421: the control DB's disk across a blue/green release (scripts/cloud-node-lib.sh).

The new coordinator is tested on a disk made from a snapshot of the control DB's disk; at cutover
the old instance stops and the disk moves to the new one, which starts on it; rollback moves it
back. The functions are run here with gcloud stubbed, and the calls read back in order.
"""

# Requirements: REQ-2421

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_LIB = _REPO / "scripts" / "cloud-node-lib.sh"
_MAIN = (_REPO / "terraform" / "gcp-saas" / "main.tf").read_text()
_OLD = "provisa-saas-coordinator"
_NEW = "provisa-saas-coordinator-v519"
_COPY = "provisa-saas-control-db-test-20261218170000"
_SNAPSHOT = "provisa-saas-control-db-20261218170000"


def _run(
    tmp_path: Path, call: str, gone: str = "was not found"
) -> tuple[subprocess.CompletedProcess, list[str]]:
    """``call`` with cloud-node-lib.sh sourced and gcloud stubbed; a describe answers ``gone``."""
    log = tmp_path / "gcloud.log"
    log.touch()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gcloud").write_text(
        f"""#!/usr/bin/env bash
echo "gcloud $*" >> {log}
case "$*" in
  *" describe "*) echo "ERROR: (gcloud.compute) {gone}" >&2; exit 1 ;;
esac
"""
    )
    (bin_dir / "gcloud").chmod(0o755)
    (bin_dir / "date").write_text("#!/usr/bin/env bash\necho 20261218170000\n")
    (bin_dir / "date").chmod(0o755)
    script = f"""
set -euo pipefail
PATH={bin_dir}:$PATH
REPO={_REPO}
STAGE={tmp_path}
REMOTE_ATTEMPTS=1
. {_LIB}
{call}
"""
    done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)
    return done, [line.removeprefix("gcloud ") for line in log.read_text().splitlines()]


def _at(lines: list[str], needle: str) -> int:
    found = [i for i, line in enumerate(lines) if line.startswith(needle)]
    assert len(found) == 1, (needle, lines)
    return found[0]


def test_the_test_copy_is_a_disk_made_from_a_snapshot_attached_under_the_device_name(tmp_path):
    done, calls = _run(tmp_path, f"control_db_test_copy {_NEW}")
    assert done.returncode == 0, done.stderr
    assert done.stdout == f"{_COPY}\n"
    order = [
        _at(
            calls,
            f"compute disks snapshot provisa-saas-control-db --snapshot-names {_SNAPSHOT} --storage-location us-central1",
        ),
        _at(
            calls, f"compute disks create {_COPY} --source-snapshot {_SNAPSHOT} --type pd-balanced"
        ),
        _at(
            calls,
            f"compute instances attach-disk {_NEW} --disk {_COPY} --device-name provisa-control-db",
        ),
    ]
    assert order == sorted(order), calls
    # Nothing touches the old coordinator or the live disk's attachment.
    assert not [c for c in calls if _OLD + " " in c or "detach" in c or " stop " in c]


def test_the_copy_is_the_same_kind_of_disk_as_terraforms():
    disk = _MAIN[_MAIN.index('resource "google_compute_disk" "control_db"') :]
    assert 'type = "pd-balanced"' in disk[: disk.index("\n}\n")]
    assert 'CONTROL_DB_DISK_TYPE="pd-balanced"' in _LIB.read_text()


def test_cutover_stops_both_moves_the_disk_starts_the_new_one_and_deletes_the_copy(tmp_path):
    done, calls = _run(tmp_path, f"control_db_cutover {_OLD} {_NEW} {_COPY}")
    assert done.returncode == 0, done.stderr
    order = [
        _at(calls, f"compute instances stop {_NEW} "),
        _at(calls, f"compute instances stop {_OLD} "),
        _at(calls, f"compute instances detach-disk {_OLD} --disk provisa-saas-control-db "),
        _at(calls, f"compute instances detach-disk {_NEW} --disk {_COPY} "),
        _at(
            calls,
            f"compute instances attach-disk {_NEW} --disk provisa-saas-control-db --device-name provisa-control-db ",
        ),
        _at(calls, f"compute instances start {_NEW} "),
        _at(calls, f"compute disks delete {_COPY} "),
        _at(calls, f"compute snapshots delete {_SNAPSHOT} "),
        _at(calls, f"compute disks describe {_COPY} "),
        _at(calls, f"compute snapshots describe {_SNAPSHOT} "),
    ]
    assert order == sorted(order), calls
    # The old instance is stopped, not deleted: it is the rollback.
    assert not [c for c in calls if c.startswith("compute instances delete")]
    assert not [c for c in calls if c.startswith(f"compute instances start {_OLD} ")]


def test_a_copy_still_there_after_its_delete_fails_the_cutover(tmp_path):
    done, _ = _run(tmp_path, f"control_db_cutover {_OLD} {_NEW} {_COPY}", gone="")
    assert done.returncode != 0
    assert f"cannot tell whether disks {_COPY} is gone" in done.stderr


def test_cutover_refuses_a_disk_that_is_not_a_test_copy(tmp_path):
    done, calls = _run(tmp_path, f"control_db_cutover {_OLD} {_NEW} provisa-saas-control-db")
    assert done.returncode != 0
    assert "is not a test copy of provisa-saas-control-db" in done.stderr
    assert not calls


def test_swap_back_moves_the_disk_to_the_old_coordinator_with_its_writes(tmp_path):
    done, calls = _run(tmp_path, f"control_db_swap_back {_NEW} {_OLD}")
    assert done.returncode == 0, done.stderr
    order = [
        _at(calls, f"compute instances stop {_NEW} "),
        _at(calls, f"compute instances detach-disk {_NEW} --disk provisa-saas-control-db "),
        _at(
            calls,
            f"compute instances attach-disk {_OLD} --disk provisa-saas-control-db --device-name provisa-control-db ",
        ),
        _at(calls, f"compute instances start {_OLD} "),
    ]
    assert order == sorted(order), calls
    # No snapshot and no copy: the disk itself goes back, with what the new instance wrote.
    assert not [c for c in calls if "snapshot" in c or "disks create" in c or "delete" in c]


@pytest.mark.parametrize(
    "name", ["control_db_test_copy", "control_db_cutover", "control_db_swap_back"]
)
def test_every_step_is_in_the_zone_and_project(tmp_path, name):
    text = _LIB.read_text()
    body = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.S | re.M)
    assert body is not None
    assert "gcloud compute instances" not in body.group(0), "a call outside gce_zonal"
