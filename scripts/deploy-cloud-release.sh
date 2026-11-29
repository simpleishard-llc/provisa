#!/usr/bin/env bash
# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# Deploy cloud.provisa.dev by installing a release from its own artifacts (REQ-1989, amended
# 2026-11-28): the release's AppImage, core image assets and Trino plugins, as a customer receives
# them, for one tag. Nothing from this checkout's source tree reaches the node; the checkout
# supplies only this script, its library and the private plugin hook (push_plugins).
#
#   scripts/deploy-cloud-release.sh <tag>                # e.g. v0.1.0-alpha.513
#   scripts/deploy-cloud-release.sh --check-only <tag>   # check, render and asset check; nothing
#                                                        # on the node is touched
#
# Steps, in order, each failing by name:
#   check     the tag is a published release and its engine images are on the registry
#   render    the release's own installer: terraform/gcp-saas's coordinator startup-script at the
#             tag, rendered by a terraform plan of that instance (-refresh=false, -lock=false, on a
#             copy of the deployment's state and variables, $CLOUD_TF_DIR). The plan is read and
#             thrown away: nothing is applied, so the instance's metadata is not changed. Then every
#             asset the rendered script downloads is checked against the release's assets, and one
#             the release lacks is refused by name.
#   wake      the node is started by a hit on the site (the front door wakes it), then awaited
#             until GCE reports RUNNING and ssh answers
#   wait      the node's own startup script has finished and the current stack is up
#             (compose-provisa-1 running, /health 200), then apt is idle: a fresh boot's own apt
#             run held the package lists' lock and the 515 install failed on it (wait_for_apt).
#             The images the running stack uses are recorded (record_running_images).
#   install   the rendered startup-script, run detached on the node. It downloads the tag's
#             assets, checks them against the release's sha256 manifest, loads the images and
#             writes the tag's compose and config. provisa.env keeps every key the installer does
#             not set (write_env_file). The source hot-patch's overlay is removed first, so the
#             stack runs the release image's own code.
#   recreate  the release's engine images pinned, the stack recreated on the new images and
#             proven to run them
#   reset     accounts and orgs back to the first start, as deploy-cloud.sh reset does
#   verify    as deploy-cloud.sh reset verifies: site, API, demo data set (orgs=, accounts=,
#             sources=, tables=, org_registry view, zero accounts), engine path, org base domain,
#             commercial seam
#   prune     the coordinator's images that neither the stack replaced nor the new one uses, the
#             images of every older release (they filled the 97G disk before 515)
#   sandbox   the sandbox tier's VM installs its release from its own startup script, which only a
#             boot runs (a resume does not): the release is pinned in $CLOUD_TF_DIR/terraform.tfvars
#             (provisa_version, engine_image, zaychik_image), the sandbox instance alone applied,
#             the hot-patch overlay removed from the VM, the VM stopped and started, and the
#             release proven to serve there
#
# Env overrides: those of scripts/cloud-node-lib.sh, GITHUB_REPO, and CLOUD_TF_DIR: the directory
# holding the deployment's terraform.tfvars, *.auto.tfvars, terraform.tfstate and initialised
# providers (.terraform/providers), by default terraform/gcp-saas in this repository's primary
# checkout, where the deployment is applied from (the sandbox step applies there). A variable the tag's module requires that those
# files do not set is given as TF_VAR_<name>, or the render fails naming it.
set -Eeuo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STAGE="$(mktemp -d)"
KEEPALIVE_PID=""
trap '[ -z "$KEEPALIVE_PID" ] || kill "$KEEPALIVE_PID" 2>/dev/null; rm -rf "$STAGE"' EXIT
# Every step refuses by name, and this names whatever `set -e` stops on that a step did not: the
# 513 deploy ended with status 1 right after "== commerce env" and nothing said why (a read of a
# missing .env under pipefail). -E carries the trap into functions and command substitutions.
trap 'echo "deploy: stopped at line $LINENO, exit $?: $BASH_COMMAND" >&2' ERR
# shellcheck source=cloud-node-lib.sh
. "$REPO/scripts/cloud-node-lib.sh"

CHECK_ONLY=""
if [ "${1:-}" = --check-only ]; then
  CHECK_ONLY=1
  shift
fi
TAG="${1:-}"
case "$TAG" in
  v[0-9]*) ;;
  *) echo "usage: $(basename "$0") [--check-only] <release tag, e.g. v0.1.0-alpha.513>" >&2; exit 2 ;;
esac

GITHUB_REPO="${GITHUB_REPO:-simpleishard-llc/provisa}"
CLOUD_TF_DIR="${CLOUD_TF_DIR:-$(git -C "$REPO" worktree list --porcelain | sed -n '1s/^worktree //p')/terraform/gcp-saas}"
# The rendered installer and the release's asset list (render_startup, check_startup_assets).
STARTUP="$STAGE/startup.sh"
ASSETS="$STAGE/assets"
# Where the tag's installer runs and logs on the node, root-only: the startup script it runs
# carries the deployment's secrets.
RELEASE_DIR="/root/.provisa/release/$TAG"
INSTALL_UNIT="provisa-release-install"
SENTINEL="/root/.provisa/.first-launch-complete"
IMAGES_MARKER="/root/.provisa/images/.version"
APP_IMAGE="provisa/provisa:local"
# The deployment's variables the release pins for the sandbox VM's apply (pin_sandbox_release).
TFVARS="$CLOUD_TF_DIR/terraform.tfvars"
SANDBOX_CONTAINER="compose-provisa-sandbox-1"
# The image ids the stack ran before the install (record_running_images); prune_old_images keeps them.
PRIOR_IMAGES="$STAGE/prior-images"
# The sha256 of the startup-script the sandbox apply wrote (pin_sandbox_release).
SANDBOX_STARTUP_SHA="$STAGE/sandbox-startup.sha256"

# The release published, and the engine pods' images on the registry, which GKE pulls by the tag
# push_engine_env pins. What the installer downloads is checked against $ASSETS after the render.
check_release() {
  echo "== check: release $TAG"
  gh release view "$TAG" --repo "$GITHUB_REPO" --json assets --jq '.assets[].name' > "$ASSETS" \
    || { echo "check: $TAG is not a release of $GITHUB_REPO" >&2; exit 1; }
  echo "   $(wc -l < "$ASSETS" | tr -d ' ') assets published"
  local name
  for name in provisa-trino-engine provisa-zaychik; do
    docker manifest inspect "$IMAGE_REGISTRY/$name:$TAG" >/dev/null \
      || { echo "check: $IMAGE_REGISTRY/$name:$TAG is not on the registry" >&2; exit 1; }
  done
  echo "   $IMAGE_REGISTRY/{provisa-trino-engine,provisa-zaychik}:$TAG present"
}

# The release's own installer: the coordinator's startup-script as the tag's terraform/gcp-saas
# renders it for this deployment. The tag's tree (the module reads files from elsewhere in it), a
# copy of the deployment's variables and state, and a plan of the coordinator alone: -refresh=false
# reads nothing back from GCP, -lock=false takes no lock on a state that is only a copy. The plan
# is the render; it is never applied, so no standing state changes. A plan that would do more than
# update the instance in place (a replace, a create) has values it cannot know yet, and is refused.
render_startup() {
  echo "== render: terraform/gcp-saas startup-script at $TAG"
  local src="$STAGE/src" tf="$STAGE/src/terraform/gcp-saas" f actions
  [ -f "$CLOUD_TF_DIR/terraform.tfstate" ] \
    || { echo "render: no terraform.tfstate in $CLOUD_TF_DIR (CLOUD_TF_DIR)" >&2; exit 1; }
  [ -d "$CLOUD_TF_DIR/.terraform/providers" ] \
    || { echo "render: no initialised providers in $CLOUD_TF_DIR/.terraform/providers (CLOUD_TF_DIR)" >&2; exit 1; }
  git -C "$REPO" fetch --quiet origin "refs/tags/$TAG:refs/tags/$TAG" \
    || { echo "render: cannot fetch tag $TAG" >&2; exit 1; }
  mkdir -p "$src"
  git -C "$REPO" archive "$TAG" | tar -x -C "$src" \
    || { echo "render: cannot extract the tree of $TAG" >&2; exit 1; }
  [ -f "$tf/main.tf" ] || { echo "render: $TAG has no terraform/gcp-saas/main.tf" >&2; exit 1; }
  for f in "$CLOUD_TF_DIR"/terraform.tfvars "$CLOUD_TF_DIR"/*.auto.tfvars "$CLOUD_TF_DIR"/terraform.tfstate; do
    [ -f "$f" ] && install -m 600 "$f" "$tf/"
  done
  ( cd "$tf" && terraform init -input=false -no-color -plugin-dir="$CLOUD_TF_DIR/.terraform/providers" ) \
    > "$STAGE/tf-init.log" 2>&1 \
    || { echo "render: terraform init failed:" >&2; tail -n 30 "$STAGE/tf-init.log" >&2; exit 1; }
  ( cd "$tf" && terraform plan -input=false -no-color -refresh=false -lock=false \
      -target=google_compute_instance.coordinator \
      -var "provisa_version=$TAG" -var "github_repo=$GITHUB_REPO" \
      -var "engine_image=$IMAGE_REGISTRY/provisa-trino-engine:$TAG" \
      -var "zaychik_image=$IMAGE_REGISTRY/provisa-zaychik:$TAG" -out=coordinator.tfplan ) \
    > "$STAGE/tf-plan.log" 2>&1 \
    || { echo "render: terraform plan failed:" >&2; grep -A12 '^Error' "$STAGE/tf-plan.log" >&2; exit 1; }
  ( cd "$tf" && terraform show -json coordinator.tfplan ) > "$STAGE/plan.json" \
    || { echo "render: cannot read the plan" >&2; exit 1; }
  actions="$(jq -r '.resource_changes[] | select(.address == "google_compute_instance.coordinator") | .change.actions | join(",")' "$STAGE/plan.json")"
  case "$actions" in
    update | no-op) ;;
    *) echo "render: the plan would ${actions:-not touch} google_compute_instance.coordinator, not update it in place" >&2; exit 1 ;;
  esac
  jq -e -r '.resource_changes[] | select(.address == "google_compute_instance.coordinator") | .change.after.metadata["startup-script"] // empty' \
    "$STAGE/plan.json" > "$STARTUP" && [ -s "$STARTUP" ] \
    || { echo "render: the plan renders no startup-script for google_compute_instance.coordinator" >&2; exit 1; }
  chmod 600 "$STARTUP"
  bash -n "$STARTUP" || { echo "render: the rendered startup-script does not parse" >&2; exit 1; }
  grep -qE "^[[:space:]]*export PROVISA_VERSION=\"$TAG\"[[:space:]]*$" "$STARTUP" \
    || { echo "render: the rendered startup-script does not export PROVISA_VERSION=$TAG" >&2; exit 1; }
  grep -qF -- "--role control-plane" "$STARTUP" \
    || { echo "render: the rendered startup-script does not install a control plane" >&2; exit 1; }
  check_startup_images "$STARTUP" "$TAG" || exit 1
  echo "   $(wc -l < "$STARTUP" | tr -d ' ') lines, release $TAG"
}

# The engine pods' images in the rendered startup-script are the release's. The plan pins them with
# -var: the deployment's terraform.tfvars names whatever image its last apply ran (on 2026-11-28,
# ghcr.io/kenstott/...:alpha.391 and zaychik alpha.344), the installer exports what the render gives
# it, and boot's converge_boot_shard rolls the shard to exactly that. Arguments: the script, the tag.
check_startup_images() {
  local script="$1" tag="$2" key want have
  for key in PROVISA_ENGINE_IMAGE:provisa-trino-engine PROVISA_ZAYCHIK_IMAGE:provisa-zaychik; do
    want="$IMAGE_REGISTRY/${key#*:}:$tag"
    key="${key%%:*}"
    have="$(sed -n "s/^[[:space:]]*export $key=\"\([^\"]*\)\"[[:space:]]*$/\1/p" "$script")"
    [ "$have" = "$want" ] \
      || { echo "render: the rendered startup-script exports $key='${have:-<unset>}', not $want" >&2; return 1; }
  done
}

# Every download in the rendered startup-script is an asset of the release. Arguments: the script,
# the release's asset names (one per line), the release (owner/name), the tag. Its downloads are
# "$gh_base/<name>" (gh_base must be the release's download URL) and the manifest loop
# `for asset in $(awk '{print $2}' /opt/<manifest>)`, whose manifest is fetched from the release
# here and read. Any other download, or a name it cannot resolve, is refused by name.
check_startup_assets() {
  local script="$1" assets="$2" repo="$3" tag="$4"
  local want="https://github.com/$repo/releases/download/$tag" base name manifest fetched=0 bad=0
  echo "== check: the startup-script's downloads against release $tag"
  base="$(sed -n 's/^[[:space:]]*gh_base="\([^"]*\)"[[:space:]]*$/\1/p' "$script")"
  [ -n "$base" ] || { echo "check: the startup-script sets no gh_base" >&2; return 1; }
  [ "$(grep -c . <<<"$base")" = 1 ] || { echo "check: the startup-script sets gh_base more than once" >&2; return 1; }
  [ "$base" = "$want" ] || { echo "check: the startup-script downloads from $base, not $want" >&2; return 1; }
  # A release URL written out instead of through gh_base is a download this check would not see.
  if grep -v '^[[:space:]]*gh_base=' "$script" | grep -F "releases/download/" >/dev/null; then
    echo "check: the startup-script downloads from a release URL other than gh_base:" >&2
    grep -v '^[[:space:]]*gh_base=' "$script" | grep -F "releases/download/" >&2
    return 1
  fi
  # The names are the startup-script's own text ("$gh_base/<name>"), matched as written: the
  # single-quoted $ is literal on purpose.
  # shellcheck disable=SC2016
  while read -r name; do
    case "$name" in
      '$asset')
        manifest="$(sed -n "s|^[[:space:]]*for asset in \$(awk '{print \$2}' /opt/\([^)]*\)); do[[:space:]]*$|\1|p" "$script")"
        [ "$(grep -c . <<<"$manifest")" = 1 ] \
          || { echo "check: the startup-script downloads \$gh_base/\$asset outside one manifest loop" >&2; return 1; }
        grep -qF "\"\$gh_base/$manifest\"" "$script" \
          || { echo "check: the startup-script reads /opt/$manifest without downloading it from the release" >&2; return 1; }
        grep -qxF "$manifest" "$assets" || continue  # refused as its own download below
        gh release download "$tag" --repo "$repo" --pattern "$manifest" --dir "$STAGE" --clobber </dev/null \
          || { echo "check: cannot download $manifest from release $tag" >&2; return 1; }
        while read -r _ name; do
          fetched=$((fetched + 1))
          grep -qxF "$name" "$assets" \
            || { echo "check: release $tag has no asset $name (listed in $manifest)" >&2; bad=1; }
        done < "$STAGE/$manifest" ;;
      *'$'*) echo "check: the startup-script downloads \$gh_base/$name, a name this check cannot resolve" >&2; return 1 ;;
      *)
        fetched=$((fetched + 1))
        grep -qxF "$name" "$assets" || { echo "check: release $tag has no asset $name" >&2; bad=1; } ;;
    esac
  done < <(grep -o '"\$gh_base/[^"]*"' "$script" | sed 's|^"\$gh_base/||; s|"$||' | sort -u)
  [ "$fetched" -gt 0 ] || { echo "check: the startup-script downloads nothing from release $tag" >&2; return 1; }
  [ "$bad" = 0 ] || return 1
  echo "   $fetched downloads, all assets of release $tag"
}

node_status() {
  gcloud compute instances describe "$NODE" --zone "$ZONE" --project "$PROJECT" --format='value(status)'
}

# The front door starts a stopped coordinator on a hit from an address it counts as use, and
# stops it again after its idle window. A hit every 10s until GCE reports RUNNING also covers a
# node caught mid-stop (STOPPING), which a single hit would not restart.
wake_node() {
  echo "== wake: $NODE"
  local status i
  for i in $(seq 1 60); do
    status="$(node_status)" || { echo "wake: cannot describe $NODE" >&2; exit 1; }
    if [ "$status" = RUNNING ]; then
      echo "   $NODE RUNNING after $((i * 10 - 10))s"
      break
    fi
    # The hit is what wakes it; its answer (a waking page, a held or refused connection) is not
    # the result, so it is not checked. RUNNING is.
    curl -s -o /dev/null --max-time 10 "$SITE/health" || true
    [ "$i" = 60 ] && { echo "wake: $NODE still $status after 600s of hits on $SITE" >&2; exit 1; }
    sleep 10
  done
  for i in $(seq 1 60); do
    if ssh_node true >/dev/null 2>&1; then
      echo "   ssh answers after $((i * 5 - 5))s"
      return 0
    fi
    sleep 5
  done
  echo "wake: $NODE is RUNNING but ssh did not answer in 300s" >&2
  exit 1
}

# Keeps the front door from idle-stopping the node while the deploy runs: the install alone
# outlasts a short idle window, and nothing else the deploy does goes through the front door.
keep_awake() {
  ( while :; do curl -s -o /dev/null --max-time 20 "$SITE/health" || true; sleep 60; done ) &
  KEEPALIVE_PID=$!
}

# The stack up: the node's own startup script finished (it recreates the stack itself when it
# runs), compose-provisa-1 running, and /health answering. Right after a boot the container is not
# yet running, and anything that reads its environment then reads nothing.
wait_for_stack() {
  echo "== wait: $1"
  local i state
  for i in $(seq 1 120); do
    # is-active exits non-zero for every state but active; the state it prints is the answer. An
    # empty answer is an ssh that failed, asked again.
    state="$(ssh_node "systemctl is-active google-startup-scripts.service" 2>/dev/null | tr -d '\r')" || true
    [ -n "$state" ] && [ "$state" != activating ] && break
    [ "$i" = 120 ] && { echo "wait: the node's startup script still running after 1800s" >&2; exit 1; }
    sleep 15
  done
  for i in $(seq 1 120); do
    state="$(ssh_node "sudo docker inspect -f '{{.State.Status}}' $API_CONTAINER" 2>/dev/null | tr -d '\r')" || state=""
    [ "$state" = running ] && break
    [ "$i" = 120 ] && {
      echo "wait: $API_CONTAINER never running (last: ${state:-not listed})" >&2
      diagnose_containers
      exit 1
    }
    sleep 5
  done
  # Before the install the stack being replaced may be the broken one this deploy exists to replace
  # (the 513 deploy, 2026-11-28: an old hot-patch tree failed startup, /health 503, and the deploy
  # stopped here, never installing): its API is not waited for. After the recreate it is.
  [ "${2:-}" = before-install ] && return 0
  verify_api
}

# The node's apt idle: no process holds the dpkg or package lists' locks. Right after a wake the
# node's own apt run (apt-daily, unattended-upgrades) holds them, and the installer's apt-get
# failed on 515 with "Could not get lock /var/lib/apt/lists/lock". fuser exits 0 while a lock is
# held, 1 when none is; anything else is the probe's own failure (255 an ssh that failed, asked
# again; 127 no fuser on the node, refused by name).
APT_LOCKS="/var/lib/dpkg/lock-frontend /var/lib/dpkg/lock /var/lib/apt/lists/lock /var/cache/apt/archives/lock"
wait_for_apt() {
  echo "== wait: apt idle on $NODE"
  local i rc
  for i in $(seq 1 120); do
    rc=0
    ssh_node "command -v fuser >/dev/null || exit 127; sudo fuser $APT_LOCKS >/dev/null 2>&1" || rc=$?
    case "$rc" in
      1) echo "   apt idle after $((i * 15 - 15))s"; return 0 ;;
      127) echo "wait: no fuser on $NODE; cannot tell whether apt holds its locks" >&2; exit 1 ;;
    esac
    [ "$i" = 120 ] && { echo "wait: apt still holds its locks on $NODE after 1800s (last probe exit $rc)" >&2; exit 1; }
    sleep 15
  done
}

# The image ids of every container on the node, one per line, before the install replaces the
# stack: the release that was running, which prune_old_images keeps beside the new one.
container_images() {
  ssh_node "sudo docker ps -aq | xargs -r sudo docker inspect -f '{{.Image}}'" | tr -d '\r' | sort -u
}

record_running_images() {
  echo "== record: the images the running stack uses"
  container_images > "$PRIOR_IMAGES"
  [ -s "$PRIOR_IMAGES" ] || { echo "record: no container images listed on $NODE" >&2; exit 1; }
  echo "   $(wc -l < "$PRIOR_IMAGES" | tr -d ' ') images"
}

# After the new release is up and verified: every image on the node that no container uses and
# the replaced stack did not use goes, the images of every release older than those two. The
# 515 deploy found the 97G disk full with 57.7G of them. The new stack's own image must be in what
# is kept, or the listing is not trusted.
prune_old_images() {
  echo "== prune: images of releases older than the replaced and the new one"
  local current loaded all remove
  current="$(container_images)"
  loaded="$(ssh_node "sudo docker image inspect -f '{{.Id}}' $APP_IMAGE" | tr -d '\r')"
  grep -qxF "$loaded" <<<"$current" \
    || { echo "prune: $APP_IMAGE ($loaded) is not among the images $NODE's containers use" >&2; exit 1; }
  all="$(ssh_node "sudo docker images -q --no-trunc" | tr -d '\r' | sort -u)"
  remove="$(comm -23 <(printf '%s\n' "$all") <(printf '%s\n' "$current" | cat - "$PRIOR_IMAGES" | sort -u) | grep . || true)"
  if [ -z "$remove" ]; then
    echo "   nothing older on $NODE"
    return 0
  fi
  echo "   removing $(wc -l <<<"$remove" | tr -d ' ') images"
  ssh_node "sudo docker image rm -f $(tr '\n' ' ' <<<"$remove") >/dev/null" \
    || { echo "prune: docker image rm failed on $NODE" >&2; exit 1; }
  ssh_node "df -h / | tail -1"
}

# The deployment's terraform.tfvars sets each variable the sandbox pin rewrites exactly once, so
# the rewrite cannot miss one or leave a second. Checked before the node is touched.
check_sandbox_tfvars() {
  echo "== check: $TFVARS pins the sandbox's release"
  [ -f "$TFVARS" ] || { echo "check: no $TFVARS (CLOUD_TF_DIR)" >&2; exit 1; }
  local key n
  for key in provisa_version engine_image zaychik_image; do
    n="$(grep -cE "^[[:space:]]*${key}[[:space:]]*=" "$TFVARS" || true)"
    [ "$n" = 1 ] || { echo "check: $TFVARS sets $key $n times, not once" >&2; exit 1; }
  done
}

ssh_sandbox() { NODE="$SANDBOX_NODE" ssh_node "$1"; }

sandbox_status() {
  gcloud compute instances describe "$SANDBOX_NODE" --zone "$ZONE" --project "$PROJECT" --format='value(status)'
}

# The release written into the deployment's terraform.tfvars and the sandbox instance alone
# applied, so its startup-script metadata installs the tag at its next boot. The 515 deploy left
# provisa_version at alpha.509 and the sandboxes served a 509 API to the 515 UI. Only an in-place
# update of the instance is applied; a replace or a create is refused.
pin_sandbox_release() {
  echo "== sandbox: pin release $TAG in $TFVARS and apply $SANDBOX_NODE"
  local actions
  awk -v tag="$TAG" -v engine="$IMAGE_REGISTRY/provisa-trino-engine:$TAG" \
      -v zaychik="$IMAGE_REGISTRY/provisa-zaychik:$TAG" '
    /^[[:space:]]*provisa_version[[:space:]]*=/ { print "provisa_version = \"" tag "\""; next }
    /^[[:space:]]*engine_image[[:space:]]*=/ { print "engine_image = \"" engine "\""; next }
    /^[[:space:]]*zaychik_image[[:space:]]*=/ { print "zaychik_image = \"" zaychik "\""; next }
    { print }' "$TFVARS" > "$STAGE/terraform.tfvars"
  # cat over it keeps the file's own mode and owner.
  cat "$STAGE/terraform.tfvars" > "$TFVARS"
  ( cd "$CLOUD_TF_DIR" && terraform plan -input=false -no-color \
      -target='google_compute_instance.sandbox[0]' -out="$STAGE/sandbox.tfplan" ) \
    > "$STAGE/tf-sandbox-plan.log" 2>&1 \
    || { echo "sandbox: terraform plan failed:" >&2; grep -A12 '^Error' "$STAGE/tf-sandbox-plan.log" >&2; exit 1; }
  (cd "$CLOUD_TF_DIR" && terraform show -json "$STAGE/sandbox.tfplan") > "$STAGE/sandbox-plan.json" \
    || { echo "sandbox: cannot read the plan" >&2; exit 1; }
  actions="$(jq -r '.resource_changes[] | select(.address == "google_compute_instance.sandbox[0]") | .change.actions | join(",")' "$STAGE/sandbox-plan.json")"
  case "$actions" in
    update | no-op) ;;
    *) echo "sandbox: the plan would ${actions:-not touch} google_compute_instance.sandbox[0], not update it in place" >&2; exit 1 ;;
  esac
  # The startup-script the VM will run, as its metadata holds it (no trailing newline): its run is
  # complete when it records this sha256 (reinstall_sandbox).
  jq -e -j '.resource_changes[] | select(.address == "google_compute_instance.sandbox[0]") | .change.after.metadata["startup-script"] // empty' \
    "$STAGE/sandbox-plan.json" > "$STAGE/sandbox-startup.sh" && [ -s "$STAGE/sandbox-startup.sh" ] \
    || { echo "sandbox: the plan renders no startup-script for google_compute_instance.sandbox[0]" >&2; exit 1; }
  openssl dgst -sha256 -r "$STAGE/sandbox-startup.sh" | cut -d' ' -f1 > "$SANDBOX_STARTUP_SHA"
  ( cd "$CLOUD_TF_DIR" && terraform apply -input=false -no-color "$STAGE/sandbox.tfplan" ) \
    > "$STAGE/tf-sandbox-apply.log" 2>&1 \
    || { echo "sandbox: terraform apply failed:" >&2; grep -A12 '^Error' "$STAGE/tf-sandbox-apply.log" >&2; exit 1; }
  echo "   google_compute_instance.sandbox[0]: $actions"
}

# The sandbox VM up and answering ssh: resumed when suspended (GCE refuses to start it), started
# when stopped.
wake_sandbox() {
  echo "== sandbox: wake $SANDBOX_NODE"
  local status i
  status="$(sandbox_status)" || { echo "sandbox: cannot describe $SANDBOX_NODE" >&2; exit 1; }
  case "$status" in
    SUSPENDED) gcloud compute instances resume "$SANDBOX_NODE" --zone "$ZONE" --project "$PROJECT" >/dev/null ;;
    TERMINATED | STOPPED) gcloud compute instances start "$SANDBOX_NODE" --zone "$ZONE" --project "$PROJECT" >/dev/null ;;
  esac
  for i in $(seq 1 60); do
    ssh_sandbox true >/dev/null 2>&1 && { echo "   ssh answers after $((i * 5 - 5))s (was $status)"; return 0; }
    sleep 5
  done
  echo "sandbox: $SANDBOX_NODE did not answer ssh in 300s (was $status)" >&2
  exit 1
}

# The source hot-patch's compose extension, which mounts its tree over the image's /app, gone
# from the sandbox VM as install_release removes it from the coordinator: on 515 one from 11-25
# masked the release image there.
remove_sandbox_overlay() {
  echo "== sandbox: remove $OVERLAY_EXT on $SANDBOX_NODE"
  ssh_sandbox "sudo rm -f $OVERLAY_EXT" || { echo "sandbox: cannot remove $OVERLAY_EXT on $SANDBOX_NODE" >&2; exit 1; }
  if ssh_sandbox "sudo test -e $OVERLAY_EXT"; then
    echo "sandbox: $OVERLAY_EXT is still on $SANDBOX_NODE" >&2
    exit 1
  fi
}

# A boot runs the startup-script the apply just wrote; a resume would not. The run is complete
# when it records its own script's sha256 as its last line (main.tf base_startup): the sha256 of
# the script the apply wrote.
reinstall_sandbox() {
  echo "== sandbox: stop and start $SANDBOX_NODE so its startup-script installs $TAG"
  gcloud compute instances stop "$SANDBOX_NODE" --zone "$ZONE" --project "$PROJECT" -q >/dev/null \
    || { echo "sandbox: cannot stop $SANDBOX_NODE" >&2; exit 1; }
  gcloud compute instances start "$SANDBOX_NODE" --zone "$ZONE" --project "$PROJECT" -q >/dev/null \
    || { echo "sandbox: cannot start $SANDBOX_NODE" >&2; exit 1; }
  local i state unit started want have
  want="$(cat "$SANDBOX_STARTUP_SHA")"
  for i in $(seq 1 240); do
    sleep 15
    # A failed poll (the VM still booting, an ssh hiccup) is asked again. The unit's start time is
    # monotonic, 0 until it has started in this boot: inactive with a start time is a run ended.
    state="$(ssh_sandbox "systemctl show -p ActiveState --value google-startup-scripts.service; \
      systemctl show -p ExecMainStartTimestampMonotonic --value google-startup-scripts.service; \
      sudo cat /var/lib/provisa-startup.sha256 2>/dev/null; echo" 2>/dev/null | tr -d '\r' | tr '\n' ' ')" || state=""
    read -r unit started have _ <<<"$state"
    if [ "$have" = "$want" ]; then
      echo "   startup-script complete after $((i * 15))s"
      return 0
    fi
    if [ -n "$started" ] && [ "$started" != 0 ] && [ "$unit" != activating ]; then
      echo "sandbox: the startup-script ended ($unit) without recording its run; its journal:" >&2
      ssh_sandbox "sudo journalctl -u google-startup-scripts.service -b -n 60 --no-pager | sed '/BREAK-GLASS ACCOUNT/,+4d'" >&2 || true
      exit 1
    fi
    [ "$i" = 240 ] && { echo "sandbox: the startup-script still ${unit:-unknown} after 3600s on $SANDBOX_NODE" >&2; exit 1; }
  done
}

# The sandbox VM serves the release: its first launch and staged images are the tag's, the tier's
# container runs the image that install loaded with no overlay mounted, and /health answers on the
# address the coordinator's UI server reaches it at.
verify_sandbox() {
  echo "== sandbox: verify $SANDBOX_NODE serves $TAG"
  local sentinel staged running loaded mounts ip i code
  sentinel="$(ssh_sandbox "sudo cat $SENTINEL" | tr -d '\r')"
  staged="$(ssh_sandbox "sudo cat $IMAGES_MARKER" | tr -d '\r')"
  [ "$sentinel" = "$TAG" ] || { echo "sandbox: $SENTINEL reads '$sentinel', expected $TAG" >&2; exit 1; }
  [ "$staged" = "$TAG" ] || { echo "sandbox: $IMAGES_MARKER reads '$staged', expected $TAG" >&2; exit 1; }
  running="$(ssh_sandbox "sudo docker inspect -f '{{.Image}}' $SANDBOX_CONTAINER" | tr -d '\r')"
  loaded="$(ssh_sandbox "sudo docker image inspect -f '{{.Id}}' $APP_IMAGE" | tr -d '\r')"
  [ -n "$loaded" ] && [ "$running" = "$loaded" ] \
    || { echo "sandbox: $SANDBOX_CONTAINER runs ${running:-nothing}, not $APP_IMAGE ($loaded) from release $TAG" >&2; exit 1; }
  mounts="$(ssh_sandbox "sudo docker inspect -f '{{range .Mounts}}{{println .Source}}{{end}}' $SANDBOX_CONTAINER" | tr -d '\r')"
  if grep -qF "$OVERLAY_DIR" <<<"$mounts"; then
    echo "sandbox: $SANDBOX_CONTAINER still mounts $OVERLAY_DIR over the release's code" >&2
    exit 1
  fi
  ip="$(gcloud compute instances describe "$SANDBOX_NODE" --zone "$ZONE" --project "$PROJECT" \
    --format='value(networkInterfaces[0].networkIP)')"
  for i in $(seq 1 90); do
    code="$(ssh_sandbox "curl -s -o /dev/null -w '%{http_code}' http://$ip:8000/health" 2>/dev/null | tr -d '\r')" || code=""
    [ "$code" = 200 ] && { echo "   $SANDBOX_NODE on $TAG, $APP_IMAGE ${loaded:7:12}, /health 200 after $((i * 2))s"; return 0; }
    sleep 2
  done
  echo "sandbox: http://$ip:8000/health on $SANDBOX_NODE -> ${code:-no answer} (never 200)" >&2
  exit 1
}

# The release replaces the node's code, so the sandbox tier's settings that only deploy-cloud.sh's
# overlay carries (its AI key, demos, published port) would go with it from a coordinator that runs
# the tier. With the tier on its own VM the coordinator runs the control plane alone.
check_sandbox_tier() {
  sandbox_on_own_vm \
    || { echo "install: the sandbox tier runs on $NODE; this deploy installs only a control-plane-only coordinator (sandbox VM $SANDBOX_NODE)" >&2; exit 1; }
}

# What runs on the node, as root, detached (install_release), beside the rendered startup.sh.
# Arguments: the tag, the overlay extension to remove.
write_node_installer() {
  cat > "$1" <<'NODE'
#!/bin/bash
set -euo pipefail
tag="$1" overlay_ext="$2"
dir="$(dirname "$0")"
# The release's own installer, rendered from the tag's terraform/gcp-saas (render_startup).
[ -s "$dir/startup.sh" ] || { echo "install: no startup.sh beside $0" >&2; exit 1; }
echo "install: release $tag"
# The source hot-patch's tree is bind-mounted over the image's /app; the release runs its own.
rm -f "$overlay_ext"
# A redeploy of the tag the images were staged for would reuse tarballs a source deploy rebuilt
# (deploy-cloud.sh push_deps saves over them); the marker gone, they are rebuilt from the assets.
rm -f /root/.provisa/images/.version
# The marker of the last complete run: present and current, the startup-script exits at once.
rm -f /var/lib/provisa-startup.sha256
# Other releases' assets, several GB each, which the boot disk does not hold twice.
find /opt -maxdepth 1 -type f \( -name 'provisa-core-image-*' -o -name 'provisa-core-images-*' \
  -o -name 'provisa-trino-plugins-*' \) ! -name "*-$tag.*" -print -delete
bash "$dir/startup.sh"
NODE
}

install_release() {
  echo "== install: release $TAG on $NODE"
  write_node_installer "$STAGE/node-install.sh"
  scp_node "$STAGE/node-install.sh" /tmp/provisa-release-install.sh
  ssh_node "sudo install -d -m 700 $RELEASE_DIR \
    && sudo install -m 700 /tmp/provisa-release-install.sh $RELEASE_DIR/node-install.sh \
    && rm -f /tmp/provisa-release-install.sh"
  # The rendered startup-script carries the deployment's secrets: sent on stdin, straight into the
  # root-only release directory, never through a world-readable /tmp file.
  ssh_node "sudo sh -c 'umask 077 && cat > $RELEASE_DIR/startup.sh'" < "$STARTUP" \
    || { echo "install: could not send the rendered startup-script to $NODE" >&2; exit 1; }
  # Detached under systemd, so a dropped ssh session cannot cut the install off half way. The
  # log is root-only: the startup-script copies the break-glass banner into its output.
  ssh_node "sudo systemctl stop $INSTALL_UNIT >/dev/null 2>&1; sudo systemctl reset-failed $INSTALL_UNIT >/dev/null 2>&1; \
    sudo systemd-run --unit $INSTALL_UNIT -p Type=oneshot -p RemainAfterExit=yes -p UMask=0077 --no-block \
      bash -c 'exec $RELEASE_DIR/node-install.sh $TAG $OVERLAY_EXT > $RELEASE_DIR/install.log 2>&1'" \
    || { echo "install: could not start $INSTALL_UNIT on $NODE" >&2; exit 1; }
  local i state=""
  for i in $(seq 1 240); do
    sleep 15
    # A failed poll (an ssh hiccup) is a probe result, not the install's: the next poll asks again.
    state="$(ssh_node "systemctl show -p ActiveState --value $INSTALL_UNIT" 2>/dev/null | tr -d '\r')" || state=""
    case "$state" in
      active) echo "   installer finished after $((i * 15))s"; break ;;
      failed)
        echo "install: the installer failed on $NODE; the end of $RELEASE_DIR/install.log:" >&2
        ssh_node "sudo tail -n 60 $RELEASE_DIR/install.log | sed '/BREAK-GLASS ACCOUNT/,+4d'" >&2 || true
        exit 1 ;;
    esac
    [ "$i" = 240 ] && { echo "install: the installer still ${state:-unknown} after 3600s; see $RELEASE_DIR/install.log on $NODE" >&2; exit 1; }
  done
  local sentinel staged
  sentinel="$(ssh_node "sudo cat $SENTINEL" | tr -d '\r')"
  staged="$(ssh_node "sudo cat $IMAGES_MARKER" | tr -d '\r')"
  [ "$sentinel" = "$TAG" ] || { echo "install: $SENTINEL reads '$sentinel', expected $TAG" >&2; exit 1; }
  [ "$staged" = "$TAG" ] || { echo "install: $IMAGES_MARKER reads '$staged', expected $TAG" >&2; exit 1; }
  if ssh_node "sudo test -e $OVERLAY_EXT"; then
    echo "install: $OVERLAY_EXT is still on $NODE" >&2
    exit 1
  fi
  echo "   $SENTINEL=$sentinel, images staged for $staged"
}

# The containers' environment is fixed when they are created, so the release's engine images and
# the billing keys are written first and the stack recreated after; then proven: the API runs the
# image the install just loaded, with no host tree mounted over it.
recreate_stack() {
  echo "== recreate: the stack on release $TAG"
  ssh_node "sudo systemctl restart provisa" || { echo "recreate: systemctl restart provisa failed on $NODE" >&2; exit 1; }
  wait_for_stack "the stack on release $TAG"
  local running loaded mounts
  running="$(ssh_node "sudo docker inspect -f '{{.Image}}' $API_CONTAINER" | tr -d '\r')"
  loaded="$(ssh_node "sudo docker image inspect -f '{{.Id}}' $APP_IMAGE" | tr -d '\r')"
  [ -n "$loaded" ] && [ "$running" = "$loaded" ] \
    || { echo "recreate: $API_CONTAINER runs ${running:-nothing}, not $APP_IMAGE ($loaded) from release $TAG" >&2; exit 1; }
  mounts="$(ssh_node "sudo docker inspect -f '{{range .Mounts}}{{println .Source}}{{end}}' $API_CONTAINER" | tr -d '\r')"
  if grep -qF "$OVERLAY_DIR" <<<"$mounts"; then
    echo "recreate: $API_CONTAINER still mounts $OVERLAY_DIR over the release's code" >&2
    exit 1
  fi
  echo "   $API_CONTAINER on $APP_IMAGE ${loaded:7:12}, no overlay mounted"
}

# docker restart keeps each container and its filesystem, so the plugin pushed into them survives
# it (a recreate would not).
restart_app() {
  echo "== restarting $(node_containers)"
  ssh_node "sudo docker restart $(node_containers)"
}

check_release
render_startup
check_startup_assets "$STARTUP" "$ASSETS" "$GITHUB_REPO" "$TAG" || exit 1
check_sandbox_tfvars
if [ -n "$CHECK_ONLY" ]; then
  echo "== check-only: release $TAG renders an installer whose every download is published"
  exit 0
fi
wake_node
keep_awake
wait_for_stack "the current stack on $NODE" before-install
wait_for_apt
record_running_images
preflight_engine
check_sandbox_tier
install_release
push_engine_env "$TAG"
push_commerce_env
recreate_stack
preflight_engine
preflight_commerce
push_plugins
reset_state
restart_app
verify
verify_api
verify_demo
verify_engine
verify_org_base
verify_commerce
prune_old_images
pin_sandbox_release
wake_sandbox
remove_sandbox_overlay
reinstall_sandbox
verify_sandbox
echo "== deployed release $TAG to $SITE"
