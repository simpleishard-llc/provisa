#!/usr/bin/env bash
# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# REQ-2421: moves cloud.provisa.dev's control-plane database off the coordinator, once, from the
# control-db service (terraform/gcp-saas/main.tf control_db_setup) to the Cloud SQL instance
# terraform creates with control_db = "cloudsql". The runbook is docs/ops/control-db-off-node.md;
# terraform is applied with control_db = "cloudsql" first, which creates the instance and changes
# only the startup scripts the VMs run at their next full boot.
#
#   scripts/move-control-db.sh check      # read-only: both sides reachable, the target empty,
#                                         # every extension available there; nothing stopped
#   scripts/move-control-db.sh move       # stop the stack, dump, restore, compare, switch, start
#   scripts/move-control-db.sh rollback --discard-writes-since-move
#                                         # back to control-db, whose data is as the move left it
#
# move, in order, changing nothing until each step before it has passed:
#   1. check (above).
#   2. provisa.service stopped on the coordinator and the sandbox VM, control-db alone started
#      again, and no client left on it (the engine shards scale down when the app stops).
#   3. every database on control-db dumped (pg_dump -Fc) to the object-store disk and copied to the
#      backups bucket under move/, then restored into Cloud SQL (pg_restore --exit-on-error,
#      no owners or grants: the Cloud SQL user owns everything, as provisa owned it on control-db).
#   4. read back: every table's row count, every schema's object inventory and the extensions,
#      read on both sides and compared; any difference stops the move.
#   5. switched: CONFIG_DB_HOST names the Cloud SQL address on both VMs, the control-db extension
#      compose is moved out of the extensions directory (kept for rollback), control-db is removed
#      and its nightly backup timer disabled (Cloud SQL's backups replace it).
#   6. provisa.service started on both VMs; the API must sign in to the Cloud SQL address and the
#      site must answer.
# A failure in 2-4 starts the stack again on control-db, unchanged. control-db's data directory on
# the object-store disk is left in place: rollback starts it again.
#
# Env overrides (beyond cloud-node-lib.sh's): CLOUDSQL_INSTANCE, BACKUP_BUCKET.

set -Eeuo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STAGE="$(mktemp -d)"
# shellcheck source=scripts/cloud-node-lib.sh
. "$REPO/scripts/cloud-node-lib.sh"

CLOUDSQL_INSTANCE="${CLOUDSQL_INSTANCE:-provisa-saas-control-db}"
BACKUP_BUCKET="${BACKUP_BUCKET:-$PROJECT-control-db-backups}"
# On the object-store disk: a dump of every org's schemas does not belong on the boot disk.
MOVE_DIR="/var/lib/provisa-object-store/control-db-move"
# Where the control-db extension compose is kept once moved out of the extensions directory.
MOVED_EXT_DIR="/root/.provisa/control-db-moved"
NODE_DB_HOST="control-db"
# The sandbox tier's API container on its own VM (deploy-cloud.sh deploy_sandbox_vm).
SANDBOX_CONTAINER="compose-provisa-sandbox-1"

STOPPED=""
SWITCHED=""
COORDINATOR="$NODE"

usage() {
  echo "usage: $0 check | move | rollback --discard-writes-since-move" >&2
  exit 2
}

# The Cloud SQL instance's private address; it has no public one (ipv4_enabled = false).
cloudsql_address() {
  local described address
  described="$(gcloud sql instances describe "$CLOUDSQL_INSTANCE" --project "$PROJECT" --format=json)" \
    || { echo "cannot describe Cloud SQL instance $CLOUDSQL_INSTANCE: apply terraform with control_db = \"cloudsql\" first" >&2; exit 1; }
  address="$(python3 -c 'import json, sys
found = [a["ipAddress"] for a in json.load(sys.stdin).get("ipAddresses", []) if a.get("type") == "PRIVATE"]
print(found[0] if len(found) == 1 else "")' <<<"$described")"
  [ -n "$address" ] || { echo "$CLOUDSQL_INSTANCE has no single private address" >&2; exit 1; }
  printf '%s\n' "$address"
}

# The script the coordinator runs as root, phase and arguments after it. It reads the sign-in from
# provisa.env (CONFIG_DB_USER, CONFIG_DB_NAME, CONFIG_DB_PASSWORD: terraform gives the Cloud SQL
# user the control-db password) and hands it to a throwaway client container on the host network
# by an env file, so the password stands in no command line. control-db is published on the
# coordinator's VPC address (control_db_setup), and the Cloud SQL address is on the VPC's peering.
remote_script() {
  cat <<'REMOTE'
set -euo pipefail
phase="$1" src="$2" dst="$3" image="$4" move_dir="$5" bucket="$6" env_file="$7"
val() { sed -n "s/^$1=//p" "$env_file" | tail -1; }
user="$(val CONFIG_DB_USER)" db="$(val CONFIG_DB_NAME)" pw="$(val CONFIG_DB_PASSWORD)"
[ -n "$user" ] && [ -n "$db" ] && [ -n "$pw" ] \
  || { echo "$env_file lacks CONFIG_DB_USER, CONFIG_DB_NAME or CONFIG_DB_PASSWORD" >&2; exit 1; }
install -d -m 700 "$move_dir"
umask 077
printf 'PGUSER=%s\nPGPASSWORD=%s\n' "$user" "$pw" > "$move_dir/pg.env"
trap 'rm -f "$move_dir/pg.env"' EXIT
pg() { docker run --rm -i --network host --env-file "$move_dir/pg.env" -v "$move_dir:/work" "$image" "$@"; }
q() { pg psql -h "$1" -d "$2" -XAtq -v ON_ERROR_STOP=1 -F $'\t' -c "$3"; }

user_dbs="SELECT datname FROM pg_database WHERE NOT datistemplate AND datname NOT IN ('postgres', 'cloudsqladmin') ORDER BY 1"
user_rels="FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
  WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname !~ '^pg_toast'"
inventory="SELECT n.nspname, c.relkind, count(*) $user_rels GROUP BY 1, 2 ORDER BY 1, 2"
rows="SELECT format('%I.%I', n.nspname, c.relname),
  (xpath('/row/c/text()', query_to_xml(format('SELECT count(*) AS c FROM %I.%I', n.nspname, c.relname), false, true, '')))[1]::text
  $user_rels AND c.relkind IN ('r', 'p') ORDER BY 1"
extensions="SELECT extname FROM pg_extension WHERE extname <> 'plpgsql' ORDER BY 1"

# Both sides answer, the target holds nothing yet, and every extension the source uses is one the
# target has. The terraform-created database is the only one the target may already have, empty.
check() {
  local d ext have
  q "$src" "$db" "SELECT 1" >/dev/null || { echo "control-db at $src does not answer" >&2; return 1; }
  q "$dst" "$db" "SELECT 1" >/dev/null || { echo "Cloud SQL at $dst does not answer" >&2; return 1; }
  for d in $(q "$src" "$db" "$user_dbs"); do
    if [ "$d" = "$db" ]; then
      have="$(q "$dst" "$d" "SELECT count(*) $user_rels AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')")"
      [ "$have" = 0 ] || { echo "Cloud SQL database $d is not empty ($have relations): the move fills an empty one" >&2; return 1; }
    else
      have="$(q "$dst" "$db" "SELECT count(*) FROM pg_database WHERE datname = '$d'")"
      [ "$have" = 0 ] || { echo "Cloud SQL already has database $d: the move creates it" >&2; return 1; }
    fi
    for ext in $(q "$src" "$d" "$extensions"); do
      have="$(q "$dst" "$db" "SELECT count(*) FROM pg_available_extensions WHERE name = '$ext'")"
      [ "$have" = 1 ] || { echo "Cloud SQL does not have extension $ext, which $d uses" >&2; return 1; }
    done
    echo "   $d: ready ($(q "$src" "$d" "SELECT count(*) $user_rels AND c.relkind IN ('r', 'p')") tables)"
  done
}

# No client on control-db but this one: the stack is stopped and nothing writes while it is copied.
quiet() {
  local clients i
  for i in $(seq 1 24); do
    clients="$(q "$src" "$db" "SELECT count(*) FROM pg_stat_activity WHERE backend_type = 'client backend' AND pid <> pg_backend_pid()")"
    [ "$clients" = 0 ] && return 0
    sleep 5
  done
  echo "control-db still has clients after 120s:" >&2
  q "$src" "$db" "SELECT datname, usename, application_name, client_addr FROM pg_stat_activity WHERE backend_type = 'client backend' AND pid <> pg_backend_pid()" >&2
  return 1
}

copy() {
  local d stamp
  stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  for d in $(q "$src" "$db" "$user_dbs"); do
    echo "   $d: dumping"
    pg pg_dump -h "$src" -d "$d" -Fc --no-owner --no-acl -f "/work/$d.dump"
    gsutil -q cp "$move_dir/$d.dump" "gs://$bucket/move/$d-$stamp.dump"
    [ "$d" = "$db" ] || q "$dst" "$db" "CREATE DATABASE \"$d\"" >/dev/null
    # plpgsql is the server's own on both sides, and its comment is its owner's to set: Cloud SQL's
    # user is not a superuser, so those entries are left out of the restore, nothing else.
    pg pg_restore -l "/work/$d.dump" | grep -Ev ' (EXTENSION|COMMENT) - (EXTENSION )?plpgsql( |$)' > "$move_dir/$d.list"
    echo "   $d: restoring"
    pg pg_restore -h "$dst" -d "$d" --no-owner --no-acl --exit-on-error -j 4 -L "/work/$d.list" "/work/$d.dump"
  done
}

# Read back: the same tables with the same row counts, the same objects per schema, the same
# extensions, on both sides.
compare() {
  local d side what bad=""
  for d in $(q "$src" "$db" "$user_dbs"); do
    for what in rows inventory extensions; do
      for side in src dst; do
        q "${!side}" "$d" "${!what}" > "$move_dir/$d.$what.$side"
      done
      if ! diff -u "$move_dir/$d.$what.src" "$move_dir/$d.$what.dst" > "$move_dir/$d.$what.diff"; then
        echo "$d: $what differ:" >&2
        head -40 "$move_dir/$d.$what.diff" >&2
        bad=yes
      fi
    done
    echo "   $d: $(wc -l < "$move_dir/$d.rows.src" | tr -d ' ') tables, row counts equal"
  done
  [ -z "$bad" ]
}

case "$phase" in
  check) check ;;
  quiet) quiet ;;
  # One after another, never joined by &&: bash ignores set -e inside a function called on the left
  # of one, so a failed restore would run on into the comparison.
  copy)
    check
    copy
    compare ;;
  *) echo "unknown phase $phase" >&2; exit 2 ;;
esac
REMOTE
}

# Runs remote_script's phase $1 on the coordinator against control-db at $2 and Cloud SQL at $3.
on_coordinator() {
  local b64
  b64="$(remote_script | base64 | tr -d '\n')"
  NODE="$COORDINATOR" ssh_node "set -e
    echo $b64 | base64 -d > /tmp/provisa-move-control-db.sh
    sudo bash /tmp/provisa-move-control-db.sh $1 $2 $3 $SQL_IMAGE $MOVE_DIR $BACKUP_BUCKET $ENV_FILE"
}

# The VMs the control DB serves: the coordinator, and the sandbox VM when it has one of its own.
db_nodes() {
  if sandbox_on_own_vm; then echo "$COORDINATOR $SANDBOX_NODE"; else echo "$COORDINATOR"; fi
}

start_stack() {
  local vm
  for vm in $(db_nodes); do
    echo "== starting provisa on $vm"
    NODE="$vm" ssh_node "sudo systemctl start provisa"
  done
}

# A failure after the stack stopped and before the switch: the stack runs again on control-db.
on_exit() {
  local code=$?
  release_awake
  if [ "$code" != 0 ] && [ -n "$STOPPED" ] && [ -z "$SWITCHED" ]; then
    echo "== the move failed before the switch; starting the stack again on control-db" >&2
    start_stack || echo "could not start the stack again: start provisa.service on $(db_nodes) by hand" >&2
  fi
  rm -rf "$STAGE"
  exit "$code"
}
trap on_exit EXIT

# The VM $1 names $2 as its control DB.
require_db_host() {
  local host
  host="$(NODE="$1" node_control_db_host)"
  [ "$host" = "$2" ] || { echo "$1's control DB is $host, not $2" >&2; exit 1; }
}

# The control DB is still control-db: the coordinator names its service, the sandbox VM the
# coordinator's VPC address it is published on (terraform/gcp-saas/sandbox.tf).
require_on_node() {
  require_db_host "$COORDINATOR" "$NODE_DB_HOST"
  if sandbox_on_own_vm; then require_db_host "$SANDBOX_NODE" "$(node_vpc_address)"; fi
}

# Every VM the control DB serves names the Cloud SQL address $1.
require_moved() {
  local vm
  for vm in $(db_nodes); do require_db_host "$vm" "$1"; done
}

# Sets CONFIG_DB_HOST to $1 on every VM the control DB serves.
point_at() {
  local vm
  for vm in $(db_nodes); do
    echo "== $vm: CONFIG_DB_HOST=$1"
    NODE="$vm" set_node_env CONFIG_DB_HOST "$1"
  done
}

# The container $2 on the VM $1 signs in to the control DB at $3.
signed_in() {
  local url
  url="$(NODE="$1" ssh_node "sudo docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' $2" \
    | tr -d '\r' | sed -n 's/^PLATFORM_DATABASE_URL=//p')"
  case "$url" in
    *"@$3:"* | *"@$3/"*) echo "== $2 on $1 signs in to $3" ;;
    *) echo "$2 on $1 does not sign in to $3" >&2; exit 1 ;;
  esac
}

# The site and the API answer, the coordinator's API signs in to $1 and the sandbox tier, on a VM of
# its own, to $2.
verify_signed_in_to() {
  verify
  verify_api
  signed_in "$COORDINATOR" "$API_CONTAINER" "$1"
  if sandbox_on_own_vm; then signed_in "$SANDBOX_NODE" "$SANDBOX_CONTAINER" "$2"; fi
}

wake() {
  # shellcheck disable=SC2046  # the VM names, each its own argument
  wake_and_hold $(db_nodes)
}

do_check() {
  local dst
  dst="$(cloudsql_address)"
  wake
  require_on_node
  echo "== check: control-db on $COORDINATOR -> $CLOUDSQL_INSTANCE ($dst)"
  on_coordinator check "$(node_vpc_address)" "$dst"
}

do_move() {
  local src dst vm
  dst="$(cloudsql_address)"
  wake
  require_on_node
  src="$(node_vpc_address)"
  [ -n "$src" ] || { echo "cannot read $COORDINATOR's VPC address" >&2; exit 1; }
  echo "== check: control-db on $COORDINATOR ($src) -> $CLOUDSQL_INSTANCE ($dst)"
  on_coordinator check "$src" "$dst"

  STOPPED=yes
  for vm in $(db_nodes); do
    echo "== stopping provisa on $vm"
    NODE="$vm" ssh_node "sudo systemctl stop provisa"
  done
  NODE="$COORDINATOR" recreate_control_db
  on_coordinator quiet "$src" "$dst"
  echo "== copying"
  on_coordinator copy "$src" "$dst"

  SWITCHED=yes
  echo "== switching to $dst"
  point_at "$dst"
  NODE="$COORDINATOR" ssh_node "set -e
    sudo install -d -m 700 $MOVED_EXT_DIR
    sudo mv $(dirname "$CONTROL_DB_YML") $MOVED_EXT_DIR/extension-\$(date -u +%Y%m%dT%H%M%SZ)
    sudo docker ps -aq --filter label=com.docker.compose.service=control-db | xargs -r sudo docker rm -f >/dev/null
    sudo systemctl disable --now provisa-control-db-backup.timer"
  start_stack
  verify_signed_in_to "$dst" "$dst"
  echo "== moved: the control DB is $CLOUDSQL_INSTANCE ($dst); control-db's data stays on $COORDINATOR for rollback"
}

# Back to control-db, from the data it held when the move stopped the stack: what was written to
# Cloud SQL since is not carried back, which is why the flag says so.
do_rollback() {
  local dst src moved vm
  dst="$(cloudsql_address)"
  wake
  require_moved "$dst"
  moved="$(NODE="$COORDINATOR" ssh_node "sudo ls -1d $MOVED_EXT_DIR/extension-* 2>/dev/null | tail -1" | tr -d '\r')"
  [ -n "$moved" ] || { echo "no control-db extension kept under $MOVED_EXT_DIR on $COORDINATOR" >&2; exit 1; }
  for vm in $(db_nodes); do
    echo "== stopping provisa on $vm"
    NODE="$vm" ssh_node "sudo systemctl stop provisa"
  done
  NODE="$COORDINATOR" ssh_node "set -e
    sudo mv $moved $(dirname "$CONTROL_DB_YML")
    sudo systemctl enable --now provisa-control-db-backup.timer"
  # The sandbox VM reaches control-db at the coordinator's VPC address, the coordinator by name.
  src="$(node_vpc_address)"
  [ -n "$src" ] || { echo "cannot read $COORDINATOR's VPC address" >&2; exit 1; }
  NODE="$COORDINATOR" set_node_env CONFIG_DB_HOST "$NODE_DB_HOST"
  if sandbox_on_own_vm; then
    NODE="$SANDBOX_NODE" set_node_env CONFIG_DB_HOST "$src"
  fi
  start_stack
  verify_signed_in_to "$NODE_DB_HOST" "$src"
  echo "== rolled back: the control DB is control-db on $COORDINATOR; apply terraform with control_db = \"node\" before the next full boot"
}

case "${1:-}" in
  check) do_check ;;
  move) do_move ;;
  rollback)
    [ "${2:-}" = "--discard-writes-since-move" ] || usage
    do_rollback ;;
  *) usage ;;
esac
