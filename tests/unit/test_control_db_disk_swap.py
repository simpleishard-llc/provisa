# Copyright (c) 2026 Kenneth Stott
# Canary: b6104add-b8d7-4aa7-b561-8dc90cf10291
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2421: the coordinator's data disks across a blue/green release (scripts/cloud-node-lib.sh).

Two disks outlive the coordinator: the control DB's (accounts, orgs, and the OTel catalog's Iceberg
metastore rows) and the object store's (the MinIO warehouse those rows name). The new coordinator is
created on copies made from snapshots of both; at cutover the old instance stops and both disks move
to the new one, which starts on them; rollback moves them back. The functions run here against a
gcloud stand-in that keeps the disks, snapshots, attachments and instance states, and the calls are
read back in order.
"""

# Requirements: REQ-2421

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_LIB = _REPO / "scripts" / "cloud-node-lib.sh"
_MAIN = (_REPO / "terraform" / "gcp-saas" / "main.tf").read_text()
_OLD = "provisa-saas-coordinator"
_NEW = "provisa-saas-coordinator-v0-1-0-alpha-519"
_CTL = "provisa-saas-control-db"
_OBJ = "provisa-saas-coordinator-data"
_STAMP = "20261218170000"
_CTL_COPY = f"{_CTL}-test-{_STAMP}"
_OBJ_COPY = f"{_OBJ}-test-{_STAMP}"
_CTL_SNAPSHOT = f"{_CTL}-{_STAMP}"
_OBJ_SNAPSHOT = f"{_OBJ}-{_STAMP}"

# A gcloud that keeps GCE's answers in a JSON file: disks (name -> the instance it is attached to,
# "" for none), snapshots, instances (name -> status). Every call is logged. A name in "sticky"
# survives its delete (a delete GCE accepted that did not take).
_FAKE_GCLOUD = r"""#!/usr/bin/env python3
import json, sys
state_path, log_path = sys.argv[1], sys.argv[2]
args = sys.argv[3:]
with open(log_path, "a") as fh:
    fh.write("gcloud " + " ".join(args) + "\n")
with open(state_path) as fh:
    st = json.load(fh)

def opt(name):
    for i, arg in enumerate(args):
        if arg == name:
            return args[i + 1]
        if arg.startswith(name + "="):
            return arg[len(name) + 1 :]
    return None

def missing(what):
    sys.stderr.write(f"ERROR: (gcloud.compute) The resource '{what}' was not found\n")
    sys.exit(1)

def save():
    with open(state_path, "w") as fh:
        json.dump(st, fh)

kind, verb = args[1], args[2]
name = args[3] if len(args) > 3 else None
if kind == "disks":
    if verb == "snapshot":
        st["snapshots"][opt("--snapshot-names")] = True
    elif verb == "create":
        st["disks"][name] = ""
    elif verb == "describe":
        if name not in st["disks"]:
            missing(name)
        if "value(users)" in (opt("--format") or ""):
            user = st["disks"][name]
            print(f"https://www.googleapis.com/compute/v1/projects/p/zones/z/instances/{user}" if user else "")
        else:
            print(name)
    elif verb == "delete":
        if name not in st["disks"]:
            missing(name)
        if name not in st.get("sticky", []):
            del st["disks"][name]
elif kind == "snapshots":
    if verb == "describe":
        if name not in st["snapshots"]:
            missing(name)
        print(name)
    elif verb == "delete":
        if name not in st["snapshots"]:
            missing(name)
        if name not in st.get("sticky", []):
            del st["snapshots"][name]
elif kind == "instances":
    if verb in ("stop", "start"):
        st["instances"][name] = "TERMINATED" if verb == "stop" else "RUNNING"
    elif verb == "attach-disk":
        disk = opt("--disk")
        if st["disks"][disk]:
            sys.stderr.write(f"ERROR: disk {disk} is already attached to {st['disks'][disk]}\n")
            sys.exit(1)
        st["disks"][disk] = name
    elif verb == "detach-disk":
        disk = opt("--disk")
        if st["disks"][disk] != name:
            sys.stderr.write(f"ERROR: disk {disk} is not attached to {name}\n")
            sys.exit(1)
        st["disks"][disk] = ""
save()
"""


def _state(**over: object) -> dict:
    state = {
        "disks": {_CTL: _OLD, _OBJ: _OLD},
        "snapshots": {},
        "instances": {_OLD: "RUNNING", _NEW: "RUNNING"},
    }
    state.update(over)
    return state


def _run(
    tmp_path: Path, call: str, state: dict
) -> tuple[subprocess.CompletedProcess, list[str], dict]:
    """``call`` with cloud-node-lib.sh sourced and gcloud stood in for; the calls and GCE's state after."""
    log = tmp_path / "gcloud.log"
    log.write_text("")
    state_file = tmp_path / "gce.json"
    state_file.write_text(json.dumps(state))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "fake_gcloud.py").write_text(_FAKE_GCLOUD)
    (bin_dir / "gcloud").write_text(
        f'#!/usr/bin/env bash\nexec python3 {bin_dir / "fake_gcloud.py"} {state_file} {log} "$@"\n'
    )
    (bin_dir / "gcloud").chmod(0o755)
    (bin_dir / "date").write_text(f"#!/usr/bin/env bash\necho {_STAMP}\n")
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
    done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60)
    calls = [line.removeprefix("gcloud ") for line in log.read_text().splitlines()]
    return done, calls, json.loads(state_file.read_text())


def _at(lines: list[str], needle: str) -> int:
    found = [i for i, line in enumerate(lines) if line.startswith(needle)]
    assert len(found) == 1, (needle, lines)
    return found[0]


def _copies_attached() -> dict:
    """GCE as a release finds it at cutover: the disks on the old coordinator, the copies on the new."""
    return _state(
        disks={_CTL: _OLD, _OBJ: _OLD, _CTL_COPY: _NEW, _OBJ_COPY: _NEW},
        snapshots={_CTL_SNAPSHOT: True, _OBJ_SNAPSHOT: True},
    )


def test_each_test_copy_is_a_disk_made_from_a_snapshot_of_one_stamp(tmp_path):
    done, calls, state = _run(tmp_path, "coordinator_test_copies", _state())
    assert done.returncode == 0, done.stderr
    assert done.stdout == f"{_CTL_COPY} {_OBJ_COPY}\n"
    order = [
        _at(
            calls,
            f"compute disks snapshot {_CTL} --snapshot-names {_CTL_SNAPSHOT} --storage-location us-central1",
        ),
        _at(
            calls,
            f"compute disks create {_CTL_COPY} --source-snapshot {_CTL_SNAPSHOT} --type pd-balanced",
        ),
        _at(
            calls,
            f"compute disks snapshot {_OBJ} --snapshot-names {_OBJ_SNAPSHOT} --storage-location us-central1",
        ),
        _at(
            calls,
            f"compute disks create {_OBJ_COPY} --source-snapshot {_OBJ_SNAPSHOT} --type pd-standard",
        ),
    ]
    assert order == sorted(order), calls
    # terraform attaches the copies when it creates the new coordinator (slots.tf): nothing here
    # attaches, detaches or stops anything, and the disks stay where they are.
    assert not [c for c in calls if "attach" in c or " stop " in c]
    assert state["disks"][_CTL] == _OLD and state["disks"][_OBJ] == _OLD


def test_the_copies_are_the_same_kinds_of_disk_as_terraforms():
    lib = _LIB.read_text()
    for resource, kind, var in (
        ("control_db", "pd-balanced", "CONTROL_DB_DISK_TYPE"),
        ("coordinator_data", "pd-standard", "OBJECT_STORE_DISK_TYPE"),
    ):
        disk = _MAIN[_MAIN.index(f'resource "google_compute_disk" "{resource}"') :]
        assert f'type = "{kind}"' in disk[: disk.index("\n}\n")]
        assert f'{var}="{kind}"' in lib


def test_the_devices_are_those_the_startup_script_mounts():
    lib = _LIB.read_text()
    assert 'CONTROL_DB_DEVICE="provisa-control-db"' in lib
    assert 'OBJECT_STORE_DEVICE="provisa-object-store"' in lib
    assert "/dev/disk/by-id/google-provisa-object-store" in _MAIN
    mount = (_REPO / "terraform" / "gcp-saas" / "control-db-mount.sh").read_text()
    assert "/dev/disk/by-id/google-provisa-control-db" in mount


def test_cutover_stops_both_moves_both_disks_starts_the_new_one_and_deletes_the_copies(tmp_path):
    done, calls, state = _run(
        tmp_path,
        f"coordinator_disks_cutover {_OLD} {_NEW} {_CTL_COPY} {_OBJ_COPY}",
        _copies_attached(),
    )
    assert done.returncode == 0, done.stderr
    order = [
        _at(calls, f"compute instances stop {_NEW} "),
        _at(calls, f"compute instances stop {_OLD} "),
        _at(calls, f"compute instances detach-disk {_OLD} --disk {_CTL} "),
        _at(calls, f"compute instances detach-disk {_NEW} --disk {_CTL_COPY} "),
        _at(
            calls,
            f"compute instances attach-disk {_NEW} --disk {_CTL} --device-name provisa-control-db ",
        ),
        _at(calls, f"compute instances detach-disk {_OLD} --disk {_OBJ} "),
        _at(calls, f"compute instances detach-disk {_NEW} --disk {_OBJ_COPY} "),
        _at(
            calls,
            f"compute instances attach-disk {_NEW} --disk {_OBJ} --device-name provisa-object-store ",
        ),
        _at(calls, f"compute instances start {_NEW} "),
        _at(calls, f"compute disks delete {_CTL_COPY} "),
        _at(calls, f"compute snapshots delete {_CTL_SNAPSHOT} "),
        _at(calls, f"compute disks delete {_OBJ_COPY} "),
        _at(calls, f"compute snapshots delete {_OBJ_SNAPSHOT} "),
    ]
    assert order == sorted(order), calls
    assert state["disks"] == {_CTL: _NEW, _OBJ: _NEW}
    assert state["snapshots"] == {}
    assert state["instances"] == {_OLD: "TERMINATED", _NEW: "RUNNING"}
    # The old instance is stopped, not deleted: it is the rollback.
    assert not [c for c in calls if c.startswith("compute instances delete")]
    assert not [c for c in calls if c.startswith(f"compute instances start {_OLD} ")]


def test_a_cutover_stopped_part_way_goes_on_from_where_it_stopped(tmp_path):
    """The control DB's disk already moved and its copy deleted; the object store's not yet."""
    state = _state(
        disks={_CTL: _NEW, _OBJ: _OLD, _OBJ_COPY: _NEW},
        snapshots={_OBJ_SNAPSHOT: True},
        instances={_OLD: "TERMINATED", _NEW: "TERMINATED"},
    )
    done, calls, after = _run(
        tmp_path, f"coordinator_disks_cutover {_OLD} {_NEW} {_CTL_COPY} {_OBJ_COPY}", state
    )
    assert done.returncode == 0, done.stderr
    assert not [c for c in calls if f"--disk {_CTL} " in c or f"--disk {_CTL_COPY} " in c]
    assert after["disks"] == {_CTL: _NEW, _OBJ: _NEW}
    assert after["snapshots"] == {}


def test_a_copy_still_there_after_its_delete_fails_the_cutover(tmp_path):
    state = _copies_attached()
    state["sticky"] = [_OBJ_COPY]
    done, _, _ = _run(
        tmp_path, f"coordinator_disks_cutover {_OLD} {_NEW} {_CTL_COPY} {_OBJ_COPY}", state
    )
    assert done.returncode != 0
    assert f"disks {_OBJ_COPY} is still there after its delete" in done.stderr


def test_a_disk_on_a_third_instance_is_refused(tmp_path):
    state = _copies_attached()
    state["disks"][_CTL] = "someone-else"
    done, calls, after = _run(
        tmp_path, f"coordinator_disks_cutover {_OLD} {_NEW} {_CTL_COPY} {_OBJ_COPY}", state
    )
    assert done.returncode != 0
    assert f"{_CTL} is attached to someone-else, neither {_OLD} nor {_NEW}" in done.stderr
    assert not [c for c in calls if "attach-disk" in c]
    assert after["disks"][_CTL] == "someone-else"


@pytest.mark.parametrize(
    "ctl, obj, refused",
    [
        (_CTL, _OBJ_COPY, f"{_CTL} is not a test copy of {_CTL}"),
        (_CTL_COPY, _OBJ, f"{_OBJ} is not a test copy of {_OBJ}"),
        (_OBJ_COPY, _CTL_COPY, f"{_OBJ_COPY} is not a test copy of {_CTL}"),
    ],
)
def test_cutover_refuses_a_disk_that_is_not_a_test_copy(tmp_path, ctl, obj, refused):
    done, calls, _ = _run(
        tmp_path, f"coordinator_disks_cutover {_OLD} {_NEW} {ctl} {obj}", _copies_attached()
    )
    assert done.returncode != 0
    assert refused in done.stderr
    assert not calls


def test_rollback_moves_both_disks_back_to_the_old_coordinator_with_their_writes(tmp_path):
    state = _state(disks={_CTL: _NEW, _OBJ: _NEW}, instances={_OLD: "TERMINATED", _NEW: "RUNNING"})
    done, calls, after = _run(tmp_path, f"coordinator_disks_back {_NEW} {_OLD}", state)
    assert done.returncode == 0, done.stderr
    order = [
        _at(calls, f"compute instances stop {_NEW} "),
        _at(calls, f"compute instances detach-disk {_NEW} --disk {_CTL} "),
        _at(
            calls,
            f"compute instances attach-disk {_OLD} --disk {_CTL} --device-name provisa-control-db ",
        ),
        _at(calls, f"compute instances detach-disk {_NEW} --disk {_OBJ} "),
        _at(
            calls,
            f"compute instances attach-disk {_OLD} --disk {_OBJ} --device-name provisa-object-store ",
        ),
        _at(calls, f"compute instances start {_OLD} "),
    ]
    assert order == sorted(order), calls
    assert after["disks"] == {_CTL: _OLD, _OBJ: _OLD}
    assert after["instances"] == {_OLD: "RUNNING", _NEW: "TERMINATED"}
    # No snapshot and no copy: the disks themselves go back, with what the new instance wrote.
    assert not [c for c in calls if "snapshot" in c or "disks create" in c or "delete" in c]


@pytest.mark.parametrize(
    "name",
    [
        "disk_test_copy",
        "coordinator_test_copies",
        "disk_user",
        "move_disk",
        "delete_test_copy",
        "coordinator_disks_cutover",
        "coordinator_disks_back",
    ],
)
def test_every_step_is_in_the_zone_and_project(name):
    text = _LIB.read_text()
    body = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.S | re.M)
    assert body is not None, name
    assert "gcloud compute instances" not in body.group(0), "a call outside gce_zonal"
    assert "gcloud compute disks" not in body.group(0), "a call outside gce_zonal"
