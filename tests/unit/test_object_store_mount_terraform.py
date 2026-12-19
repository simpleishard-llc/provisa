# Copyright (c) 2026 Kenneth Stott
# Canary: 1f6a8d33-9e2c-4b57-a0d4-c7b3e5f2a918
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The coordinator's warehouse and the catalog that names its tables share one disk, and one
lifecycle (terraform/gcp-saas/main.tf).

The telemetry warehouse (MinIO) and the control DB holding the ``otel`` catalog's table rows both
live on the object-store disk. A wake that finds its startup script unchanged runs none of it,
and Docker's restart policy brings the stack back -- before the disk is mounted, unless Docker
waits for it. A MinIO started first served the empty directory beneath the mountpoint to a
catalog that still named every table: ICEBERG_MISSING_METADATA on every telemetry statement."""

from __future__ import annotations

import re
from pathlib import Path

_TF = Path(__file__).resolve().parents[2] / "terraform" / "gcp-saas"
_MAIN = (_TF / "main.tf").read_text()
# control_db_setup writes the control-db compose from this template (templatefile).
_CONTROL_DB_COMPOSE = (_TF / "control-db.compose.yml.tftpl").read_text()


def _local(name: str) -> str:
    """The heredoc of local ``name``: one, or one per release slot (REQ-2421, slots.tf)."""
    found = re.search(rf"^  {name} = (?:\{{ for [^\n]* => )?<<-SHELL", _MAIN, re.M)
    assert found is not None, name
    return _MAIN[found.start() : _MAIN.index("\n  SHELL", found.start())]


def test_docker_waits_for_the_object_store_disk():
    mount = _local("object_store_mount")
    assert "RequiresMountsFor=/var/lib/provisa-object-store" in mount
    assert "/etc/systemd/system/docker.service.d/" in mount
    assert "systemctl daemon-reload" in mount


def test_the_warehouse_is_on_that_disk_and_the_catalogs_database_on_its_own():
    """The catalog that names the warehouse's tables outlives the instance too, on the control
    DB's own disk (REQ-2421, tests/unit/test_control_db_disk_terraform.py)."""
    assert "control-db.compose.yml.tftpl" in _local("control_db_setup")
    assert "/var/lib/provisa-control-db/pgdata:/var/lib/postgresql/data" in _CONTROL_DB_COMPOSE
    assert "/var/lib/provisa-object-store" not in _CONTROL_DB_COMPOSE
    assert "export PROVISA_OBJECT_STORE_DIR=/var/lib/provisa-object-store" in _local(
        "object_store_mount"
    )


def test_the_disk_is_mounted_before_the_control_db_is_set_up():
    coordinator = _MAIN[_MAIN.index('resource "google_compute_instance" "coordinator"') :]
    assert coordinator.index("${local.object_store_mount}") < coordinator.index(
        "${local.control_db_setup[each.key]}"
    )
