# Copyright (c) 2026 Kenneth Stott
# Canary: 0858821c-67e4-4c9e-8e4a-1cb00ea7f869
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2421: terraform/gcp-saas keys every per-instance resource by release slot (slots.tf).

A release creates its own coordinator and sandbox VM beside the running pair, from its own
published assets and images, on its own addresses; the front door follows var.active_slot. The pair
built before blue/green is the slot "base" and keeps its names and addresses, carried over by moved
blocks so the first release replaces nothing.
"""

# Requirements: REQ-2421

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_TF = Path(__file__).resolve().parents[2] / "terraform" / "gcp-saas"
_MAIN = (_TF / "main.tf").read_text()
_SANDBOX = (_TF / "sandbox.tf").read_text()
_SLOTS = (_TF / "slots.tf").read_text()
_VARIABLES = (_TF / "variables.tf").read_text()
_OUTPUTS = (_TF / "outputs.tf").read_text()


def _block(text: str, header: str) -> str:
    start = text.index(header)
    return text[start : text.index("\n}\n", start) + 3]


_PER_SLOT = {
    'resource "google_compute_address" "coordinator_internal"': (
        _MAIN,
        "for_each     = local.slots",
    ),
    'resource "google_compute_instance" "coordinator"': (_MAIN, "for_each     = local.slots"),
    'resource "google_compute_address" "sandbox_internal"': (
        _SANDBOX,
        "for_each     = var.sandbox_vm ? local.slots : {}",
    ),
    'resource "google_compute_instance" "sandbox"': (
        _SANDBOX,
        "for_each     = var.sandbox_vm ? local.slots : {}",
    ),
    'resource "google_compute_instance_iam_member" "sandbox_power"': (
        _SANDBOX,
        "for_each      = var.sandbox_vm ? local.slots : {}",
    ),
}


@pytest.mark.parametrize("header", sorted(_PER_SLOT))
def test_every_per_instance_resource_is_one_per_slot(header):
    text, for_each = _PER_SLOT[header]
    assert for_each in _block(text, header), header


@pytest.mark.parametrize(
    "old, new",
    [
        (
            "google_compute_address.coordinator_internal",
            'google_compute_address.coordinator_internal["base"]',
        ),
        ("google_compute_instance.coordinator", 'google_compute_instance.coordinator["base"]'),
        (
            "google_compute_address.sandbox_internal[0]",
            'google_compute_address.sandbox_internal["base"]',
        ),
        ("google_compute_instance.sandbox[0]", 'google_compute_instance.sandbox["base"]'),
        (
            "google_compute_instance_iam_member.sandbox_power[0]",
            'google_compute_instance_iam_member.sandbox_power["base"]',
        ),
    ],
)
def test_the_pair_built_before_blue_green_is_moved_into_the_base_slot_not_replaced(old, new):
    assert f"moved {{\n  from = {old}\n  to   = {new}\n}}" in _SLOTS


def test_the_base_slot_keeps_its_names_and_its_pinned_addresses():
    assert 'k == "base" ? "provisa-saas-coordinator" : "provisa-saas-coordinator-${k}"' in _SLOTS
    assert 'k == "base" ? "provisa-saas-sandbox" : "provisa-saas-sandbox-${k}"' in _SLOTS
    assert (
        "base = { provisa_version = null, control_db_disk = null, object_store_disk = null, engine_namespace = null }"
        in _SLOTS
    )
    # A release slot's address is a free one GCE picks, reserved before its instance exists.
    assert 'address = each.key == "base" ? var.coordinator_internal_ip : null' in _MAIN
    assert 'address = each.key == "base" ? var.sandbox_internal_ip : null' in _SANDBOX


def test_a_release_slot_runs_its_tags_assets_and_images():
    assert (
        "slot_version       = { for k, s in local.slots : k => s.provisa_version == null ? "
        "var.provisa_version : s.provisa_version }"
    ) in _SLOTS
    assert (
        '"ghcr.io/simpleishard-llc/provisa-trino-engine:${s.provisa_version}"' in _SLOTS
        and '"ghcr.io/simpleishard-llc/provisa-zaychik:${s.provisa_version}"' in _SLOTS
    )
    startup = _MAIN[
        _MAIN.index("  base_startup = { for k, version in local.slot_version : k => <<-SHELL") :
    ]
    startup = startup[: startup.index("\n  SHELL\n")]
    assert 'gh_base="https://github.com/${var.github_repo}/releases/download/${version}"' in startup
    assert 'export PROVISA_VERSION="${version}"' in startup
    assert "var.provisa_version" not in startup
    assert 'export PROVISA_ENGINE_IMAGE="${local.slot_engine_image[k]}"' in _MAIN
    assert 'export PROVISA_ZAYCHIK_IMAGE="${local.slot_zaychik_image[k]}"' in _MAIN
    assert '"ghcr.io/simpleishard-llc/provisa-demo:${version}"' in _SANDBOX


def test_each_slots_instances_boot_from_their_own_slots_scripts():
    coordinator = _block(_MAIN, 'resource "google_compute_instance" "coordinator"')
    for part in (
        "${local.base_startup[each.key]}",
        "${local.engine_cluster_exports[each.key]}",
        "${local.control_db_setup[each.key]}",
        "${local.coordinator_sandbox_exports[each.key]}",
        "network_ip = google_compute_address.coordinator_internal[each.key].address",
    ):
        assert part in coordinator, part
    sandbox = _block(_SANDBOX, 'resource "google_compute_instance" "sandbox"')
    for part in (
        "${local.base_startup[each.key]}",
        "${local.engine_cluster_exports[each.key]}",
        "${local.sandbox_demo_image_install[each.key]}",
        'export CONFIG_DB_HOST="${google_compute_address.coordinator_internal[each.key].address}"',
        "network_ip = google_compute_address.sandbox_internal[each.key].address",
    ):
        assert part in sandbox, part


def test_a_release_slots_coordinator_is_created_on_the_test_copies_and_then_left_to_the_deploy():
    coordinator = _block(_MAIN, 'resource "google_compute_instance" "coordinator"')
    attached = re.findall(
        r"attached_disk \{\n\s*source\s*= (\S+)\n\s*device_name = \"([^\"]+)\"", coordinator
    )
    assert attached == [
        ("local.slot_object_store_disk[each.key]", "provisa-object-store"),
        ("local.slot_control_db_disk[each.key]", "provisa-control-db"),
    ]
    assert "s.object_store_disk == null ? google_compute_disk.coordinator_data.name" in _SLOTS
    assert "s.control_db_disk == null ? google_compute_disk.control_db.name" in _SLOTS
    # The deploy moves the disks; a changed script reaches the deployment as the next slot.
    assert "ignore_changes = [attached_disk, metadata]" in coordinator
    sandbox = _block(_SANDBOX, 'resource "google_compute_instance" "sandbox"')
    assert "ignore_changes = [boot_disk[0].initialize_params[0].size, metadata]" in sandbox


def test_the_disks_stay_one_per_deployment_and_are_never_destroyed():
    for name in ("control_db", "coordinator_data"):
        disk = _block(_MAIN, f'resource "google_compute_disk" "{name}"')
        assert not re.search(r"^\s+(for_each|count)\s+=", disk, re.M), name
        assert "prevent_destroy = true" in disk


def test_the_front_door_and_its_cost_guard_follow_the_active_slot():
    assert "active_coordinator_name    = local.coordinator_name[var.active_slot]" in _SLOTS
    assert (
        "active_coordinator_address = google_compute_address.coordinator_internal[var.active_slot].address"
        in _SLOTS
    )
    assert "google_compute_instance.coordinator.name" not in _MAIN
    assert "google_compute_instance.coordinator.network_interface" not in _MAIN
    assert "google_compute_instance.coordinator[var.active_slot]" in _OUTPUTS
    declared = _block(_VARIABLES, 'variable "active_slot"')
    assert 'default     = "base"' in declared
