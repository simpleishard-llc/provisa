#!/usr/bin/env bash
# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# The cloud.provisa.dev node, shared by its two deploys: scripts/deploy-cloud.sh (a source
# hot-patch between releases) and scripts/deploy-cloud-release.sh (REQ-1989: a release installed
# from its own artifacts). Sourced, never executed. The caller sets REPO (the checkout) and STAGE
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
# names the file each attempt reads its standard input from (set_node_env's value).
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
# stack is recreated. deploy-cloud-release.sh recreates the stack itself (recreate_stack).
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
# applied from (deploy-cloud-release.sh reads its terraform state there too, CLOUD_TF_DIR). Not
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
COMMERCE_FILL=""
plan_commerce_env() {
  local env_dump k want
  COMMERCE_FILL=""
  env_dump="$(ssh_node "sudo docker exec $API_CONTAINER printenv | grep -E '^STRIPE_' || true" | tr -d '\r')"
  for k in $COMMERCE_KEYS $COMMERCE_CREDENTIAL_KEYS; do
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

# REQ-1562, REQ-1564: the eight price ids, the webhook secret, and the secret and publishable key
# the mode selects, in the environment the API container is to run with. Each script that sources
# this defines commerce_env, which prints that environment's STRIPE_ settings one KEY=value per
# line: deploy-cloud.sh the values the compose it installs will hand the recreated container,
# BEFORE anything is pushed, so a node that cannot bill is refused before it changes;
# deploy-cloud-release.sh the running container's, once its recreate has brought it up.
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

# The running API container's STRIPE_ settings: deploy-cloud-release.sh's commerce_env.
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

# Distributions that are not part of this source tree but that the deployed node runs on top of it.
# provisa.core.commerce is the ONE seam they bind to (REQ-1473) and every hook there no-ops when the
# import fails, so a checkout without them deploys a node that runs — it just has no billing. The
# hook is sourced rather than executed: it patches the same containers through ssh_node/scp_node and
# has no business re-deriving the node, the zone or the container list.
push_plugins() {
  local hook="$COMMERCIAL_DIR/deploy-plugin.sh"
  if [ ! -f "$hook" ]; then
    echo "== no private plugins at $COMMERCIAL_DIR; the node deploys without them"
    return 0
  fi
  # shellcheck source=/dev/null
  . "$hook"
  # The hook reads the plugin's tree under $REPO: the checkout COMMERCIAL_DIR is in.
  REPO="${COMMERCIAL_DIR%/.claude/commercial}" CONTAINERS="$(node_containers)" push_commercial
}

# Runs SQL against the control plane, the control-db service on the coordinator. A throwaway psql
# container is joined to the API container's own network, because that network is what reaches
# control-db (and, run against the sandbox VM, the coordinator's control-db address); the DSN is read
# out of the API container's env inside the remote shell and passed by file, so the password stays
# out of both the transcript and the node's process list. The +driver part of the SQLAlchemy URL is
# stripped because libpq rejects it.
run_sql() {
  local sql_file="$1" label="$2"
  local b64
  b64="$(base64 < "$sql_file" | tr -d '\n')"
  ssh_node "set -e
    echo $b64 | base64 -d | sudo tee /tmp/provisa-$label.sql >/dev/null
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
  address="$(node_vpc_address)"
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

# ── The control DB's disk across a blue/green release (REQ-2421) ─────────────────────────────
# terraform/gcp-saas/main.tf google_compute_disk.control_db, attached to the coordinator under
# CONTROL_DB_DEVICE, the name control-db-mount.sh mounts by. A blue/green release:
#   1. control_db_test_copy NEW: a snapshot of the disk, a disk made from it, attached to the new
#      coordinator NEW under the same device name; NEW is tested on the rows as of the snapshot.
#   2. control_db_cutover OLD NEW COPY: OLD and NEW stop, the disk moves from OLD to NEW in COPY's
#      place, NEW starts on it; COPY and its snapshot are deleted and read back.
#   3. control_db_swap_back NEW OLD, within the rollback window: the disk moves back to OLD, with
#      every write NEW made since the cutover.
CONTROL_DB_DISK="${CONTROL_DB_DISK:-provisa-saas-control-db}"
CONTROL_DB_DEVICE="provisa-control-db"
# terraform's type for the disk; a copy made from its snapshot is the same kind of disk.
CONTROL_DB_DISK_TYPE="pd-balanced"
# Snapshots are kept in the disk's region (a regional snapshot bills less than a multi-region one).
CONTROL_DB_SNAPSHOT_REGION="${ZONE%-*}"

# gcloud compute $@ in $ZONE, retried only when the call never reached GCE.
gce_zonal() {
  remote_retry "gcloud compute $1 $2" gcloud compute "$@" --zone "$ZONE" --project "$PROJECT"
}

# Fails unless the GCE resource $2 of kind $1 (disks, snapshots; any further arguments go to the
# describe) is gone ("was not found"); any other failure is no answer and fails too.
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

# Prints the name of the copy attached to the new coordinator $1. The snapshot is crash-consistent
# while the old coordinator writes, which PostgreSQL recovers from as from a power loss.
control_db_test_copy() {
  local new="$1" stamp snapshot copy
  stamp="$(date -u +%Y%m%d%H%M%S)"
  snapshot="$CONTROL_DB_DISK-$stamp"
  copy="$CONTROL_DB_DISK-test-$stamp"
  echo "== control DB disk: snapshot $snapshot" >&2
  gce_zonal disks snapshot "$CONTROL_DB_DISK" --snapshot-names "$snapshot" \
    --storage-location "$CONTROL_DB_SNAPSHOT_REGION" >&2
  echo "== control DB disk: test copy $copy, attached to $new" >&2
  gce_zonal disks create "$copy" --source-snapshot "$snapshot" --type "$CONTROL_DB_DISK_TYPE" \
    --labels project=provisa,deployment=saas >&2
  gce_zonal instances attach-disk "$new" --disk "$copy" --device-name "$CONTROL_DB_DEVICE" >&2
  printf '%s\n' "$copy"
}

# The disk moves from the old coordinator $1 to the new one $2, in place of its test copy $3.
control_db_cutover() {
  local old="$1" new="$2" copy="$3" snapshot
  case "$copy" in
    "$CONTROL_DB_DISK"-test-*) snapshot="$CONTROL_DB_DISK-${copy#"$CONTROL_DB_DISK"-test-}" ;;
    *) echo "$copy is not a test copy of $CONTROL_DB_DISK" >&2; exit 1 ;;
  esac
  echo "== control DB disk: cutover $old -> $new"
  gce_zonal instances stop "$new"
  gce_zonal instances stop "$old"
  gce_zonal instances detach-disk "$old" --disk "$CONTROL_DB_DISK"
  gce_zonal instances detach-disk "$new" --disk "$copy"
  gce_zonal instances attach-disk "$new" --disk "$CONTROL_DB_DISK" --device-name "$CONTROL_DB_DEVICE"
  gce_zonal instances start "$new"
  echo "== control DB disk: deleting the test copy $copy and its snapshot $snapshot"
  gce_zonal disks delete "$copy" --quiet
  remote_retry "delete snapshot $snapshot" gcloud compute snapshots delete "$snapshot" --project "$PROJECT" --quiet
  require_gone disks "$copy" --zone "$ZONE"
  require_gone snapshots "$snapshot"
}

# Rollback: the disk moves from the new coordinator $1 back to the old one $2.
control_db_swap_back() {
  local new="$1" old="$2"
  echo "== control DB disk: back $new -> $old"
  gce_zonal instances stop "$new"
  gce_zonal instances detach-disk "$new" --disk "$CONTROL_DB_DISK"
  gce_zonal instances attach-disk "$old" --disk "$CONTROL_DB_DISK" --device-name "$CONTROL_DB_DEVICE"
  gce_zonal instances start "$old"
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

# $1, when given, is the release to pin (deploy-cloud-release.sh passes the tag it installs);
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
    code=$(curl -s -o /dev/null -w '%{http_code}' -H 'Accept: text/html' -H 'Sec-Fetch-Dest: document' -H 'Sec-Fetch-Mode: navigate' "$SITE/") || code="unreachable"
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
  for i in $(seq 1 90); do
    code=$(curl -s -o /dev/null -w '%{http_code}' "$SITE/health") || code="unreachable"
    [ "$code" = "200" ] && { echo "$SITE/health -> 200 after $((i * 2))s"; return 0; }
    sleep 2
  done
  echo "$SITE/health -> $code (never reached 200)" >&2
  diagnose_containers
  return 1
}

# REQ-1562: the env keys preflight_commerce asserts are only half of what signup needs -- the OTHER
# half is the plugin that reads them. provisa.core.commerce imports provisa_commercial inside a try
# and every hook no-ops when it fails, which is right for a self-hosted install and wrong for this
# node: a hosted deployment whose seam is off mounts no /billing routes at all, so the signup page's
# GET /billing/catalog has no route and "Get started" cannot create an organization. The seam is
# silent by design, so the deploy is what has to speak. Asserted AFTER the restart, because
# push_plugins is what lands the tree and the import is resolved once per process.
#
# Only when the deploy carries the plugin (COMMERCIAL_DIR): push_plugins already treats its absence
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

# The end-to-end signal for this topology: /health only proves the app started, and the app starts
# whether or not it can reach a shard. A query is what wakes the shard and proves the path from the
# control plane through the GKE provisioner to the Trino shard is live. verify_engine needs no
# account: a release deploy resets the control plane to zero accounts, so no user exists to ask
# the site as. It runs scripts/cloud_engine_probe.py inside the API container instead, which
# resolves, wakes and dials the engine through the app's own code and proves by the coordinator's
# id that the pinned engine answered (see the probe's docstring). One check serves every arm.
verify_engine() {
  echo "== verifying the engine path (cold start may take ~90s)"
  # The probe runs in the API container as python's stdin, sent base64 so its text needs no
  # quoting through the two shells. It prints the engine, shard, coordinator and query id that
  # answered.
  local probe answer errfile
  probe="$(base64 <"$REPO/scripts/cloud_engine_probe.py" | tr -d '\n')"
  errfile="$(mktemp)"
  answer="$(ssh_node "echo $probe | base64 -d | sudo docker exec -i $API_CONTAINER python - $ENGINE_PIN" 2>"$errfile" | tr -d '\r')" || {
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
# answer is not checked: a restart in progress refuses it, and the next minute's asks again.
KEEPALIVE_PID=""
hold_awake() {
  release_awake
  local parent=$$
  ( while kill -0 "$parent" 2>/dev/null; do curl -s -o /dev/null --max-time 20 "$1" || true; sleep 60; done ) \
    </dev/null >/dev/null 2>&1 &
  KEEPALIVE_PID=$!
}

release_awake() {
  [ -z "$KEEPALIVE_PID" ] || kill "$KEEPALIVE_PID" 2>/dev/null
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
