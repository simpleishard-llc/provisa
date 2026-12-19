#!/usr/bin/env bash
# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# REQ-2421: moves cloud.provisa.dev's control-plane database onto its own disk, once. Before the
# move, control-db keeps its data on the coordinator's object-store disk (OLD_DATA), which a
# blue/green release cannot hand to a new instance without the warehouse beside it. After it, the
# data is on terraform's google_compute_disk.control_db (CONTROL_DB_DATA), which moves between
# instances on its own. The runbook is docs/ops/control-db-off-node.md; terraform is applied first,
# which creates and attaches the disk and changes only the startup script the coordinator runs at
# its next full boot.
#
#   scripts/move-control-db.sh disk       # terraform's google_compute_disk.control_db made (only
#                                         # it: a plan that would change anything else is refused)
#                                         # and attached to the coordinator; a disk already made and
#                                         # attached is kept as it is
#   scripts/move-control-db.sh check      # read-only: the disk attached, control-db answering on
#                                         # the object-store disk, the new disk holding no database
#   scripts/move-control-db.sh move       # stop the stack, dump, restore, compare, switch, start
#   scripts/move-control-db.sh rollback --discard-writes-since-move
#                                         # back to the object-store disk, as the move left it
#
# move, in order, changing nothing until each step before it has passed:
#   1. check (above).
#   2. provisa.service stopped on the coordinator and the sandbox VM, control-db alone started
#      again, and no client left on it (the engine shards scale down when the app stops).
#   3. the disk mounted (terraform/gcp-saas/control-db-mount.sh, the startup script's own), and a
#      second PostgreSQL, control-db's image, started on it on the coordinator's loopback.
#   4. the roles (pg_dumpall --globals-only) and every database (pg_dump -Fc) dumped to the
#      object-store disk and copied to the backups bucket under move/, then restored into the new
#      server (pg_restore --exit-on-error, owners and grants kept).
#   5. read back: every table's row count (one statement per table), every schema's object
#      inventory, the extensions and the roles, read on both servers and compared; any difference
#      stops the move.
#   6. switched: the second server removed, the control-db compose from terraform's template (data
#      on the disk) installed, the old one kept for rollback, control-db recreated on the disk, and
#      its max_connections and max_locks_per_transaction no lower than they were on the old disk.
#   7. provisa.service started on both VMs; control-db must run on the disk and the site and the
#      API must answer.
# A failure in 2-5 removes the second server, sets its partial data aside on the disk and starts the
# stack again on the object-store disk, unchanged. control-db's data on the object-store disk is
# left in place: rollback starts it again.
#
# Env overrides (beyond cloud-node-lib.sh's): BACKUP_BUCKET, CLOUD_TF_DIR.

set -Eeuo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STAGE="$(mktemp -d)"
# shellcheck source=scripts/cloud-node-lib.sh
. "$REPO/scripts/cloud-node-lib.sh"

BACKUP_BUCKET="${BACKUP_BUCKET:-$PROJECT-control-db-backups}"
# Where the deployment's terraform is applied from (as scripts/deploy-cloud.sh): its
# terraform.tfvars, state and initialised providers, in the primary checkout. disk plans there.
CLOUD_TF_DIR="${CLOUD_TF_DIR:-$(git -C "$REPO" worktree list --porcelain | sed -n '1s/^worktree //p')/terraform/gcp-saas}"
# Where control-db's data is before the move (the template's volume until REQ-2421).
OLD_DATA="/var/lib/provisa-object-store/control-db"
# On the object-store disk: a dump of every org's schemas does not belong on the boot disk.
MOVE_DIR="/var/lib/provisa-object-store/control-db-move"
# Where the pre-move control-db compose is kept for rollback.
MOVED_EXT_DIR="/root/.provisa/control-db-moved"
KEPT_COMPOSE="$MOVED_EXT_DIR/docker-compose.control-db.yml"
MOUNT_SCRIPT="$REPO/terraform/gcp-saas/control-db-mount.sh"
# The device control-db-mount.sh mounts (terraform's attached_disk device_name).
DEVICE="/dev/disk/by-id/google-$CONTROL_DB_DEVICE"
# The second server listens on the coordinator's loopback only, beside control-db's 5432.
TARGET_PORT=55432

STOPPED=""
TARGET=""
# control-db on the coordinator's VPC address, and the second server on its loopback (do_move).
SRC=""
DST=""
SWITCHED=""
COORDINATOR="$NODE"

usage() {
  echo "usage: $0 disk | check | move | rollback --discard-writes-since-move" >&2
  exit 2
}

# The script the coordinator runs as root, its arguments in order: phase, source and target as
# host:port, the client image, control-db's image, the move directory, the backups bucket,
# provisa.env, the old and the new data directory, the installed control-db compose and the disk's
# device. It reads the sign-in from provisa.env (CONFIG_DB_USER, CONFIG_DB_NAME,
# CONFIG_DB_PASSWORD) and hands it to throwaway client containers on the host network by an env
# file, so the password stands in no command line. control-db is published on the coordinator's VPC
# address (control_db_setup); the second server listens on its loopback.
remote_script() {
  cat <<'REMOTE'
set -euo pipefail
phase="$1" src="$2" dst="$3" image="$4" server_image="$5" move_dir="$6" bucket="$7" env_file="$8"
old_data="$9" new_data="${10}" compose="${11}" device="${12}"
target=provisa-control-db-move-target
val() { sed -n "s/^$1=//p" "$env_file" | tail -1; }
user="$(val CONFIG_DB_USER)" db="$(val CONFIG_DB_NAME)" pw="$(val CONFIG_DB_PASSWORD)"
[ -n "$user" ] && [ -n "$db" ] && [ -n "$pw" ] \
  || { echo "$env_file lacks CONFIG_DB_USER, CONFIG_DB_NAME or CONFIG_DB_PASSWORD" >&2; exit 1; }
install -d -m 700 "$move_dir"
umask 077
printf 'PGUSER=%s\nPGPASSWORD=%s\n' "$user" "$pw" > "$move_dir/pg.env"
trap 'rm -f "$move_dir/pg.env" "$move_dir/target.env"' EXIT
pg() { docker run --rm -i --network host --env-file "$move_dir/pg.env" -v "$move_dir:/work" "$image" "$@"; }
# $1 is host:port.
q() { pg psql -h "${1%:*}" -p "${1##*:}" -d "$2" -XAtq -v ON_ERROR_STOP=1 -F $'\t' -c "$3"; }
# Every table's row count on side $1 (host:port) in database $2, one statement per table ($counts),
# the statements written to $move_dir/$3.
rows() {
  q "$1" "$2" "$counts" > "$move_dir/$3"
  pg psql -h "${1%:*}" -p "${1##*:}" -d "$2" -XAtq -v ON_ERROR_STOP=1 -F $'\t' -f "/work/$3"
}
# The server settings that size its lock table (max_connections x max_locks_per_transaction), on
# side $1, tab-separated.
locks="SELECT current_setting('max_connections'), current_setting('max_locks_per_transaction')"

user_dbs="SELECT datname FROM pg_database WHERE NOT datistemplate AND datname <> 'postgres' ORDER BY 1"
user_rels="FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
  WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname !~ '^pg_toast'"
inventory="SELECT n.nspname, c.relkind, count(*) $user_rels GROUP BY 1, 2 ORDER BY 1, 2"
# One count statement per table, in table order: psql runs each in its own transaction, so no
# statement locks more than one table and its indexes. One statement counting every table locked
# all of them at once, and a target with 6,510 tables ran out of max_locks_per_transaction ("out of
# shared memory") in it.
counts="SELECT format('SELECT %L, count(*) FROM %I.%I;', format('%I.%I', n.nspname, c.relname), n.nspname, c.relname)
  $user_rels AND c.relkind IN ('r', 'p') ORDER BY format('%I.%I', n.nspname, c.relname)"
extensions="SELECT extname FROM pg_extension WHERE extname <> 'plpgsql' ORDER BY 1"
roles="SELECT rolname, rolsuper, rolinherit, rolcreaterole, rolcreatedb, rolcanlogin FROM pg_roles WHERE rolname !~ '^pg_' ORDER BY 1"

# control-db answers from the object-store disk, the new disk is attached and holds no database.
check() {
  q "$src" "$db" "SELECT 1" >/dev/null || { echo "control-db at $src does not answer" >&2; return 1; }
  [ -s "$old_data/PG_VERSION" ] || { echo "$old_data holds no database: control-db is not on the object-store disk" >&2; return 1; }
  grep -qF -- "- $old_data:/var/lib/postgresql/data" "$compose" \
    || { echo "$compose does not keep control-db's data in $old_data" >&2; return 1; }
  [ -e "$device" ] || { echo "$device is not attached: apply terraform first" >&2; return 1; }
  [ ! -e "$new_data/PG_VERSION" ] || { echo "$new_data already holds a database: the move fills an empty disk" >&2; return 1; }
  local tables
  tables="$(q "$src" "$db" "SELECT count(*) $user_rels AND c.relkind IN ('r', 'p')")"
  echo "   control-db: $tables tables in $db, on $old_data"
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

# The second server, control-db's own image, initialised on the new disk with control-db's sign-in.
# Its lock table is control-db's: the same max_connections and max_locks_per_transaction, so a
# restore or a read that control-db can hold the locks of, it can too (PostgreSQL's defaults, 100
# and 64, ran out on 6,510 tables). The disk must have room for every database control-db holds;
# an earlier failed move's data, set aside on it (abandon), is named when it does not.
target_up() {
  local i settings need free
  [ ! -e "$new_data/PG_VERSION" ] || { echo "$new_data already holds a database" >&2; return 1; }
  need="$(q "$src" "$db" "SELECT (sum(pg_database_size(datname)) / 1024)::bigint FROM pg_database WHERE NOT datistemplate AND datname <> 'postgres'")"
  free="$(df -Pk "$(dirname "$new_data")" | awk 'NR == 2 { print $4 }')"
  [[ "$need" =~ ^[0-9]+$ ]] && [[ "$free" =~ ^[0-9]+$ ]] \
    || { echo "cannot compare the disk's free space ('$free' KiB) with control-db's databases ('$need' KiB)" >&2; return 1; }
  if [ "$free" -le "$need" ]; then
    echo "the disk at $(dirname "$new_data") has ${free} KiB free; control-db's databases take ${need} KiB. Set aside there:" >&2
    ls -d "$new_data".* >&2 2>/dev/null || echo "   nothing" >&2
    return 1
  fi
  settings="$(q "$src" "$db" "$locks")"
  install -d -m 700 "$new_data"
  printf 'POSTGRES_USER=%s\nPOSTGRES_PASSWORD=%s\nPOSTGRES_DB=%s\n' "$user" "$pw" "$db" > "$move_dir/target.env"
  docker run -d --name "$target" --network host --env-file "$move_dir/target.env" \
    -v "$new_data:/var/lib/postgresql/data" "$server_image" \
    postgres -c listen_addresses="${dst%:*}" -c port="${dst##*:}" \
    -c max_connections="${settings%%$'\t'*}" -c max_locks_per_transaction="${settings##*$'\t'}" >/dev/null
  for i in $(seq 1 60); do
    if docker exec "$target" pg_isready -h "${dst%:*}" -p "${dst##*:}" -U "$user" -d "$db" >/dev/null 2>&1; then
      echo "   target: answering on $dst, data in $new_data"
      return 0
    fi
    sleep 2
  done
  echo "the target server did not answer on $dst after 120s:" >&2
  docker logs --tail 40 "$target" >&2
  return 1
}

# The target is empty and has every extension the source uses.
check_target() {
  local d ext have
  for d in $(q "$src" "$db" "$user_dbs"); do
    if [ "$d" = "$db" ]; then
      have="$(q "$dst" "$d" "SELECT count(*) $user_rels AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')")"
      [ "$have" = 0 ] || { echo "target database $d is not empty ($have relations)" >&2; return 1; }
    else
      have="$(q "$dst" "$db" "SELECT count(*) FROM pg_database WHERE datname = '$d'")"
      [ "$have" = 0 ] || { echo "target already has database $d" >&2; return 1; }
    fi
    for ext in $(q "$src" "$d" "$extensions"); do
      have="$(q "$dst" "$db" "SELECT count(*) FROM pg_available_extensions WHERE name = '$ext'")"
      [ "$have" = 1 ] || { echo "target does not have extension $ext, which $d uses" >&2; return 1; }
    done
  done
}

copy() {
  local d stamp
  stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  echo "   roles: dumping"
  pg pg_dumpall -h "${src%:*}" -p "${src##*:}" --globals-only -f /work/globals.sql
  gsutil -q cp "$move_dir/globals.sql" "gs://$bucket/move/globals-$stamp.sql"
  # The target's initialisation already made control-db's own user, with the same password.
  grep -vxF "CREATE ROLE $user;" "$move_dir/globals.sql" > "$move_dir/globals.restore.sql"
  echo "   roles: restoring"
  pg psql -h "${dst%:*}" -p "${dst##*:}" -d "$db" -Xq -v ON_ERROR_STOP=1 -f /work/globals.restore.sql
  for d in $(q "$src" "$db" "$user_dbs"); do
    echo "   $d: dumping"
    pg pg_dump -h "${src%:*}" -p "${src##*:}" -d "$d" -Fc -f "/work/$d.dump"
    gsutil -q cp "$move_dir/$d.dump" "gs://$bucket/move/$d-$stamp.dump"
    [ "$d" = "$db" ] || q "$dst" "$db" "CREATE DATABASE \"$d\"" >/dev/null
    echo "   $d: restoring"
    pg pg_restore -h "${dst%:*}" -p "${dst##*:}" -d "$d" --exit-on-error -j 4 "/work/$d.dump"
  done
}

# Read back: the same tables with the same row counts, the same objects per schema, the same
# extensions and the same roles, on both sides.
compare() {
  local d side what bad=""
  for d in $(q "$src" "$db" "$user_dbs"); do
    for what in rows inventory extensions roles; do
      for side in src dst; do
        if [ "$what" = rows ]; then
          rows "${!side}" "$d" "$d.counts.$side.sql" > "$move_dir/$d.$what.$side"
        else
          q "${!side}" "$d" "${!what}" > "$move_dir/$d.$what.$side"
        fi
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

target_down() {
  if [ -n "$(docker ps -aq --filter "name=^$target\$")" ]; then
    docker rm -f "$target" >/dev/null
  fi
}

case "$phase" in
  check) check ;;
  quiet) quiet ;;
  target-up) target_up ;;
  # One after another, never joined by &&: bash ignores set -e inside a function called on the left
  # of one, so a failed restore would run on into the comparison.
  copy)
    check_target
    copy
    compare ;;
  target-down) target_down ;;
  # control-db's lock table settings ($locks), read from the source address.
  locks) q "$src" "$db" "$locks" ;;
  # A failed move: the target removed and what it wrote set aside, so check passes on the next try.
  abandon)
    target_down
    if [ -e "$new_data" ]; then
      mv "$new_data" "$new_data.failed-$(date -u +%Y%m%dT%H%M%SZ)"
    fi ;;
  *) echo "unknown phase $phase" >&2; exit 2 ;;
esac
REMOTE
}

# Runs remote_script's phase $1 on the coordinator against control-db at $2 and the target at $3.
on_coordinator() {
  local b64 server_image
  b64="$(remote_script | base64 | tr -d '\n')"
  server_image="$(sed -n 's/^    image: //p' "$REPO/$CONTROL_DB_TEMPLATE" | head -1)"
  [ -n "$server_image" ] || { echo "no control-db image in $CONTROL_DB_TEMPLATE" >&2; exit 1; }
  NODE="$COORDINATOR" ssh_node "set -e
    echo $b64 | base64 -d > /tmp/provisa-move-control-db.sh
    sudo bash /tmp/provisa-move-control-db.sh $1 $2 $3 $SQL_IMAGE $server_image $MOVE_DIR $BACKUP_BUCKET $ENV_FILE $OLD_DATA $CONTROL_DB_DATA $CONTROL_DB_YML $DEVICE"
}

# The VMs the control DB serves: the coordinator, and the sandbox VM when it has one of its own.
db_nodes() {
  if sandbox_on_own_vm; then echo "$COORDINATOR $SANDBOX_NODE"; else echo "$COORDINATOR"; fi
}

stop_stack() {
  local vm
  for vm in $(db_nodes); do
    echo "== stopping provisa on $vm"
    NODE="$vm" ssh_node "sudo systemctl stop provisa"
  done
}

start_stack() {
  local vm
  for vm in $(db_nodes); do
    echo "== starting provisa on $vm"
    NODE="$vm" ssh_node "sudo systemctl start provisa"
  done
}

# A failure after the stack stopped and before the switch: the target is removed, its data set
# aside, and the stack runs again on the object-store disk.
on_exit() {
  local code=$?
  release_awake
  if [ "$code" != 0 ] && [ -n "$STOPPED" ] && [ -z "$SWITCHED" ]; then
    echo "== the move failed before the switch; starting the stack again on $OLD_DATA" >&2
    if [ -n "$TARGET" ]; then
      on_coordinator abandon "$SRC" "$DST" \
        || echo "could not remove the target server: docker rm -f provisa-control-db-move-target on $COORDINATOR by hand" >&2
    fi
    start_stack || echo "could not start the stack again: start provisa.service on $(db_nodes) by hand" >&2
  fi
  rm -rf "$STAGE"
  exit "$code"
}
trap on_exit EXIT

# The disk terraform made is attached to the coordinator.
require_attached() {
  local users
  users="$(gce_zonal disks describe "$CONTROL_DB_DISK" --format='value(users)')" \
    || { echo "cannot describe $CONTROL_DB_DISK: apply terraform first" >&2; exit 1; }
  case "$users" in
    */instances/"$COORDINATOR") ;;
    *) echo "$CONTROL_DB_DISK is not attached to $COORDINATOR (users: ${users:-none})" >&2; exit 1 ;;
  esac
}

# control-db on the coordinator runs with its data in $1.
require_control_db_data() {
  local source
  source="$(NODE="$COORDINATOR" ssh_node "sudo docker inspect -f '{{range .Mounts}}{{if eq .Destination \"/var/lib/postgresql/data\"}}{{.Source}}{{end}}{{end}}' \$(sudo docker ps -q --filter label=com.docker.compose.service=control-db)" | tr -d '\r')"
  [ "$source" = "$1" ] || { echo "control-db on $COORDINATOR keeps its data in '${source:-nothing}', not $1" >&2; exit 1; }
  echo "== control-db on $COORDINATOR runs on $1"
}

# yes or no: the pre-move compose is kept on the coordinator (a move not yet final).
kept_compose() {
  NODE="$COORDINATOR" ssh_node "if sudo test -s $KEPT_COMPOSE; then echo yes; else echo no; fi" | tr -d '\r'
}

wake() {
  # shellcheck disable=SC2046  # the VM names, each its own argument
  wake_and_hold $(db_nodes)
}

# control-db's lock table on the coordinator: max_connections and max_locks_per_transaction,
# tab-separated, read at $SRC.
lock_settings() {
  on_coordinator locks "$SRC" "$DST" | tr -d '\r'
}

# control-db's lock table now ($2) holds what it held before the move ($1): neither setting lower.
# A restore or a dump of every org's schemas takes a lock on each of their tables at once.
require_lock_settings() {
  local before="$1" now="$2" v
  for v in "${before%%$'\t'*}" "${before##*$'\t'}" "${now%%$'\t'*}" "${now##*$'\t'}"; do
    [[ "$v" =~ ^[0-9]+$ ]] || { echo "cannot read control-db's lock settings (before: '$before', now: '$now')" >&2; exit 1; }
  done
  if [ "${now%%$'\t'*}" -lt "${before%%$'\t'*}" ] || [ "${now##*$'\t'}" -lt "${before##*$'\t'}" ]; then
    echo "control-db on $CONTROL_DB_DATA runs with max_connections, max_locks_per_transaction = ${now/$'\t'/, }, lower than ${before/$'\t'/, } on $OLD_DATA: raise them in $CONTROL_DB_TEMPLATE, then rollback --discard-writes-since-move (nothing was written: the stack is stopped) and move again" >&2
    exit 1
  fi
  echo "== control-db's lock table: max_connections, max_locks_per_transaction = ${now/$'\t'/, }"
}

# The control DB's disk, terraform's google_compute_disk.control_db, made by a plan of that resource
# alone (tf_apply refuses one that would change anything else, and every terraform failure stops
# here) and attached to the coordinator under the device name control-db-mount.sh mounts. A disk
# terraform already made is a no-op plan; one already on the coordinator stays; one on any other
# instance is refused. terraform never attaches it: the coordinator ignores changes to its attached
# disks (main.tf).
do_disk() {
  local user
  wake
  echo "== control-db disk: $CONTROL_DB_DISK (google_compute_disk.control_db)"
  tf_apply '^google_compute_disk\.control_db create$' google_compute_disk.control_db
  user="$(disk_user "$CONTROL_DB_DISK")"
  case "$user" in
    "$COORDINATOR") echo "   $CONTROL_DB_DISK is attached to $COORDINATOR" ;;
    "")
      gce_zonal instances attach-disk "$COORDINATOR" --disk "$CONTROL_DB_DISK" --device-name "$CONTROL_DB_DEVICE"
      echo "   $CONTROL_DB_DISK attached to $COORDINATOR as $CONTROL_DB_DEVICE" ;;
    *) echo "$CONTROL_DB_DISK is attached to $user, not $COORDINATOR" >&2; exit 1 ;;
  esac
}

do_check() {
  local src
  wake
  require_attached
  src="$(node_vpc_address)"
  [ -n "$src" ] || { echo "cannot read $COORDINATOR's VPC address" >&2; exit 1; }
  echo "== check: control-db on $COORDINATOR ($OLD_DATA) -> $CONTROL_DB_DISK ($CONTROL_DB_DATA)"
  on_coordinator check "$src:5432" "127.0.0.1:$TARGET_PORT"
}

do_move() {
  local src dst locks now
  wake
  require_attached
  src="$(node_vpc_address)"
  [ -n "$src" ] || { echo "cannot read $COORDINATOR's VPC address" >&2; exit 1; }
  src="$src:5432"
  dst="127.0.0.1:$TARGET_PORT"
  SRC="$src" DST="$dst"
  case "$(kept_compose)" in
    no) ;;
    yes) echo "$KEPT_COMPOSE is there from an earlier move: roll back, or remove it once that move is final" >&2; exit 1 ;;
    *) echo "cannot tell whether $KEPT_COMPOSE is on $COORDINATOR" >&2; exit 1 ;;
  esac
  echo "== check: control-db on $COORDINATOR ($OLD_DATA) -> $CONTROL_DB_DISK ($CONTROL_DB_DATA)"
  on_coordinator check "$src" "$dst"
  locks="$(lock_settings)"
  require_lock_settings "$locks" "$locks"

  STOPPED=yes
  stop_stack
  NODE="$COORDINATOR" recreate_control_db
  on_coordinator quiet "$src" "$dst"
  echo "== mounting $CONTROL_DB_DISK"
  NODE="$COORDINATOR" scp_node "$MOUNT_SCRIPT" /tmp/provisa-control-db-mount.sh
  NODE="$COORDINATOR" ssh_node "sudo bash /tmp/provisa-control-db-mount.sh"
  TARGET=yes
  on_coordinator target-up "$src" "$dst"
  echo "== copying"
  on_coordinator copy "$src" "$dst"
  on_coordinator target-down "$src" "$dst"

  echo "== switching control-db to $CONTROL_DB_DATA"
  render_control_db_compose "$STAGE/docker-compose.control-db.yml"
  grep -qF -- "- $CONTROL_DB_DATA:/var/lib/postgresql/data" "$STAGE/docker-compose.control-db.yml" \
    || { echo "$CONTROL_DB_TEMPLATE does not keep control-db's data in $CONTROL_DB_DATA" >&2; exit 1; }
  NODE="$COORDINATOR" scp_node "$STAGE/docker-compose.control-db.yml" /tmp/docker-compose.control-db.yml
  SWITCHED=yes
  NODE="$COORDINATOR" ssh_node "set -e
    sudo install -d -m 700 $MOVED_EXT_DIR
    sudo cp $CONTROL_DB_YML $KEPT_COMPOSE
    sudo cp /tmp/docker-compose.control-db.yml $CONTROL_DB_YML"
  NODE="$COORDINATOR" recreate_control_db
  require_control_db_data "$CONTROL_DB_DATA"
  now="$(lock_settings)"
  require_lock_settings "$locks" "$now"
  start_stack
  verify
  verify_api
  echo "== moved: control-db runs on $CONTROL_DB_DISK; its old data stays in $OLD_DATA for rollback"
}

# Back to the object-store disk, from the data it held when the move stopped the stack: what was
# written on the disk since is not carried back, which is why the flag says so. The disk's data is
# set aside, not deleted, and the coordinator's next full boot refuses (control_db_setup) until the
# move is run again.
do_rollback() {
  wake
  case "$(kept_compose)" in
    yes) ;;
    no) echo "no control-db compose kept at $KEPT_COMPOSE on $COORDINATOR: nothing to roll back to" >&2; exit 1 ;;
    *) echo "cannot tell whether $KEPT_COMPOSE is on $COORDINATOR" >&2; exit 1 ;;
  esac
  require_control_db_data "$CONTROL_DB_DATA"
  stop_stack
  NODE="$COORDINATOR" ssh_node "set -e
    stamp=\$(date -u +%Y%m%dT%H%M%SZ)
    sudo cp $KEPT_COMPOSE $CONTROL_DB_YML
    sudo mv $KEPT_COMPOSE $KEPT_COMPOSE.rolled-back-\$stamp
    sudo mv $CONTROL_DB_DATA $CONTROL_DB_DATA.rolled-back-\$stamp"
  NODE="$COORDINATOR" recreate_control_db
  require_control_db_data "$OLD_DATA"
  start_stack
  verify
  verify_api
  echo "== rolled back: control-db runs on $OLD_DATA; run move again before the coordinator's next full boot"
}

case "${1:-}" in
  disk) do_disk ;;
  check) do_check ;;
  move) do_move ;;
  rollback)
    [ "${2:-}" = "--discard-writes-since-move" ] || usage
    do_rollback ;;
  *) usage ;;
esac
