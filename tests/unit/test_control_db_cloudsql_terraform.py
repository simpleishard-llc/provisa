# Copyright (c) 2026 Kenneth Stott
# Canary: d7d7af19-72dd-42a4-b7f8-76347996c9ce
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2421: the cloud control-plane database can leave the coordinator for Cloud SQL.

A blue/green release tests new instances against the live accounts and orgs before the old ones
stop, so the database cannot be a container on the old coordinator's disk. terraform's
``control_db`` picks where it runs: ``node`` (control-db on the coordinator, as before) or
``cloudsql`` (a private Cloud SQL for PostgreSQL 16 instance both VMs and the engine pods reach).
"""

# Requirements: REQ-2421

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_TF = _REPO / "terraform" / "gcp-saas"
_MAIN = (_TF / "main.tf").read_text()
_VARIABLES = (_TF / "variables.tf").read_text()
_SANDBOX = (_TF / "sandbox.tf").read_text()


def _block(text: str, header: str) -> str:
    """The block ``header`` opens, to its closing brace at column 0."""
    start = text.index(header)
    return text[start : text.index("\n}\n", start) + 3]


def _local(name: str) -> str:
    start = _MAIN.index(f"  {name} = <<-SHELL")
    return _MAIN[start : _MAIN.index("\n  SHELL", start)]


def test_the_control_db_stays_on_the_node_until_the_move_flips_it():
    declared = _block(_VARIABLES, 'variable "control_db"')
    assert 'default     = "node"' in declared
    assert 'contains(["node", "cloudsql"], var.control_db)' in declared
    # The flip is a data move with a runbook, never a bare apply.
    assert "docs/ops/control-db-off-node.md" in declared
    assert (_REPO / "docs" / "ops" / "control-db-off-node.md").is_file()


def test_the_cloud_sql_instance_is_private_postgres_16_enterprise_with_backups():
    instance = _block(_MAIN, 'resource "google_sql_database_instance" "control"')
    for line in (
        'count               = var.control_db == "cloudsql" ? 1 : 0',
        'database_version    = "POSTGRES_16"',
        "deletion_protection = true",
        "depends_on = [google_service_networking_connection.psa]",
        # PostgreSQL 16 defaults to Enterprise Plus, which bills several times this tier.
        'edition           = "ENTERPRISE"',
        "tier              = var.cloudsql_tier",
        'availability_type = "ZONAL"',
        "zone = var.zone",
        "ipv4_enabled    = false",
        "private_network = google_compute_network.main.id",
        "enabled                        = true",
        "point_in_time_recovery_enabled = true",
        'name  = "max_connections"',
        "value = local.control_db_max_connections",
    ):
        assert line in instance, line


def test_the_cloud_sql_user_signs_in_with_the_control_db_password():
    """The move signs in to both sides with the node's one CONFIG_DB_PASSWORD."""
    user = _block(_MAIN, 'resource "google_sql_user" "control"')
    assert "name     = local.control_db_user" in user
    assert "password = random_password.db.result" in user
    database = _block(_MAIN, 'resource "google_sql_database" "control"')
    assert "name     = local.control_db_name" in database


def test_every_vm_is_pointed_at_the_control_db_terraform_chose():
    exports = _local("external_db_exports")
    assert 'export CONFIG_DB_HOST="${local.control_db_host}"' in exports
    assert "export CONFIG_DB_HOST=control-db" not in exports
    assert (
        'control_db_host     = var.control_db == "cloudsql" ? '
        'google_sql_database_instance.control[0].private_ip_address : "control-db"'
    ) in _MAIN
    assert (
        'control_db_vpc_host = var.control_db == "cloudsql" ? '
        "google_sql_database_instance.control[0].private_ip_address : "
        "google_compute_address.coordinator_internal.address"
    ) in _MAIN
    sandbox = _SANDBOX[_SANDBOX.index('resource "google_compute_instance" "sandbox"') :]
    assert 'export CONFIG_DB_HOST="${local.control_db_vpc_host}"' in sandbox
    # Set after external_db_exports, so the sandbox VM's line is the one it keeps.
    assert sandbox.index("${local.external_db_exports}") < sandbox.index(
        'export CONFIG_DB_HOST="${local.control_db_vpc_host}"'
    )


def test_control_db_is_set_up_on_the_coordinator_only_while_it_is_the_nodes():
    coordinator = _MAIN[_MAIN.index('resource "google_compute_instance" "coordinator"') :]
    coordinator = coordinator[: coordinator.index("\n}\n")]
    assert "${local.control_db_node_setup}" in coordinator
    assert "${local.control_db_setup}" not in coordinator
    assert 'control_db_node_setup = var.control_db == "node" ? local.control_db_setup : ""' in _MAIN


def test_the_pods_keep_their_way_to_control_db_until_the_move_switches_the_app():
    """The apply that creates Cloud SQL comes before the move; the engine pods dial control-db
    until then, so the rule is not tied to var.control_db."""
    rule = _block(_MAIN, 'resource "google_compute_firewall" "control_db_from_pods"')
    assert "count" not in rule
    assert 'ports    = ["5432"]' in rule
    assert "source_ranges = [var.pods_cidr]" in rule


def test_the_cloud_sql_tier_is_sized_and_named_in_its_variable():
    tier = _block(_VARIABLES, 'variable "cloudsql_tier"')
    assert 'default     = "db-custom-2-13312"' in tier
    assert "2,000" in tier
    disk = _block(_VARIABLES, 'variable "cloudsql_disk_gb"')
    assert "default     = 20" in disk
