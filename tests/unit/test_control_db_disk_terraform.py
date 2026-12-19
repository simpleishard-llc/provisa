# Copyright (c) 2026 Kenneth Stott
# Canary: 9af9f1fa-32fb-46ae-8402-f514904276bf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2421: the cloud control-plane database keeps its data on a disk of its own.

A blue/green release swaps the coordinator's instance, so accounts and orgs cannot live on a disk
that goes with it. The maintainer refused Cloud SQL's cost (2026-12-18): control-db stays a
container on the coordinator, its data on google_compute_disk.control_db, which a cutover detaches
from the old instance and attaches to the new one.
"""

# Requirements: REQ-2421

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_TF = _REPO / "terraform" / "gcp-saas"
_MAIN = (_TF / "main.tf").read_text()
_VARIABLES = (_TF / "variables.tf").read_text()
_TEMPLATE = (_TF / "control-db.compose.yml.tftpl").read_text()
_MOUNT = _TF / "control-db-mount.sh"
_LIB = (_REPO / "scripts" / "cloud-node-lib.sh").read_text()
_OLD = "/var/lib/provisa-object-store/control-db"
_NEW = "/var/lib/provisa-control-db/pgdata"


def _block(text: str, header: str) -> str:
    """The block ``header`` opens, to its closing brace at column 0."""
    start = text.index(header)
    return text[start : text.index("\n}\n", start) + 3]


def _local(name: str) -> str:
    """The heredoc of local ``name``: one, or one per release slot (REQ-2421, slots.tf)."""
    found = re.search(rf"^  {name} = (?:\{{ for [^\n]* => )?<<-SHELL", _MAIN, re.M)
    assert found is not None, name
    return _MAIN[found.start() : _MAIN.index("\n  SHELL", found.start())]


def _coordinator() -> str:
    return _block(_MAIN, 'resource "google_compute_instance" "coordinator"')


def test_the_control_db_has_a_disk_of_its_own_that_terraform_never_destroys():
    disk = _block(_MAIN, 'resource "google_compute_disk" "control_db"')
    for line in (
        'name   = "provisa-saas-control-db"',
        "zone   = var.zone",
        "size   = var.control_db_disk_gb",
        "labels = local.all_labels",
        'type = "pd-balanced"',
        "prevent_destroy = true",
    ):
        assert line in disk, line
    assert "default     = 10" in _block(_VARIABLES, 'variable "control_db_disk_gb"')


def test_the_disk_is_attached_to_the_coordinator_by_the_device_name_it_is_mounted_by():
    attached = re.findall(
        r"attached_disk \{\n\s*source\s*= (\S+)\n\s*device_name = \"([^\"]+)\"", _coordinator()
    )
    # A release slot's coordinator is created on the disk's test copy; the base slot's on the
    # disk itself (slots.tf, REQ-2421).
    assert ("local.slot_control_db_disk[each.key]", "provisa-control-db") in attached
    assert (
        "s.control_db_disk == null ? google_compute_disk.control_db.name"
        in (_TF / "slots.tf").read_text()
    )
    assert 'CONTROL_DB_DEVICE="provisa-control-db"' in _LIB
    assert "dev=/dev/disk/by-id/google-provisa-control-db" in _MOUNT.read_text()


def test_no_cloud_sql_is_left():
    for path in _TF.glob("*.tf"):
        text = path.read_text()
        assert "google_sql_" not in text, path
        assert "cloudsql" not in text, path
    assert 'variable "control_db"' not in _VARIABLES


def test_the_monthly_cost_is_stated_where_the_disk_is_sized():
    sized = _block(_VARIABLES, 'variable "control_db_disk_gb"')
    assert "$1.00 a month at 10 GB" in sized
    assert "snapshot" in sized


def test_the_mount_formats_only_a_blank_device_and_docker_waits_for_it():
    mount = _MOUNT.read_text()
    assert 'if ! blkid "$dev" >/dev/null 2>&1; then\n  mkfs.ext4' in mount
    assert "/var/lib/provisa-control-db ext4 discard,defaults,nofail 0 2" in mount
    assert "mountpoint -q /var/lib/provisa-control-db || mount /var/lib/provisa-control-db" in mount
    assert "RequiresMountsFor=/var/lib/provisa-control-db" in mount
    assert "${" not in mount, "a terraform interpolation in a file read with file()"
    assert 'control_db_mount = file("${path.module}/control-db-mount.sh")' in _MAIN
    assert subprocess.run(["bash", "-n", str(_MOUNT)], capture_output=True).returncode == 0


def test_control_db_keeps_its_data_on_the_disk():
    assert f"      - {_NEW}:/var/lib/postgresql/data" in _TEMPLATE
    assert _OLD not in _TEMPLATE
    assert f'CONTROL_DB_DATA="{_NEW}"' in _LIB


def test_the_disk_is_mounted_before_control_db_is_set_up():
    coordinator = _coordinator()
    assert (
        coordinator.index("${local.object_store_mount}")
        < coordinator.index("${local.control_db_mount}")
        < coordinator.index("${local.control_db_setup[each.key]}")
    )


def _guard(tmp_path: Path, old: bool, new: bool) -> subprocess.CompletedProcess[str]:
    """control_db_setup run against a node whose old and new data directories hold a database or
    not; its writes land under tmp_path."""
    setup = _local("control_db_setup").split("<<-SHELL\n", 1)[1]
    setup = setup.split("    cat > /usr/local/bin/provisa-control-db-backup")[0]
    root = tmp_path / "root"
    script = "set -euo pipefail\n" + "\n".join(line[4:] for line in setup.splitlines()).replace(
        _OLD, str(tmp_path / "old")
    ).replace("/var/lib/provisa-control-db", str(tmp_path / "disk")).replace("/root/", f"{root}/")
    script = re.sub(r"\$\{trimsuffix\(templatefile\(.*\)\}", "compose", script)
    if old:
        (tmp_path / "old").mkdir()
        (tmp_path / "old" / "PG_VERSION").write_text("16\n")
    if new:
        (tmp_path / "disk" / "pgdata").mkdir(parents=True)
        (tmp_path / "disk" / "pgdata" / "PG_VERSION").write_text("16\n")
    return subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=30, env=dict(os.environ)
    )


def test_a_boot_whose_data_is_still_on_the_object_store_disk_is_refused(tmp_path):
    done = _guard(tmp_path, old=True, new=False)
    assert done.returncode == 1
    assert "run scripts/move-control-db.sh move" in done.stderr
    # Refused before anything is written: the installed compose still names the old directory.
    assert not (tmp_path / "root").exists()
    assert not (tmp_path / "disk").exists()


@pytest.mark.parametrize(("old", "new"), [(True, True), (False, False), (False, True)])
def test_a_moved_or_a_new_node_sets_control_db_up_on_the_disk(tmp_path, old, new):
    done = _guard(tmp_path, old=old, new=new)
    assert done.returncode == 0, done.stderr
    assert (tmp_path / "disk" / "pgdata").is_dir()
    written = tmp_path / "root" / ".provisa/extensions/control-db/docker-compose.control-db.yml"
    assert written.read_text() == "compose\n"


def test_the_engine_pods_still_reach_control_db_on_the_coordinator():
    rule = _block(_MAIN, 'resource "google_compute_firewall" "control_db_from_pods"')
    assert 'ports    = ["5432"]' in rule
    assert "export CONFIG_DB_HOST=control-db" in _local("external_db_exports")
