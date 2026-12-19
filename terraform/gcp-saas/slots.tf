# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# Release slots (REQ-2421). A release reaches cloud.provisa.dev on new instances, never by patching
# a live one: scripts/deploy-cloud.sh release <tag> adds the tag's slot to var.coordinator_slots,
# applies its coordinator and sandbox VM (from the release's published assets and images, with no
# overlay), tests them on their private addresses, moves the control DB's and the object store's
# disks to the new coordinator, switches the front door to it, keeps the old pair stopped for the
# rollback window and then deletes it.
#
# Every per-instance resource is keyed by slot: the coordinator and its reserved internal address
# (main.tf), the sandbox VM, its address and its power grant (sandbox.tf). The disks, the front door
# and everything else are one per deployment.

locals {
  # The pair built before blue/green is the slot "base", the one there is when no release has added
  # a slot of its own.
  slots = length(var.coordinator_slots) > 0 ? var.coordinator_slots : {
    base = { provisa_version = null, control_db_disk = null, object_store_disk = null }
  }

  # The base pair keeps the names it was built with: a rename is a destroy and a create.
  coordinator_name = { for k in keys(local.slots) : k => k == "base" ? "provisa-saas-coordinator" : "provisa-saas-coordinator-${k}" }
  sandbox_name     = { for k in keys(local.slots) : k => k == "base" ? "provisa-saas-sandbox" : "provisa-saas-sandbox-${k}" }
  sandbox_path     = { for k in keys(local.slots) : k => "projects/${var.project}/zones/${var.zone}/instances/${local.sandbox_name[k]}" }

  # The release each slot runs. A release slot's engine and Zaychik images are its tag's, as the
  # release publishes them (release-publish.yml); the base slot keeps the deployment's pins.
  slot_version       = { for k, s in local.slots : k => s.provisa_version == null ? var.provisa_version : s.provisa_version }
  slot_engine_image  = { for k, s in local.slots : k => s.provisa_version == null ? var.engine_image : "ghcr.io/simpleishard-llc/provisa-trino-engine:${s.provisa_version}" }
  slot_zaychik_image = { for k, s in local.slots : k => s.provisa_version == null ? var.zaychik_image : "ghcr.io/simpleishard-llc/provisa-zaychik:${s.provisa_version}" }

  # The disks a slot's coordinator is created on. Only creation reads them: the coordinator ignores
  # later changes to its attached disks, which the deploy moves (scripts/cloud-node-lib.sh).
  slot_control_db_disk   = { for k, s in local.slots : k => s.control_db_disk == null ? google_compute_disk.control_db.name : s.control_db_disk }
  slot_object_store_disk = { for k, s in local.slots : k => s.object_store_disk == null ? google_compute_disk.coordinator_data.name : s.object_store_disk }

  # The coordinator the front door sends to.
  active_coordinator_name    = local.coordinator_name[var.active_slot]
  active_coordinator_address = google_compute_address.coordinator_internal[var.active_slot].address
}

# The base pair was built before it had a slot.
moved {
  from = google_compute_address.coordinator_internal
  to   = google_compute_address.coordinator_internal["base"]
}

moved {
  from = google_compute_instance.coordinator
  to   = google_compute_instance.coordinator["base"]
}

moved {
  from = google_compute_address.sandbox_internal[0]
  to   = google_compute_address.sandbox_internal["base"]
}

moved {
  from = google_compute_instance.sandbox[0]
  to   = google_compute_instance.sandbox["base"]
}

moved {
  from = google_compute_instance_iam_member.sandbox_power[0]
  to   = google_compute_instance_iam_member.sandbox_power["base"]
}
