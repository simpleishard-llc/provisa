#!/usr/bin/env bash
# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# The cloud.provisa.dev node, for scripts/deploy-cloud.sh: its source hot-patch between releases,
# and its release arms (REQ-2421: a release blue/green on new instances, docs/ops/release-deploy.md).
# Sourced, never executed. The caller sets REPO (the checkout) and STAGE
# (a scratch directory it removes on exit) before sourcing, and `set -euo pipefail` itself.
#
# Env overrides: NODE, ZONE, PROJECT, CONTAINERS, SITE, SQL_IMAGE, API_CONTAINER, SANDBOX_NODE.

NODE="${NODE:-provisa-saas-coordinator}"
ZONE="${ZONE:-us-central1-a}"
PROJECT="${PROJECT:-provisa-test-473}"
CONTAINERS="${CONTAINERS:-compose-provisa-1 compose-provisa-ui-1 compose-provisa-sandbox-1}"
SITE="${SITE:-https://cloud.provisa.dev}"
# The control plane is the control-db service on the coordinator (terraform/gcp-saas/main.tf,
# control_db_setup). No app container is a psql client, so SQL runs in a throwaway container joined
# to the app's own network, which is the network control-db answers on.
SQL_IMAGE="${SQL_IMAGE:-postgres:16}"
API_CONTAINER="${API_CONTAINER:-compose-provisa-1}"

ssh_node() { remote_retry "ssh $NODE" gcloud compute ssh "$NODE" --zone "$ZONE" --project "$PROJECT" --ssh-flag="-o ConnectTimeout=20" --ssh-flag="-o ServerAliveInterval=15" --ssh-flag="-o ServerAliveCountMax=3" --command "$1"; }
# scp's options go by --scp-flag: `gcloud compute scp` hands an --ssh-flag to scp as it is, which
# refuses it as an illegal option.
scp_node() { remote_retry "scp to $NODE" gcloud compute scp --scp-flag="-o ConnectTimeout=20" --scp-flag="-o ServerAliveInterval=15" --scp-flag="-o ServerAliveCountMax=3" "$1" "$NODE:$2" --zone "$ZONE" --project "$PROJECT"; }

# A remote call that failed before it reached the node, retried: on a slow network the 518 patch
# deploy of 2026-12-18 ended on an IAP ssh that never connected (exit 255) and on a gcloud API call
# that timed out (ReadTimeout), each after ~20 minutes of builds and pushes. Only a failure that
# says the command never ran is retried: gcloud's ReadTimeout (its API call, before any ssh), and an
# ssh exit 255 whose error is the connection's own (refused, timed out, closed during the key
# exchange, IAP 4003/4033). A session that dropped part way (client_loop, "closed by remote host",
# "server not responding") may have run its command, and is not run again. Each failed attempt is
# printed with its count, the last one too; nothing is retried silently. REMOTE_STDIN, when set,
# names the file each attempt reads its standard input from: set_node_env's value, and every file a
# node is sent to run (run_sql). One put in the command is a single argument of the node's shell,
# which takes 128 KiB.
REMOTE_ATTEMPTS="${REMOTE_ATTEMPTS:-4}"
REMOTE_RETRY_WAIT="${REMOTE_RETRY_WAIT:-10}"

# Whether the failure with exit status $1 and the error text in file $2 is one remote_retry retries.
transient_remote_error() {
  grep -qE 'ReadTimeout|Read timed out' "$2" && return 0
  [ "$1" = 255 ] || return 1
  grep -qE 'client_loop|closed by remote host|server not responding' "$2" && return 1
  grep -qE "Connection timed out|Operation timed out|Connection refused|Connection closed by|kex_exchange_identification|banner exchange|No route to host|failed to connect to backend|\[4003|\[4033" "$2"
}

# Runs "$@" (labelled $1 in what it prints) until it succeeds, fails for good, or has failed
# REMOTE_ATTEMPTS times with a transient_remote_error; returns the last attempt's status. Its error
# output is passed on after each attempt.
remote_retry() {
  local label="$1" attempt=1 status errfile wait
  shift
  errfile="$(mktemp)"
  while :; do
    status=0
    if [ -n "${REMOTE_STDIN:-}" ]; then
      "$@" <"$REMOTE_STDIN" 2>"$errfile" || status=$?
    else
      "$@" 2>"$errfile" || status=$?
    fi
    cat "$errfile" >&2
    if [ "$status" = 0 ] || ! transient_remote_error "$status" "$errfile"; then
      rm -f "$errfile"
      return "$status"
    fi
    if [ "$attempt" -ge "$REMOTE_ATTEMPTS" ]; then
      # A caller that retries itself (wake_vm's ssh wait, REMOTE_ATTEMPTS=1) prints its own count.
      [ "$REMOTE_ATTEMPTS" = 1 ] \
        || echo "remote: $label: attempt $attempt of $REMOTE_ATTEMPTS failed (exit $status); giving up" >&2
      rm -f "$errfile"
      return "$status"
    fi
    wait=$((REMOTE_RETRY_WAIT * attempt))
    echo "remote: $label: attempt $attempt of $REMOTE_ATTEMPTS failed (exit $status, the call never reached the node); retrying in ${wait}s" >&2
    sleep "$wait"
    attempt=$((attempt + 1))
  done
}

# A step that changes what the stack is created from (a compose file, provisa.env, the image) does
# not recreate the stack itself: it records that $NODE's stack must be recreated, and the arm's one
# restart (deploy-cloud.sh restart) recreates it once, after every package, plugin, dependency and
# config push. A step that recreated as it went started the sandbox VM's new compose on the code
# from before it (2026-12-01: `provisa.sandbox_supervisor` not importable, the container
# restart-looped and provisa.service failed). $1, when given, is a check the restart runs once the
# stack is recreated. A release's new pair is recreated by its configure step itself
# (deploy-cloud.sh release_configure).
RECREATE=""
RECREATE_CHECKS=""
request_recreate() {
  RECREATE="$NODE"
  [ -z "${1:-}" ] || RECREATE_CHECKS="$RECREATE_CHECKS $1"
}

# The engine contract this node must satisfy before anything is pushed. The control plane runs no
# engine locally: provisioner_settings() (provisa/federation/k8s_provisioner.py:124-141) raises
# unless every one of these is set, provisioning_available() then reports false, and the node
# silently degrades to "routes to an engine somebody else operates" — i.e. no engine at all. Read
# from the RUNNING container, not from provisa.env: the container's environment is what the code
# sees, and a provisa.env edit that was never applied by a stack recreate is exactly the gap this
# is here to catch. PROVISA_ENGINE_SHARD is separate from the provisioner settings —
# engine_wake.boot_shard() (provisa/federation/engine_wake.py:86) raises without it, so boot dies
# after the app is already listening.
ENGINE_KEYS="PROVISA_ENGINE_CLUSTER_PROJECT PROVISA_ENGINE_CLUSTER_LOCATION \
PROVISA_ENGINE_CLUSTER_NAME PROVISA_ENGINE_CLUSTER_ZONE PROVISA_ENGINE_IMAGE \
PROVISA_ZAYCHIK_IMAGE PROVISA_ENGINE_SHARD"

# The SaaS node runs Trino — terraform/gcp-saas pins it and nothing else is supported here, so the
# engine is asserted rather than discovered. Reading the pin and keeping the shipped value when it
# came back empty is what once put duckdb on the node: a regenerated provisa.env dropped
# PROVISA_ENGINE, the read returned nothing, and the deploy quietly shipped the desktop default.
ENGINE_PIN="trino"

preflight_engine() {
  echo "== engine preflight"
  local env_dump running missing=""
  env_dump="$(ssh_node "sudo docker inspect $API_CONTAINER --format '{{range .Config.Env}}{{println .}}{{end}}' | grep -E '^(PROVISA_ENGINE|PROVISA_ZAYCHIK)' || true" | tr -d '\r')"
  running="$(printf '%s\n' "$env_dump" | sed -n 's/^PROVISA_ENGINE=//p')"
  if [ "$running" != "$ENGINE_PIN" ]; then
    echo "$API_CONTAINER runs PROVISA_ENGINE='${running:-<unset>}', expected '$ENGINE_PIN'." >&2
    echo "Fix the node's /root/.provisa/provisa.env and recreate the containers, then re-run." >&2
    exit 1
  fi
  for k in $ENGINE_KEYS; do
    grep -q "^$k=." <<<"$env_dump" || missing="$missing $k"
  done
  if [ -n "$missing" ]; then
    echo "$API_CONTAINER is missing engine settings:$missing" >&2
    echo "Without them the control plane provisions no shard and every query fails." >&2
    exit 1
  fi
  printf '%s\n' "$env_dump" \
    | grep -E '^(PROVISA_ENGINE|PROVISA_ENGINE_SHARD|PROVISA_ENGINE_IMAGE|PROVISA_ZAYCHIK_IMAGE|PROVISA_ENGINE_CLUSTER_NAME|PROVISA_ENGINE_CLUSTER_MODE)=' \
    | sed 's/^/   /'
}

# REQ-1455/REQ-1514, REQ-1562: on a HOSTED node the plan catalog is the first thing the signup page
# asks for, and the plugin raises rather than inventing a Stripe price id, so a node missing these
# answers GET /billing/catalog with a 500 and "Get started" cannot create an organization. The
# price ids ARE the billing configuration -- there is no default to fall back to -- so the deploy
# asserts them the way it asserts the engine pin, from the RUNNING container. Each plan has two
# prices on its one subscription: its active hour and its data transfer.
COMMERCE_KEYS="STRIPE_PRICE_STARTER STRIPE_PRICE_PRO_S STRIPE_PRICE_PRO_M STRIPE_PRICE_PRO_L \
STRIPE_PRICE_EGRESS_STARTER STRIPE_PRICE_EGRESS_PRO_S \
STRIPE_PRICE_EGRESS_PRO_M STRIPE_PRICE_EGRESS_PRO_L \
STRIPE_WEBHOOK_SECRET"
# REQ-1564: STRIPE_MODE picks the credentials. Every one of them is carried to the node; which pair
# is asserted is the mode's (commerce_mode_keys).
COMMERCE_CREDENTIAL_KEYS="STRIPE_MODE STRIPE_SECRET_KEY STRIPE_PUBLISHABLE_KEY \
STRIPE_TEST_SECRET_KEY STRIPE_TEST_PUBLISHABLE_KEY"

# REQ-1564: the secret and publishable key STRIPE_MODE selects, from a `printenv` dump. The plugin
# reads "test" (any case, surrounding space ignored) as the sandbox and anything else, unset
# included, as live; this reads the mode the same way.
commerce_mode_keys() {
  local mode
  mode="$(printf '%s\n' "$1" | sed -n 's/^STRIPE_MODE=//p' | tr -d ' \r' | tr '[:upper:]' '[:lower:]')"
  if [ "$mode" = "test" ]; then
    echo "STRIPE_TEST_SECRET_KEY STRIPE_TEST_PUBLISHABLE_KEY"
  else
    echo "STRIPE_SECRET_KEY STRIPE_PUBLISHABLE_KEY"
  fi
}

# REQ-1455/REQ-1514 continued: provisa.env is the systemd EnvironmentFile first-launch.sh writes
# ONCE, at first boot (ENV_FILE's own comment) -- but the GCE instance metadata startup-script
# re-runs that ENTIRE first-boot install on every instance START, not just true first boot (this
# node scales to zero on idle and wakes on the next hit), and that startup-script's own exported
# env only covers the engine/auth/mail keys it was written with. Any key added to this deploy
# AFTER a node's first boot -- exactly what the billing settings are -- gets silently regenerated
# away every time the node idle-stops and restarts, so a preflight that only ASSERTS (and tells a
# human to SSH in and fix it) turns into repeat manual surgery on every cold start. Verified live
# 2026-09-17: a value set by hand via set_node_env was gone after the very next idle-stop/restart
# cycle, mid-deploy. Self-heal from the repo .env instead, the same shape push_mail_env already
# uses for PROVISA_EMAIL_API_KEY -- this is the fix, not a workaround: preflight_commerce below
# stays a hard gate for the case this truly can't heal (the value is missing from .env too).
# The deployment's own .env: the repo .env of the PRIMARY checkout, the checkout the deployment is
# applied from (a release reads and applies its terraform state there too, CLOUD_TF_DIR). Not
# $REPO/.env: a deploy run from a job worktree has a checkout with no .env at all. REPO_ENV
# overrides it.
REPO_ENV="${REPO_ENV:-$(git -C "$REPO" worktree list --porcelain | sed -n '1s/^worktree //p')/.env}"

# The private plugin (provisa_commercial) every deploy carries, from the primary checkout as REPO_ENV
# is: a job worktree has no .claude, and a deploy from one dropped the plugin from the node, sign-up
# and billing with it, and reported success. COMMERCIAL_DIR overrides it.
COMMERCIAL_DIR="${COMMERCIAL_DIR:-$(git -C "$REPO" worktree list --porcelain | sed -n '1s/^worktree //p')/.claude/commercial}"

# The last value $REPO_ENV gives key $1, empty when it names none. A missing file is refused by
# name: it is the only source of the value, and a read of a missing file under pipefail ended the
# 513 release deploy with status 1 and no message.
repo_env_value() {
  [ -f "$REPO_ENV" ] || {
    echo "$1 is not set on the node and $REPO_ENV, the only source of it, does not exist (REPO_ENV)" >&2
    return 1
  }
  sed -n "s/^$1=//p" "$REPO_ENV" | tail -1
}

# The commerce keys push_commerce_env will write: those the running container lacks and $REPO_ENV
# names. Read-only, so that preflight_commerce can judge them before anything is written.
# COMMERCE_HOLD, when a release's configure step sets it, names keys left out (deploy-cloud.sh
# release_configure).
COMMERCE_FILL=""
plan_commerce_env() {
  local env_dump k want
  COMMERCE_FILL=""
  env_dump="$(ssh_node "sudo docker exec $API_CONTAINER printenv | grep -E '^STRIPE_' || true" | tr -d '\r')"
  for k in $COMMERCE_KEYS $COMMERCE_CREDENTIAL_KEYS; do
    [[ " ${COMMERCE_HOLD:-} " != *" $k "* ]] || continue
    grep -Eq "^$k=.*[^[:space:]]" <<<"$env_dump" && continue
    want="$(repo_env_value "$k")"
    [ -z "$want" ] || COMMERCE_FILL="$COMMERCE_FILL $k"
  done
}

push_commerce_env() {
  echo "== commerce env"
  local k want
  plan_commerce_env
  for k in $COMMERCE_FILL; do
    want="$(repo_env_value "$k")"
    echo "== commerce env: $k -> <set>"
    set_node_env "$k" "$want"
  done
  if [ -n "$COMMERCE_FILL" ]; then
    echo "== commerce env: set; the stack is recreated at the restart"
    request_recreate
  else
    echo "== commerce env: up to date"
  fi
}

# REQ-2424: the commerce keys whose value in $REPO_ENV differs from the running container's, the
# ones push_commerce_replace writes. push_commerce_env fills only the keys the container lacks, so
# a Stripe account move (new prices, keys, webhook secret, mode in .env) reached no node; this is
# the read that does. A key $REPO_ENV does not name is left as the node has it: the .env holds only
# the pair its mode uses, and a key it lacks is not a value to blank. Read-only; nothing printed.
# COMMERCE_REPLACE_NEW: those of them the container lacks or holds blank.
COMMERCE_REPLACE="" COMMERCE_REPLACE_NEW=""
plan_commerce_replace() {
  local env_dump k want have
  COMMERCE_REPLACE="" COMMERCE_REPLACE_NEW=""
  env_dump="$(ssh_node "sudo docker exec $API_CONTAINER printenv | grep -E '^STRIPE_' || true" | tr -d '\r')"
  for k in $COMMERCE_KEYS $COMMERCE_CREDENTIAL_KEYS; do
    want="$(repo_env_value "$k")"
    [ -n "$want" ] || continue
    have="$(sed -n "s/^$k=//p" <<<"$env_dump" | tail -1)"
    [ "$have" != "$want" ] || continue
    COMMERCE_REPLACE="$COMMERCE_REPLACE $k"
    grep -Eq "^$k=.*[^[:space:]]" <<<"$env_dump" || COMMERCE_REPLACE_NEW="$COMMERCE_REPLACE_NEW $k"
  done
}

# REQ-2424: each STRIPE_ value of $REPO_ENV that the running container does not hold is written to
# the node's provisa.env (set_node_env: the value on ssh stdin) and the stack recreated at the
# restart. Names are printed, each as "set" (the container lacked it) or "changed"; values never.
push_commerce_replace() {
  echo "== commerce replace (from $REPO_ENV)"
  local k how want
  plan_commerce_replace
  if [ -z "$COMMERCE_REPLACE" ]; then
    echo "== commerce replace: every STRIPE_ value $REPO_ENV names is the one $NODE runs"
    return 0
  fi
  for k in $COMMERCE_REPLACE; do
    how=changed
    case " $COMMERCE_REPLACE_NEW " in *" $k "*) how=set ;; esac
    echo "   $k: $how"
    want="$(repo_env_value "$k")"
    set_node_env "$k" "$want"
  done
  echo "== commerce replace: written; the stack is recreated at the restart"
  request_recreate
}

# REQ-1562, REQ-1564: the eight price ids, the webhook secret, and the secret and publishable key
# the mode selects, in the environment the API container is to run with. Each script that sources
# this defines commerce_env, which prints that environment's STRIPE_ settings one KEY=value per
# line: deploy-cloud.sh the values the compose it installs will hand the recreated container,
# BEFORE anything is pushed, so a node that cannot bill is refused before it changes;
# a release's configure step the running container's, once its recreate has brought it up.
# A blank value is a missing value: compose forwards every declared variable, so an unset key
# reaches the container as "" and the plugin would refuse it on first use. The publishable key is
# asserted with the secret one because the embedded checkout cannot mount without it. Names and
# "<set>" are printed; values never are.
preflight_commerce() {
  echo "== commerce preflight"
  local env_dump missing="" k
  env_dump="$(commerce_env)"
  for k in $COMMERCE_KEYS; do
    grep -Eq "^$k=.*[^[:space:]]" <<<"$env_dump" || missing="$missing $k"
  done
  local mode
  mode="$(printf '%s\n' "$env_dump" | sed -n 's/^STRIPE_MODE=//p' | tr -d ' \r')"
  for k in $(commerce_mode_keys "$env_dump"); do
    grep -Eq "^$k=.*[^[:space:]]" <<<"$env_dump" \
      || missing="$missing $k(STRIPE_MODE=${mode:-<unset>})"
  done
  if [ -n "$missing" ]; then
    echo "$API_CONTAINER would be missing commerce settings:$missing" >&2
    echo "Without them /billing/catalog 500s and nobody can sign up." >&2
    echo "Add them to the node's /root/.provisa/provisa.env and re-run; nothing was changed by this check." >&2
    exit 1
  fi
  printf '%s\n' "$env_dump" | grep -E '^STRIPE_[A-Z_]*=.*[^[:space:]]' \
    | sed -n 's/^\(STRIPE_[A-Z_]*\)=.*/   \1=<set>/p'
}

# The running API container's STRIPE_ settings: commerce_env's for a release's new pair
# (deploy-cloud.sh stage_commerce_compose running).
running_commerce_env() {
  ssh_node "sudo docker exec $API_CONTAINER printenv | grep -E '^STRIPE_' || true" | tr -d '\r'
}

# REQ-1276/REQ-1348: the base domain org subdomains live under. The control plane is
# cloud.<base>, so it is $SITE's host without its `cloud.` label: cloud.provisa.dev declares
# provisa.dev. Every process that reads an org from a Host reads it under this value, as
# VITE_ORG_BASE_DOMAIN: the UI's build and its /deployment-config.js, and the API containers
# (provisa/security/sni.py org_from_host). Unset, no host names an org, so a deploy without it
# would leave every org subdomain unaddressable.
org_base_domain() {
  local base="${SITE#https://cloud.}"
  case "$base" in
    ""|*/*|*:*) echo "SITE=$SITE is not https://cloud.<base domain>; cannot declare the base domain" >&2; exit 1 ;;
  esac
  printf '%s\n' "$base"
}

# Refuses a deploy that would take the private plugin off a node that runs it: without this, one whose
# COMMERCIAL_DIR holds none removed sign-up and billing and passed (no verify asks for it then).
# The running container is asked, and an answer that is neither is refused too.
preflight_plugin() {
  if [ -f "$COMMERCIAL_DIR/deploy-plugin.sh" ]; then
    echo "== private plugin: $COMMERCIAL_DIR"
    return 0
  fi
  local runs
  runs="$(ssh_node "sudo docker exec $API_CONTAINER sh -c 'if [ -d /app/provisa_commercial ]; then echo yes; else echo no; fi'" | tr -d '\r')" || runs=""
  case "$runs" in
    no) echo "== private plugin: none here and none on $NODE" ;;
    yes)
      echo "$NODE runs provisa_commercial and this deploy carries none ($COMMERCIAL_DIR has no deploy-plugin.sh):" >&2
      echo "sign-up and billing would be gone. Set COMMERCIAL_DIR to the plugin's checkout and re-run." >&2
      exit 1 ;;
    *)
      echo "no plugin at $COMMERCIAL_DIR, and $API_CONTAINER on $NODE does not say whether it runs one." >&2
      echo "Set COMMERCIAL_DIR to the plugin's checkout and re-run." >&2
      exit 1 ;;
  esac
}

# The private plugin on a release slot (REQ-1473: provisa.core.commerce is the one seam it binds
# to, and every hook there no-ops when the import fails). A release slot runs its image's own code
# and no overlay, so the plugin is a host tree of its own, mounted at /app/provisa_commercial by an
# extension compose the launcher reads (scripts/provisa: extensions/*/docker-compose.*.yml). Copied
# into the containers, as it was, it was gone at the next recreate: 519 stopped at verify_commerce
# after release_site_env's. A later source deploy's overlay mounts its own tree at the same target
# and wins it: compose merges a service's volumes by target, the later file's kept, and overlay/
# sorts after commercial/.
PLUGIN_HOST_DIR="/root/.provisa/commercial"
PLUGIN_EXT="/root/.provisa/extensions/commercial/docker-compose.commercial.yml"

# One digest of the checkout's plugin tree, compiled files aside: the node records it beside the
# tree it unpacked (push_plugin_mount).
plugin_tree_digest() {
  python3 - "$COMMERCIAL_DIR/provisa_commercial" <<'PY'
import hashlib
import os
import sys

root = sys.argv[1]
paths = []
for here, dirs, files in os.walk(root):
    dirs[:] = [d for d in dirs if d != "__pycache__"]
    paths += [os.path.join(here, f) for f in files if not f.endswith(".pyc")]
digest = hashlib.sha256()
for path in sorted(paths):
    digest.update(os.path.relpath(path, root).encode() + b"\0")
    with open(path, "rb") as fh:
        digest.update(fh.read())
    digest.update(b"\0")
print(digest.hexdigest())
PY
}

# Writes $STAGE/docker-compose.commercial.yml: the plugin's mount on each service this node runs
# (node_containers, compose-<service>-1), the ones the plugin was copied into. A service the node's
# compose lacks is never named: an extension that names one stops the stack.
render_plugin_mount() {
  local c
  {
    echo "# Installed by scripts/deploy-cloud.sh: the private plugin, on the host disk, so that a"
    echo "# container recreate does not drop it."
    echo "services:"
    for c in $(node_containers); do
      c="${c#compose-}"
      printf '  %s:\n    volumes:\n      - %s/provisa_commercial:/app/provisa_commercial\n' \
        "${c%-1}" "$PLUGIN_HOST_DIR"
    done
  } > "$STAGE/docker-compose.commercial.yml"
}

# The checkout's plugin tree and its mount on $NODE, each replaced whole when it is not what the
# node has; PLUGIN_MOUNT_CHANGED says whether it was, for the caller to recreate the stack that
# mounts it. Nothing for a checkout without the plugin: preflight_plugin has refused that on a node
# that runs one.
# shellcheck disable=SC2034  # read by the scripts that source this library
PLUGIN_MOUNT_CHANGED=""
push_plugin_mount() {
  PLUGIN_MOUNT_CHANGED=""
  if [ ! -f "$COMMERCIAL_DIR/deploy-plugin.sh" ]; then
    echo "== no private plugins at $COMMERCIAL_DIR; the node deploys without them"
    return 0
  fi
  render_plugin_mount
  local digest have
  digest="$(plugin_tree_digest)"
  # A node without the mount is the case this installs: a missing file is a probe result, not an
  # abort.
  have="$(ssh_node "sudo cat $PLUGIN_HOST_DIR/.digest $PLUGIN_EXT 2>/dev/null" | tr -d '\r')" || have=""
  if [ "$have" = "$(printf '%s\n' "$digest"; cat "$STAGE/docker-compose.commercial.yml")" ]; then
    echo "== private plugin: mounted on $NODE, up to date"
    return 0
  fi
  tar czf "$STAGE/commercial-mount.tgz" -C "$COMMERCIAL_DIR" \
    --exclude='__pycache__' --exclude='*.pyc' provisa_commercial
  echo "== private plugin: mounting provisa_commercial from $PLUGIN_HOST_DIR on $NODE ($(du -h "$STAGE/commercial-mount.tgz" | cut -f1))"
  scp_node "$STAGE/commercial-mount.tgz" /tmp/provisa-commercial-mount.tgz
  scp_node "$STAGE/docker-compose.commercial.yml" /tmp/docker-compose.commercial.yml
  # Unpacked beside the live tree and moved over it, so a module the plugin deleted is gone.
  ssh_node "set -e; sudo rm -rf $PLUGIN_HOST_DIR.next; sudo mkdir -p $PLUGIN_HOST_DIR.next; \
    sudo tar xzf /tmp/provisa-commercial-mount.tgz -C $PLUGIN_HOST_DIR.next; \
    echo $digest | sudo tee $PLUGIN_HOST_DIR.next/.digest >/dev/null; \
    sudo rm -rf $PLUGIN_HOST_DIR; sudo mv $PLUGIN_HOST_DIR.next $PLUGIN_HOST_DIR; \
    sudo mkdir -p $(dirname "$PLUGIN_EXT"); sudo cp /tmp/docker-compose.commercial.yml $PLUGIN_EXT"
  PLUGIN_MOUNT_CHANGED=1
}

# The mount proven rather than assumed, after the recreate that made it: a file written in the host
# tree is read inside the API container.
check_plugin_mount() {
  [ -f "$COMMERCIAL_DIR/deploy-plugin.sh" ] || return 0
  ssh_node "sudo touch $PLUGIN_HOST_DIR/provisa_commercial/.mount-probe \
    && sudo docker exec $API_CONTAINER test -f /app/provisa_commercial/.mount-probe \
    && sudo rm -f $PLUGIN_HOST_DIR/provisa_commercial/.mount-probe" \
    || { echo "$API_CONTAINER on $NODE does not mount $PLUGIN_HOST_DIR/provisa_commercial at /app/provisa_commercial" >&2; exit 1; }
  echo "== private plugin: $API_CONTAINER mounts it"
}

# Runs SQL against the control plane, the control-db service on the coordinator. A throwaway psql
# container is joined to the API container's own network, because that network is what reaches
# control-db (and, run against the sandbox VM, the coordinator's control-db address); the DSN is read
# out of the API container's env inside the remote shell and passed by file, so the password stays
# out of both the transcript and the node's process list. The +driver part of the SQLAlchemy URL is
# stripped because libpq rejects it.
run_sql() {
  local sql_file="$1" label="$2"
  # The statements go on standard input: in the command they were one argument of the node's shell,
  # which takes 128 KiB, and 524's schema check is longer (its cloud release, 2026-12-31).
  REMOTE_STDIN="$sql_file" ssh_node "set -e
    sudo tee /tmp/provisa-$label.sql >/dev/null
    NET=\$(sudo docker inspect -f '{{range \$k, \$v := .NetworkSettings.Networks}}{{\$k}}{{end}}' $API_CONTAINER)
    [ -n \"\$NET\" ] || { echo 'cannot resolve the network of $API_CONTAINER' >&2; exit 1; }
    # Read from the container's configuration, not a shell in it: the sandbox reset runs it with
    # the tier stopped.
    ENVS=\$(sudo docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' $API_CONTAINER)
    DSN=\$(printf '%s\n' \"\$ENVS\" | sed -n 's/^PLATFORM_DATABASE_URL=//p' | sed -E 's|^([a-z]+)\+[a-z0-9]+://|\1://|')
    [ -n \"\$DSN\" ] || { echo '$API_CONTAINER names no PLATFORM_DATABASE_URL' >&2; exit 1; }
    # ORG_ID names the bootstrap org's schema (provisa/api/app.py:216 — 'default' when unset).
    BOOT=\$(printf '%s\n' \"\$ENVS\" | sed -n 's/^ORG_ID=//p')
    BOOT=\${BOOT:-default}
    # The DSN is expanded INSIDE the container, not by the node's shell: as a command-line
    # argument it would stand in the node's process list for the life of the query.
    sudo docker run --rm -i --network \"\$NET\" -e PGDSN=\"\$DSN\" -e BOOT=\"\$BOOT\" \
      -v /tmp/provisa-$label.sql:/tmp/q.sql:ro --entrypoint sh $SQL_IMAGE \
      -c 'psql \"\$PGDSN\" -v ON_ERROR_STOP=1 -v boot=\"\$BOOT\" -f /tmp/q.sql'"
}

reset_state() {
  echo "== resetting accounts and orgs"
  cat > "$STAGE/reset.sql" <<'SQL'
\pset pager off
-- set_config, not a psql variable: psql does not interpolate :'boot' inside a dollar-quoted
-- DO body, and the schema sweep below has to be dynamic SQL.
SELECT set_config('provisa.boot_org', :'boot', false);
BEGIN;
-- Every DELETE carries a WHERE: the SQL classifier rejects an unqualified DELETE outright.
DELETE FROM public.superadmin_bootstrap WHERE id IS NOT NULL;
DELETE FROM public.org_invites WHERE org_id IS NOT NULL;
DELETE FROM public.user_org_memberships WHERE user_id IS NOT NULL;
DELETE FROM public.user_profiles WHERE user_id IS NOT NULL;
DELETE FROM public.orgs WHERE id <> current_setting('provisa.boot_org');
DO $$
DECLARE
  boot text := current_setting('provisa.boot_org');
BEGIN
  -- The bootstrap org's schema stays: startup re-seeds its registry row unconditionally
  -- (provisa/core/schema_admin.py:236-255), so dropping it only makes it reappear empty.
  -- Its tenant-plane role assignments do go, or the wiped accounts keep their grants.
  EXECUTE format('DELETE FROM %I.user_role_assignments WHERE user_id IS NOT NULL', 'org_' || boot);
END $$;
COMMIT;
-- One schema per statement, each its own transaction (psql autocommit + \gexec), as the sandbox
-- reset does: a sandbox template's schema holds hundreds of views, and dropping every org's schema
-- in one transaction runs out of locks (max_locks_per_transaction). The orgs rows are already gone,
-- so a failure part way leaves only schemas a rerun drops.
SELECT format('DROP SCHEMA IF EXISTS %I CASCADE', nspname)
  FROM pg_namespace
 WHERE nspname LIKE 'org\_%'
   AND nspname <> 'org_' || current_setting('provisa.boot_org')
   AND nspname <> 'org_' || current_setting('provisa.boot_org') || '_mv_cache' \gexec
SQL
  run_sql "$STAGE/reset.sql" reset
}

# Whether this coordinator's sandbox tier runs on a VM of its own. A describe that finds no VM is
# the answer "no", not a failure.
# Any other failure is no answer at all and ends the deploy by name: a describe that timed out once
# read as "no sandbox VM", and the coordinator was given the tier's work.
sandbox_on_own_vm() {
  [ "$NODE" != "$SANDBOX_NODE" ] || return 1
  local errfile
  errfile="$(mktemp)"
  if remote_retry "describe $SANDBOX_NODE" gcloud compute instances describe "$SANDBOX_NODE" \
    --zone "$ZONE" --project "$PROJECT" --format='value(name)' >/dev/null 2>"$errfile"; then
    # The attempts it retried, printed: never silently.
    grep '^remote: ' "$errfile" >&2 || true
    rm -f "$errfile"
    return 0
  fi
  if grep -q 'was not found' "$errfile"; then
    rm -f "$errfile"
    return 1
  fi
  echo "cannot tell whether the sandbox VM $SANDBOX_NODE exists:" >&2
  cat "$errfile" >&2
  rm -f "$errfile"
  exit 1
}

# The app containers on this node. The sandbox tier's container is on its VM when it has one
# (deploy_sandbox_vm pushes to and restarts it there).
node_containers() {
  if sandbox_on_own_vm; then
    tr ' ' '\n' <<<"$CONTAINERS" | grep -vx compose-provisa-sandbox-1 | tr '\n' ' '
  else
    echo "$CONTAINERS"
  fi
}

# The source hot-patch's host tree (deploy-cloud.sh push_overlay) and the compose extension that
# bind-mounts it over the image's /app. A release install removes the extension, so the node runs
# the release image's own code, UI and configs.
# shellcheck disable=SC2034  # read by the scripts that source this library
OVERLAY_DIR="/root/.provisa/overlay"
# shellcheck disable=SC2034  # read by the scripts that source this library
OVERLAY_EXT="/root/.provisa/extensions/overlay/docker-compose.overlay.yml"

# The systemd EnvironmentFile first-launch.sh writes; the containers' environment comes from it.
ENV_FILE="/root/.provisa/provisa.env"

# The control-db extension compose, rendered from terraform's template (render_control_db_compose)
# and written on the coordinator by control_db_setup (terraform/gcp-saas/main.tf).
CONTROL_DB_TEMPLATE="terraform/gcp-saas/control-db.compose.yml.tftpl"
CONTROL_DB_YML="/root/.provisa/extensions/control-db/docker-compose.control-db.yml"
# REQ-2421: control-db's data directory, on its own disk (terraform/gcp-saas/control-db-mount.sh
# mounts it); the template names it.
CONTROL_DB_DATA="/var/lib/provisa-control-db/pgdata"
# provisa.service's ExecStart (first-launch.sh install_systemd: LOCAL_BIN/provisa, run as root).
PROVISA_BIN="/root/.local/bin/provisa"

node_vpc_address() {
  remote_retry "describe $NODE" gcloud compute instances describe "$NODE" --zone "$ZONE" --project "$PROJECT" \
    --format='value(networkInterfaces[0].networkIP)'
}

# Writes the control-db compose for $NODE to $1, as terraform's templatefile renders it: the one
# variable is coordinator_internal's address, which terraform makes the coordinator's network_ip,
# so it is read from the instance.
render_control_db_compose() {
  local address
  address="$(node_vpc_address)" || exit 1
  [ -n "$address" ] || { echo "cannot read $NODE's VPC address" >&2; exit 1; }
  sed -e "s|\${coordinator_internal_address}|$address|g" -e 's|\$\${|${|g' \
    "$REPO/$CONTROL_DB_TEMPLATE" > "$1"
  grep -q '^  control-db:' "$1" \
    || { echo "cannot render the control-db compose from $CONTROL_DB_TEMPLATE" >&2; exit 1; }
}

# Recreates control-db alone on $NODE and returns once it is healthy (compose --wait, whose
# healthcheck is pg_isready), under provisa.service's own environment and compose files
# (scripts/provisa sourced, as `provisa start` builds them).
recreate_control_db() {
  echo "== control-db: recreating ($NODE)"
  # shellcheck disable=SC2016  # $(get_compose) and $COMPOSE_FILES expand on the node, from scripts/provisa
  ssh_node "sudo systemd-run --quiet --pipe --wait --collect -p User=root -p EnvironmentFile=-$ENV_FILE -p \"Environment=\$(systemctl show provisa -p Environment --value)\" /bin/bash -c '. $PROVISA_BIN help >/dev/null && \$(get_compose) \$COMPOSE_FILES up -d --no-deps --wait control-db'"
  echo "== control-db: healthy ($NODE)"
}

# ── The coordinator's data disks across a blue/green release (REQ-2421) ──────────────────────
# Two disks outlive the coordinator's instance and move to the next one, each attached under the
# device name its mount reads (terraform/gcp-saas/main.tf):
#   the control DB's (google_compute_disk.control_db, mounted by control-db-mount.sh): accounts,
#   orgs, models, and the Iceberg metastore rows of the OTel catalog;
#   the object store's (google_compute_disk.coordinator_data, local.object_store_mount): the MinIO
#   warehouse those rows name.
# The warehouse is carried across the swap with its catalog, not moved off the node: a metastore
# that survives an instance must point at a warehouse that survives it too.
# A blue/green release (scripts/deploy-cloud.sh release):
#   1. coordinator_test_copies: a snapshot of each disk and a disk made from it. terraform creates
#      the new coordinator on the copies (var.coordinator_slots), and it is tested on the rows and
#      the warehouse as of the snapshots while the old one keeps serving.
#   2. coordinator_disks_cutover OLD NEW CTL_COPY OBJ_COPY: OLD and NEW stopped, each disk moved
#      from OLD to NEW in its copy's place, NEW started; the copies and their snapshots deleted and
#      read back.
#   3. coordinator_disks_back NEW OLD, within the rollback window: the disks back to OLD with every
#      write NEW made since the cutover, and OLD started.
# Each move first reads where its disk is attached (disk_user), so a cutover or a rollback stopped
# part way is run again from where it stopped.
CONTROL_DB_DISK="${CONTROL_DB_DISK:-provisa-saas-control-db}"
CONTROL_DB_DEVICE="provisa-control-db"
# terraform's types for the disks; a copy made from a snapshot is the same kind of disk.
CONTROL_DB_DISK_TYPE="pd-balanced"
OBJECT_STORE_DISK="${OBJECT_STORE_DISK:-provisa-saas-coordinator-data}"
OBJECT_STORE_DEVICE="provisa-object-store"
OBJECT_STORE_DISK_TYPE="pd-standard"
# Snapshots are kept in the disks' region (a regional snapshot bills less than a multi-region one).
DISK_SNAPSHOT_REGION="${ZONE%-*}"

# gcloud compute $@ in $ZONE, retried only when the call never reached GCE.
gce_zonal() {
  remote_retry "gcloud compute $1 $2" gcloud compute "$@" --zone "$ZONE" --project "$PROJECT"
}

# Fails unless the GCE resource $2 of kind $1 (disks, snapshots, instances, addresses; any further
# arguments go to the describe) is gone ("was not found"); any other failure is no answer and fails
# too.
require_gone() {
  local kind="$1" name="$2" errfile
  shift 2
  errfile="$(mktemp)"
  if remote_retry "describe $kind $name" gcloud compute "$kind" describe "$name" "$@" --project "$PROJECT" \
    --format='value(name)' >/dev/null 2>"$errfile"; then
    rm -f "$errfile"
    echo "$kind $name is still there after its delete" >&2
    exit 1
  fi
  if grep -q 'was not found' "$errfile"; then
    rm -f "$errfile"
    return 0
  fi
  echo "cannot tell whether $kind $name is gone:" >&2
  cat "$errfile" >&2
  rm -f "$errfile"
  exit 1
}

# Whether the GCE resource $2 of kind $1 exists (further arguments go to the describe): 0 when it
# does, 1 when GCE says it was not found; any other failure is no answer and fails the deploy.
gce_exists() {
  local kind="$1" name="$2" errfile
  shift 2
  errfile="$(mktemp)"
  if remote_retry "describe $kind $name" gcloud compute "$kind" describe "$name" "$@" --project "$PROJECT" \
    --format='value(name)' >/dev/null 2>"$errfile"; then
    rm -f "$errfile"
    return 0
  fi
  if grep -q 'was not found' "$errfile"; then
    rm -f "$errfile"
    return 1
  fi
  echo "cannot tell whether $kind $name exists:" >&2
  cat "$errfile" >&2
  rm -f "$errfile"
  exit 1
}

# The disk $1 and its snapshot $2 deleted, each only while it is there (a rerun after a delete that
# completed finds it gone), then both read back gone.
delete_test_copy() {
  local copy="$1" snapshot="$2"
  if gce_exists disks "$copy" --zone "$ZONE"; then
    echo "== deleting the test copy $copy"
    gce_zonal disks delete "$copy" --quiet
  fi
  if gce_exists snapshots "$snapshot"; then
    echo "== deleting its snapshot $snapshot"
    remote_retry "delete snapshot $snapshot" gcloud compute snapshots delete "$snapshot" --project "$PROJECT" --quiet
  fi
  require_gone disks "$copy" --zone "$ZONE"
  require_gone snapshots "$snapshot"
}

# The snapshot a test copy $2 of disk $1 was made from; refuses a name that is no test copy of $1.
test_copy_snapshot() {
  case "$2" in
    "$1"-test-*) printf '%s\n' "$1-${2#"$1"-test-}" ;;
    *) echo "$2 is not a test copy of $1" >&2; exit 1 ;;
  esac
}

# A copy of disk $1 (of type $2) as of now, stamped $3: a snapshot and a disk made from it. Prints
# the copy's name. The snapshot of a disk in use is crash-consistent, which PostgreSQL recovers from
# as from a power loss. Its callers read it through $(...), where `set -e` does not reach (bash
# does not carry errexit into a command substitution): each failure exits here by name, and each
# caller ends its substitution with `|| exit 1` (the 519 release went on past a snapshot of a disk
# that did not exist, 2026-12-19). A copy that cannot be made takes its snapshot with it.
disk_test_copy() {
  local disk="$1" type="$2" stamp="$3" snapshot copy
  snapshot="$disk-$stamp"
  copy="$disk-test-$stamp"
  echo "== $disk: snapshot $snapshot" >&2
  gce_zonal disks snapshot "$disk" --snapshot-names "$snapshot" --storage-location "$DISK_SNAPSHOT_REGION" >&2 \
    || { echo "release: cannot snapshot disk $disk; no copy of it was made" >&2; exit 1; }
  echo "== $disk: test copy $copy" >&2
  if ! gce_zonal disks create "$copy" --source-snapshot "$snapshot" --type "$type" \
    --labels project=provisa,deployment=saas >&2; then
    echo "release: cannot make the test copy $copy of disk $disk from $snapshot; deleting what was made" >&2
    delete_test_copy "$copy" "$snapshot" >&2
    exit 1
  fi
  printf '%s\n' "$copy"
}

# Prints the control DB's test copy and the object store's, one stamp for both, on one line. When
# the second cannot be made, the first is deleted: a failed run leaves no copy behind.
coordinator_test_copies() {
  local stamp ctl obj
  stamp="$(date -u +%Y%m%d%H%M%S)"
  ctl="$(disk_test_copy "$CONTROL_DB_DISK" "$CONTROL_DB_DISK_TYPE" "$stamp")" || exit 1
  obj="$(disk_test_copy "$OBJECT_STORE_DISK" "$OBJECT_STORE_DISK_TYPE" "$stamp")" || {
    delete_test_copy "$ctl" "$CONTROL_DB_DISK-$stamp" >&2
    exit 1
  }
  printf '%s %s\n' "$ctl" "$obj"
}

# The module directory a release applies: the released tag's own (deploy-cloud.sh release_module).
# Empty, tf_apply runs the deployment's own directory, CLOUD_TF_DIR: move-control-db.sh's.
TF_MODULE_DIR=""

# Whether the failed apply whose output is file $1 took effect after all, for the front door. The google
# provider waits one minute for a metadata update and has no setting for it (5.45: its metadata
# retry takes transport.Retry's default, not the resource's update timeout); Google took 69 s on
# 2026-12-31 and the 524 release stopped. Only that failure is asked about: once no operation runs on
# the front door, a new plan (run in directory $2, written to $3, of the same targets $4...) must have
# nothing left to change. Returns 1 otherwise.
front_door_update_took() {
  local log="$1" dir="$2" plan="$3" i running left
  shift 3
  grep -qF "timeout while waiting for state to become 'success' (timeout: 1m0s)" "$log" || return 1
  [ "$(grep -c '^Error: ' "$log")" = 1 ] || return 1
  grep -qF 'with google_compute_instance.front_door,' "$log" || return 1
  echo "== terraform: stopped waiting for the update of $FRONT_DOOR after its one minute; reading the operation back"
  for i in $(seq 1 60); do
    running="$(remote_retry "list operations on $FRONT_DOOR" gcloud compute operations list --project "$PROJECT" --zones "$ZONE" \
      --filter="targetLink ~ \"/instances/$FRONT_DOOR\$\" AND status != DONE" --format='value(name)')" \
      || { echo "terraform: cannot read the operations on $FRONT_DOOR" >&2; return 1; }
    [ -n "$running" ] || break
    [ "$i" != 60 ] || { echo "terraform: $running on $FRONT_DOOR still runs after 600s" >&2; return 1; }
    sleep 10
  done
  (cd "$dir" && terraform plan -input=false -no-color -out="$plan" "$@") > "$STAGE/tf-plan.log" 2>&1 \
    || { echo "terraform: the plan that reads $FRONT_DOOR back failed:" >&2; grep -A12 '^Error' "$STAGE/tf-plan.log" >&2; return 1; }
  (cd "$dir" && terraform show -json "$plan") > "$STAGE/tf-plan.json" \
    || { echo "terraform: cannot read the plan that reads $FRONT_DOOR back" >&2; return 1; }
  left="$(jq -r '.resource_changes[] | "\(.address) \(.change.actions | join(","))"
    | select((endswith(" no-op") or endswith(" read")) | not)' "$STAGE/tf-plan.json")" || return 1
  [ -z "$left" ] || { echo "terraform: the update did not take; still to change: $left" >&2; return 1; }
  echo "   $FRONT_DOOR: the update took; nothing is left to change"
}

# A terraform apply (in TF_MODULE_DIR or CLOUD_TF_DIR, above) of the targets $2..., refused before anything changes when the
# plan would change anything but what $1 allows: a jq regex over "<address> <actions>" lines. A
# refused update names each attribute it would change, live value first: the 519 move's plan
# would have changed the base coordinator's machine_type (e2-standard-4 -> e2-standard-2, a stale
# terraform.tfvars), which GCE refuses on a running instance. Every failure exits.
tf_apply() {
  local allowed="$1" plan="$STAGE/release.tfplan" args=() t bad dir="${TF_MODULE_DIR:-$CLOUD_TF_DIR}"
  shift
  for t in "$@"; do args+=("-target=$t"); done
  [ -f "$CLOUD_TF_DIR/terraform.tfstate" ] || { echo "terraform: no terraform.tfstate in $CLOUD_TF_DIR (CLOUD_TF_DIR)" >&2; exit 1; }
  (cd "$dir" && terraform plan -input=false -no-color -out="$plan" "${args[@]}") > "$STAGE/tf-plan.log" 2>&1 \
    || { echo "terraform: plan failed:" >&2; grep -A12 '^Error' "$STAGE/tf-plan.log" >&2; exit 1; }
  (cd "$dir" && terraform show -json "$plan") > "$STAGE/tf-plan.json" \
    || { echo "terraform: cannot read the plan" >&2; exit 1; }
  bad="$(jq -r --arg allowed "$allowed" '.resource_changes[]
    | select(("\(.address) \(.change.actions | join(","))" | (endswith(" no-op") or endswith(" read"))) | not)
    | select(("\(.address) \(.change.actions | join(","))" | test($allowed)) | not)
    | "\(.address) \(.change.actions | join(","))"
      + (if (.change.before | type) == "object" and (.change.after | type) == "object" then
           (.change.before as $b | [.change.after | to_entries[] | select(.value != $b[.key])
             | "\n      \(.key): \($b[.key] | tojson | .[0:120]) -> \(.value | tojson | .[0:120])"] | join(""))
         else "" end)' "$STAGE/tf-plan.json")"
  if [ -n "$bad" ]; then
    echo "terraform: refused, nothing applied; the plan would also change:" >&2
    sed 's/^/   /' <<<"$bad" >&2
    exit 1
  fi
  jq -r '.resource_changes[] | "\(.address) \(.change.actions | join(","))"
    | select((endswith(" no-op") or endswith(" read")) | not) | "   \(.)"' "$STAGE/tf-plan.json"
  (cd "$dir" && terraform apply -input=false -no-color "$plan") > "$STAGE/tf-apply.log" 2>&1 \
    || front_door_update_took "$STAGE/tf-apply.log" "$dir" "$plan" "${args[@]}" \
    || { echo "terraform: apply failed:" >&2; grep -A12 '^Error' "$STAGE/tf-apply.log" >&2; exit 1; }
}

# ── A slot's engines (REQ-2421) ─────────────────────────────────────────────────────────────────
# Each slot's engines run in a namespace of their own (terraform/gcp-saas gke.tf). The cost guard
# watches the live slot's alone.

# The HTTP status of $1 (GET, PATCH) on path $2 of the engine cluster's Kubernetes API, with the merge
# patch $3 when one is given; the answer is in $STAGE/engine-api.json. As the operator's own gcloud
# account, its token on curl's standard input, never in an argument.
engine_api() {
  local cluster endpoint ca token args=()
  cluster="$(remote_retry "find the engine cluster" gcloud container clusters list --project "$PROJECT" \
    --filter="name=provisa-saas-engine" --format='value(endpoint,masterAuth.clusterCaCertificate)')" || return 1
  IFS=$'\t' read -r endpoint ca <<<"$cluster"
  [ -n "$endpoint" ] && [ -n "$ca" ] || { echo "engines: no cluster provisa-saas-engine in $PROJECT" >&2; return 1; }
  openssl base64 -d -A <<<"$ca" > "$STAGE/engine-ca.pem" || return 1
  token="$(gcloud auth print-access-token)" || return 1
  [ -z "${3:-}" ] || args=(-H "Content-Type: application/merge-patch+json" --data "$3")
  curl -sS --max-time 60 -K - -X "$1" --cacert "$STAGE/engine-ca.pem" -o "$STAGE/engine-api.json" \
    -w '%{http_code}' ${args[@]+"${args[@]}"} "https://$endpoint$2" <<<"header = \"Authorization: Bearer $token\""
}

# Every engine in namespace $1 still wanting a pod scaled to zero: a slot's, once its coordinator,
# which does it otherwise, no longer serves. A namespace that is not there has none.
stop_slot_engines() {
  local code names name
  code="$(engine_api GET "/apis/apps/v1/namespaces/$1/deployments")" || code="no answer"
  [ "$code" = 200 ] || { echo "engines: cannot list those of $1 ($code)" >&2; exit 1; }
  names="$(jq -r '.items[] | select(.spec.replicas != 0) | .metadata.name' "$STAGE/engine-api.json")" || exit 1
  for name in $names; do
    echo "== engines: $name of $1 scaled to zero"
    code="$(engine_api PATCH "/apis/apps/v1/namespaces/$1/deployments/$name/scale" '{"spec":{"replicas":0}}')" || code="no answer"
    [ "$code" = 200 ] || { echo "engines: cannot scale $name of $1 to zero ($code)" >&2; exit 1; }
  done
}

# Fails unless the engine namespace $1 is gone (404), waited for while it is still going; any other
# answer is none, and fails too.
require_namespace_gone() {
  local i code
  for i in $(seq 1 30); do
    code="$(engine_api GET "/api/v1/namespaces/$1")" || code="no answer"
    case "$code" in
      404) return 0 ;;
      200) [ "$i" = 30 ] || sleep 10 ;;
      *) echo "cannot tell whether the engine namespace $1 is gone ($code)" >&2; exit 1 ;;
    esac
  done
  echo "engine namespace $1 is still there after its delete" >&2
  exit 1
}

# The namespace the API container of coordinator $1 makes its engines in; none named fails.
engine_namespace_on() {
  local answer
  answer="$(NODE="$1" ssh_node "sudo docker inspect $API_CONTAINER --format '{{range .Config.Env}}{{println .}}{{end}}' | grep '^PROVISA_ENGINE_NAMESPACE='" \
    | tr -d '\r' | sed -n 's/^PROVISA_ENGINE_NAMESPACE=//p')" && [ -n "$answer" ] \
    || { echo "engines: $API_CONTAINER on $1 names no engine namespace" >&2; return 1; }
  printf '%s\n' "$answer"
}

# The instance disk $1 is attached to, empty when none.
disk_user() {
  local users
  users="$(gce_zonal disks describe "$1" --format='value(users)')" \
    || { echo "cannot read where disk $1 is attached" >&2; exit 1; }
  printf '%s\n' "${users##*/}"
}

# Disk $1 moved to the stopped instance $4 under device name $2, from the stopped instance $3, in
# place of $4's copy $5 when one is given. A disk already on $4 stays; one on any other instance is
# refused.
move_disk() {
  local disk="$1" device="$2" from="$3" to="$4" copy="${5:-}" user copy_user
  user="$(disk_user "$disk")" || exit 1
  if [ "$user" = "$to" ]; then
    echo "   $disk is on $to"
    return 0
  fi
  if [ "$user" = "$from" ]; then
    gce_zonal instances detach-disk "$from" --disk "$disk"
  elif [ -n "$user" ]; then
    echo "$disk is attached to $user, neither $from nor $to" >&2
    exit 1
  fi
  if [ -n "$copy" ]; then
    copy_user="$(disk_user "$copy")" || exit 1
    [ "$copy_user" != "$to" ] || gce_zonal instances detach-disk "$to" --disk "$copy"
  fi
  gce_zonal instances attach-disk "$to" --disk "$disk" --device-name "$device"
}

# The disks move from the old coordinator $1 to the new one $2, in place of its test copies $3 (the
# control DB's) and $4 (the object store's); then the copies and their snapshots are deleted. The
# old instance stays, stopped, for the rollback window.
coordinator_disks_cutover() {
  local old="$1" new="$2" ctl_copy="$3" obj_copy="$4" ctl_snapshot obj_snapshot
  ctl_snapshot="$(test_copy_snapshot "$CONTROL_DB_DISK" "$ctl_copy")" || exit 1
  obj_snapshot="$(test_copy_snapshot "$OBJECT_STORE_DISK" "$obj_copy")" || exit 1
  echo "== coordinator disks: cutover $old -> $new"
  gce_zonal instances stop "$new"
  gce_zonal instances stop "$old"
  move_disk "$CONTROL_DB_DISK" "$CONTROL_DB_DEVICE" "$old" "$new" "$ctl_copy"
  move_disk "$OBJECT_STORE_DISK" "$OBJECT_STORE_DEVICE" "$old" "$new" "$obj_copy"
  gce_zonal instances start "$new"
  delete_test_copy "$ctl_copy" "$ctl_snapshot"
  delete_test_copy "$obj_copy" "$obj_snapshot"
}

# Rollback: the disks move from the new coordinator $1 back to the old one $2, which starts on them.
coordinator_disks_back() {
  local new="$1" old="$2"
  echo "== coordinator disks: back $new -> $old"
  gce_zonal instances stop "$new"
  move_disk "$CONTROL_DB_DISK" "$CONTROL_DB_DEVICE" "$new" "$old"
  move_disk "$OBJECT_STORE_DISK" "$OBJECT_STORE_DEVICE" "$new" "$old"
  gce_zonal instances start "$old"
}

# ── The front door's backend (REQ-2421) ─────────────────────────────────────────────────────────
# The front door owns the shared address and splices every protocol port to one coordinator
# (front-door/proxy.py, config.json: instance, backend_host, sandbox_instance); its cost guard
# reads the same pair by name, and its engines' namespace (cost-guard.json: coordinator,
# daily_max_hours, engine_namespace). A release's cutover
# closes the front door while the disks move, so no request wakes the old coordinator under them,
# and the cost guard, which scales its slot's engines to zero once its coordinator is down, waits too.
# The switch then writes both files and opens the front door on the new coordinator in one step.
FRONT_DOOR="${FRONT_DOOR:-provisa-saas-front-door}"
FRONT_DOOR_CONFIG="/etc/provisa-front-door/config.json"
COST_GUARD_CONFIG="/etc/provisa-front-door/cost-guard.json"

front_door_close() {
  echo "== front door: closed until the switch ($FRONT_DOOR: proxy and cost guard stopped)"
  NODE="$FRONT_DOOR" ssh_node "sudo systemctl stop provisa-cost-guard.timer provisa-front-door"
}

# What front_door_switch runs on the front door: python3 - <config.json> <cost-guard.json>
# <coordinator> <address> <sandbox VM, "" with none> <engine namespace>. Each file is written beside and moved over.
front_door_switch_script() {
  cat <<'PY'
import json, os, sys

door_path, guard_path, coordinator, address, sandbox, namespace = sys.argv[1:7]


def load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def save(path, cfg):
    with open(path + ".new", "w", encoding="utf-8") as fh:
        json.dump(cfg, fh)
    os.replace(path + ".new", path)


door, guard = load(door_path), load(guard_path)
if bool(door["sandbox_instance"]) != bool(sandbox):
    sys.exit(f"front door: its sandbox VM is {door['sandbox_instance']!r}, the switch names {sandbox!r}")
renames = {door["instance"]: coordinator, door["sandbox_instance"]: sandbox}
print(f"   {door['instance']} ({door['backend_host']}) -> {coordinator} ({address})")
guard["coordinator"] = coordinator
guard["engine_namespace"] = namespace
guard["daily_max_hours"] = {renames.get(k, k): v for k, v in guard["daily_max_hours"].items()}
door.update(instance=coordinator, backend_host=address, sandbox_instance=sandbox)
save(guard_path, guard)
save(door_path, door)
PY
}

# The one switch: the front door's backend and its cost guard's pair moved to the coordinator $1 at
# its VPC address $2 with the sandbox VM $3 ("" with none) and the engines in namespace $4, and the
# front door opened on them. The
# deploy's terraform apply after it makes the front door's metadata say the same for its next boot.
front_door_switch() {
  local script status=0
  script="$(mktemp)"
  front_door_switch_script > "$script"
  echo "== front door: switch to $1"
  REMOTE_STDIN="$script" NODE="$FRONT_DOOR" ssh_node \
    "sudo python3 - $FRONT_DOOR_CONFIG $COST_GUARD_CONFIG '$1' '$2' '$3' '$4' && sudo systemctl start provisa-front-door provisa-cost-guard.timer" \
    || status=$?
  rm -f "$script"
  return "$status"
}

# The running front door brought to its metadata, which the deploy's apply just made the released
# module's: its startup script (main.tf front_door) run again, which writes proxy.py, the
# binary-streams.js it reads at its start and config.json from the metadata and restarts the proxy
# on them (not left to the VM's next boot); then its proxy.py read back as the module's file $1, and
# the front door answering again: an HTTP status for $SITE/health, any status (an asleep
# coordinator's is the waking 503), within 120s.
FRONT_DOOR_PROXY="/opt/provisa-front-door/proxy.py"
front_door_refresh() {
  local want held start code
  want="$(shasum -a 256 "$1" | cut -d' ' -f1)" || { echo "front door: cannot read $1" >&2; exit 1; }
  echo "== front door: its startup script run again from its metadata, the proxy restarted ($FRONT_DOOR)"
  NODE="$FRONT_DOOR" ssh_node "sudo google_metadata_script_runner startup" \
    || { echo "front door: its startup script failed on $FRONT_DOOR" >&2; exit 1; }
  held="$(NODE="$FRONT_DOOR" ssh_node "sudo sha256sum $FRONT_DOOR_PROXY" | tr -d '\r')" \
    || { echo "front door: cannot read $FRONT_DOOR_PROXY on $FRONT_DOOR" >&2; exit 1; }
  [ "${held%% *}" = "$want" ] \
    || { echo "front door: $FRONT_DOOR_PROXY on $FRONT_DOOR is not the module's proxy.py ($1)" >&2; exit 1; }
  start=$SECONDS
  while [ $((SECONDS - start)) -lt 120 ]; do
    # A refused connection (curl's 000, and its failure status) is the proxy still starting.
    code="$(curl -s -o /dev/null --max-time 10 -w '%{http_code}' "$SITE/health")" || code=000
    [ "$code" = 000 ] || { echo "   the front door answers ($SITE/health -> $code) after $((SECONDS - start))s"; return 0; }
    sleep 2
  done
  echo "front door: $SITE/health got no answer in 120s after the proxy's restart on $FRONT_DOOR" >&2
  exit 1
}

# ── A coordinator's private address (REQ-2421) ──────────────────────────────────────────────────
# A release tests its new coordinator before the front door sends it anything: the site's own
# requests (verify, verify_api, verify_sandbox_demos) go through an ssh tunnel to the node's VPC
# address, under the site's own name (curl --connect-to, demo_walk --connect), so TLS and the Host
# header are what a visitor's are. SITE_CONNECT is the tunnel's local end while one is open.
SITE_CONNECT=""
TUNNEL_PID=""

site_host() {
  local host="${SITE#https://}"
  printf '%s\n' "${host%%/*}"
}

# curl "$@", to the private address while a tunnel is open.
site_curl() {
  if [ -n "$SITE_CONNECT" ]; then
    curl --connect-to "$(site_host):443:$SITE_CONNECT" "$@"
  else
    curl "$@"
  fi
}

# A tunnel from this machine to port 443 of the VPC address $2, through an ssh session on the node $1.
open_private_site() {
  close_private_site
  local port i errfile="$STAGE/tunnel.err"
  port="$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()')"
  gcloud compute ssh "$1" --zone "$ZONE" --project "$PROJECT" -- \
    -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -L "127.0.0.1:$port:$2:443" \
    </dev/null >/dev/null 2>"$errfile" &
  TUNNEL_PID=$!
  for i in $(seq 1 60); do
    if (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null; then
      SITE_CONNECT="127.0.0.1:$port"
      echo "== private address: $SITE answered by $1 at $2:443"
      return 0
    fi
    kill -0 "$TUNNEL_PID" 2>/dev/null \
      || { echo "the tunnel to $1 ($2:443) ended: $(tail -n 3 "$errfile")" >&2; exit 1; }
    sleep 2
  done
  echo "the tunnel to $1 ($2:443) did not open in 120s: $(tail -n 3 "$errfile")" >&2
  exit 1
}

close_private_site() {
  if [ -n "$TUNNEL_PID" ] && kill -0 "$TUNNEL_PID" 2>/dev/null; then kill "$TUNNEL_PID"; fi
  TUNNEL_PID=""
  SITE_CONNECT=""
}

# Where a node's startup script records the sha256 of the script it ran, as its last line (main.tf
# base_startup's startup_done): a boot whose metadata script has that sha skips the script.
STARTUP_DONE="/var/lib/provisa-startup.sha256"

# The node $1's own startup script run to its end: the run records the sha256 of the script it ran
# as its last line (main.tf base_startup), compared on the node with the sha256 of the script its
# metadata holds, so none of the script, which carries the deployment's secrets, leaves it. A run
# that ended without recording is refused with its journal. With $2 = stack (REQ-2421, a release's
# new pair), a run that stopped exactly at the stack's start (startup_stopped_at_stack:
# first-launch wrote the control-plane compose and provisa.service would not start) is the one end
# the release goes on from: it pushes the checkout's compose to the coordinator, starts each stack
# itself, and records each run once its stack is up (STARTUP_AT_STACK, record_startup_run). The 519
# coordinator's AppImage named MinIO images no registry would serve anonymously (the fix is on
# main), and its sandbox VM's stack, which reads the coordinator's control DB, failed with it.
STARTUP_AT_STACK=""
# Whether node $1's startup script stopped at the stack's start (wait_for_startup stack).
startup_at_stack() { [[ " $STARTUP_AT_STACK " == *" $1 "* ]]; }
wait_for_startup() {
  local name="$1" mode="${2:-}" i state unit started run
  echo "== wait: the startup script of $name"
  for i in $(seq 1 240); do
    # A failed poll (the VM still booting, an ssh hiccup) is asked again. The unit's start time is
    # monotonic, 0 until it has started in this boot: inactive with a start time is a run ended.
    state="$(NODE="$name" REMOTE_ATTEMPTS=1 ssh_node "systemctl show -p ActiveState --value google-startup-scripts.service; \
      systemctl show -p ExecMainStartTimestampMonotonic --value google-startup-scripts.service; \
      want=\$(curl -fsS -H 'Metadata-Flavor: Google' http://metadata.google.internal/computeMetadata/v1/instance/attributes/startup-script | sha256sum | cut -d' ' -f1); \
      if [ \"\$(sudo cat $STARTUP_DONE 2>/dev/null)\" = \"\$want\" ]; then echo complete; else echo running; fi" \
      2>/dev/null | tr -d '\r' | tr '\n' ' ')" || state=""
    read -r unit started run _ <<<"$state"
    if [ "$run" = complete ]; then
      echo "   $name: startup script complete after $((i * 15 - 15))s"
      return 0
    fi
    if [ -n "$started" ] && [ "$started" != 0 ] && [ "$unit" != activating ]; then
      if [ "$mode" = stack ] && startup_stopped_at_stack "$name"; then
        echo "   $name: startup script stopped at the stack's start (provisa.service); the release pushes its compose and starts it"
        STARTUP_AT_STACK="$STARTUP_AT_STACK $name"
        return 0
      fi
      echo "$name: its startup script ended ($unit) without recording its run; its journal:" >&2
      NODE="$name" ssh_node "sudo journalctl -u google-startup-scripts.service -b -n 60 --no-pager | sed '/BREAK-GLASS ACCOUNT/,+4d'" >&2 || true
      exit 1
    fi
    [ "$i" = 240 ] && { echo "$name: its startup script still ${unit:-unknown} after 3600s" >&2; exit 1; }
    sleep 15
  done
}

# Records on node $1 the run of its startup script as the script's own last line does: the sha256
# of the script its metadata holds, in STARTUP_DONE. Only for a run that stopped at the stack's
# start (wait_for_startup stack) once the release has started that stack and it is up: what the
# script had left was that start and the wait for it. A later boot then skips the script, as after
# any complete run, and does not rerun first-launch over the compose the release pushed.
record_startup_run() {
  NODE="$1" ssh_node "set -o pipefail; curl -fsS -H 'Metadata-Flavor: Google' http://metadata.google.internal/computeMetadata/v1/instance/attributes/startup-script \
    | sha256sum | cut -d' ' -f1 | sudo tee $STARTUP_DONE >/dev/null"
  echo "   $1: its startup script's run recorded"
}

# REQ-1330: the origin invite links are built from. It is not a per-node knob an operator sets — it
# is $SITE, the address this script already deploys to and verifies against, and terraform derives
# the same value from the DNS zone it creates the record in. But first-launch writes provisa.env
# once, at first boot, so a node booted before the build knew the origin keeps an environment with
# no origin in it and every invite fails to send with nothing to link to. Reconciled here for the
# same reason the overlays are: what the build says the deployment is has to reach the running
# container, not just the next one to be created. Read from the RUNNING container (a provisa.env
# edit nothing recreated is exactly the gap) and, like the overlays, recreate only on a difference.
#
# The provider key is the same shape of problem and gets the same treatment. It is not something an
# operator types into Admin -> Email either: this deployment sends through one Resend account, whose
# key lives in the repo .env.
# A node whose key is empty creates invitations it cannot send, which is the failure this closes.
# The key's VALUE is never printed — only whether it changed.
set_node_env() {
  # first-launch omits the line entirely when the value is empty, so deleting and appending both
  # replaces an existing line and adds a missing one. Value passed on stdin, never in the command
  # line, so a secret does not land in the node's process table or the ssh log. From a file of
  # this user's own (mktemp: mode 0600), which each attempt remote_retry makes reads again, removed
  # once the write is done or has failed.
  local value status=0
  value="$(mktemp)"
  printf '%s=%s\n' "$1" "$2" > "$value"
  REMOTE_STDIN="$value" ssh_node "sudo sed -i '/^$1=/d' $ENV_FILE && sudo tee -a $ENV_FILE >/dev/null" \
    < "$value" || status=$?
  rm -f "$value"
  return "$status"
}

# REQ-2194: the engine image and the Zaychik proxy image must match the release being deployed.
# Release-publish.yml tags both at the same version as the git tag, so the checkout's tag is the
# right pin. Without this, a node provisioned by an older terraform apply keeps its old images
# across deploys: the same idle-stop/restart that resets commerce settings would revert hand-edits
# too, so the deploy sets them here, the same way push_commerce_env heals the Stripe keys.
# After the images are pinned in the env file, the main restart in each arm starts the app with
# the new settings; the app's own converge_boot_shard then applies the updated pod manifest to
# GKE, rolling the engine pod to the new images (engine_wake.py:302).
IMAGE_REGISTRY="ghcr.io/simpleishard-llc"
# REQ-2006: the demo image the sandbox and regions tiers run (docker/demo.Dockerfile), published
# beside the engine image: :<release tag> by the release (release-prebuilt.yml demo-image,
# build-dmg.yml publish-demo-image), :<commit sha> for each commit the Docker Image workflow
# builds on main (docker-image.yml), which deploy-cloud.sh pulls for the commit it deploys.
DEMO_IMAGE_REPO="$IMAGE_REGISTRY/provisa-demo"

# The checkout's nearest tag, which push_engine_env pins when it is a release tag; fails when there
# is none.
checkout_release() {
  git -C "$REPO" describe --tags --abbrev=0 HEAD 2>/dev/null
}

# The engine image and the Zaychik image of release $1, one a line: what push_engine_env pins.
engine_images() {
  printf '%s\n' "$IMAGE_REGISTRY/provisa-trino-engine:$1" "$IMAGE_REGISTRY/provisa-zaychik:$1"
}

# $1, when given, is the release to pin (a release's configure step passes its tag);
# without it the checkout's nearest tag is the release.
push_engine_env() {
  echo "== engine image env"
  local ver engine_img zaychik_img changed="" env_dump running_engine running_zaychik
  if [ -n "${1:-}" ]; then
    ver="$1"
  # --abbrev=0 gives the nearest tag without a commit-count suffix, so a worktree that has
  # a local-only commit on top of a release tag still pins to that release's images.
  elif ! ver="$(checkout_release)"; then
    echo "   no release tag found; engine image pin skipped"
    return 0
  fi
  # Only v0.1.0-alpha.NNN tags are release tags; a dev branch tag could be anything else.
  case "$ver" in
    v[0-9]*) ;;
    *) echo "   HEAD has no release tag ($ver); engine image pin skipped"; return 0 ;;
  esac
  { read -r engine_img; read -r zaychik_img; } <<<"$(engine_images "$ver")"
  env_dump="$(ssh_node "sudo docker inspect $API_CONTAINER --format '{{range .Config.Env}}{{println .}}{{end}}' | grep -E '^PROVISA_(ENGINE_IMAGE|ZAYCHIK_IMAGE)=' || true" | tr -d '\r')"
  running_engine="$(printf '%s\n' "$env_dump" | sed -n 's/^PROVISA_ENGINE_IMAGE=//p')"
  running_zaychik="$(printf '%s\n' "$env_dump" | sed -n 's/^PROVISA_ZAYCHIK_IMAGE=//p')"
  if [ "$running_engine" != "$engine_img" ]; then
    echo "   PROVISA_ENGINE_IMAGE: ${running_engine:-<unset>} -> $engine_img"
    set_node_env PROVISA_ENGINE_IMAGE "$engine_img"
    changed=1
  fi
  if [ "$running_zaychik" != "$zaychik_img" ]; then
    echo "   PROVISA_ZAYCHIK_IMAGE: ${running_zaychik:-<unset>} -> $zaychik_img"
    set_node_env PROVISA_ZAYCHIK_IMAGE "$zaychik_img"
    changed=1
  fi
  if [ -n "$changed" ]; then
    echo "== engine image env: set; engine shard will roll on startup"
  else
    echo "== engine image env: up to date ($ver)"
  fi
}

# The demo data set is not pushed by this script: startup rebuilds the bootstrap org from the
# deployment's own config on every boot (REQ-1296), and dropping the tenant schemas above also
# cascaded away the cross-org org_registry view (REQ-1301). Both are restart-rebuilt, so this
# asserts the rebuild actually happened instead of assuming it.
verify_demo() {
  echo "== verifying demo data set"
  cat > "$STAGE/verify_demo.sql" <<'SQL'
\pset pager off
SELECT set_config('provisa.boot_org', :'boot', false);
DO $$
DECLARE
  boot text := current_setting('provisa.boot_org');
  n_src int; n_tbl int; n_view int; n_org text; n_acct int;
BEGIN
  EXECUTE format('SELECT count(*) FROM %I.sources', 'org_' || boot) INTO n_src;
  EXECUTE format('SELECT count(*) FROM %I.registered_tables', 'org_' || boot) INTO n_tbl;
  SELECT count(*) INTO n_view FROM pg_views
   WHERE schemaname = 'org_' || boot AND viewname = 'org_registry';
  SELECT string_agg(id, ',' ORDER BY id) INTO n_org FROM public.orgs;
  SELECT count(*) INTO n_acct FROM public.user_profiles;
  RAISE INFO 'orgs=% accounts=% sources=% tables=% org_registry=%', n_org, n_acct, n_src, n_tbl, n_view;
  IF n_src = 0 OR n_tbl = 0 THEN
    RAISE EXCEPTION 'demo data set missing after restart: sources=% tables=%', n_src, n_tbl;
  END IF;
  IF n_view = 0 THEN
    RAISE EXCEPTION 'org_registry view was not rebuilt after the reset';
  END IF;
  IF n_acct <> 0 THEN
    RAISE EXCEPTION 'reset left % account(s) behind', n_acct;
  END IF;
END $$;
SQL
  run_sql "$STAGE/verify_demo.sql" verify-demo
}

# What a failed poll says about the node: every container's state, and the last log lines of each
# one that is down. The front door answers 503 for any backend that is not answering, which names
# no container; a UI server crash-looping on its environment looked exactly like a slow start.
#
# failing_containers reads one line per container -- name, state, exit code, restart count, health
# ("-" when it has no check) -- and prints the names of those that are not up: not running (an
# init container that exited 0 and was never restarted is done, not down), health-checked
# unhealthy, or restarted by their policy since they were created. A crash loop is "running" at
# the instant between two of its restarts, so the restart count is what gives it away.
failing_containers() {
  awk '{ down = ($2 != "running" && !($2 == "exited" && $3 == 0 && $4 == 0)) || $4 > 0 || $5 == "unhealthy" }
       down { print $1 }'
}

diagnose_containers() {
  local states c
  # The node may be what is down; that is a finding too, not a reason to lose the poll's.
  states="$(ssh_node "sudo docker inspect -f '{{.Name}} {{.State.Status}} {{.State.ExitCode}} {{.RestartCount}} {{if .State.Health}}{{.State.Health.Status}}{{else}}-{{end}}' \$(sudo docker ps -aq)" \
    | tr -d '\r' | sed 's|^/||')" || states=""
  if [ -z "$states" ]; then
    echo "   $NODE: no container state (the node or its docker did not answer)" >&2
    return
  fi
  echo "   containers on $NODE (name state exit restarts health):" >&2
  # shellcheck disable=SC2001  # indents every line of a multi-line value
  sed 's/^/     /' <<<"$states" >&2
  for c in $(failing_containers <<<"$states"); do
    echo "   $c is down; its last 40 log lines:" >&2
    ssh_node "sudo docker logs --tail 40 $c 2>&1" | sed 's/^/     | /' >&2 || true
  done
}

verify() {
  echo "== verifying $SITE"
  # Accept: text/html with Sec-Fetch-Dest: document marks this a page load, which the front door and
  # ui_server send to the UI; anything else goes to the API, where an unauthenticated GET / is a
  # 401 and says nothing about the deploy (ui_server proxies anything else to
  # the API, where an unauthenticated GET / is a 401 and says nothing about the deploy.
  # 300s. The old 120s budget was shorter than a cold restart on this node, where the API's
  # lifespan spends ~115s in engine-wake alone, so the poll reported 503 on a deploy that then
  # came up seconds later.
  for i in $(seq 1 150); do
    # A refused connection is the expected state while the container restarts, so it is
    # recorded as a probe result instead of tripping `set -e` and aborting the poll. It is
    # never treated as success: the loop still fails loudly below if 200 never arrives.
    code=$(site_curl -s -o /dev/null -w '%{http_code}' -H 'Accept: text/html' -H 'Sec-Fetch-Dest: document' -H 'Sec-Fetch-Mode: navigate' "$SITE/") || code="unreachable"
    [ "$code" = "200" ] && { echo "$SITE/ -> 200 after $((i * 2))s"; return 0; }
    sleep 2
  done
  echo "$SITE/ -> $code (never reached 200)" >&2
  diagnose_containers
  return 1
}

# The document request above is answered by the UI container, which serves static assets the
# moment it restarts — it says nothing about the API, whose lifespan re-seeds the bootstrap org
# and rebuilds the org_registry view. Checking the demo data set on that signal alone read the
# database mid-startup and failed on a view the API had not created yet. /health is served by the
# API itself and only answers once the lifespan has completed, so it is the readiness gate.
verify_api() {
  echo "== verifying API readiness"
  await_health || { diagnose_containers; return 1; }
}

# How many 2 s tries await_health gives the API's /health. A release's first start against a copy
# of the live control DB took 300 s (521, 2026-12-24) and more than 600 s (524, 2026-12-31); a
# restarted API spends ~115 s in engine-wake alone.
API_HEALTH_TRIES=600

# The one wait for the API's /health to answer 200, through the private address while a release's
# tunnel is open (site_curl): verify_api's and deploy-cloud.sh's ensure_coordinator's. Returns 1,
# naming the last answer, when it never does.
await_health() {
  local i code
  for i in $(seq 1 "$API_HEALTH_TRIES"); do
    code=$(site_curl -s -o /dev/null -w '%{http_code}' "$SITE/health") || code="unreachable"
    [ "$code" = "200" ] && { echo "$SITE/health -> 200 after $((i * 2))s"; return 0; }
    sleep 2
  done
  echo "$SITE/health -> $code (never reached 200 in $((API_HEALTH_TRIES * 2))s)" >&2
  return 1
}

# REQ-1562: the env keys preflight_commerce asserts are only half of what signup needs -- the OTHER
# half is the plugin that reads them. provisa.core.commerce imports provisa_commercial inside a try
# and every hook no-ops when it fails, which is right for a self-hosted install and wrong for this
# node: a hosted deployment whose seam is off mounts no /billing routes at all, so the signup page's
# GET /billing/catalog has no route and "Get started" cannot create an organization. The seam is
# silent by design, so the deploy is what has to speak. Asserted AFTER the restart, because
# the import is resolved once per process.
#
# Only when the deploy carries the plugin (COMMERCIAL_DIR): push_plugin_tree and push_plugin_mount
# already treat its absence
# as a deliberate no-billing deploy, and this verify holds to the same rule. Both deploys refuse it
# on a node that runs the plugin (preflight_plugin).
verify_commerce() {
  [ -f "$COMMERCIAL_DIR/deploy-plugin.sh" ] || return 0
  echo "== verifying the commercial seam"
  local seam
  seam="$(ssh_node "sudo docker exec $API_CONTAINER python -c \"import provisa.core.commerce as c; print(c.enabled())\"" | tr -d '\r')"
  case "$seam" in
    *True*) echo "   provisa.core.commerce.enabled() -> True" ;;
    *) echo "$API_CONTAINER did not load provisa_commercial: $seam" >&2
       echo "Without it no /billing routes mount and nobody can sign up." >&2
       exit 1 ;;
  esac
}

# REQ-1276: the API container must carry the base domain after a deploy. Read from the RUNNING
# container, like the engine's keys: that is what org_from_host sees. Without it every host names
# no org, and the deploy would otherwise report success on a cloud nobody can sign in to.
verify_org_base() {
  echo "== org base domain"
  local want have
  want="$(org_base_domain)" || exit 1
  have="$(ssh_node "sudo docker exec $API_CONTAINER printenv VITE_ORG_BASE_DOMAIN || true" | tr -d '\r')"
  if [ "$have" != "$want" ]; then
    echo "$API_CONTAINER has VITE_ORG_BASE_DOMAIN='${have:-<unset>}', expected '$want'." >&2
    echo "The API reads an org from a Host only under it; without it no host names an org." >&2
    exit 1
  fi
  echo "   VITE_ORG_BASE_DOMAIN=$have"
}

# REQ-1276, REQ-2135: what a node's startup (terraform/gcp-saas/main.tf base_startup) derives from
# tls_domain and first-launch writes into provisa.env once, KEY=value a line: the org base domain
# and the deployment's public address. Both are $SITE's: the base domain is its host without
# `cloud.`, the public address $SITE itself (cloud.<tls_domain>).
SITE_ENV_KEYS="VITE_ORG_BASE_DOMAIN PROVISA_PUBLIC_URL"
site_env_want() {
  local base
  base="$(org_base_domain)" || exit 1
  printf 'VITE_ORG_BASE_DOMAIN=%s\nPROVISA_PUBLIC_URL=%s\n' "$base" "$SITE"
}

# Every place on $NODE whose SITE_ENV_KEYS value is not site_env_want's, "<where> <KEY> <value>" a
# line (<unset> for none): `env` for provisa.env, which must name each key, then each running
# container whose environment names the key at all. The 519 slot was created with
# tls_domain=cloud.provisa.dev (2026-12-19): its provisa.env and containers on both VMs carried
# VITE_ORG_BASE_DOMAIN=cloud.provisa.dev and PROVISA_PUBLIC_URL=https://cloud.cloud.provisa.dev.
site_env_drift() {
  local want have keys key where value
  want="$(site_env_want)" || exit 1
  keys="$(tr ' ' '|' <<<"$SITE_ENV_KEYS")"
  have="$(ssh_node "sudo sed -n -E 's/^($keys)=/env \\1 /p' $ENV_FILE; \
for c in \$(sudo docker ps --format '{{.Names}}'); do \
sudo docker inspect \$c --format '{{range .Config.Env}}{{println .}}{{end}}' | sed -n -E \"s/^($keys)=/\$c \\1 /p\"; done")" \
    || { echo "cannot read $SITE_ENV_KEYS on $NODE" >&2; exit 1; }
  have="$(tr -d '\r' <<<"$have")"
  for key in $SITE_ENV_KEYS; do
    grep -q "^env $key " <<<"$have" || echo "env $key <unset>"
  done
  while read -r where key value; do
    [ -n "$where" ] || continue
    [ "$key=$value" = "$(grep "^$key=" <<<"$want")" ] || echo "$where $key ${value:-<unset>}"
  done <<<"$have"
}

# site_env_drift's places on $NODE brought to site_env_want: each provisa.env value that differs is
# written (set_node_env), and the node is named in SITE_ENV_RESTART when any place differed, for
# its stack to be recreated with them (systemctl restart provisa: compose recreates a container
# whose environment changed). Values are printed: neither is a secret.
SITE_ENV_RESTART=""
push_site_env() {
  echo "== site env on $NODE"
  local drift where key value
  drift="$(site_env_drift)" || exit 1
  if [ -z "$drift" ]; then
    echo "   $SITE_ENV_KEYS: up to date"
    return 0
  fi
  while read -r where key value; do
    echo "   $where: $key=$value, expected $(site_env_want | sed -n "s/^$key=//p")"
    [ "$where" != env ] || set_node_env "$key" "$(site_env_want | sed -n "s/^$key=//p")"
  done <<<"$drift"
  SITE_ENV_RESTART="$SITE_ENV_RESTART $NODE"
}

# Refuses a node where any site_env_drift place remains, naming each.
verify_site_env() {
  echo "== site env verified on $NODE"
  local drift
  drift="$(site_env_drift)" || exit 1
  if [ -n "$drift" ]; then
    echo "$NODE still has $SITE_ENV_KEYS other than $SITE's:" >&2
    sed 's/^/   /' <<<"$drift" >&2
    exit 1
  fi
  echo "   $SITE_ENV_KEYS: $SITE's"
}

# The end-to-end signal for this topology: /health only proves the app started, and the app starts
# whether or not it can reach a shard. A query is what wakes the shard and proves the path from the
# control plane through the GKE provisioner to the Trino shard is live. verify_engine needs no
# account: a release deploy resets the control plane to zero accounts, so no user exists to ask
# the site as. It runs scripts/cloud_engine_probe.py inside the API container instead, which
# resolves, wakes and dials the engine through the app's own code and proves by the coordinator's
# id that the pinned engine answered (see the probe's docstring). One check serves every arm.
verify_engine() {
  echo "== verifying the engine path (cold start may take ~90s)"
  # The probe runs in the API container as python's stdin, sent on standard input so its text
  # needs no quoting through the two shells. It prints the engine, shard, coordinator and query id that
  # answered.
  local answer errfile
  errfile="$(mktemp)"
  answer="$(REMOTE_STDIN="$REPO/scripts/cloud_engine_probe.py" ssh_node "sudo docker exec -i $API_CONTAINER python - $ENGINE_PIN" 2>"$errfile" | tr -d '\r')" || {
    echo "the engine probe in $API_CONTAINER failed${answer:+: $answer}" >&2
    echo "probe stderr:" >&2
    cat "$errfile" >&2
    rm -f "$errfile"
    exit 1
  }
  rm -f "$errfile"
  echo "   $answer"
}

# The sandbox tier's own VM (terraform/gcp-saas/sandbox.tf, var.sandbox_vm), when the deployment
# has one.
SANDBOX_NODE="${SANDBOX_NODE:-provisa-saas-sandbox}"

# REQ-2006: the coordinator (its front door, after idle_stop_minutes with no traffic through it)
# and the sandbox VM (its own stop_idle_sandbox_vm job) suspend when idle, so a deploy finds either
# suspended as a matter of course. A deploy reaches them over ssh through IAP, which neither idle
# clock sees: every deploy wakes the VMs it touches before its first ssh (wake_vm) and holds them
# awake until it exits (hold_awake, released by release_awake in the caller's EXIT trap).

# The instance $1 RUNNING and answering ssh: a SUSPENDED one resumed (GCE refuses to start it), a
# TERMINATED or STOPPED one started, one mid-suspend or mid-stop awaited until it settles and then
# woken. Each bound passed is refused by name, the ssh one with ssh's last error (an IAP 4003
# "failed to connect to backend" while the VM's sshd is not yet up).
wake_vm() {
  local name="$1" hold_url_arg="${2:-}" status="" now err="" i
  for i in $(seq 1 120); do
    status="$(remote_retry "describe $name" gcloud compute instances describe "$name" \
      --zone "$ZONE" --project "$PROJECT" --format='value(status)')" \
      || { echo "wake: cannot describe $name" >&2; exit 1; }
    case "$status" in
      RUNNING) break ;;
      SUSPENDED | TERMINATED | STOPPED)
        local verb=start
        [ "$status" = SUSPENDED ] && verb=resume
        echo "== wake: $name $status; $verb"
        if ! err="$(remote_retry "$verb $name" gcloud compute instances "$verb" "$name" --zone "$ZONE" --project "$PROJECT" 2>&1 >/dev/null)"; then
          # A refusal for quota (the project's IN_USE_ADDRESSES, when a release's slot and the
          # active pair hold every address) is no race: nothing else can start the VM either.
          if grep -qE "Quota '|QUOTA_EXCEEDED|IN_USE_ADDRESSES" <<<"$err"; then
            echo "wake: $verb $name refused for quota: $(grep -E "Quota '|QUOTA_EXCEEDED|IN_USE_ADDRESSES" <<<"$err" | sed 's/^[ -]*//' | tr '\n' ' ')" >&2
            exit 1
          fi
          # The front door (or the UI server, for the sandbox VM) may have woken it first: a
          # refusal that found it moved on is that race, asked again; one that did not is the
          # deploy's failure.
          now="$(remote_retry "describe $name" gcloud compute instances describe "$name" \
            --zone "$ZONE" --project "$PROJECT" --format='value(status)')" \
            || { echo "wake: cannot describe $name" >&2; exit 1; }
          [ "$now" != "$status" ] || { echo "wake: $verb $name ($status) failed: $err" >&2; exit 1; }
        fi
        ;;
    esac
    [ "$i" = 120 ] && { echo "wake: $name still $status after 600s" >&2; exit 1; }
    sleep 5
  done
  # Start the keepalive before the ssh wait: the node is RUNNING but sshd may take a few seconds to
  # answer IAP probes. Without the hold, the front door sees no /health traffic during this window
  # and can re-suspend the coordinator (patch 5, 2026-12-05: re-suspended at 21:12 ET after the
  # resume at 20:51 ET because the first IAP ssh probe hung and hold_awake had not yet started).
  [ -z "$hold_url_arg" ] || hold_awake "$hold_url_arg"
  # This loop is the probe's retry (REMOTE_ATTEMPTS=1: ssh_node's own would multiply it), and
  # like it prints each failed attempt with its count.
  for i in $(seq 1 60); do
    if err="$(NODE="$name" REMOTE_ATTEMPTS=1 ssh_node true 2>&1 >/dev/null)"; then
      echo "== wake: $name RUNNING, ssh answers after $((i * 5 - 5))s"
      return 0
    fi
    echo "wake: $name ssh attempt $i of 60 failed: $(tail -n 1 <<<"$err")" >&2
    sleep 5
  done
  echo "wake: $name is RUNNING but ssh did not answer in 300s; last error: $(tail -n 3 <<<"$err")" >&2
  exit 1
}

# The demo the sandbox VM's hold asks after: the first of the tier's bundles.
sandbox_demo() {
  tr -d '[:space:]' < "$REPO/packaging/linux/demo-stores/sandbox-tier-bundles" | cut -d, -f1
}

# What hold_awake asks for, to hold the VM $1 awake. The coordinator: /health, through the front
# door, which resets its idle clock. The sandbox VM: a demo's status (GET /public/demos/<demo>/status),
# which the coordinator's UI server routes to the sandbox tier and the tier counts as use of it
# (demo_sandbox.demo_status calls used()): one request through the front door holds both.
hold_url() {
  if [ "$1" = "$SANDBOX_NODE" ]; then
    echo "$SITE/public/demos/$(sandbox_demo)/status"
  else
    echo "$SITE/health"
  fi
}

# One request to $1 a minute until release_awake, or until the deploy's own process is gone. Its
# answer is not checked: a restart in progress refuses it, and the next minute's asks again. It
# replaces every hold before it. KEEPALIVE_PID lists each hold's process (hold_slot adds one).
KEEPALIVE_PID=""
hold_awake() {
  release_awake
  local parent=$$
  ( while kill -0 "$parent" 2>/dev/null; do curl -s -o /dev/null --max-time 20 "$1" || true; sleep 60; done ) \
    </dev/null >/dev/null 2>&1 &
  KEEPALIVE_PID=$!
}

# Every hold let go.
release_awake() {
  local pid
  for pid in $KEEPALIVE_PID; do kill "$pid" 2>/dev/null || true; done
  KEEPALIVE_PID=""
}

# Each of the instances $@ woken (wake_vm), in order, and held awake from the moment it is up.
# Named coordinator first, sandbox VM second: the coordinator is held while the sandbox VM wakes,
# and the sandbox VM's hold (hold_url) then holds both.
# The hold URL is passed to wake_vm so hold_awake starts before the ssh wait: a resume at 20:51 ET
# was followed by an IAP ssh probe that hung, and without a hold the front door re-suspended the
# coordinator at 21:12 ET because it saw no /health traffic during the wait (patch 5, 2026-12-05).
wake_and_hold() {
  local vm url
  for vm in "$@"; do
    url="$(hold_url "$vm")"
    wake_vm "$vm" "$url"
  done
}

# ── A release's new pair (REQ-2421) ─────────────────────────────────────────────────────────────
# Until the cutover the front door sends the site to the old pair, so hold_url's requests never
# reach the new one: its coordinator falls to the cost guard's rule for any other VM (stopped,
# TERMINATED) and its sandbox VM suspends itself once its tier sees no use (stop_idle_sandbox_vm).
# A resumed 519 release found both down and failed on ssh 255 (cloud-519-release-11, -13).

# The release's coordinator $1 (VPC address $2) and its sandbox VM $3, if it has one, woken
# (wake_vm: TERMINATED started, SUSPENDED resumed) and held with hold_slot, beside any hold already
# running (the old coordinator's). The hold is what hold_url asks for, sent through the new pair.
wake_slot_and_hold() {
  local coordinator="$1" address="$2" sandbox="${3:-}" url
  wake_vm "$coordinator"
  [ -z "$sandbox" ] || wake_vm "$sandbox"
  if [ -n "$sandbox" ]; then url="$SITE/public/demos/$(sandbox_demo)/status"; else url="$SITE/health"; fi
  hold_slot "$coordinator" "$address" "$url"
}

# One request to $3 a minute, asked on the node $1 to its VPC address $2 under the site's name (as
# open_private_site's tunnel asks it), until release_awake or the deploy's exit. Its answer is not
# checked, as hold_awake's is not. The sandbox tier counts its status probe as use, and the UI server
# resumes the tier's VM on a request that finds it down (provisa/sandbox_wake.py). Added to the
# holds running, not in place of them.
hold_slot() {
  local parent=$$ node="$1" connect url="$3"
  connect="$(site_host):443:$2:443"
  ( while kill -0 "$parent" 2>/dev/null; do
      NODE="$node" REMOTE_ATTEMPTS=1 ssh_node "curl -s -o /dev/null --max-time 20 --connect-to $connect $url" || true
      sleep 60
    done ) </dev/null >/dev/null 2>&1 &
  KEEPALIVE_PID="${KEEPALIVE_PID:+$KEEPALIVE_PID }$!"
}
