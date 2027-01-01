#!/usr/bin/env bash
# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# Prints the visits to the live demos of cloud.provisa.dev over the last 30 days: which demo, which
# link brought them, and how many ran a query (REQ-2006, scripts/demo-visits.sql). Reads only. The
# coordinator sleeps when idle and this does not wake it: asleep, it says so.
#
#   scripts/demo-visits.sh
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
# shellcheck source=cloud-node-lib.sh
. "$REPO/scripts/cloud-node-lib.sh"

# A release deploys to a new instance named for it, so the one that serves is asked for, not assumed.
NODE="$(gcloud compute instances list --project "$PROJECT" --filter='name~^provisa-saas-coordinator AND status=RUNNING' --format='value(name)')"
case "$NODE" in
  "") echo "cloud.provisa.dev is asleep: open $SITE, wait for it to start, and run this again" >&2; exit 1 ;;
  *$'\n'*) echo "more than one coordinator is running (a release is under way); run this again after it:" "$NODE" >&2; exit 1 ;;
esac
run_sql "$REPO/scripts/demo-visits.sql" demo-visits
