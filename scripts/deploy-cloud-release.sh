#!/usr/bin/env bash
# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# Retired for cloud releases (REQ-2421, amended 2026-12-19). This script installed a release's own
# artifacts on the live coordinator and its sandbox VM, google_compute_instance.coordinator and
# sandbox[0], which terraform/gcp-saas's release slots (slots.tf) replaced. A release now reaches
# cloud.provisa.dev blue/green on new instances: scripts/deploy-cloud.sh release <tag>, with
# release-rollback and release-finish (docs/ops/release-deploy.md). It refuses every call and
# touches nothing.
echo "deploy-cloud-release.sh is retired: a release reaches the cloud with scripts/deploy-cloud.sh release <tag> (then release-rollback or release-finish); see docs/ops/release-deploy.md" >&2
exit 2
