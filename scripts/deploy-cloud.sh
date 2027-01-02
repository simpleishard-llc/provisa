#!/usr/bin/env bash
# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# Compile local source and push it straight into the running cloud.provisa.dev
# containers, skipping the image rebuild + terraform re-provision cycle.
#
# TOPOLOGY (REQ-1447..1451): the coordinator VM is the control plane. It runs the app, the UI
# proxy, the control-plane database (the control-db service, terraform/gcp-saas/main.tf
# control_db_setup), the observability tier and the demo mock backends; it runs no Trino of its
# own. Every query is dispatched to a Trino shard the control plane provisions on GKE
# (provisa-saas-engine, in its release slot's own namespace) and scales to zero when idle. The sandbox tier
# runs on a VM of its own when the deployment has one (terraform/gcp-saas/sandbox.tf).
#
# Both VMs suspend when idle (REQ-2006): the front door suspends the coordinator, the sandbox VM's
# own idle job suspends it. Every arm first wakes the VMs it reaches and holds them awake until
# the script exits, failure included (cloud-node-lib.sh wake_and_hold, release_awake): the
# coordinator always, the sandbox VM when the arm deploys to it.
#
# Both compose-provisa-1 (API) and compose-provisa-ui-1 (UI proxy) run the full application image,
# so both need the same /app/static, /app/provisa and /app/config. They get it from ONE host
# directory bind-mounted into each (push_overlay): a container recreate — which this node does on
# every idle-stop — no longer reverts a push, and there are no longer two copies to disagree.
#
# The pushes never write that directory while the containers run on it: each deploy builds the next
# tree beside it (seed_overlay), every push lands there, and the one restart switches it in
# (restart). A deploy that fails before its restart leaves the running containers' files as they
# were.
#
#   scripts/deploy-cloud.sh ui     # vite build -> /app/static (restarts both)
#   scripts/deploy-cloud.sh api    # python package -> /app/provisa (restarts both)
#   scripts/deploy-cloud.sh cfg    # shipped configs -> /app/config (restarts both)
#   scripts/deploy-cloud.sh all    # all three, one restart at the end
#   scripts/deploy-cloud.sh reset  # accounts/orgs -> none, demo data re-seeded
#   scripts/deploy-cloud.sh patch  # the same steps as all
#   scripts/deploy-cloud.sh sandbox        # the sandbox tier alone, brought to this tree: no build
#                                          # (the tree's builds from a code arm), no coordinator push,
#                                          # no reset
#   scripts/deploy-cloud.sh sandbox-reset  # the sandbox tier alone: its orgs -> none, no build
#                                          # (the only arm that resets the sandbox tier)
#   scripts/deploy-cloud.sh commerce       # REQ-2424: the node's STRIPE_ values brought to the
#                                          # deployment's .env, the stack recreated only if one
#                                          # differed; no build, no reset
#   scripts/deploy-cloud.sh verify-demos   # every published demo walked, no build/push/restart
#   scripts/deploy-cloud.sh release <tag>  # REQ-2421: the release blue/green on new instances, tested
#                                          # on their private addresses, the front door switched,
#                                          # the old pair deleted after the rollback window
#   scripts/deploy-cloud.sh release-check <ref>  # before a release is published: what 'release' checks
#                                          # first, for a branch or full sha with no tag yet.
#                                          # Read-only: wakes, creates and records nothing
#   scripts/deploy-cloud.sh release-rollback  # within the window: back to the old pair
#   scripts/deploy-cloud.sh release-finish    # the inactive pair deleted (after the window or a
#                                             # rollback)
#
# A run records each step it completes under ~/.provisa-agent/deploy-cloud (DEPLOY_STATE_ROOT),
# keyed by its target and the git tree it deploys; run again on the same tree, it starts at the step
# that stopped it (begin_run, run_step). Its preflight (preflight_release) first runs every check a
# release deploy failed on, all of them, before anything is built or changed. A remote call that
# never reached the node (ssh exit 255 connecting, gcloud ReadTimeout) is retried, each attempt
# printed (cloud-node-lib.sh remote_retry).
#
# Run it bare, never under an outer heavy.sh: each local build step takes the machine-wide slot
# around its own build command and gives it back (in_slot), and the pushes, the restart and the
# remote verification run outside it. The demo walk alone once held the slot for 80+ minutes.
#
# Every arm first checks what it needs (the deployment's .env keys, the private plugin, the node's
# own settings, the commit's demo image), then runs its local builds, ahead of the slot's queue, and
# only then changes the node: from there on no input is found missing and nothing waits on this machine.
#
# Every arm pushes the code, plugin, dependency set and configs first, then the compose files and
# overlays, then restarts the stack once (restart: a recreate when any of them changed). Every
# arm that pushes ensures the observability and demo overlays are installed on the
# node — the ops reports over the OTLP parquet store (traces, queries, metrics, logs) are empty
# without a collector, and the demo config's OpenAPI/GraphQL/gRPC sources are unresolvable without
# the mock backends (REQ-1468). Both are content-compared; already-current is a no-op.
#
# Only `reset` wipes the control plane back to the first-start state (no claimed
# super-admin, no accounts, no tenant orgs, no invites) and lets the restart re-seed
# the bootstrap org's demo data set from the deployment config, and the sandbox org
# with its public invite (provisa/api/sandbox_org.py). Every arm that deploys code
# (ui, api, cfg, all, patch) keeps accounts and orgs: deploying code and returning
# the deployment to its first start are two acts, and an `all` that did both wiped
# cloud-dev on 2026-11-16.
#
# No arm that deploys code resets the sandbox tier (REQ-2006: a patch keeps the demo templates,
# the visitors' sandboxes and their processes). Each deploy to a sandbox VM restarts the tier only
# when what it runs changed (sandbox_tier_digest), and the restarted tier keeps what the new code
# still reads: a template whose readiness record names its demo version, this release and the
# pushed code's table shape is served as built, and only a template recorded otherwise is rebuilt
# (demo_templates._queue_template); a visitor's sandbox is reaped only when the release or the
# table shape changed (demo_sandbox.reap_visitors_of_another_release). Every such deploy proves
# every published demo opens and answers its tour. `sandbox-reset` alone resets the tier
# (reset_sandbox_state: its sandboxes and every demo template not built under the pushed code's
# table shapes, never the coordinator's accounts or orgs), with no build.
#
# Env overrides: NODE, ZONE, PROJECT, CONTAINERS, SITE, SQL_IMAGE.
set -Eeuo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# The run's scratch directory, kept with its record until the run completes (begin_run): set once
# the run is known, after the wake.
STAGE=""
# Every step refuses by name, and this names whatever `set -e` stops on that a step did not: the 516
# deploy ended on 2026-12-11 with no message at all (a read of a missing .env under pipefail). -E
# carries the trap into functions. Only the script's own shell reports: it fails whenever a subshell's
# failure ends the deploy, while a probe's handled failure (`have="$(...)" || have=""`) stops nothing.
# A stop inside a step names the step too (RUN_STEP, run_step): a step's function is redefined
# under another name to record it, which moves the line bash reports.
report_stop() {
  [ "$BASH_SUBSHELL" -gt 0 ] \
    || echo "deploy: stopped at $(basename "$1") line $2, exit $3: $4${RUN_STEP:+ (in step $RUN_STEP)}" >&2
}
trap 'report_stop "${BASH_SOURCE[0]}" "$LINENO" "$?" "$BASH_COMMAND"' ERR
# The node, its ssh, the engine and commerce gates, the reset, the verifies and the wake and hold:
# the shared library, which every arm here uses, the release arms included.
# shellcheck source=cloud-node-lib.sh
. "$REPO/scripts/cloud-node-lib.sh"

TARGET="${1:-}"
# The tag a release deploys (release <tag>), or the branch or commit release-check checks.
RELEASE_TAG="${2:-}"
case "$TARGET" in
  ui|api|cfg|all|reset|patch|sandbox|sandbox-reset|verify-demos|commerce|release-rollback|release-finish) ;;
  release) [ -n "$RELEASE_TAG" ] || { echo "usage: $(basename "$0") release <tag, e.g. v0.1.0-alpha.519>" >&2; exit 2; } ;;
  release-check) [ -n "$RELEASE_TAG" ] || { echo "usage: $(basename "$0") release-check <branch or full sha>" >&2; exit 2; } ;;
  *) echo "usage: $(basename "$0") {ui|api|cfg|all|reset|patch|sandbox|sandbox-reset|verify-demos|commerce|release <tag>|release-check <ref>|release-rollback|release-finish}" >&2; exit 2 ;;
esac

# Runs one local build command in the machine-wide slot (heavy.sh), which every local build, test and
# commit on this machine shares, and gives the slot back when the command returns. Only the build
# steps take it: the pushes, the restart and the remote verification wait on the cloud, not on
# this machine, and holding the slot through them blocked every other job. HEAVY_PRIORITY puts a
# deploy's builds ahead of the queue: on 2026-12-11 they waited 36 minutes behind other jobs while the
# site was down.
in_slot() {
  local heavy="$HOME/.provisa-agent/heavy.sh"
  [ -x "$heavy" ] || { echo "$heavy not found: the local build steps run in its machine-wide slot" >&2; exit 1; }
  HEAVY_PRIORITY=1 "$heavy" "$@"
}

build_ui() {
  local base
  base="$(org_base_domain)" || exit 1
  echo "== building UI (org base domain: $base)"
  # The UI builds on the repository's Node pin (.nvmrc), as CI and the image do.
  local want
  want="v$(cat "$REPO/.nvmrc")"
  export NVM_DIR="${NVM_DIR:-$HOME/.nvm}"
  # shellcheck disable=SC1091
  [ -s "$NVM_DIR/nvm.sh" ] && . "$NVM_DIR/nvm.sh" && nvm use "$want" >/dev/null
  if [ "$(node --version)" != "$want" ]; then
    echo "The UI builds on Node $want (.nvmrc); node on PATH is $(node --version). nvm install ${want#v}" >&2
    exit 1
  fi
  (cd "$REPO/provisa-ui" && VITE_ORG_BASE_DOMAIN="$base" in_slot npm run build)
  # index.html carries the hashed bundle names, so it ships with the assets it references.
  # auth-relay.html is the second HTML entry (REQ-1348) and does the same for the relay bundle;
  # left behind, the control plane answers an org subdomain's token request with a stale page or
  # a 502 and sign-in on that subdomain never completes.
  # voyager/ is the vendored GraphQL Voyager bundle the Schema Explorer's SDL iframe loads;
  # it is part of the UI build output, so a patch that left it behind could serve a node whose
  # image predates it and the SDL view would render blank.
  # swagger-ui/ is Swagger UI, copied from the swagger-ui-dist npm package by the build, which the
  # REST docs page loads; left behind, that page renders blank.
  # shellcheck disable=SC2086  # UI_DIRS is a list of directory names, one argument each
  tar czf "$STAGE/ui.tgz" -C "$REPO/provisa-ui/dist" $UI_DIRS index.html auth-relay.html
}

# The directories of the UI build shipped whole: push_ui replaces each, so a file a release deleted
# (or a content-hashed bundle a build no longer emits) is gone from the next tree.
UI_DIRS="assets voyager swagger-ui"

push_ui() {
  echo "== pushing UI ($(du -h "$STAGE/ui.tgz" | cut -f1))"
  scp_node "$STAGE/ui.tgz" /tmp/provisa-ui-deploy.tgz
  # One host directory, bind-mounted into both containers by push_overlay — there is no longer a
  # per-container copy for the two to disagree about.
  # The shipped directories are removed first: asset filenames are content-hashed, so extracting
  # over them accumulates every bundle ever deployed and hides which one is live.
  local dirs
  # shellcheck disable=SC2086  # UI_DIRS is a list of directory names, one argument each
  dirs="$(printf " $OVERLAY_NEXT/static/%s" $UI_DIRS)"
  ssh_node "sudo rm -rf$dirs \
    && sudo tar xzf /tmp/provisa-ui-deploy.tgz -C $OVERLAY_NEXT/static \
    && echo \"static assets=\$(sudo ls $OVERLAY_NEXT/static/assets | wc -l)\""
}

build_api() {
  echo "== packaging python package"
  # provisa/_graph_render is a checkout's symlink to provisa-ui/graph-render (gitignored); the image
  # carries the built renderer there as a directory, which a pushed symlink cannot replace.
  # REQ-2194: provisa's compiled encoders (provisa._encoders), taken from provisa's Linux wheels,
  # which the Dockerfile's provisa-wheel stage builds from this checkout for both architectures.
  # Each module file is given its architecture's name (_encoders.cpython-312-<arch>-linux-gnu.so),
  # so the one pushed tree imports on an amd64 node and an arm64 one alike. A checkout's own
  # (macOS) module stays out. The built-in connectors' worker (provisa-connectors, REQ-2267) is one
  # program with no such name to be found by: each architecture's travels under the architecture
  # `uname -m` answers, and push_api keeps the node's own.
  echo "== compiling provisa's encoders (linux/amd64, linux/arm64)"
  rm -rf "$STAGE/encoders"
  local platform arch wheel
  for platform in linux/amd64 linux/arm64; do
    arch=x86_64; [ "$platform" = linux/arm64 ] && arch=aarch64
    in_slot docker build --quiet --platform "$platform" --target provisa-wheel \
      --output "type=local,dest=$STAGE/encoders/$arch" "$REPO" >/dev/null
    wheel="$(ls "$STAGE/encoders/$arch"/provisa-*-manylinux_2_28_"$arch".whl)"
    unzip -q -o "$wheel" 'provisa/_encoders*.so' -d "$STAGE/encoders/$arch/tree"
    unzip -q -o "$wheel" 'provisa/provisa-connectors' -d "$STAGE/encoders/$arch/tree"
    mkdir -p "$STAGE/encoders/tree/provisa"
    mv "$STAGE/encoders/$arch"/tree/provisa/_encoders*.so \
      "$STAGE/encoders/tree/provisa/_encoders.cpython-312-$arch-linux-gnu.so"
    mv "$STAGE/encoders/$arch/tree/provisa/provisa-connectors" \
      "$STAGE/encoders/tree/provisa/provisa-connectors.$arch"
  done
  tar czf "$STAGE/api.tgz" -C "$REPO" --exclude='__pycache__' --exclude='*.pyc' \
    --exclude='provisa/_graph_render' --exclude='provisa/_encoders*-darwin.so' \
    --exclude='provisa/provisa-connectors' provisa \
    -C "$REPO/vendor/buenavista" buenavista \
    -C "$STAGE/encoders/tree" provisa/_encoders.cpython-312-x86_64-linux-gnu.so \
    provisa/_encoders.cpython-312-aarch64-linux-gnu.so \
    provisa/provisa-connectors.x86_64 provisa/provisa-connectors.aarch64
}

push_api() {
  echo "== pushing python package ($(du -h "$STAGE/api.tgz" | cut -f1))"
  scp_node "$STAGE/api.tgz" /tmp/provisa-api-deploy.tgz
  # The tarball's top-level entries ARE `provisa/` and `buenavista/`, so it unpacks into
  # $OVERLAY_NEXT itself. Both packages are replaced, not unpacked over the copy of the live tree:
  # 518 deleted provisa/codesource/source_descriptor.py, 517's copy stayed, and the dependency layer
  # failed on "source type 'spark' is declared twice". provisa/_graph_render alone stays: the image
  # builds the renderer there and build_api leaves it out of the tarball.
  ssh_node "sudo find $OVERLAY_NEXT/provisa -mindepth 1 -maxdepth 1 ! -name _graph_render -exec rm -rf {} + \
    && sudo rm -rf $OVERLAY_NEXT/buenavista \
    && sudo tar xzf /tmp/provisa-api-deploy.tgz -C $OVERLAY_NEXT \
    && sudo mv $OVERLAY_NEXT/provisa/provisa-connectors.\$(uname -m) $OVERLAY_NEXT/provisa/provisa-connectors \
    && sudo find $OVERLAY_NEXT/provisa -maxdepth 1 -name 'provisa-connectors.*' -delete \
    && echo \"host provisa=\$(sudo ls $OVERLAY_NEXT/provisa | wc -l)\""
}

# The shipped runtime configs, which were previously reachable only through an image rebuild. The
# node is a demo install, so its demo overlay points PROVISA_CONFIG at
# /app/config/provisa-install.yaml (packaging/linux/first-launch.sh, write_demo_overlay; the base
# compose sets provisa-install-base.yaml). A config change that never shipped left the node
# registering a stale source and column-grant set: the pre-REQ-1297 copy still named platform_admin in every column's
# visible_to, and repositories/table.py strips that role at write time, which emptied the grant
# lists and dropped whole tables out of every role's schema.
#
# The set is the SAME explicit list the Dockerfile bakes (Dockerfile:31-34) — never the whole
# config/ dir, which also holds the divergent dev-local config/provisa.yaml.
CONFIG_FILES="capabilities.yaml pg_extension_catalog.yaml custom_connectors.yaml \
provisa-install.yaml provisa-install-base.yaml provisa-control-plane-base.yaml \
provisa-sandbox-regions.yaml"

# The sample data provisa-install.yaml's SQLite sources resolve to, via ${env:PROVISA_DEMO_DIR},
# which the demo overlay sets to /app/config/demo/files (Dockerfile:41-45). It ships WITH the config
# because the config is what registers the tables inside it: shipping only the yaml left the node
# registering pet_store's REQ-1586 junction tables against an image-baked sqlite that still held
# `pets` alone, so the schema showed Playgroups and every query through PLAYGROUP_MEMBERS failed
# with TABLE_NOT_FOUND. Same explicit list as the Dockerfile COPY; the paths are relative to the
# repo root so they unpack to demo/files/ under /app/config.
DEMO_DATA="demo/files/pet_store.sqlite demo/files/inquiries.sqlite demo/files/documents"
# The directories in the config tarball, shipped whole: push_cfg replaces each.
CONFIG_DIRS="pgbouncer demo/files/documents"

build_cfg() {
  echo "== packaging configs"
  # shellcheck disable=SC2086  # CONFIG_FILES and DEMO_DATA are lists of paths, one argument each
  in_slot tar czf "$STAGE/cfg.tgz" -C "$REPO/config" $CONFIG_FILES pgbouncer -C "$REPO" $DEMO_DATA
}

push_cfg() {
  echo "== pushing configs ($(du -h "$STAGE/cfg.tgz" | cut -f1))"
  scp_node "$STAGE/cfg.tgz" /tmp/provisa-cfg-deploy.tgz
  # federation_engine is rewritten to the node's own $PROVISA_ENGINE pin
  # (terraform/gcp-saas/main.tf:224 exports it) rather than shipped as a second SaaS config file.
  # The pin already decides which engine boots; without this the persisted selection stayed at the
  # shipped desktop default (duckdb) and /admin/federation-engine reported a saved selection that
  # disagreed with the running engine on every page load. preflight_engine has already asserted the
  # node agrees with this value, so it is written, not discovered.
  local pin="$ENGINE_PIN"
  local dirs
  # shellcheck disable=SC2086  # CONFIG_DIRS is a list of paths, one argument each
  dirs="$(printf " $OVERLAY_NEXT/config/%s" $CONFIG_DIRS)"
  ssh_node "sudo rm -rf$dirs \
    && sudo tar xzf /tmp/provisa-cfg-deploy.tgz -C $OVERLAY_NEXT/config \
    && sudo sed -i \"s|^federation_engine:.*|federation_engine: $pin|\" $OVERLAY_NEXT/config/provisa-install.yaml \
    && echo \"host config=\$(sudo sh -c 'ls $OVERLAY_NEXT/config/*.yaml' | wc -l) \$(sudo grep ^federation_engine: $OVERLAY_NEXT/config/provisa-install.yaml)\""
}

# The arm's one restart, after every package, plugin, dependency and config push. A container
# restart keeps the compose, environment and image it was created from, so a node a step asked to
# recreate (request_recreate: a compose file, provisa.env or the image changed) is recreated
# instead, once, and that step's checks run on the recreated stack.
#
# It is also what switches in the tree the pushes built (seed_overlay), in the same remote command,
# so nothing can fail between the two. A running container keeps the directories it was started on
# through the renames, and resolves the mounts' paths again when it starts.
restart() {
  local switch=""
  if [ -n "$RECREATE" ]; then
    [ "$RECREATE" = "$NODE" ] \
      || { echo "restart on $NODE: the recreate was asked for $RECREATE" >&2; exit 1; }
    local checks="$RECREATE_CHECKS" check
    RECREATE="" RECREATE_CHECKS="" COLLECTOR_RESTART=""
    [ -z "$TREE_STAGED" ] || switch="$(switch_tree) && "
    echo "== recreating the stack on $NODE"
    ssh_node "${switch}sudo systemctl restart provisa"
    drop_previous_tree
    for check in $checks; do "$check"; done
    return
  fi
  local containers mounting
  containers="$(node_containers)"
  # The collector's own config changed (push_obs_config): restarted with the app, not before it.
  [ -z "$COLLECTOR_RESTART" ] || containers="$containers $COLLECTOR_CONTAINER"
  COLLECTOR_RESTART=""
  if [ -n "$TREE_STAGED" ]; then
    switch="$(switch_tree) && "
    # Every running container that mounts the tree (the regions tier's too), each once: one left
    # running would stay on the previous tree, which is removed below.
    mounting="$(ssh_node "sudo docker ps --filter volume=/app/provisa --format '{{.Names}}'" | tr -d '\r')"
    # shellcheck disable=SC2086  # each list is split into its names on purpose
    containers="$(printf '%s\n' $containers $mounting | awk '!seen[$0]++' | tr '\n' ' ')"
  fi
  echo "== restarting"
  ssh_node "${switch}sudo docker restart $containers"
  drop_previous_tree
}

# REQ-2424: the commerce arm's recreate, made only when push_commerce_replace wrote a value: an arm
# that found every value in place changes nothing on the node.
commerce_recreate() {
  if [ -z "$RECREATE" ]; then
    echo "== commerce: no value changed; nothing recreated"
    return 0
  fi
  restart
}

# The remote command that puts the next tree, and the overlay push_overlay staged with it, in the
# live one's place. Renames within one directory: no file is copied or deleted under a container.
switch_tree() {
  local overlay=""
  [ -z "$OVERLAY_STAGED" ] || overlay=" && sudo mv $OVERLAY_EXT.next $OVERLAY_EXT"
  printf '%s' "sudo test -d $OVERLAY_NEXT && sudo rm -rf $OVERLAY_PREV" \
    " && { sudo test ! -d $OVERLAY_DIR || sudo mv $OVERLAY_DIR $OVERLAY_PREV; }" \
    " && sudo mv $OVERLAY_NEXT $OVERLAY_DIR$overlay"
}

# After the restart: no container is on the previous tree any more.
drop_previous_tree() {
  [ -n "$TREE_STAGED" ] || return 0
  TREE_STAGED="" OVERLAY_STAGED=""
  ssh_node "sudo rm -rf $OVERLAY_PREV"
}

# A deploy that changed nothing the node runs restarts nothing, so its tree is not switched in.
discard_next_tree() {
  TREE_STAGED=""
  ssh_node "sudo rm -rf $OVERLAY_NEXT"
}

# The release's Python dependency set. push_api ships the source tree onto the node's image and
# never rebuilds it, so a release that added a package reached the node as code importing what the
# image did not have: 511 (lemminflect, rdflib, pypdf, python-docx, statsmodels,
# pixeltable-pgserver) crash-looped the coordinator and the sandbox VM on 2026-11-23.
# scripts/deploy_deps.py exports the set exactly as the Dockerfile installs it and fingerprints
# pyproject.toml, uv.lock and the Dockerfile's extras; the image records the fingerprint it holds
# (deploy_deps.RECORD_PATH), so a node is rebuilt only when the set changed since its last install.
DEPS_RECORD=/etc/provisa-deps.sha256
DEPS_DIR=/tmp/provisa-deps
DEPS_BUILD_LOG=/tmp/provisa-deps-build.log
# first-launch.sh (load_images) reloads every image from the tarballs staged here on every boot,
# and the GCE startup-script runs it on every instance start: a rebuilt image is saved over its
# tarball, or the node's next wake would bring back the image without the set.
IMAGE_TARBALL=/root/.provisa/images/provisa-local.tar.gz

# The fingerprint of the set build_deps staged, which push_deps plans with: kept with the tree's
# build (run_step) for a resumed run that does not build it again.
DEPS_WANT=""
build_deps() {
  echo "== staging the release's python dependency set"
  # The checkout's venv interpreter, as verify_sandbox_demos runs: heavy.sh refuses a bare python3.
  DEPS_WANT="$(in_slot "$REPO/.venv/bin/python" "$REPO/scripts/deploy_deps.py" stage "$REPO" "$STAGE/deps")"
  tar czf "$STAGE/deps.tgz" -C "$STAGE/deps" .
}

# Installs the set into the image $API_CONTAINER runs on $NODE when the image's record differs, then
# proves it (verify_deps). Before any compose change and the restart, so a node that cannot import
# the pushed code is refused while its running containers are still up.
push_deps() {
  local image have action
  image="$(ssh_node "sudo docker inspect -f '{{.Config.Image}}' $API_CONTAINER" | tr -d '\r')"
  [ -n "$image" ] || { echo "dependencies on $NODE: no image for $API_CONTAINER" >&2; exit 1; }
  stage_deps_on_node
  # cat exits non-zero when the file is absent: an image no deploy has installed onto records
  # nothing, which deploy_deps plans as "install".
  have="$(ssh_node "sudo docker run --rm --entrypoint cat $image $DEPS_RECORD 2>/dev/null" | tr -d '\r')" || have=""
  action="$(python3 "$REPO/scripts/deploy_deps.py" plan "$DEPS_WANT" "$have")"
  if [ "$action" = install ]; then
    echo "== dependencies on $NODE: installing the set into $image"
    # The layer stages the DuckDB extensions with the pushed code (push_api ran first), not the
    # image's: deploy_deps.layer_dockerfile. The copy replaces DEPS_DIR/provisa whole: cp -r into
    # an existing one nests the package in it and keeps every module the release deleted.
    ssh_node "sudo rm -rf $DEPS_DIR/provisa && sudo cp -r $OVERLAY_NEXT/provisa $DEPS_DIR/provisa"
    # The pushed buenavista too, which the layer puts in place of the image's site-packages copy:
    # a process not run from /app (the codehost pgwire sidecar) imported the previous release's
    # there and failed on a module 518 deleted (2026-12-18).
    ssh_node "sudo rm -rf $DEPS_DIR/buenavista && sudo cp -r $OVERLAY_NEXT/buenavista $DEPS_DIR/buenavista"
    # The build's whole output goes to a log on the node, and its tail is printed when the build
    # fails: a --quiet build failed on 2026-11-30 naming only its RUN line, not the command in it
    # that exited.
    ssh_node "sudo docker build --progress=plain --build-arg BASE=$image -t $image $DEPS_DIR > $DEPS_BUILD_LOG 2>&1" \
      || { ssh_node "sudo tail -n 80 $DEPS_BUILD_LOG" >&2
           echo "dependencies on $NODE: the layer build failed (the last lines of $DEPS_BUILD_LOG above)" >&2
           exit 1; }
    ssh_node "sudo test -f $IMAGE_TARBALL" \
      || { echo "dependencies on $NODE: no $IMAGE_TARBALL to save the rebuilt image over" >&2; exit 1; }
    ssh_node "sudo sh -c 'docker save $image | gzip > $IMAGE_TARBALL.new && mv $IMAGE_TARBALL.new $IMAGE_TARBALL'"
    request_recreate
  else
    echo "== dependencies on $NODE: current"
  fi
  verify_deps "$image"
}

# The set build_deps staged, unpacked into DEPS_DIR on $NODE, where verify_deps reads it.
stage_deps_on_node() {
  scp_node "$STAGE/deps.tgz" /tmp/provisa-deps.tgz
  ssh_node "sudo rm -rf $DEPS_DIR && sudo mkdir -p $DEPS_DIR && sudo tar xzf /tmp/provisa-deps.tgz -C $DEPS_DIR"
}

# docker's -v flags that put each directory of the next tree at its place under /app, in front of the
# live one a --volumes-from brings: what the restart will run, before the restart.
next_tree_mounts() {
  local mounts
  mounts="$(ssh_node "sudo find $OVERLAY_NEXT -mindepth 1 -maxdepth 1 -type d -printf '-v $OVERLAY_NEXT/%f:/app/%f '" | tr -d '\r')"
  [ -n "$mounts" ] || { echo "no next tree at $OVERLAY_NEXT on $NODE" >&2; exit 1; }
  printf '%s' "$mounts"
}

# Every locked requirement at its version, then the app's own import, in throwaway containers on the
# image the restart will run, with $API_CONTAINER's mounts and the pushed tree over its live one.
verify_deps() {
  echo "== verifying dependencies on $NODE"
  local mounts
  mounts="$(next_tree_mounts)"
  ssh_node "sudo docker run --rm --volumes-from $API_CONTAINER $mounts -v $DEPS_DIR:/deps:ro --entrypoint python $1 /deps/deploy_deps.py check /deps/requirements.txt" \
    || { echo "dependencies on $NODE: $1 does not hold the release's set" >&2; exit 1; }
  ssh_node "sudo docker run --rm --volumes-from $API_CONTAINER $mounts -w /app --entrypoint python $1 -c 'import provisa.api.app'" \
    || { echo "dependencies on $NODE: provisa.api.app does not import on $1" >&2; exit 1; }
  # Every DuckDB extension the pushed code loads, from the image's staged directory: one staged for
  # another provisa-duckdb-ext release refused LOAD postgres FROM provisa at every boot (2026-11-30).
  ssh_node "sudo docker run --rm --volumes-from $API_CONTAINER $mounts -w /app --entrypoint python $1 -m provisa.federation.duckdb_extensions" \
    || { echo "dependencies on $NODE: $1 does not hold the DuckDB extensions the code loads" >&2; exit 1; }
  # The uv the code sources build with (REQ-1993, code_runtimes.uv_executable): an image holding the
  # uv package without its executable failed every demo with a code source (2026-11-30).
  ssh_node "sudo docker run --rm --entrypoint python $1 -c \"import subprocess, uv; subprocess.run([uv.find_uv_bin(), '--version'], check=True)\"" \
    || { echo "dependencies on $NODE: uv --version does not answer on $1" >&2; exit 1; }
}

# The telemetry tier the ops reports read. `traces`, `queries`, `metrics` and `logs` are views over
# the OTLP parquet store, so with no collector on the node those four reports return zero rows no
# matter how much traffic the node serves — and docker-compose.app.yml deliberately stopped
# defaulting OTEL_EXPORTER_OTLP_ENDPOINT, so the app exports nothing until a collector exists.
#
# Installed as an extension rather than by flag: scripts/provisa enumerates
# ${PROVISA_HOME}/extensions/*/docker-compose.*.yml into COMPOSE_FILES (scripts/provisa:141-146),
# and the endpoint export is keyed off that resolved list matching *observability*
# (scripts/provisa:427-432), so dropping the overlay in that directory is what both creates the
# collector and points the app at it. The observability config tree it mounts
# (./observability/*.yaml) already ships to ${PROVISA_HOME}/compose/observability.
#
# Adding a compose file needs a stack recreate, which the arm's one restart does after the pushes.
# Already-installed is the no-op path: no recreate.
# What makes a push durable. The three push targets used to be written into the CONTAINER
# filesystem, and the container is not durable: provisa.service runs `provisa stop` on shutdown,
# which is `docker compose down` — it REMOVES the containers (scripts/provisa, cmd_stop) — and the
# front door idle-stops this node whenever nobody is using it. Every boot therefore recreated both
# containers from the baked provisa/provisa:local image and silently discarded every patch this
# script had ever pushed; the node kept answering, just with the image's code. The three targets are
# bind-mounted from the host disk instead, so what was deployed outlives the container.
#
# Installed as an extension for the same reason the observability tier is: scripts/provisa
# enumerates ${PROVISA_HOME}/extensions/*/docker-compose.*.yml into COMPOSE_FILES
# (scripts/provisa:141-146), and compose unions `volumes` across files, so the mounts land on the
# services the generated control-plane base already declares without editing that generated file.
# The next host tree is built beside the live one (seed_overlay) BEFORE the pushes, which land in it;
# the overlay file is staged (push_overlay) after them, and the arm's one restart switches both in
# and recreates the stack (restart, switch_tree). Deleted and rebuilt in place, the live tree was
# empty in both running containers until that restart, and a deploy that failed on the way left the
# site down on it (2026-12-11).
# OVERLAY_DIR and OVERLAY_EXT are in scripts/cloud-node-lib.sh: a release install removes the overlay.
# The next and previous trees are the live one's siblings, so that the switch is two renames.
OVERLAY_NEXT="$OVERLAY_DIR.next"
OVERLAY_PREV="$OVERLAY_DIR.prev"
# Set while a next tree, and an overlay file with it, wait on $NODE for the restart.
TREE_STAGED=""
OVERLAY_STAGED=""
# The hub cache of the embedding models the app and the sandbox tier load (a demo's own, REQ-2006).
HF_CACHE_DIR="/root/.provisa/hf-cache"
# The runtime-deps cache: the connector bundles (hundreds of megabytes each) a source reads
# through, mounted over the image's own (govdata's bundle is not in the image) and staged once by
# stage_runtime_deps, before the containers that read it start (provisa/runtime_deps/pgwire_bundles.py).
RUNTIME_DEPS_DIR="/root/.provisa/runtime-deps"

# The rest of the overlay of a node running the regions tier's other nodes: only the sandbox VM,
# whose compose push_compose has brought up to them. An overlay naming a service a node's compose
# does not have stops that node's stack.
REGIONS_NODES_OVERLAY=""

# REQ-2006 (THE DEMO TIER IS A CONTAINER IMAGE): the image the sandbox and regions tiers run on
# the node deploy_sandbox_vm reaches, written into their overlay services (render_overlay; the
# regions tier's warehouse node's after REGIONS_NODES_OVERLAY, its last service). Empty on every
# other node, whose overlay names no image: there the tiers' services are not run.
SANDBOX_IMAGE=""

demo_image() {
  local commit
  commit="$(git -C "$REPO" rev-parse HEAD)" || return 1
  echo "$DEMO_IMAGE_REPO:$commit"
}

# The deployed commit's demo image onto $NODE (REQ-2006): the app image of that commit with its
# demo bundles and every prepared template baked in, built and published by the Docker Image
# workflow on main (docker-image.yml) as $DEMO_IMAGE_REPO:<commit sha>. The tiers run it from the
# restart (render_overlay), and the demo stores unit copies the bundles out of it
# (start_demo_stores): nothing is synced, pulled or prepared at run time. A commit that workflow
# did not build has no demo image, and the deploy is refused naming it. The image is that commit's
# own build, its dependency set the commit's, so no dependency layer is added (push_deps); the set
# the checkout locks and the pushed code's import are verified on it before the restart.
push_demo_image() {
  local image
  image="$(demo_image)"
  echo "== demo image: pulling $image onto $NODE"
  ssh_node "sudo docker pull --quiet $image" \
    || { echo "demo image: $NODE cannot pull $image. The Docker Image workflow publishes the demo image of each commit it builds on main; deploy a commit it built (REQ-2006)." >&2; exit 1; }
  stage_deps_on_node
  verify_deps "$image"
  SANDBOX_IMAGE="$image"
}

# REQ-294: every connector's bundle (govdata's too, which the image does not hold), into the host
# directory the overlay mounts. Staged by the running image's own Python against the deployed tree,
# so its pins are the deployed ones. Fetches only what is not yet there.
stage_runtime_deps() {
  echo "== runtime deps: staging connector bundles"
  ssh_node "set -e; IMG=\$(sudo docker inspect -f '{{.Config.Image}}' $API_CONTAINER) \
    && sudo mkdir -p $RUNTIME_DEPS_DIR \
    && sudo docker run --rm -w /app -e PROVISA_RUNTIME_DEPS_CACHE=/deps \
         -v $RUNTIME_DEPS_DIR:/deps -v $OVERLAY_NEXT/provisa:/app/provisa \
         \$IMG python -m provisa.runtime_deps.stage_pgwire_bundles"
}

# The plugin's tree onto the host disk beside provisa/, which render_overlay mounts at
# /app/provisa_commercial on the services node_containers names: copied into a container, it was
# gone at the next recreate, and the arm's one restart recreates whenever a compose changed.
push_plugin_tree() {
  if [ ! -f "$COMMERCIAL_DIR/deploy-plugin.sh" ]; then
    echo "== no private plugins at $COMMERCIAL_DIR; the node deploys without them"
    return 0
  fi
  tar czf "$STAGE/commercial.tgz" -C "$COMMERCIAL_DIR" \
    --exclude='__pycache__' --exclude='*.pyc' provisa_commercial
  echo "== pushing provisa_commercial ($(du -h "$STAGE/commercial.tgz" | cut -f1))"
  scp_node "$STAGE/commercial.tgz" /tmp/provisa-commercial-deploy.tgz
  # Replaced whole, so a module the plugin deleted is gone from the next tree.
  ssh_node "sudo rm -rf $OVERLAY_NEXT/provisa_commercial \
    && sudo tar xzf /tmp/provisa-commercial-deploy.tgz -C $OVERLAY_NEXT \
    && echo \"host provisa_commercial=\$(sudo ls $OVERLAY_NEXT/provisa_commercial | wc -l)\""
}

# Writes the overlay this node is to run to $STAGE/docker-compose.overlay.yml.
render_overlay() {
  local ORG_BASE PLUGIN_MOUNT=""
  ORG_BASE="$(org_base_domain)" || exit 1
  # The services the plugin was copied into (node_containers' API, UI and sandbox tier), only for a
  # checkout that carries the plugin: push_plugin_tree puts it on the host first.
  [ ! -f "$COMMERCIAL_DIR/deploy-plugin.sh" ] || PLUGIN_MOUNT="
      - ${OVERLAY_DIR}/provisa_commercial:/app/provisa_commercial"
  cat > "$STAGE/docker-compose.overlay.yml" <<YAML
# Installed by scripts/deploy-cloud.sh — the deployed app tree, on the host disk, so that a
# container recreate (every idle-stop on this node) does not revert it.
services:
  provisa:
    # REQ-1276: the API reads an org from a Host only under this base domain. Literal here, not
    # interpolated from the node's provisa.env, so the deploy is what puts it in the container.
    environment:
      VITE_ORG_BASE_DOMAIN: "${ORG_BASE}"
      # REQ-2135: the deployment's public address. Each org's subject IRIs start with its own
      # host, this address addressed to the org (<org>.<base>, provisa/gql/iri.py).
      PROVISA_PUBLIC_URL: "${SITE}"
    volumes:
      - ${OVERLAY_DIR}/static:/app/static
      - ${OVERLAY_DIR}/provisa:/app/provisa
      - ${OVERLAY_DIR}/buenavista:/app/buenavista
      - ${OVERLAY_DIR}/config:/app/config${PLUGIN_MOUNT}
      # A huggingface embedding model is fetched into the hub cache at its first use; on the host,
      # a recreate does not fetch it again.
      - ${HF_CACHE_DIR}:/root/.cache/huggingface
      - ${RUNTIME_DEPS_DIR}:/opt/provisa/runtime-deps
  provisa-ui:
    environment:
      VITE_ORG_BASE_DOMAIN: "${ORG_BASE}"
    volumes:
      - ${OVERLAY_DIR}/static:/app/static
      - ${OVERLAY_DIR}/provisa:/app/provisa
      - ${OVERLAY_DIR}/buenavista:/app/buenavista
      - ${OVERLAY_DIR}/config:/app/config${PLUGIN_MOUNT}
  # REQ-2006: the sandbox tier runs the same app; without the tree it ran the image's own code
  # beside an API on the deployed one.
  provisa-sandbox:
${SANDBOX_IMAGE:+    image: $SANDBOX_IMAGE}
    volumes:
      - ${OVERLAY_DIR}/static:/app/static
      - ${OVERLAY_DIR}/provisa:/app/provisa
      - ${OVERLAY_DIR}/buenavista:/app/buenavista
      - ${OVERLAY_DIR}/config:/app/config${PLUGIN_MOUNT}
      - ${HF_CACHE_DIR}:/root/.cache/huggingface
      - ${RUNTIME_DEPS_DIR}:/opt/provisa/runtime-deps
    # Where the tier is published (first-launch.sh's PROVISA_SANDBOX_PUBLISH): on a sandbox VM its
    # VPC address, where the coordinator reaches it. A VM set up by a release from before that
    # variable has no port in its compose, and its systemd unit passes no such variable through.
    ports:
      - "${SANDBOX_PUBLISH}:8000"
    environment:
      VITE_ORG_BASE_DOMAIN: "${ORG_BASE}"
      # REQ-2135: as provisa's. A sandbox's subject IRIs start with its own host (sbx<hex>.<base>);
      # unset, every sandbox's SPARQL refused for a missing server.public_url.
      PROVISA_PUBLIC_URL: "${SITE}"
      # The demos cloud.provisa.dev offers (packaging/linux/demo-stores/sandbox-tier-bundles,
      # the list first-launch.sh and terraform's sandbox VM read).
      PROVISA_DEMO_BUNDLES: "$(tr -d '[:space:]' < "$REPO/packaging/linux/demo-stores/sandbox-tier-bundles")"
      # The SQLite sample data of the deployment's demo config, which this tier also builds at
      # startup (first-launch.sh writes the same on a node set up since).
      PROVISA_DEMO_DIR: "/app/config/demo/files"
      # REQ-2006: the children's connector-server range, carved by the supervisor into a block per
      # child (first-launch.sh's): a VM whose compose was written by a release from before it
      # has none, and its supervisor would not start.
      PROVISA_SANDBOX_PGWIRE_PORTS: "19000-19767"
      # REQ-2006: the control-plane connections the children hold together (first-launch.sh's):
      # a VM whose compose was written before the pool floor (sandbox_pg_budget.CHILD_POOL_FLOOR)
      # holds a budget its supervisor refuses.
      PROVISA_SANDBOX_PG_CONNECTIONS: "1728"
      # REQ-2006: how many children may be starting at once, the CPUs the supervisor may run on
      # (first-launch.sh's): a VM whose compose was written before it has none, and its supervisor
      # would not start.
      PROVISA_SANDBOX_STARTS_AT_ONCE: "cpus"
      # REQ-2006: Polly and every AI role in a sandbox, through OpenRouter (provisa/core/sandbox_ai.py;
      # the model is sandbox.ai_model's, a Claude Haiku). The key is the node's own
      # OPENROUTER_API_KEY (provisa.env, preflight_sandbox_ai), named here, never written here.
      PROVISA_SANDBOX_AI_BASE_URL: "https://openrouter.ai/api/v1"
      PROVISA_SANDBOX_AI_API_KEY: "\$\${env:OPENROUTER_API_KEY}"
      OPENROUTER_API_KEY: "\${OPENROUTER_API_KEY:-}"
  # REQ-2068: the regions sandbox tier runs the same app under its own deployment config
  # (provisa-sandbox-regions.yaml, shipped in CONFIG_FILES); without the tree it ran the image's
  # code and the image's config directory.
  provisa-sandbox-regions:
${SANDBOX_IMAGE:+    image: $SANDBOX_IMAGE}
    environment:
      VITE_ORG_BASE_DOMAIN: "${ORG_BASE}"
      PROVISA_PUBLIC_URL: "${SITE}"  # REQ-2135: as provisa-sandbox's
    volumes:
      - ${OVERLAY_DIR}/static:/app/static
      - ${OVERLAY_DIR}/provisa:/app/provisa
      - ${OVERLAY_DIR}/buenavista:/app/buenavista
      - ${OVERLAY_DIR}/config:/app/config
      - ${HF_CACHE_DIR}:/root/.cache/huggingface
      - ${RUNTIME_DEPS_DIR}:/opt/provisa/runtime-deps
${REGIONS_NODES_OVERLAY}
${REGIONS_NODES_OVERLAY:+${SANDBOX_IMAGE:+    image: $SANDBOX_IMAGE}}
YAML
}

# Whether the node's installed overlay is the one render_overlay wrote.
overlay_current() {
  local want have
  want="$(shasum -a 256 "$STAGE/docker-compose.overlay.yml" | cut -d' ' -f1)"
  # A node that has never had the overlay is the case push_overlay installs, so shasum's failure
  # on a missing file is a probe result, not an abort — the same rule push_obs follows.
  have="$(ssh_node "sudo shasum -a 256 $OVERLAY_EXT 2>/dev/null" | tr -d '\r' | cut -d' ' -f1)" || have=""
  [ "$want" = "$have" ]
}

# Before the pushes, which land in the next tree: a copy of the live one, which no step but the
# restart's switch touches. A node whose overlay is to change has the copy's baked directories
# replaced from the image.
seed_overlay() {
  render_overlay
  local current=""
  if overlay_current; then current=1; fi
  echo "== host overlay: building the next tree beside the live one"
  # A node with the overlay installed has a live tree; only one without may have none to copy.
  ssh_node "set -e; sudo mkdir -p $HF_CACHE_DIR $RUNTIME_DEPS_DIR; sudo rm -rf $OVERLAY_NEXT; \
    if [ -n '$current' ] || sudo test -d $OVERLAY_DIR; then sudo cp -a $OVERLAY_DIR $OVERLAY_NEXT; \
    else sudo mkdir -p $OVERLAY_NEXT; fi"
  TREE_STAGED=1
  if [ -n "$current" ]; then
    echo "== host overlay: up to date"
    return
  fi
  # Seeded from the IMAGE, through a created (never started) container of it. A bind mount hides
  # whatever the image baked at that path, and an empty /app/provisa is an empty import root — the
  # app would not start at all. The pushes ship explicit subsets (CONFIG_FILES, the ui tarball),
  # never the whole tree, so the host copy has to begin as a full copy of the baked one. Never the
  # running container's /app: once an earlier overlay is mounted, that is the live host directory,
  # not the image's.
  echo "== host overlay: seeding from the image"
  # One command per step: set -e does not stop on a failure inside an && list, and a failed copy
  # must end the deploy.
  ssh_node "set -e; IMG=\$(sudo docker inspect -f '{{.Config.Image}}' $API_CONTAINER); \
    SEED=\$(sudo docker create \$IMG); \
    trap 'sudo docker rm -f \$SEED >/dev/null' EXIT; \
    for d in static provisa config; do \
      sudo rm -rf $OVERLAY_NEXT/\$d; \
      sudo docker cp \$SEED:/app/\$d $OVERLAY_NEXT/\$d; \
      echo \"seeded \$d=\$(sudo ls $OVERLAY_NEXT/\$d | wc -l)\"; \
    done"
}

# After the pushes: the connector bundles staged against the pushed tree, then the overlay staged
# beside the installed one when it differs, and the stack recreated from it at the arm's one
# restart, which installs it with the tree it mounts (switch_tree).
push_overlay() {
  render_overlay
  stage_runtime_deps
  if overlay_current; then
    return
  fi
  echo "== host overlay: staging overlay"
  scp_node "$STAGE/docker-compose.overlay.yml" /tmp/docker-compose.overlay.yml
  ssh_node "sudo mkdir -p $(dirname $OVERLAY_EXT) \
    && sudo cp /tmp/docker-compose.overlay.yml $OVERLAY_EXT.next"
  OVERLAY_STAGED=1
  request_recreate check_overlay_mount
}

# The mount is the whole point of the overlay, so prove it took rather than assume it: the file is
# written on the host and read inside the recreated container.
check_overlay_mount() {
  ssh_node "sudo touch $OVERLAY_DIR/provisa/.overlay-probe \
    && sudo docker exec $API_CONTAINER test -f /app/provisa/.overlay-probe \
    && sudo rm -f $OVERLAY_DIR/provisa/.overlay-probe" \
    || { echo "overlay installed but /app/provisa is not the host directory" >&2; exit 1; }
}

OBS_EXT="/root/.provisa/extensions/observability/docker-compose.observability.yml"

push_obs() {
  # Content-compared, not merely existence-checked: a present-but-stale overlay is the same failure
  # push_app was written to close. The parquet writer's object store lives in this file, so an
  # existence check left otlp2parquet writing to the node's bundled MinIO after the deployment had
  # been pointed at an external store — the writer and the compactor addressed different buckets.
  local want have
  want="$(shasum -a 256 "$REPO/docker-compose.observability.yml" | cut -d' ' -f1)"
  # A node that has never had the overlay is the case this function installs, so shasum's failure
  # on a missing file is a probe result, not an abort — the same rule verify()'s poll follows.
  have="$(ssh_node "sudo shasum -a 256 $OBS_EXT 2>/dev/null" | tr -d '\r' | cut -d' ' -f1)" || have=""
  if [ "$want" = "$have" ]; then
    echo "== observability: up to date"
    return
  fi
  echo "== observability: installing overlay"
  scp_node "$REPO/docker-compose.observability.yml" /tmp/docker-compose.observability.yml
  ssh_node "sudo mkdir -p $(dirname $OBS_EXT) \
    && sudo cp /tmp/docker-compose.observability.yml $OBS_EXT"
  # A recreate, not `docker restart`: the collector container does not exist yet, and the app's
  # OTEL_EXPORTER_OTLP_ENDPOINT is set from the resolved compose set at `provisa start`.
  echo "== observability: installed; the stack is recreated at the restart"
  request_recreate check_otlp_endpoint
}

check_otlp_endpoint() {
  local otlp
  # printenv exits 1 for an unset variable: that, a failed ssh and an empty value are the same refusal.
  if ! otlp="$(ssh_node "sudo docker exec $API_CONTAINER printenv OTEL_EXPORTER_OTLP_ENDPOINT")" \
    || [ -z "$otlp" ]; then
    echo "observability installed but the app exports no OTLP endpoint" >&2
    exit 1
  fi
}

# REQ-1428: the collector's own config, which the overlay bind-mounts from
# ${PROVISA_HOME}/compose/observability. Only the release installer ever wrote that directory, so a
# change to observability/*.yaml reached the repo and never the node: the node kept running a
# collector without REQ-1425's filter, Trino's per-split/per-task span tree poured into the parquet
# lane, and the compaction job spent every run sweeping tens of thousands of engine-internal files
# for rows no view reads — while the queries report the filter exists to serve stayed empty. Config
# is bind-mounted, so a container restart is enough; no stack recreate, no loss of hot-pushed code.
OBS_CONF_DIR="/root/.provisa/compose/observability"
COLLECTOR_CONTAINER="compose-otel-collector-1"
COLLECTOR_RESTART=""

push_obs_config() {
  local changed=0 name want have
  for f in "$REPO"/observability/*.yaml; do
    name="$(basename "$f")"
    want="$(shasum -a 256 "$f" | cut -d' ' -f1)"
    have="$(ssh_node "sudo shasum -a 256 $OBS_CONF_DIR/$name 2>/dev/null" | tr -d '\r' | cut -d' ' -f1)" || have=""
    [ "$want" = "$have" ] && continue
    scp_node "$f" "/tmp/$name"
    ssh_node "sudo mkdir -p $OBS_CONF_DIR && sudo cp /tmp/$name $OBS_CONF_DIR/$name"
    echo "== collector config: updated $name"
    changed=1
  done
  if [ "$changed" = "0" ]; then
    echo "== collector config: up to date"
    return
  fi
  # Restarted by the arm's one restart (a recreate starts it on this config too).
  COLLECTOR_RESTART=1
}

# The sandbox tier's demo stores (REQ-2006, amended 2026-12-05): scripts/demo_stores.py, the shared
# stores' compose file, their settings and their one oneshot unit
# (packaging/linux/demo-stores/provisa-demo-stores.service), as terraform/gcp-saas/sandbox.tf
# installs them at boot. Copied when they differ; the unit runs at the node's start and at each
# deploy (start_demo_stores), from the bundles baked into the demo image the tier runs. There is no
# sync, timer, path unit, on-demand start or pull: the sync, its timer, path and boot units that a
# node set up before this still holds are disabled and removed.
DEMO_STORES_DIR="/root/.provisa/bin"
DEMO_STORES_UNITS="/etc/systemd/system"
DEMO_STORES_ENV="/root/.provisa/demo-stores.env"
DEMO_STORES_RETIRED="provisa-demo-stores.timer provisa-demo-stores.path provisa-demo-stores-boot.service"

push_demo_stores() {
  local changed=0 f name dest want have
  # A coordinator whose sandbox tier runs on its own VM runs no demo stores: deploy_sandbox_vm
  # installs them there.
  if sandbox_on_own_vm; then
    echo "== demo stores: on $SANDBOX_NODE, not $NODE"
    return
  fi
  for f in "$REPO/scripts/demo_stores.py" \
      "$REPO/packaging/linux/demo-stores/docker-compose.shared.yml" \
      "$REPO/packaging/linux/demo-stores/demo-stores.env" \
      "$REPO/packaging/linux/demo-stores/provisa-demo-stores.service"; do
    name="$(basename "$f")"
    case "$name" in
      demo_stores.py) dest="$DEMO_STORES_DIR/demo_stores.py" ;;
      docker-compose.shared.yml) dest="$DEMO_STORES_DIR/demo-stores-shared.yml" ;;
      demo-stores.env) dest="$DEMO_STORES_ENV" ;;
      *) dest="$DEMO_STORES_UNITS/$name" ;;
    esac
    want="$(shasum -a 256 "$f" | cut -d' ' -f1)"
    have="$(ssh_node "sudo shasum -a 256 $dest 2>/dev/null" | tr -d '\r' | cut -d' ' -f1)" || have=""
    [ "$want" = "$have" ] && continue
    scp_node "$f" "/tmp/$name"
    ssh_node "sudo mkdir -p $(dirname "$dest") && sudo install -m 644 /tmp/$name $dest"
    echo "== demo stores: updated $name"
    changed=1
  done
  local retired unit
  retired="$(ssh_node "sudo find $DEMO_STORES_UNITS $DEMO_STORES_DIR -maxdepth 1 \\( $(printf -- "-name %s -o " $DEMO_STORES_RETIRED)-name demo_stores_sync.sh \\) -printf '%f\\n'" | tr -d '\r')"
  for unit in $retired; do
    case "$unit" in
      demo_stores_sync.sh) ssh_node "sudo rm $DEMO_STORES_DIR/$unit" ;;
      *) ssh_node "sudo systemctl disable --now $unit && sudo rm $DEMO_STORES_UNITS/$unit" ;;
    esac
    echo "== demo stores: removed $unit"
  done
  if [ "$changed" = "0" ]; then
    echo "== demo stores: up to date"
  fi
  ssh_node "sudo systemctl daemon-reload && sudo systemctl enable provisa-demo-stores.service"
}

# The demo stores started from the image the tier now runs, after the deploy's restart: the unit's
# copy of the image's bundles and its up-all, waited for, so a demo whose stores did not start
# fails the deploy by name (journalctl shows its unit's log).
start_demo_stores() {
  if sandbox_on_own_vm; then
    return
  fi
  echo "== demo stores: starting every demo's stores from the demo image's bundles"
  ssh_node "sudo systemctl start provisa-demo-stores.service" \
    || { ssh_node "sudo journalctl -u provisa-demo-stores.service -n 80 --no-pager" >&2; echo "demo stores did not start" >&2; exit 1; }
  echo "== demo stores: up"
}

# The app overlay itself. ${PROVISA_HOME}/compose/docker-compose.app.yml is whatever the release
# installer wrote, and nothing in this script ever refreshed it — so an env passthrough added to the
# repo's overlay (the PROVISA_OTEL_S3_* block the OTLP compactor needs, say) reaches the image but
# never the container, and the fix looks deployed while the node still runs the old environment.
# REQ-2006: the sandbox tier's AI (push_overlay) reads the key from OPENROUTER_API_KEY in the
# provisa.env of the node the tier runs on. The key is the maintainer's to put there; this only
# refuses, by name, a node without it, before anything is pushed to it. No value is printed.
preflight_sandbox_ai() {
  echo "== sandbox AI preflight ($NODE)"
  if ! ssh_node "sudo grep -q '^OPENROUTER_API_KEY=.' $ENV_FILE"; then
    echo "$NODE's $ENV_FILE has no OPENROUTER_API_KEY: Polly in its sandboxes would have no key." >&2
    echo "Add it from the repo .env (the value goes over stdin, never on a command line):" >&2
    # shellcheck disable=SC2028  # the \\n is printed for the operator's printf, not expanded here
    echo "  printf 'OPENROUTER_API_KEY=%s\\n' \"\$(sed -n 's/^OPENROUTER_API_KEY=//p' .env | tail -1)\" | gcloud compute ssh $NODE --zone $ZONE --project $PROJECT --command \"sudo sed -i '/^OPENROUTER_API_KEY=/d' $ENV_FILE && sudo tee -a $ENV_FILE >/dev/null\"" >&2
    echo "then re-run." >&2
    exit 1
  fi
  echo "   OPENROUTER_API_KEY=<set>"
}

# Same rule as the extensions: the stack is recreated from it at the arm's one restart.
APP_YML="/root/.provisa/compose/docker-compose.app.yml"

push_app() {
  local want have
  want="$(shasum -a 256 "$REPO/docker-compose.app.yml" | cut -d' ' -f1)"
  have="$(ssh_node "sudo shasum -a 256 $APP_YML" | tr -d '\r' | cut -d' ' -f1)" || have=""
  # Unlike the extensions, the installer always writes this file: an unreadable one means the node
  # is not a Provisa install, which is why this stays an abort rather than an install.
  [ -n "$have" ] || { echo "cannot read $APP_YML on the node" >&2; exit 1; }
  if [ "$want" = "$have" ]; then
    echo "== app overlay: up to date"
    return
  fi
  echo "== app overlay: updating"
  scp_node "$REPO/docker-compose.app.yml" /tmp/docker-compose.app.yml
  ssh_node "sudo cp $APP_YML $APP_YML.bak-\$(date +%s) && sudo cp /tmp/docker-compose.app.yml $APP_YML"
  echo "== app overlay: updated; the stack is recreated at the restart"
  request_recreate
}

# The control-plane database's own compose, the control-db extension. terraform's control_db_setup
# (terraform/gcp-saas/main.tf) writes it from CONTROL_DB_TEMPLATE at the coordinator's first boot,
# and nothing else refreshed it: a raised max_connections reached the template and never the running
# database. It is rendered here from that same template (cloud-node-lib.sh
# render_control_db_compose), installed when the node's differs, and control-db alone is recreated
# from it (recreate_control_db). After every push and before the arm's one restart, so the app
# reconnects once, at that restart.
#
# REQ-2421: the template keeps the data on the control DB's own disk (CONTROL_DB_DATA). A node whose
# data is not there yet (a coordinator built before the disk, or one rolled back) is refused, never
# given a compose that would start control-db empty: scripts/move-control-db.sh moves it first.
push_control_db() {
  render_control_db_compose "$STAGE/docker-compose.control-db.yml"
  local want have
  want="$(shasum -a 256 "$STAGE/docker-compose.control-db.yml" | cut -d' ' -f1)"
  have="$(ssh_node "sudo shasum -a 256 $CONTROL_DB_YML" | tr -d '\r' | cut -d' ' -f1)" || have=""
  # control_db_setup writes this file on every coordinator; an unreadable one means control-db is
  # not where this deploy assumes it is, so this aborts rather than installs.
  [ -n "$have" ] || { echo "cannot read $CONTROL_DB_YML on the node" >&2; exit 1; }
  if [ "$want" = "$have" ]; then
    echo "== control-db compose: up to date"
    return
  fi
  local moved
  moved="$(ssh_node "if sudo test -s $CONTROL_DB_DATA/PG_VERSION; then echo yes; else echo no; fi" | tr -d '\r')"
  case "$moved" in
    yes) ;;
    no)
      echo "$NODE's control DB is not on its disk yet ($CONTROL_DB_DATA holds no database): run scripts/move-control-db.sh move first (docs/ops/control-db-off-node.md)" >&2
      exit 1 ;;
    *)
      echo "cannot tell whether $CONTROL_DB_DATA on $NODE holds the control DB" >&2
      exit 1 ;;
  esac
  echo "== control-db compose: updating"
  scp_node "$STAGE/docker-compose.control-db.yml" /tmp/docker-compose.control-db.yml
  ssh_node "sudo cp $CONTROL_DB_YML $CONTROL_DB_YML.bak-\$(date +%s) && sudo cp /tmp/docker-compose.control-db.yml $CONTROL_DB_YML"
  recreate_control_db
}

# The node's generated control-plane base, the same gap push_app closes for the app overlay.
# first-launch.sh writes ${PROVISA_HOME}/compose-control-plane.yml once, at first boot, and nothing
# here refreshed it: when provisa/ui_server.py came to read PROVISA_SANDBOX_REGIONS_DEMOS as
# region pairs and PROVISA_SANDBOX_REGIONS_NODES as a map, the code reached the node and the
# compose that sets them did not, and the UI container crash-looped on the old value.
#
# Generated, not shipped, like the demo overlay: write_control_plane_compose() holds the only
# copy, so the expected file is that function's own output, run here rather than duplicated. It
# holds none of the node's values: each one is a ${...} that `provisa start` resolves from the
# node's provisa.env (and the launcher's store-credentials.env), so the regenerated file keeps
# them. What it bakes in is the node's PROVISA_HOME and the certificate directory under it.
CP_HOME="/root/.provisa"
CP_YML="$CP_HOME/compose-control-plane.yml"
STORE_CREDENTIALS="$CP_HOME/store-credentials.env"

# Whether node $1's startup script stopped exactly at the stack's start (wait_for_startup stack): its
# first-launch wrote the control-plane compose, and the start of provisa.service that followed
# failed. Read from this boot's journal of the script and matched here, since grep -q on the node
# stops reading at its first match. With no compose on the node the journal is not read.
startup_stopped_at_stack() {
  local journal
  journal="$(NODE="$1" ssh_node "if sudo test -s $CP_YML; then sudo journalctl -u google-startup-scripts.service -b --no-pager; fi")" \
    || { echo "startup_stopped_at_stack: reading $1's startup journal failed" >&2; exit 1; }
  [[ "$journal" == *'Job for provisa.service failed'* ]]
}

# Writes write_control_plane_compose's output for the node to $1.
render_control_plane_compose() {
  local fn home="$STAGE/cp-home"
  fn="$(awk '/^write_control_plane_compose\(\) \{$/{f=1} f; f&&/^}$/{exit}' \
    "$REPO/packaging/linux/first-launch.sh")"
  # An empty extraction means the function was restructured and this awk no longer matches.
  grep -q 'compose-control-plane.yml' <<<"$fn" \
    || { echo "cannot extract write_control_plane_compose from first-launch.sh" >&2; exit 1; }
  mkdir -p "$home"
  # In a subshell: ROLE, PROVISA_HOME and CERT_DIR are first-launch's globals, not this script's.
  # PROVISA_HOME is a staging directory (the function writes the file under it) and is put back to
  # the node's in the output.
  # shellcheck disable=SC2317  # ok is called by the eval'd first-launch function
  (
    ok() { :; }
    ROLE=control-plane PROVISA_HOME="$home" CERT_DIR="$CP_HOME/certs"
    eval "$fn"
    write_control_plane_compose
  )
  sed "s|$home|$CP_HOME|g" "$home/compose-control-plane.yml" > "$1"
  grep -q '^services:' "$1" \
    || { echo "write_control_plane_compose wrote no services" >&2; exit 1; }
}

# REQ-2006: after a reboot every service comes back by itself. provisa.service is a oneshot whose
# start a boot can fail (docker not yet serving, a compose error, its timeout); its restart policy is
# a drop-in first-launch.sh writes (write_unit_restart), and first-launch runs once, at a node's
# first boot. So, as the control-plane compose is, it is rendered from first-launch's own function
# and pushed when the node's differs. A daemon-reload is enough: the policy applies to the next
# failed start, and the stack running now is left alone.
UNIT_RESTART="/etc/systemd/system/provisa.service.d/restart.conf"

push_unit_restart() {
  local fn want have
  fn="$(awk '/^write_unit_restart\(\) \{$/{f=1} f; f&&/^}$/{exit}' \
    "$REPO/packaging/linux/first-launch.sh")"
  grep -q 'restart.conf' <<<"$fn" \
    || { echo "cannot extract write_unit_restart from first-launch.sh" >&2; exit 1; }
  (eval "$fn"; write_unit_restart "$STAGE/unit")
  want="$(shasum -a 256 "$STAGE/unit/restart.conf" | cut -d' ' -f1)"
  have="$(ssh_node "sudo shasum -a 256 $UNIT_RESTART 2>/dev/null" | tr -d '\r' | cut -d' ' -f1)" || have=""
  if [ "$want" = "$have" ]; then
    echo "== provisa.service restart policy: up to date ($NODE)"
    return
  fi
  scp_node "$STAGE/unit/restart.conf" /tmp/provisa-restart.conf
  ssh_node "sudo install -d $(dirname "$UNIT_RESTART") && sudo install -m 644 /tmp/provisa-restart.conf $UNIT_RESTART && sudo systemctl daemon-reload"
  echo "== provisa.service restart policy: installed ($NODE)"
}

# The control-plane compose the arm's restart will create the API container from, for
# preflight_commerce: "rendered" is the one push_cp_compose installs, "installed" the node's own
# (the reset arm installs none), "running" the container already created from the release's own
# compose (a release's new pair, after its configure step's recreate).
COMMERCE_COMPOSE=""
stage_commerce_compose() {
  COMMERCE_COMPOSE="$STAGE/commerce-compose.yml"
  case "$1" in
    rendered) render_control_plane_compose "$COMMERCE_COMPOSE" ;;
    installed) ssh_node "sudo cat $CP_YML" | tr -d '\r' > "$COMMERCE_COMPOSE" ;;
    running) COMMERCE_COMPOSE=running; return 0 ;;
    *) echo "stage_commerce_compose: rendered or installed, not '$1'" >&2; exit 1 ;;
  esac
  grep -q '^  provisa:$' "$COMMERCE_COMPOSE" \
    || { echo "the control-plane compose for $NODE has no provisa service" >&2; exit 1; }
}

# preflight_commerce's environment (cloud-node-lib.sh): the STRIPE_ settings the provisa service
# of $COMMERCE_COMPOSE will hand the recreated container, resolved against the node's provisa.env
# and store-credentials.env as `provisa start` interpolates them, with what push_commerce_env is to
# write there (COMMERCE_FILL). Names only leave the node: a set value is printed as <set>,
# STRIPE_MODE (a mode, not a secret) as itself.
commerce_env() {
  [ -n "$COMMERCE_COMPOSE" ] || { echo "commerce_env: no compose staged (stage_commerce_compose)" >&2; exit 1; }
  if [ "$COMMERCE_COMPOSE" = running ]; then
    running_commerce_env
    # What a release's pair is given only at its cutover is there to give.
    for fill in ${COMMERCE_HOLD:-}; do
      [ -z "$(repo_env_value "$fill")" ] || echo "$fill=<set>"
    done
    return 0
  fi
  local keys mode key template var default fill
  keys="$(ssh_node "sudo sh -c 'cat $ENV_FILE; cat $STORE_CREDENTIALS 2>/dev/null || true'" \
    | tr -d '\r' | sed -n 's/^\([A-Za-z_][A-Za-z0-9_]*\)=..*/\1/p')"
  mode="$(ssh_node "sudo sed -n 's/^STRIPE_MODE=//p' $ENV_FILE" | tr -d '\r' | tail -1)"
  for fill in $COMMERCE_FILL; do
    keys="$keys"$'\n'"$fill"
    [ "$fill" != STRIPE_MODE ] || mode="$(repo_env_value STRIPE_MODE)"
  done
  # KEY<tab>template for each STRIPE_ entry of the provisa service's environment.
  awk '/^  [A-Za-z0-9_-]+:/ { svc = $1 } /^    [A-Za-z_]+:/ { block = $1 }
       svc == "provisa:" && block == "environment:" && match($0, /^      STRIPE_[A-Z_]+: /) {
         key = substr($0, 7, RLENGTH - 8); value = substr($0, RLENGTH + 1)
         gsub(/^"|"$/, "", value); print key "\t" value }' "$COMMERCE_COMPOSE" \
  | while IFS=$'\t' read -r key template; do
      if [[ "$template" =~ ^\$\{([A-Za-z_][A-Za-z0-9_]*)(:?-([^}]*))?\}$ ]]; then
        var="${BASH_REMATCH[1]}" default="${BASH_REMATCH[3]}"
        if grep -qx "$var" <<<"$keys"; then
          if [ "$var" = STRIPE_MODE ]; then echo "$key=$mode"; else echo "$key=<set>"; fi
        elif [ -n "$default" ]; then
          echo "$key=$default"
        fi
      elif [ -n "$template" ]; then
        echo "$key=$template"
      fi
    done
}

# The variables a compose file requires (${NAME:?...}) that $2 did not already require and that
# the node's environment ($3: one name per line, each set to a non-empty value) does not set.
# What the installed file requires is already satisfied however the launcher satisfies it (the
# stack resolves it at every start), so only what the shipped file adds is asked of the node.
missing_compose_vars() {
  # shellcheck disable=SC2016  # the pattern matches a literal ${NAME:? in the compose file
  required() { grep -o '\${[A-Za-z_][A-Za-z0-9_]*:?' "$1" | sed 's/^\${//; s/:?$//' | sort -u; }
  comm -23 <(required "$1") <({ required "$2"; cat "$3"; } | sort -u)
}

# Refuses, by name, the control-plane compose $1 when it requires a variable $NODE does not set: that
# stops `provisa start` with the stack down. $2... are names this deploy writes before the restart.
# Leaves the installed file in $STAGE/compose-control-plane.installed.yml. Names only: no value
# leaves the node.
require_compose_vars() {
  local shipped="$1" missing
  shift
  ssh_node "sudo cat $CP_YML" | tr -d '\r' > "$STAGE/compose-control-plane.installed.yml"
  ssh_node "sudo sh -c 'cat $ENV_FILE; cat $STORE_CREDENTIALS 2>/dev/null || true'" \
    | tr -d '\r' | sed -n 's/^\([A-Za-z_][A-Za-z0-9_]*\)=..*/\1/p' > "$STAGE/node-env-keys"
  printf '%s\n' "$@" >> "$STAGE/node-env-keys"
  missing="$(missing_compose_vars "$shipped" \
    "$STAGE/compose-control-plane.installed.yml" "$STAGE/node-env-keys")"
  if [ -n "$missing" ]; then
    echo "the shipped control-plane compose requires what $NODE's $ENV_FILE does not set:" >&2
    # shellcheck disable=SC2001  # indents every line of a multi-line list
    sed 's/^/  /' <<<"$missing" >&2
    echo "Set each there and re-run; $CP_YML is unchanged." >&2
    exit 1
  fi
}

push_cp_compose() {
  render_control_plane_compose "$STAGE/compose-control-plane.yml"
  local want have
  want="$(shasum -a 256 "$STAGE/compose-control-plane.yml" | cut -d' ' -f1)"
  have="$(ssh_node "sudo shasum -a 256 $CP_YML" | tr -d '\r' | cut -d' ' -f1)" || have=""
  # Only a control-plane node has one, and every node this script deploys to is one: a missing
  # file is a node that is not, which is an abort, as push_app's is.
  [ -n "$have" ] || { echo "cannot read $CP_YML on $NODE" >&2; exit 1; }
  if [ "$want" = "$have" ]; then
    echo "== control-plane compose: up to date"
    return
  fi
  require_compose_vars "$STAGE/compose-control-plane.yml"
  echo "== control-plane compose: updating"
  diff -u "$STAGE/compose-control-plane.installed.yml" "$STAGE/compose-control-plane.yml" \
    | sed -n 's/^\([-+]\)\([^-+]\)/   \1\2/p' || true
  scp_node "$STAGE/compose-control-plane.yml" /tmp/compose-control-plane.yml
  ssh_node "sudo cp $CP_YML $CP_YML.bak-\$(date +%s) && sudo cp /tmp/compose-control-plane.yml $CP_YML"
  echo "== control-plane compose: updated; the stack is recreated at the restart"
  request_recreate
}

# The compose files this script pushes come from the build, while the launcher that interpolates
# them (scripts/provisa) is still the one the node's release installed. A file that requires a
# variable that launcher does not set -- the store address, the OTel object store's account,
# Grafana's admin password -- stops the stack at its next start. Each one missing from the node's
# environment is taken from what the node runs: the address its MinIO is published on, its running
# MinIO's own root account; Grafana's password is generated once. No value is printed.
MINIO_CONTAINER="compose-minio-1"
# What the engine tree no longer holds on disk: the catalog directory an earlier release's file
# catalog store wrote each catalog's properties into, passwords included (the catalogs are in
# Trino's memory now), and the Kafka client properties written before the writer made them 0600
# for Trino alone. The node runs no compose init container that would remove them (its engines are
# pods), so the deploy does.
clear_dead_engine_files() {
  echo "== removing the engine tree's on-disk catalogs"
  # Expanded by root's shell: the ssh user cannot list /root, so its own shell would match nothing.
  ssh_node "sudo sh -c 'rm -rf /root/.provisa/trino/catalog && rm -f /root/.provisa/trino/kafka-client/*.properties'"
}

# What $NODE's environment lacks of them, one KEY=value a line in STORE_ENV, refused by name when the
# node does not run what a value is taken from. Read-only (preflight_inputs).
STORE_ENV=""
read_store_env() {
  local have value
  STORE_ENV=""
  have="$(ssh_node "sudo cut -d= -f1 $ENV_FILE" | tr -d '\r')"
  if ! grep -qx PROVISA_STORE_BIND_IP <<<"$have"; then
    value="$(ssh_node "sudo sed -n 's/^PROVISA_MINIO_BIND_IP=//p' $ENV_FILE" | tr -d '\r')"
    [ -n "$value" ] || { echo "$ENV_FILE names no PROVISA_MINIO_BIND_IP to publish the stores on" >&2; exit 1; }
    STORE_ENV="${STORE_ENV}PROVISA_STORE_BIND_IP=$value"$'\n'
  fi
  for pair in "PROVISA_OTEL_S3_ACCESS_KEY MINIO_ROOT_USER" "PROVISA_OTEL_S3_SECRET_KEY MINIO_ROOT_PASSWORD"; do
    # shellcheck disable=SC2086  # the pair is split into its two names on purpose
    set -- $pair
    grep -qx "$1" <<<"$have" && continue
    value="$(ssh_node "sudo docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' $MINIO_CONTAINER" \
      | sed -n "s/^$2=//p" | tr -d '\r')"
    [ -n "$value" ] || { echo "$MINIO_CONTAINER on the node carries no $2" >&2; exit 1; }
    STORE_ENV="${STORE_ENV}$1=$value"$'\n'
  done
  if ! grep -qx PROVISA_GRAFANA_ADMIN_PASSWORD <<<"$have"; then
    STORE_ENV="${STORE_ENV}PROVISA_GRAFANA_ADMIN_PASSWORD=$(openssl rand -hex 24)"$'\n'
  fi
}

push_store_env() {
  local pair
  read_store_env
  if [ -z "$STORE_ENV" ]; then
    echo "== store env: up to date"
    return
  fi
  while IFS= read -r pair; do
    [ -z "$pair" ] || set_node_env "${pair%%=*}" "${pair#*=}"
  done <<<"$STORE_ENV"
  echo "== store env: reconciled"
}

# The last value $REPO_ENV gives key $1, refused by name when it gives none: $2 says what is lost.
required_env_value() {
  local value
  value="$(repo_env_value "$1")" || exit 1
  if [ -z "$value" ]; then
    echo "$1 is not set ($REPO_ENV), so $2. Set it and re-run." >&2
    exit 1
  fi
  printf '%s\n' "$value"
}

mail_key() {
  if [ -n "${PROVISA_EMAIL_API_KEY:-}" ]; then
    printf '%s\n' "$PROVISA_EMAIL_API_KEY"
    return
  fi
  required_env_value PROVISA_EMAIL_API_KEY "$NODE would accept invitations it cannot send"
}

askamerica_key() {
  required_env_value ASKAMERICA_API_KEY "the sandbox tier's govdata demos would have no key"
}

# Everything else a push of code or configs to the coordinator needs, refused by name before the
# builds and before anything changes: a deploy that stopped for a missing key half way through left
# the site down (2026-12-11). Each push reads its own value again.
preflight_inputs() {
  preflight_plugin
  echo "== inputs preflight"
  mail_key >/dev/null
  preflight_sandbox_tier
  read_store_env
  # shellcheck disable=SC2046  # one name a word
  require_compose_vars "$COMMERCE_COMPOSE" $COMMERCE_FILL $(sed -n 's/=.*//p' <<<"$STORE_ENV")
}

# What a deploy to the sandbox tier needs, on the node the tier runs on. preflight_sandbox_ai has
# asked $NODE already when the tier runs there.
preflight_sandbox_tier() {
  askamerica_key >/dev/null
  sandbox_on_own_vm || return 0
  (NODE="$SANDBOX_NODE"; preflight_sandbox_ai)
  # verify_sandbox_demos walks the demos with it, the deploy's last step.
  [ -x "$REPO/.venv/bin/python" ] \
    || { echo "$REPO/.venv/bin/python not found: the demo walk that ends the deploy runs on it" >&2; exit 1; }
}

push_mail_env() {
  local origin key want_key changed=""
  origin="$(ssh_node "sudo docker exec $API_CONTAINER printenv PROVISA_MAIL_BASE_URL || true" | tr -d '\r')"
  if [ "$origin" = "$SITE" ]; then
    echo "== mail origin: up to date ($SITE)"
  else
    echo "== mail origin: ${origin:-<unset>} -> $SITE"
    set_node_env PROVISA_MAIL_BASE_URL "$SITE"
    changed=1
  fi

  # Read the one key rather than sourcing .env: .env also carries names this script uses
  # (PROJECT, ZONE), and sourcing it would redirect the deploy at another node.
  want_key="$(mail_key)"
  key="$(ssh_node "sudo docker exec $API_CONTAINER printenv PROVISA_EMAIL_API_KEY || true" | tr -d '\r')"
  if [ "$key" = "$want_key" ]; then
    echo "== mail key: up to date"
  else
    # Only whether the node had a key: ${key:-<unset>} printed the old key in full (2026-12-18).
    local was="<unset>"
    [ -z "$key" ] || was="<stale>"
    echo "== mail key: $was -> <set>"
    set_node_env PROVISA_EMAIL_API_KEY "$want_key"
    changed=1
  fi

  [ -n "$changed" ] || return 0
  echo "== mail env: set; the stack is recreated at the restart"
  request_recreate
}

# REQ-2379: the sandbox tier's live govdata demos read AskAmerica at run time with
# ASKAMERICA_API_KEY (their configs: ${env:ASKAMERICA_API_KEY}). terraform hands it to a node at
# boot (askamerica_api_key -> first-launch's write_env_file); between boots it comes from the
# deployment's .env, as the mail key and the Stripe keys do, into the provisa.env of the node the
# tier runs on (the coordinator, or the sandbox VM in deploy_sandbox_vm). The control-plane compose
# (first-launch's write_control_plane_compose, installed by push_cp_compose / push_compose) passes
# it through to provisa-sandbox. Compared with the RUNNING tier, recreated only on a difference.
# The value is never printed.
SANDBOX_CONTAINER="compose-provisa-sandbox-1"

push_askamerica_env() {
  local key want_key
  want_key="$(askamerica_key)"
  key="$(ssh_node "sudo docker exec $SANDBOX_CONTAINER printenv ASKAMERICA_API_KEY || true" | tr -d '\r')"
  if [ "$key" = "$want_key" ]; then
    echo "== askamerica key: up to date"
    return 0
  fi
  local was="<unset>"
  [ -z "$key" ] || was="<stale>"
  echo "== askamerica key: $was -> <set>"
  set_node_env ASKAMERICA_API_KEY "$want_key"
  echo "== askamerica key: set; the stack is recreated at the restart"
  request_recreate
}

# REQ-1468: the demo overlay, which is what makes the demo sources part of the deployment rather
# than something started by hand. Three of the demo config's sources are served by Provisa's own
# mock backends — petstore-mock:8080 (OpenAPI), graphql-demo:4000 (GraphQL) and grpc-demo:50071 —
# and a node whose overlay predates them registers three sources nothing answers. That is precisely
# how this node ended up with two hand-started containers outside compose: they were not in the
# generated overlay, so nothing recreated them and nothing would have restarted them.
#
# The overlay is generated, not shipped: write_demo_overlay() in packaging/linux/first-launch.sh
# holds the only copy, so the expected content is extracted from that heredoc rather than
# duplicated here — two copies would drift and the installed node would be right by accident.
# The stack is recreated from it at the arm's one restart, like the other overlays.
DEMO_EXT="/root/.provisa/extensions/demo/docker-compose.demo.yml"

push_demo() {
  awk '/^  cat > "\$file" <<.YAML.$/{f=1;next} f&&/^YAML$/{exit} f' \
    "$REPO/packaging/linux/first-launch.sh" > "$STAGE/docker-compose.demo.yml"
  # An empty extraction means write_demo_overlay was restructured and this awk no longer matches;
  # installing nothing would take the mocks off the node.
  grep -q 'petstore-mock:' "$STAGE/docker-compose.demo.yml" \
    || { echo "cannot extract the demo overlay from first-launch.sh" >&2; exit 1; }
  local want have
  want="$(shasum -a 256 "$STAGE/docker-compose.demo.yml" | cut -d' ' -f1)"
  have="$(ssh_node "sudo shasum -a 256 $DEMO_EXT 2>/dev/null" | tr -d '\r' | cut -d' ' -f1)" || have=""
  if [ "$want" = "$have" ]; then
    echo "== demo overlay: up to date"
    return
  fi
  echo "== demo overlay: installing"
  scp_node "$STAGE/docker-compose.demo.yml" /tmp/docker-compose.demo.yml
  ssh_node "sudo mkdir -p $(dirname $DEMO_EXT) && sudo cp /tmp/docker-compose.demo.yml $DEMO_EXT"
  # Any hand-started mock is removed first. Compose names its own containers
  # <project>-<service>-1, so a bare `petstore-mock` on the same network does not collide by
  # container name — it collides by DNS: both answer to the service alias the demo config's source
  # URL resolves, and which one a request reaches is then arbitrary.
  for svc in petstore-mock graphql-demo grpc-demo; do
    ssh_node "sudo docker rm -f $svc >/dev/null 2>&1 || true"
  done
  echo "== demo overlay: installed; the stack is recreated at the restart"
  request_recreate check_demo_mocks
}

# The mocks are what the demo config's sources resolve to, so their absence is a broken deploy,
# not a cosmetic gap. Compose names them <project>-<service>-1; match on the service name.
check_demo_mocks() {
  local svc
  for svc in petstore-mock graphql-demo grpc-demo; do
    [ -n "$(ssh_node "sudo docker ps --filter name=$svc --format '{{.Names}} {{.Status}}'")" ] \
      || { echo "demo overlay installed but $svc is not running" >&2; exit 1; }
  done
}

# The sandbox tier's own VM (terraform/gcp-saas/sandbox.tf, var.sandbox_vm), when the deployment
# has one: the same overlay (its tree, configs and demo stores) on its disk, so the tier runs
# the code the coordinator runs. It powers itself off when no sandbox is used, and a tree pushed
# to it only while it runs would leave it on the old one at its next start -- so a stopped VM is
# started for the push (it stops itself again once idle).
# The tier's port on the node it runs on: loopback on a node running both profiles, where the UI
# server reaches it by service name (first-launch.sh's default); deploy_sandbox_vm sets the VM's.
SANDBOX_PUBLISH="127.0.0.1:18000"

# The sandbox VM's base compose. first-launch.sh writes it, and runs only when a release changes,
# while every deploy pushes the configs that name what it sets: a config naming a variable the
# node's compose did not (PROVISA_DEMO_LEDGER_ADDRESS) crash-looped the regions tier at startup.
# Rendered by first-launch.sh's own function, as push_demo extracts its overlay, so the two cannot
# drift. The stack is recreated from it at the arm's one restart, after the pushes: recreated on
# the code from before it, the VM's new compose started a module that code did not have
# (2026-12-01). The coordinator's is push_cp_compose's: the UI server reads what it holds (PROVISA_SANDBOX_REGIONS_*).
CONTROL_PLANE_YML="/root/.provisa/compose-control-plane.yml"

push_compose() {
  # shellcheck disable=SC2034,SC2317  # these globals and ok are read by the eval'd first-launch function
  (
    ROLE=control-plane PROVISA_HOME=/root/.provisa CERT_DIR=/root/.provisa/certs
    ok() { :; }
    eval "$(awk '/^write_control_plane_compose\(\) \{$/,/^}$/' "$REPO/packaging/linux/first-launch.sh")"
    write_control_plane_compose "$STAGE/compose-control-plane.yml"
  )
  # An empty rendering means the function was restructured and this awk no longer matches;
  # installing nothing would take the stack off the node.
  grep -q 'provisa-sandbox-regions:' "$STAGE/compose-control-plane.yml" \
    || { echo "cannot render the control-plane compose from first-launch.sh" >&2; exit 1; }
  local want have
  want="$(shasum -a 256 "$STAGE/compose-control-plane.yml" | cut -d' ' -f1)"
  have="$(ssh_node "sudo shasum -a 256 $CONTROL_PLANE_YML" | tr -d '\r' | cut -d' ' -f1)" || have=""
  if [ "$want" = "$have" ]; then
    echo "== compose: up to date"
    return
  fi
  echo "== compose: updating"
  scp_node "$STAGE/compose-control-plane.yml" /tmp/compose-control-plane.yml
  ssh_node "sudo cp $CONTROL_PLANE_YML $CONTROL_PLANE_YML.bak-\$(date +%s) && sudo cp /tmp/compose-control-plane.yml $CONTROL_PLANE_YML"
  echo "== compose: updated; the stack is recreated at the restart"
  request_recreate
}

# The sandbox tier's containers on its VM: the tier and, where they run, the regions tier's nodes.
sandbox_containers() {
  ssh_node "sudo docker ps -a --format '{{.Names}}'" | tr -d '\r' \
    | grep -xE 'compose-provisa-sandbox-1|compose-provisa-sandbox-regions(-warehouse)?-1' | tr '\n' ' '
}

# What the sandbox tier on NODE runs on the host tree $1, as one digest: that tree (code, plugin,
# configs, UI; compiled files aside), the environment file they are created with (its
# lines sorted: set_node_env rewrites a line at the end) and the compose files they are created
# from. A deploy that leaves it as it was restarts nothing there (deploy_sandbox_vm), so the
# templates' and sandboxes' processes keep serving (REQ-2006).
sandbox_tier_digest() {
  ssh_node "sudo sh -c '{ cd $1 && find . -type f ! -name \"*.pyc\" ! -path \"*/__pycache__/*\" -print0 | sort -z | xargs -0 -r sha256sum; sort $ENV_FILE; cat $CONTROL_PLANE_YML $OVERLAY_EXT 2>/dev/null; } | sha256sum'" \
    | tr -d '\r' | cut -d' ' -f1
}

# The SQL file $1, which drops sandbox schemas, run in every database of the regions tier's stores on
# $NODE, the databases each store itself lists.
region_stores_sql() {
  local running store databases database
  running="$(ssh_node "sudo docker ps --format '{{.Names}}'" | tr -d '\r')" || return 1
  for store in $(grep -E 'region-pg-(eu|us)' <<<"$running"); do
    databases="$(ssh_node "sudo docker exec $store psql -U provisa -d provisa -tAc 'SELECT datname FROM pg_database WHERE NOT datistemplate ORDER BY datname'" | tr -d '\r')" || return 1
    [ -n "$databases" ] || { echo "sandbox VM: $store lists no database" >&2; return 1; }
    for database in $databases; do
      REMOTE_STDIN="$1" ssh_node "sudo docker exec -i $store psql -U provisa -d $database -v ON_ERROR_STOP=1 -q -f -" || return 1
      echo "   $store/$database: sandbox schemas dropped"
    done
  done
}

# The sandbox tier back to no orgs of its own but its demo templates still good: every sandbox
# (ids sbx*, REQ-2006) and every other template out of the control plane, their schemas out of it
# and out of the regions tier's two stores, and their folders off the VM. There are no migrations
# (V1): a template built by older code keeps its old tables, and a sandbox opened from it fails on
# a column added since (500 ProgrammingError, "column calendars.day_close does not exist"). So a
# template is kept only when its readiness record names the DDL fingerprint of the pushed code's
# tables (schema_org.ddl_fingerprint, read from that code through the tier's own image and mounts):
# the tier's start trusts it only when its demo version matches too (demo_templates.warm_ready),
# and replaces it otherwise. The coordinator's accounts and orgs are untouched; the tier rebuilds
# each template it does not keep from its bundle at its next start. Runs with NODE set to the
# sandbox VM (deploy_sandbox_vm), its containers stopped so nothing writes while it runs.
reset_sandbox_state() {
  local containers
  containers="$(sandbox_containers)"
  [ -n "$containers" ] || { echo "sandbox VM: no sandbox tier container on $NODE" >&2; exit 1; }
  echo "== sandbox VM: resetting the sandbox tier's orgs (stopping $containers)"
  # A step that fails below ends the script (set -e); the tier is started again on the way out,
  # so a failed reset never leaves it down. Replaced by the stage cleanup alone once it is done.
  # shellcheck disable=SC2064  # the containers are named now, as they are at the stop
  trap "echo 'sandbox reset failed: starting $containers again' >&2; ssh_node 'sudo docker start $containers >/dev/null'; release_awake; end_run" EXIT
  ssh_node "sudo docker stop $containers >/dev/null"
  local tier image mounts ddl kept keep
  tier="${containers%% *}"
  image="$(ssh_node "sudo docker inspect -f '{{.Config.Image}}' $tier" | tr -d '\r')"
  mounts="$(next_tree_mounts)"
  ddl="$(ssh_node "sudo docker run --rm --volumes-from $tier $mounts --entrypoint python $image -c 'from provisa.core.schema_org import ddl_fingerprint; print(ddl_fingerprint())'" | tr -d '\r' | tail -1)"
  [[ "$ddl" =~ ^[0-9a-f]{16}$ ]] || { echo "sandbox VM: no DDL fingerprint from the pushed code on $tier: $ddl" >&2; exit 1; }
  cat > "$STAGE/kept_templates.sql" <<SQL
\pset tuples_only on
\pset format unaligned
SELECT template_org FROM public.demo_template_readiness
 WHERE template_org LIKE 'sbxtpl%' AND version LIKE '%@$ddl' ORDER BY template_org;
SQL
  # Only names a template id can be: each is written into the statements below.
  kept="$(run_sql "$STAGE/kept_templates.sql" kept-templates | tr -d '\r' | grep -xE 'sbxtpl[a-z0-9]+' | tr '\n' ' ')" || kept=""
  kept="${kept% }"
  echo "   templates kept (DDL $ddl): ${kept:-none}"
  keep="ARRAY[$(for k in $kept; do printf "'%s'," "$k"; done | sed 's/,$//')]::text[]"
  # One schema per statement, each its own transaction (psql autocommit + \gexec): every
  # template's schema holds hundreds of views, and dropping them all in one transaction runs
  # out of locks (max_locks_per_transaction). Schemas first, then the orgs rows, so a failure
  # part way leaves orgs whose schemas a rerun drops. A kept template's schemas are org_<id> and
  # org_<id>_<more> (environments.org_schema); a template id has no underscore of its own.
  cat > "$STAGE/reset_sandbox.sql" <<SQL
\pset pager off
SELECT format('DROP SCHEMA IF EXISTS %I CASCADE', nspname)
  FROM pg_namespace WHERE nspname LIKE 'org\_sbx%'
   AND NOT EXISTS (SELECT 1 FROM unnest($keep) k
                    WHERE nspname = 'org_' || k OR nspname LIKE 'org\_' || k || '\_%') \gexec
-- Every admin row of an org cascades from its orgs row (provisa/core/schema_admin.py).
DELETE FROM public.orgs WHERE id LIKE 'sbx%' AND id <> ALL($keep);
SELECT count(*) AS sandbox_orgs_left FROM public.orgs WHERE id LIKE 'sbx%';
SQL
  run_sql "$STAGE/reset_sandbox.sql" reset-sandbox
  # The regions tier's stores (first-launch.sh: region-pg-eu, region-pg-us) hold each region's
  # schemas of its orgs, a database per region. Which databases a store holds is the store's own
  # answer, not this script's: the VM's compose comes from its installed release (terraform's
  # provisa_version), which a deploy never rewrites, and a release before REQ-2107's has neither
  # ledger nor warehouse (first-launch.sh's REGION_PG_ALSO).
  cat > "$STAGE/reset_sandbox_store.sql" <<SQL
SELECT format('DROP SCHEMA IF EXISTS %I CASCADE', nspname)
  FROM pg_namespace WHERE nspname LIKE 'org\_sbx%'
   AND NOT EXISTS (SELECT 1 FROM unnest($keep) k
                    WHERE nspname = 'org_' || k OR nspname LIKE 'org\_' || k || '\_%') \gexec
SQL
  region_stores_sql "$STAGE/reset_sandbox_store.sql"
  # Their folders (provisa.core.org_files: <data dir>/orgs/<org>; first-launch.sh mounts the
  # tiers' data dirs from these), but a kept template's. Only orgs/sbx*: demo-bundles/ beside it is
  # the demo stores unit's. Expanded as root: the login user cannot list /root, where its own shell
  # would expand nothing.
  ssh_node "sudo sh -c 'for d in /root/.provisa/sandbox-data/orgs/sbx* /root/.provisa/sandbox-regions-data/orgs/sbx* /root/.provisa/sandbox-regions-warehouse-data/orgs/sbx*; do case \" $kept \" in *\" \${d##*/} \"*) ;; *) rm -rf \"\$d\" ;; esac; done'"
  trap 'release_awake; end_run' EXIT
  CONTAINERS="$containers"
}

# Every published demo (demo.yaml published: true, the list the site's demos page shows) opened
# through the public site as a visitor opens one, its tour walked through the visitor's surfaces
# and closed again: the proof the sandbox tier serves after a deploy (REQ-2006). The walk is the
# walk test's own (scripts/demo_walk.py): a step that errors or answers "still being built" fails
# the deploy, naming the demo and the step. Templates rebuilt from their bundles can take minutes;
# one bound from the start covers them all, a failed one's retries included. The VMs are held
# awake until the script exits (wake_and_hold), so the walk runs inside the hold.
# While a release tests a new coordinator, the walk goes to its private address (SITE_CONNECT).
# DEMO_WALK_AT_ONCE demos are walked at a time (one when unset), and DEMO_WALK_DEADLINE_S is the bound
# in seconds (demo_walk.py's own when unset): the front door stops a server up 4 hours in one go.
verify_sandbox_demos() {
  local named=""
  echo "== verifying every published demo opens and answers its tour"
  if [ -n "$RELEASE_TAG" ]; then
    named="$(release_demos)" || exit 1
  fi
  (cd "$REPO" && .venv/bin/python -m scripts.demo_walk verify --site "$SITE" ${SITE_CONNECT:+--connect "$SITE_CONNECT"} \
    ${DEMO_WALK_DEADLINE_S:+--open-deadline "$DEMO_WALK_DEADLINE_S"} ${DEMO_WALK_AT_ONCE:+--at-once "$DEMO_WALK_AT_ONCE"} \
    ${named:+--named "$named"})
}

# A release's demos as its tag holds them, for its walk: the slot runs the tag's demo image, whose
# demos, tours and example queries are the tag's, not this checkout's. Walked from the checkout, the
# 519 release asked for realcustomers, published on main after the tag, and was refused it
# (sandbox.unknown_org), and walked main's tours against 519's demos. Prints the demo/named directory.
release_demos() {
  local out="$STAGE/release-demos"
  fetch_release_tag "$RELEASE_TAG" || exit 1
  rm -rf "$out" && mkdir -p "$out"
  git -C "$REPO" archive "$RELEASE_TAG" demo/named | tar -x -C "$out" \
    || { echo "release demos: cannot read demo/named at $RELEASE_TAG" >&2; exit 1; }
  printf '%s\n' "$out/demo/named"
}

# The coordinator's API up and answering before the sandbox reset changes its control plane: the
# api arm has just restarted it, and the VM itself is woken and held from the start
# (wake_and_hold). Awaited on /health, which the API answers only once its lifespan, database
# included, is up.
ensure_coordinator() {
  echo "== coordinator: $NODE"
  await_health || { echo "coordinator $NODE: its API never answered" >&2; exit 1; }
}

# The sandbox VM's VPC address, from the instance.
sandbox_vm_ip() {
  remote_retry "describe $SANDBOX_NODE" gcloud compute instances describe "$SANDBOX_NODE" --zone "$ZONE" \
    --project "$PROJECT" --format='value(networkInterfaces[0].networkIP)'
}

# REQ-2006 (amended 2026-11-30): the coordinator's UI server asks the sandbox VM's supervisor which
# port serves a sandbox-tier org, and reaches that process at the VM's address
# (provisa/ui_server.py). Written into the coordinator's provisa.env, which its compose's
# provisa-ui reads (first-launch.sh), before the compose is rewritten: a node set up before the
# supervisor has the single tier's PROVISA_SANDBOX_API_URL only. Without a sandbox VM the tier is
# this node's, reached by service name (the compose's default), and nothing is written.
push_sandbox_route_env() {
  sandbox_on_own_vm || return 0
  set_node_env PROVISA_SANDBOX_SUPERVISOR_URL "https://$(sandbox_vm_ip):8000"
}

# The sandbox VM's images no container runs and its whole build cache, after the deploy's
# restart and before the demo stores start: each dependency layer build (push_deps) retags the
# image and leaves the one it replaced dangling, and its cache stays. Neither was ever removed:
# 16 GB of dangling images and 12 GB of cache, part of the disk that filled to 92% on 2026-12-05
# and jammed Elasticsearch. After the restart, so the image the recreated tier left behind is no
# container's and goes too.
# Each deploy of code also pulls its commit's demo image (push_demo_image), 12 GB that no
# dangling-image prune removes: every pulled demo image no container, running or stopped, was
# created from goes too, but the one the tier runs. One built on the VM (no registry digest) is
# never removed. Before the stores: on 2026-12-18 the previous and the new demo image held 25 GB,
# the disk reached 90%, and Elasticsearch refused to allocate the restored reviews index.
prune_sandbox_images() {
  echo "== sandbox VM: removing dangling images, pulled demo images no container uses and the build cache"
  ssh_node "sudo docker image prune --force"
  ssh_node "used=\"\$(sudo docker ps -aq | xargs -r sudo docker inspect -f '{{.Image}}' | tr '\\n' ' ')\";"\
" sudo docker images --no-trunc --format '{{.ID}} {{.Repository}}:{{.Tag}} {{.Digest}}' $DEMO_IMAGE_REPO"\
" | while read -r id ref digest; do"\
" [ \"\$digest\" != '<none>' ] || continue;"\
" case \"\$ref\" in *:'<none>'|'$SANDBOX_IMAGE') continue ;; esac;"\
" case \" \$used \" in *\" \$id \"*) continue ;; esac;"\
" echo \"\$ref\"; done | xargs -r sudo docker rmi"
  ssh_node "sudo docker builder prune --all --force"
}

# Elasticsearch's low disk watermark (cluster.routing.allocation.disk.watermark.low): at or past
# it, it allocates no new shard, so a demo store's restored index stays red and
# provisa-demo-stores.service fails. The demo stores' Elasticsearch
# (packaging/linux/demo-stores/docker-compose.shared.yml) sets none, so it runs with
# Elasticsearch's default, 85%.
SANDBOX_ES_LOW_WATERMARK_PCT=85

# Before the demo stores start on the sandbox VM: the disk holding docker's volumes (Elasticsearch's
# data among them) under Elasticsearch's low watermark, used as Elasticsearch counts it (total less
# available). Short, the deploy is refused with the numbers, before a store's restore fails red.
check_sandbox_disk() {
  local root total avail used_pct need_kb
  root="$(ssh_node "sudo docker info -f '{{.DockerRootDir}}'" | tr -d '\r')"
  [ -n "$root" ] || { echo "sandbox VM: docker names no root directory" >&2; exit 1; }
  read -r _ total _ avail _ <<<"$(ssh_node "df -Pk $root | tail -n 1" | tr -d '\r')"
  used_pct=$(( (total - avail) * 100 / total ))
  if [ "$used_pct" -ge "$SANDBOX_ES_LOW_WATERMARK_PCT" ]; then
    need_kb=$(( total * (100 - SANDBOX_ES_LOW_WATERMARK_PCT) / 100 - avail ))
    awk -v node="$SANDBOX_NODE" -v root="$root" -v pct="$used_pct" -v wm="$SANDBOX_ES_LOW_WATERMARK_PCT" \
      -v avail="$avail" -v total="$total" -v need="$need_kb" 'BEGIN {
        printf "sandbox VM %s: %s is %d%% used (%.1f GiB free of %.1f GiB), at or past Elasticsearch'"'"'s low watermark (%d%%): the demo stores'"'"' restored indices would not be allocated. Free %.1f GiB more before deploying.\n",
          node, root, pct, avail / 1048576, total / 1048576, wm, need / 1048576 > "/dev/stderr" }'
    exit 1
  fi
  echo "== sandbox VM: $root is ${used_pct}% used, under Elasticsearch's low watermark (${SANDBOX_ES_LOW_WATERMARK_PCT}%)"
}

deploy_sandbox_vm() {
  if ! sandbox_on_own_vm; then
    echo "== sandbox VM: none ($SANDBOX_NODE); the tier runs on $NODE"
    return
  fi
  # Asked of the coordinator before NODE names the sandbox VM below. The VM is up and held since
  # the arm began (wake_and_hold).
  if [ -f "$STAGE/api.tgz" ] || [ "$TARGET" = sandbox-reset ]; then
    ensure_coordinator
  fi
  NODE="$SANDBOX_NODE" API_CONTAINER=compose-provisa-sandbox-1 CONTAINERS=compose-provisa-sandbox-1
  SANDBOX_PUBLISH="$(sandbox_vm_ip):8000"
  local i state
  for i in $(seq 1 120); do
    # Empty while the VM boots and docker has not yet listed it.
    state="$(ssh_node "sudo docker inspect -f '{{.State.Status}}' $API_CONTAINER 2>/dev/null" 2>/dev/null \
      | tr -d '\r')" || state=""
    [ "$state" = running ] && break
    # Stopped (a reset that failed before this guard, or a hand stop): nothing else starts it.
    if [ "$state" = exited ] || [ "$state" = created ]; then
      echo "== sandbox VM: $API_CONTAINER is $state; starting it"
      ssh_node "sudo docker start $API_CONTAINER >/dev/null"
    fi
    [ "$i" = 120 ] && { echo "sandbox VM: $API_CONTAINER never came up (last: ${state:-not listed})" >&2; exit 1; }
    sleep 15
  done
  echo "== sandbox VM: $SANDBOX_NODE"
  # What the tier runs before this deploy touches it, its environment file included: unchanged
  # after the pushes, nothing restarts.
  local before
  before="$(sandbox_tier_digest "$OVERLAY_DIR")"
  # A VM set up by a release from before the regions tier's warehouse node has no such variable.
  grep -qx PROVISA_SANDBOX_REGIONS_WAREHOUSE_PUBLISH <<<"$(ssh_node "sudo cut -d= -f1 $ENV_FILE" | tr -d '\r')" \
    || set_node_env PROVISA_SANDBOX_REGIONS_WAREHOUSE_PUBLISH "${SANDBOX_PUBLISH%:*}:8101"
  # The supervisor's children's ports, on the VM's VPC address (first-launch.sh's provisa-sandbox):
  # a VM set up before the supervisor has no such variable.
  set_node_env PROVISA_SANDBOX_BIND_IP "${SANDBOX_PUBLISH%:*}"
  # The image the tier runs now: the overlay keeps naming it unless this deploy pushes code, whose
  # commit's demo image then replaces it (push_demo_image).
  SANDBOX_IMAGE="$(ssh_node "sudo docker inspect -f '{{.Config.Image}}' $API_CONTAINER" | tr -d '\r')"
  [ -n "$SANDBOX_IMAGE" ] || { echo "sandbox VM: no image for $API_CONTAINER" >&2; exit 1; }
  REGIONS_NODES_OVERLAY="  provisa-sandbox-regions-warehouse:
    volumes:
      - ${OVERLAY_DIR}/static:/app/static
      - ${OVERLAY_DIR}/provisa:/app/provisa
      - ${OVERLAY_DIR}/buenavista:/app/buenavista
      - ${OVERLAY_DIR}/config:/app/config
      - ${HF_CACHE_DIR}:/root/.cache/huggingface
      - ${RUNTIME_DEPS_DIR}:/opt/provisa/runtime-deps"
  # Every package, plugin, dependency and config push first, then the compose and overlay
  # changes, then the one restart: recreated before its code, the VM's new compose started a
  # module the old tree did not have and the tier restart-looped (2026-12-01).
  seed_overlay
  # What this deploy built: the api arm has no configs, the cfg arm no package. A package is
  # deployed with its commit's demo image (REQ-2006), which holds the commit's dependency set.
  [ -f "$STAGE/api.tgz" ] && { push_api; push_demo_image; }
  [ -f "$STAGE/cfg.tgz" ] && push_cfg
  push_plugin_tree
  push_unit_restart; push_demo_stores; push_compose; push_askamerica_env; push_overlay
  # REQ-2006: only sandbox-reset resets the tier. A deploy of code keeps its templates and
  # sandboxes: the restarted tier rebuilds only a template recorded under another demo version,
  # release or table shape, and reaps a visitor's sandbox only under another release or shape.
  [ "$TARGET" != sandbox-reset ] || reset_sandbox_state
  if [ "$TARGET" != sandbox-reset ] && [ -z "$RECREATE" ] && [ "$(sandbox_tier_digest "$OVERLAY_NEXT")" = "$before" ]; then
    # Nothing the tier runs changed: its supervisor, templates and sandboxes keep their processes.
    echo "== sandbox VM: nothing the tier runs changed; its templates, sandboxes and processes kept"
    discard_next_tree
  else
    restart
  fi
  prune_sandbox_images
  check_sandbox_disk
  start_demo_stores
  verify_sandbox_demos
}

# ---- The release preflight ----
# Every check the 518 patch deploy failed on 2026-12-18, one per run, each after ~20 minutes of
# builds and pushes (nine runs; the sandbox tier, the last step, was reached once): a missing engine
# image tag, a disk past Elasticsearch's watermark, an org schema's column of an older type with
# views on it. preflight_release runs every one the arm needs before anything is built or changed,
# names every failure, and only then refuses. Each check returns its answer rather than exiting,
# so a failed one does not hide the next.

# Whether image $1 is on its registry, asked with this machine's docker login (docker manifest
# inspect reads the registry, never the local image store).
registry_has() {
  local err
  if err="$(docker manifest inspect "$1" 2>&1 >/dev/null)"; then
    echo "   $1 present"
    return 0
  fi
  echo "image $1 is not on the registry: $(tail -n 1 <<<"$err")" >&2
  return 1
}

# The engine and Zaychik images push_engine_env is to pin on the node, which the control plane's
# engine shard pulls once the node restarts: a tag the release workflow never published left the
# shard unable to start (2026-12-18).
preflight_engine_images() {
  local ver image missing=0
  # No tag at all is push_engine_env's "pin skipped", not a failure.
  ver="$(checkout_release)" || ver=""
  case "$ver" in
    v[0-9]*) ;;
    *) echo "   engine images: HEAD has no release tag; push_engine_env pins none"; return 0 ;;
  esac
  for image in $(engine_images "$ver"); do
    registry_has "$image" || missing=1
  done
  return "$missing"
}

# The commit's demo image (push_demo_image), asked on the sandbox VM with the login its pull uses.
preflight_demo_image() {
  local image
  image="$(demo_image)" || { echo "demo image: no commit at $REPO" >&2; return 1; }
  if NODE="$SANDBOX_NODE" ssh_node "sudo docker manifest inspect $image >/dev/null"; then
    echo "   $image present"
    return 0
  fi
  echo "demo image: $image is not on the registry as $SANDBOX_NODE reads it. The Docker Image workflow publishes the demo image of each commit it builds on main; deploy a commit it built (REQ-2006)." >&2
  return 1
}

# Docker's size notation (go-units HumanSize: 1 kB = 1000 B) as KiB.
human_kb() {
  awk -v s="$1" 'BEGIN {
    if (match(s, /^[0-9.]+/) == 0) exit 1
    n = substr(s, 1, RLENGTH); u = substr(s, RLENGTH + 1)
    f["B"] = 1; f["kB"] = 1e3; f["KB"] = 1e3; f["MB"] = 1e6; f["GB"] = 1e9; f["TB"] = 1e12
    if (!(u in f)) exit 1
    printf "%d\n", n * f[u] / 1024 }'
}

# What pulling image $1 onto the sandbox VM downloads, in KiB: its layers for the VM's architecture,
# as the registry sizes them.
image_download_kb() {
  local arch manifest
  arch="$(NODE="$SANDBOX_NODE" ssh_node "uname -m" | tr -d '\r')" \
    || { echo "sandbox disk: $SANDBOX_NODE did not name its architecture" >&2; return 1; }
  manifest="$(NODE="$SANDBOX_NODE" ssh_node "sudo docker manifest inspect -v $1")" \
    || { echo "sandbox disk: $SANDBOX_NODE cannot read the manifest of $1" >&2; return 1; }
  python3 -c '
import json, sys
arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(sys.argv[1])
if arch is None:
    sys.exit(f"sandbox disk: no image architecture for machine {sys.argv[1]!r}")
data = json.load(sys.stdin)
entries = data if isinstance(data, list) else [data]
for entry in entries:
    platform = (entry.get("Descriptor") or {}).get("platform") or {}
    if len(entries) > 1 and platform.get("architecture") != arch:
        continue
    manifest = entry.get("SchemaV2Manifest") or entry.get("OCIManifest")
    print(sum(layer["size"] for layer in manifest["layers"]) // 1024)
    break
else:
    sys.exit(f"sandbox disk: {sys.argv[2]} has no {arch} manifest")
' "$arch" "$1" <<<"$manifest"
}

# Run on the sandbox VM as root: its docker disk (total and available KiB), the bytes of the images
# prune_sandbox_images will remove ($1 the demo image repository, $2 this deploy's demo image or
# empty, $3 non-empty when that image replaces the tier's), the build cache as docker sizes it, and
# "present" when the new image is already there.
SANDBOX_DISK_PROBE='set -eu
repo="$1" new="$2" replaces="$3"
root="$(docker info -f "{{.DockerRootDir}}")"
set -- $(df -Pk "$root" | tail -n 1)
total="$2" avail="$4"
used=" $(docker ps -aq | xargs -r docker inspect -f "{{.Image}}" | tr "\n" " ") "
tier="$(docker inspect -f "{{.Image}}" compose-provisa-sandbox-1)"
present=""
if [ -n "$new" ] && docker image inspect "$new" >/dev/null 2>&1; then
  present="$(docker image inspect -f "{{.Id}}" "$new")"
fi
ids="$(docker images -q --no-trunc -f dangling=true)"
for line in $(docker images --no-trunc --format "{{.ID}}|{{.Repository}}:{{.Tag}}|{{.Digest}}" "$repo"); do
  id="${line%%|*}"; rest="${line#*|}"; ref="${rest%%|*}"; digest="${rest#*|}"
  [ "$digest" != "<none>" ] || continue
  case "$ref" in *:"<none>") continue ;; esac
  [ "$id" != "$present" ] || continue
  if [ "$id" = "$tier" ]; then
    [ -z "$replaces" ] || ids="$ids $id"
    continue
  fi
  case "$used" in *" $id "*) continue ;; esac
  ids="$ids $id"
done
bytes=0
for id in $(printf "%s\n" $ids | sort -u); do
  bytes=$((bytes + $(docker image inspect -f "{{.Size}}" "$id")))
done
cache="$(docker system df --format "{{.Type}}={{.Size}}" | sed -n "s/^Build Cache=//p")"
echo "$total $avail $bytes $cache ${present:+present}"'

# The sandbox VM's disk once the deploy has pulled its demo image and pruned (prune_sandbox_images),
# under Elasticsearch's low watermark: on 2026-12-18 the disk passed it and the restored reviews
# index was refused, at the very end of a run. Estimated before anything changes, leaning to let
# the deploy through: every image the prune removes counted whole (layers it shares included), the
# whole build cache, and the new image at its download size. check_sandbox_disk still measures the
# disk itself after the prune.
preflight_sandbox_disk() {
  local new="" replaces="" probe out total avail bytes cache present cache_kb incoming_kb=0 after_kb pct
  case "$TARGET" in
    api | all | patch | sandbox) new="$(demo_image)"; replaces=1 ;;
  esac
  probe="$(base64 <<<"$SANDBOX_DISK_PROBE" | tr -d '\n')"
  out="$(NODE="$SANDBOX_NODE" ssh_node "echo $probe | base64 -d | sudo bash -s -- $DEMO_IMAGE_REPO '$new' '$replaces'" \
    | tr -d '\r' | tail -n 1)" || { echo "sandbox disk: $SANDBOX_NODE could not be measured" >&2; return 1; }
  read -r total avail bytes cache present <<<"$out"
  if ! [[ "$total" =~ ^[0-9]+$ && "$avail" =~ ^[0-9]+$ && "$bytes" =~ ^[0-9]+$ ]] || [ "$total" = 0 ]; then
    echo "sandbox disk: $SANDBOX_NODE answered '$out', not its disk" >&2
    return 1
  fi
  cache_kb="$(human_kb "$cache")" || { echo "sandbox disk: build cache size '$cache' is not a size" >&2; return 1; }
  if [ -n "$new" ] && [ -z "$present" ]; then
    incoming_kb="$(image_download_kb "$new")" || return 1
  fi
  after_kb=$(( total - avail - bytes / 1024 - cache_kb + incoming_kb ))
  pct=$(( after_kb * 100 / total ))
  if [ "$pct" -ge "$SANDBOX_ES_LOW_WATERMARK_PCT" ]; then
    awk -v node="$SANDBOX_NODE" -v pct="$pct" -v wm="$SANDBOX_ES_LOW_WATERMARK_PCT" -v total="$total" \
      -v used="$((total - avail))" -v images="$((bytes / 1024))" -v cache="$cache_kb" -v incoming="$incoming_kb" 'BEGIN {
        printf "sandbox disk: %s would be about %d%% used after the deploy (%.1f GiB used of %.1f GiB, less %.1f GiB of images and %.1f GiB of build cache the prune removes, plus %.1f GiB of the new demo image), at or past Elasticsearch'"'"'s low watermark (%d%%): the demo stores'"'"' restored indices would not be allocated. Free %.1f GiB more before deploying.\n",
          node, pct, used / 1048576, total / 1048576, images / 1048576, cache / 1048576, incoming / 1048576, wm,
          (used - images - cache + incoming - total * wm / 100) / 1048576 + 0.1 > "/dev/stderr" }'
    return 1
  fi
  echo "   sandbox disk: about ${pct}% used after the deploy's pull and prune, under Elasticsearch's low watermark (${SANDBOX_ES_LOW_WATERMARK_PCT}%)"
}

# What starts each row scripts/deploy_schema_types.py's queries return: a column of another type
# (its MISMATCH_PREFIX) and a CHECK constraint that is not schema.sql's (its CHECK_PREFIX).
SCHEMA_MISMATCH_PREFIX="schema mismatch: "
SCHEMA_CHECK_PREFIX="check mismatch: "

# Every org schema's control-plane columns against the types the pushed schema.sql gives them, and
# every org schema's and public's CHECK constraints against the ones its layout makes, read-only
# (scripts/deploy_schema_types.py): V1 has no migrations. On 2026-12-18 an org schema's
# model_names.table_id was still INTEGER (schema.sql: BIGINT) with six views on it; on 2026-12-24
# the live control DB's reference_citations_citer_kind_check had no 'term', so 521's demo-context
# task failed. Each column is named with every view on it, each check with the exact statement
# that brings it to schema.sql; the deploy changes no database itself. $1 is the schema.sql the
# deploy pushes: the checkout's, or a release tag's (release_schema_check). public's checks are the
# platform registry's metadata of the checkout that runs this. Returns 1 when a column or check is not
# schema.sql's, and 2 when the question was not answered.
preflight_schema_types() {
  "$REPO/.venv/bin/python" "$REPO/scripts/deploy_schema_types.py" sql "$1" \
    > "$STAGE/schema_types.sql" \
    || { echo "schema types: scripts/deploy_schema_types.py could not lay out $1" >&2; return 2; }
  local answer mismatches checks failed=""
  answer="$(run_sql "$STAGE/schema_types.sql" schema-types | tr -d '\r')" \
    || { echo "schema types: the control plane on $NODE did not answer the check" >&2; return 2; }
  if mismatches="$(grep "^$SCHEMA_MISMATCH_PREFIX" <<<"$answer")"; then
    printf '%s\n' "$mismatches" >&2
    echo "schema types: $(wc -l <<<"$mismatches" | tr -d ' ') org schema column(s) above are not of schema.sql's type, and the pushed code reads them as it. The deploy alters no database: change each (the views named first), or drop the org, then re-run." >&2
    failed=1
  else
    echo "   schema types: every org schema's columns have schema.sql's types"
  fi
  if checks="$(grep "^$SCHEMA_CHECK_PREFIX" <<<"$answer")"; then
    printf '%s\n' "$checks" >&2
    echo "schema checks: $(wc -l <<<"$checks" | tr -d ' ') CHECK constraint(s) above are not schema.sql's, and the pushed code writes what schema.sql allows. The deploy alters no database: run each statement named, then re-run." >&2
    failed=1
  else
    echo "   schema checks: every org schema's and public's CHECK constraints are schema.sql's"
  fi
  [ -z "$failed" ]
}

# A release's schema check, on the coordinator $1 the release replaces, before anything is created:
# its control DB is the one the new pair is copied from and then moved onto, and the tag's
# schema.sql is the one the new pair lays out (not the checkout's: 519's walk failed on main's demos).
release_schema_check() {
  fetch_release_tag "$RELEASE_TAG" || exit 1
  git -C "$REPO" show "$RELEASE_TAG:provisa/core/schema.sql" > "$STAGE/release-schema.sql" \
    || { echo "release: cannot read provisa/core/schema.sql at $RELEASE_TAG" >&2; exit 1; }
  local status=0
  NODE="$1" preflight_schema_types "$STAGE/release-schema.sql" || status=$?
  case "$status" in
    0) ;;
    1) echo "release: refused before anything was created: the control DB on $1 is not $RELEASE_TAG's schema.sql (each named above)" >&2; exit 1 ;;
    *) echo "release: refused before anything was created: whether the control DB on $1 is $RELEASE_TAG's schema.sql was not answered (the failure is above)" >&2; exit 1 ;;
  esac
}

# The one preflight: every check above the arm needs, all of them, then the refusal.
preflight_release() {
  echo "== release preflight"
  local failed=""
  case "$TARGET" in
    api | cfg | all | patch | reset) preflight_engine_images || failed="$failed engine-images" ;;
  esac
  if sandbox_on_own_vm; then
    case "$TARGET" in
      api | all | patch | sandbox) preflight_demo_image || failed="$failed demo-image" ;;
    esac
    case "$TARGET" in
      api | cfg | all | patch | sandbox | sandbox-reset) preflight_sandbox_disk || failed="$failed sandbox-disk" ;;
    esac
  fi
  case "$TARGET" in
    api | all | patch | sandbox) preflight_schema_types "$REPO/provisa/core/schema.sql" || failed="$failed schema-types" ;;
  esac
  # REQ-918 (amended 2026-12-20): every node whose stack the arm recreates holds the recorded key.
  case "$TARGET" in
    api | cfg | all | patch)
      if sandbox_on_own_vm; then preflight_encryption_key "$NODE" "$SANDBOX_NODE"; else preflight_encryption_key "$NODE"; fi \
        || failed="$failed encryption-key" ;;
    # ui recreates the control-plane stack when its overlay changes, commerce when a value changes.
    reset | ui | commerce) preflight_encryption_key "$NODE" || failed="$failed encryption-key" ;;
    sandbox | sandbox-reset) preflight_encryption_key "$SANDBOX_NODE" || failed="$failed encryption-key" ;;
  esac
  if [ -n "$failed" ]; then
    echo "release preflight: refused before anything was built or changed; failed:$failed (each named above)" >&2
    exit 1
  fi
}

# ---- Resume ----
# A run records each step it completes, keyed by its target and the tree it deploys, and a rerun of
# the same target on the same tree starts at the step that failed: on 2026-12-18 every failure of
# the 518 patch deploy restarted it from its builds, ~20 minutes a run. The checks (RESUME_CHECKS)
# run on every run: they read the node as it is now and set what the steps read. Every other step
# of an arm is a RESUME_STEPS step. The builds are kept per tree beyond the run that made them, so
# another target on the same tree (the sandbox arm) uses them.
STATE_ROOT="${DEPLOY_STATE_ROOT:-$HOME/.provisa-agent/deploy-cloud}"
RESUME_CHECKS="sandbox_on_own_vm preflight_sandbox_ai preflight_engine plan_commerce_env \
stage_commerce_compose preflight_commerce preflight_inputs preflight_plugin preflight_sandbox_tier \
preflight_release stage_tree_builds"
RESUME_STEPS="build_ui build_api build_deps build_cfg push_commerce_env push_commerce_replace commerce_recreate \
push_engine_env seed_overlay \
push_ui push_api push_plugin_tree push_cfg push_deps clear_dead_engine_files push_store_env push_app \
push_sandbox_route_env push_cp_compose push_unit_restart push_mail_env push_askamerica_env push_obs \
push_obs_config push_demo push_demo_stores push_overlay push_control_db reset_state restart \
start_demo_stores verify verify_api verify_demo verify_engine verify_org_base verify_commerce \
deploy_sandbox_vm verify_sandbox_demos"
# What a completed step leaves for the steps after it, carried to a resumed run.
RESUME_VARS="RECREATE RECREATE_CHECKS TREE_STAGED OVERLAY_STAGED COLLECTOR_RESTART DEPS_WANT SANDBOX_IMAGE"
TREE="" RUN_DIR="" RUN_KEY="" BUILD_DIR="" RUN_STEP="" DEPLOY_DONE=""
# Beside the next tree on the node: which run built it (mark_next_tree).
OVERLAY_NEXT_RUN="$OVERLAY_DIR.next-run"

# The git tree of the checkout as it stands, uncommitted and untracked files included (what the
# builds read), from a copy of its index so the checkout's own is untouched.
deploy_tree_id() {
  local index tree
  index="$(mktemp)"
  cp "$(cd "$REPO" && git rev-parse --path-format=absolute --git-path index)" "$index"
  GIT_INDEX_FILE="$index" git -C "$REPO" add -A
  tree="$(GIT_INDEX_FILE="$index" git -C "$REPO" write-tree)"
  rm -f "$index"
  printf '%s\n' "$tree"
}

step_done() {
  [ -f "$RUN_DIR/done" ] && grep -qxF "$1" "$RUN_DIR/done"
}

# The record without step $1 and every step after it.
forget_steps_from() {
  awk -v step="$1" '$0 == step { exit } { print }' "$RUN_DIR/done" > "$RUN_DIR/done.new"
  mv "$RUN_DIR/done.new" "$RUN_DIR/done"
}

save_run_vars() {
  local v
  for v in $RESUME_VARS; do printf '%s=%q\n' "$v" "${!v}"; done > "$RUN_DIR/vars"
}

# The files build step $1 leaves in STAGE, kept in BUILD_DIR for the tree.
build_artifacts() {
  case "$1" in
    build_ui) echo ui.tgz ;;
    build_api) echo api.tgz ;;
    build_cfg) echo cfg.tgz ;;
    build_deps) echo "deps.tgz deps.want" ;;
  esac
}

# Runs step $1 (function $2, with the rest as its arguments) unless this run's record or the tree's
# builds hold it already, and records it once it completes. A step run by another step (the sandbox
# VM's own pushes inside deploy_sandbox_vm, the restart's checks) is part of that step.
run_step() {
  local key="$1" fn="$2" artifacts art
  shift 2
  if [ -n "$RUN_STEP" ]; then
    "$fn" "$@"
    return
  fi
  artifacts="$(build_artifacts "$key")"
  # shellcheck disable=SC2086  # the artifacts are a list of file names, one argument each
  if [ -n "$artifacts" ] && (cd "$BUILD_DIR" && ls $artifacts >/dev/null 2>&1); then
    for art in $artifacts; do cp "$BUILD_DIR/$art" "$STAGE/$art"; done
    [ "$key" != build_deps ] || DEPS_WANT="$(cat "$STAGE/deps.want")"
    echo "== resume: $key: this tree's build, kept in $BUILD_DIR"
    return 0
  fi
  if step_done "$key"; then
    echo "== resume: $key completed by this tree's earlier run"
    return 0
  fi
  RUN_STEP="$key"
  "$fn" "$@"
  RUN_STEP=""
  if [ -n "$artifacts" ]; then
    [ "$key" != build_deps ] || printf '%s\n' "$DEPS_WANT" > "$STAGE/deps.want"
    for art in $artifacts; do cp "$STAGE/$art" "$BUILD_DIR/$art"; done
  fi
  [ "$key" != seed_overlay ] || mark_next_tree
  echo "$key" >> "$RUN_DIR/done"
  save_run_vars
}

# Every RESUME_STEPS function redefined to run through run_step, its body kept under __step_<name>.
wrap_steps() {
  local name
  for name in $RESUME_STEPS; do
    eval "$(declare -f "$name" | sed "1s/^$name /__step_$name /")"
    eval "$name() { run_step $name __step_$name \"\$@\"; }"
  done
}

mark_next_tree() {
  ssh_node "echo $RUN_KEY | sudo tee $OVERLAY_NEXT_RUN >/dev/null"
}

# A resumed run whose pushes landed in the node's next tree, before its restart, goes on with them
# only if that tree is still there and still this run's: another deploy in between rebuilt or
# switched it in, and its pushes are then made again from seed_overlay.
resume_guard_next_tree() {
  step_done seed_overlay || return 0
  ! step_done restart || return 0
  local marker
  # No next tree (or no answer) reads as "not this run's": the pushes are made again, never skipped.
  marker="$(ssh_node "sudo test -d $OVERLAY_NEXT && sudo cat $OVERLAY_NEXT_RUN" | tr -d '\r')" || marker=""
  if [ "$marker" = "$RUN_KEY" ]; then
    echo "== resume: $NODE's next tree is this run's; its pushes are kept"
    return 0
  fi
  echo "== resume: $NODE's next tree is not this run's (${marker:-none}); its pushes are made again"
  forget_steps_from seed_overlay
  TREE_STAGED="" OVERLAY_STAGED=""
  save_run_vars
}

# Another tree's record of this target is dead (a run resumes only on its own tree), and only the
# three newest trees' builds are kept.
prune_state() {
  local run
  for run in "$STATE_ROOT/runs/$TARGET@"*; do
    if [ -e "$run" ] && [ "$run" != "$RUN_DIR" ]; then rm -rf "$run"; fi
  done
  touch "$BUILD_DIR"
  ls -1t "$STATE_ROOT/builds" | sed 1,3d | while read -r build; do rm -rf "${STATE_ROOT:?}/builds/$build"; done
}

# The run's record, scratch directory and builds; a record of an earlier run of this target on this
# tree is resumed.
begin_run() {
  TREE="$(deploy_tree_id)"
  RUN_KEY="$TARGET@$TREE"
  RUN_DIR="$STATE_ROOT/runs/$RUN_KEY"
  BUILD_DIR="$STATE_ROOT/builds/$TREE-$(org_base_domain)"
  STAGE="$RUN_DIR/stage"
  mkdir -p "$STAGE" "$BUILD_DIR"
  prune_state
  if [ -s "$RUN_DIR/done" ]; then
    # shellcheck source=/dev/null
    . "$RUN_DIR/vars"
    echo "== resume: $TARGET on tree $TREE; completed: $(tr '\n' ' ' < "$RUN_DIR/done")"
    resume_guard_next_tree
  else
    echo "== run: $TARGET on tree $TREE ($RUN_DIR)"
  fi
  wrap_steps
}

# On exit: a completed run's record is removed; a stopped one's is kept and named.
end_run() {
  [ -n "$RUN_DIR" ] || return 0
  if [ -n "$DEPLOY_DONE" ]; then
    rm -rf "$RUN_DIR"
    return 0
  fi
  echo "resume: $TARGET stopped${RUN_STEP:+ in step $RUN_STEP}; what it completed is recorded in $RUN_DIR. Run scripts/deploy-cloud.sh $TARGET again on this tree to go on from there." >&2
}
# Set here, once end_run exists: set at the top, a refused command line (exit 2) ended in this trap's
# "end_run: command not found", exit 127. Nothing before this line holds or opens anything.
trap 'release_awake; close_private_site; end_run' EXIT

# The sandbox arm builds nothing: it deploys this tree's package, configs and dependency set as a
# code arm built them (kept in BUILD_DIR), so the sandbox tier can be brought to the release alone.
stage_tree_builds() {
  local art missing=""
  for art in api.tgz cfg.tgz deps.tgz; do
    [ -f "$BUILD_DIR/$art" ] || missing="$missing $art"
  done
  if [ -n "$missing" ]; then
    echo "sandbox: no build of this tree ($TREE) in $BUILD_DIR:$missing. The sandbox arm builds nothing; run scripts/deploy-cloud.sh patch (or api, all) on this tree first: its builds are kept." >&2
    exit 1
  fi
  for art in api.tgz cfg.tgz deps.tgz; do cp "$BUILD_DIR/$art" "$STAGE/$art"; done
  echo "== sandbox: this tree's builds from $BUILD_DIR"
}

# ---- Release: blue/green to new instances (REQ-2421) ----
# A release reaches the cloud on new instances, never by patching a live node (patch stays for hot
# fixes):
#   release <tag>     check, then create the tag's coordinator and sandbox VM (terraform/gcp-saas
#                     slots.tf) on test copies of the coordinator's data disks, from the release's
#                     published assets and images with no overlay; configure (billing keys and the
#                     private plugin, as a release install does) and verify them on their private
#                     addresses; cut over (the front door closed, the disks moved to the new
#                     coordinator, the front door switched to it in one step); then keep the old pair
#                     stopped for the rollback window and delete it.
#   release-rollback  within the window: the disks moved back and the front door switched back.
#   release-finish    the inactive pair deleted and read back gone: after the window, or after a
#                     rollback. release runs it itself once the window has passed.
# Each step records its phase in RELEASE_STATE, and a rerun of the release goes on from the phase
# that stopped it. Run from a checkout of the tag: the verifies are this checkout's. Never run
# against cloud-dev without the maintainer's go.
#
# The pair under test is apart from the live one (maintainer 2026-12-31): it has its own servers, its own copies of the control DB and the object store, its own
# Redis and demo stores (on its own VMs), its own engines (a namespace of its own, with its own grants
# and Secrets), and its own folder of nightly dumps. It is given neither the mail key nor the Stripe
# secret key until the cutover (give_live_credentials): its copy names real people and customers.
# What both slots use, and why:
#   the front door and the address   the switch itself: it sends to one slot, never to the one under test.
#   the encryption key               the copy's stored secrets open only with the key they were written under.
#   the *.provisa.dev certificate    the test asks for the site by its own name. The VMs only read it.
#   the GKE cluster                  one free cluster fee; a namespace is what separates the engines in it.
#   the node service account         it reads the key and the certificate. Each slot is told its own
#                                    namespace, the account is granted both.
#   the control DB's password        it is stored in the database that is copied. Redis's and MinIO's are
#                                    the deployment's too, each slot's store at an address of its own.
#   the sign-in project, AskAmerica  the same people sign in after the switch; the release only reads them.
# Not separated yet, because only the app can: what the copied control DB makes its servers do outside.
# They join the live Kafka consumer groups and take their messages, run the schedules and webhooks the
# copy holds, and read and write the sources organizations have connected.
GITHUB_REPO="${GITHUB_REPO:-simpleishard-llc/provisa}"
# Where the deployment is applied from: its terraform.tfvars, state and initialised providers, in
# the primary checkout.
CLOUD_TF_DIR="${CLOUD_TF_DIR:-$(git -C "$REPO" worktree list --porcelain | sed -n '1s/^worktree //p')/terraform/gcp-saas}"
# The release arms apply the released tag's own module (release_module) with these; the directory's
# own .tf files, whatever the primary checkout has checked out, are not applied.
# var.coordinator_slots and var.active_slot, which only this script writes.
SLOTS_FILE="$CLOUD_TF_DIR/blue-green.auto.tfvars.json"
ROLLBACK_WINDOW_SECONDS="${ROLLBACK_WINDOW_SECONDS:-7200}"
RELEASE_DIR="$STATE_ROOT/release"
RELEASE_STATE="$RELEASE_DIR/state"
# What the state records, in its order: the tag and its slot, the slot it replaces and the namespace of
# that slot's engines (read after the slot has left SLOTS_FILE), the test copies,
# whether the deployment has a sandbox VM, the phase, when the front door switched and the control
# DB the demo tier was last reset on (release_reset_demo_tier: copy, then live).
RELEASE_KEYS="TAG SLOT OLD_SLOT OLD_NAMESPACE CTL_COPY OBJ_COPY HAS_SANDBOX PHASE CUTOVER_AT TIER_RESET"
# The phases, in order. rolled-back ends a release as finished does, once release-finish has run.
RELEASE_PHASES="created configured verified closed switched live recorded finished"
# A rollback's phases from the front door's close on, in order, recorded in PHASE as the release's
# are, so a rollback stopped at any of them is run again from there (release_rollback): the front
# door closed for it, switched back to the old pair, the site verified on it through the front
# door, and rolled-back once the old slot is recorded active, the state release-finish takes.
ROLLBACK_PHASES="back-closed back-switched back-live rolled-back"
TAG="" SLOT="" OLD_SLOT="" OLD_NAMESPACE="" CTL_COPY="" OBJ_COPY="" HAS_SANDBOX="" PHASE="" CUTOVER_AT="" TIER_RESET=""

# The local clock time of epoch second $1.
clock_time() {
  python3 -c 'import sys, time; print(time.strftime("%H:%M %Z", time.localtime(int(sys.argv[1]))))' "$1"
}

# The slot of release tag $1, as terraform keys it (variables.tf coordinator_slots): lower case,
# dots as dashes. Only a release tag has one.
release_slot() {
  [[ "$1" =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-[a-z]+\.[0-9]+)?$ ]] \
    || { echo "release: '$1' is not a release tag (v0.1.0-alpha.519)" >&2; exit 2; }
  printf '%s\n' "$1" | tr '.' '-'
}

# The names terraform gives a slot's instances and addresses (slots.tf, main.tf, sandbox.tf).
slot_coordinator() { if [ "$1" = base ]; then echo provisa-saas-coordinator; else echo "provisa-saas-coordinator-$1"; fi; }
slot_sandbox() { if [ "$1" = base ]; then echo provisa-saas-sandbox; else echo "provisa-saas-sandbox-$1"; fi; }
slot_coordinator_address() { if [ "$1" = base ]; then echo provisa-saas-coordinator-internal; else echo "provisa-saas-coordinator-internal-$1"; fi; }
slot_sandbox_address() { if [ "$1" = base ]; then echo provisa-saas-sandbox-internal; else echo "provisa-saas-sandbox-internal-$1"; fi; }

# The namespace of release slot $1's engines (gke.tf), which its slot is added with.
slot_namespace() { echo "provisa-engines-$1"; }

release_load() {
  [ -f "$RELEASE_STATE" ] || return 0
  # shellcheck source=/dev/null
  . "$RELEASE_STATE"
}

# The record with each KEY VALUE pair given set.
release_set() {
  while [ "$#" -gt 1 ]; do
    printf -v "$1" '%s' "$2"
    shift 2
  done
  local k
  mkdir -p "$RELEASE_DIR"
  for k in $RELEASE_KEYS; do printf '%s=%q\n' "$k" "${!k}"; done > "$RELEASE_STATE.new"
  mv "$RELEASE_STATE.new" "$RELEASE_STATE"
}

# The place of phase $1 in RELEASE_PHASES, 0 for none (no phase yet, or rolled-back).
phase_index() {
  local i=0 p
  for p in $RELEASE_PHASES; do
    i=$((i + 1))
    [ "$p" != "$1" ] || { echo "$i"; return 0; }
  done
  echo 0
}

# Whether the release has reached phase $1.
phase_reached() {
  local at
  at="$(phase_index "$PHASE")"
  [ "$at" -gt 0 ] && [ "$at" -ge "$(phase_index "$1")" ]
}

# Whether the rollback in flight has reached its phase $1 (ROLLBACK_PHASES).
rollback_reached() {
  local i=0 at=0 want=0 p
  for p in $ROLLBACK_PHASES; do
    i=$((i + 1))
    [ "$p" != "$PHASE" ] || at=$i
    [ "$p" != "$1" ] || want=$i
  done
  [ "$at" -gt 0 ] && [ "$at" -ge "$want" ]
}

# var.coordinator_slots and var.active_slot in SLOTS_FILE: `active` prints the active slot, `add SLOT
# TAG CTL_COPY OBJ_COPY NAMESPACE` adds the tag's slot on its test copies with its engines' namespace,
# `namespace SLOT` prints a slot's, `activate SLOT` makes it the active
# one on the disks themselves (it holds them from the cutover), `remove SLOT` takes an inactive slot
# out.
slots_json() {
  python3 - "$SLOTS_FILE" "$@" <<'PY'
import json, os, sys

path, op, *args = sys.argv[1:]
if os.path.exists(path):
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
else:
    # REQ-2421: no file is the module's default, the base slot alone (variables.tf coordinator_slots).
    data = {"coordinator_slots": {"base": {}}, "active_slot": "base"}
slots = data["coordinator_slots"]
if op == "active":
    print(data["active_slot"])
    sys.exit(0)
if op == "namespace":
    (slot,) = args
    if slot not in slots:
        sys.exit(f"slots: no slot {slot}")
    # REQ-2421: a slot made before the field existed names none; its engines are in provisa-engines,
    # where every slot's were (slots.tf slot_engine_namespace).
    print(slots[slot].get("engine_namespace", "provisa-engines"))
    sys.exit(0)
if op == "add":
    slot, tag, ctl, obj, namespace = args
    slots[slot] = {
        "provisa_version": tag,
        "control_db_disk": ctl,
        "object_store_disk": obj,
        "engine_namespace": namespace,
    }
elif op == "activate":
    (slot,) = args
    if slot not in slots:
        sys.exit(f"slots: no slot {slot} to activate")
    slots[slot] = {k: v for k, v in slots[slot].items() if k in ("provisa_version", "engine_namespace")}
    data["active_slot"] = slot
elif op == "remove":
    (slot,) = args
    if slot == data["active_slot"]:
        sys.exit(f"slots: {slot} is the active slot")
    slots.pop(slot, None)
else:
    sys.exit(f"slots: no operation {op}")
with open(path + ".new", "w", encoding="utf-8") as fh:
    json.dump(data, fh, indent=2, sort_keys=True)
    fh.write("\n")
os.replace(path + ".new", path)
PY
}

# The per-slot resources (slots.tf). Targeted whole, not by key, while the base pair's moved blocks
# are in effect: terraform refuses a target that leaves out a resource instance it moves.
SLOT_RESOURCES="google_compute_address.coordinator_internal google_compute_instance.coordinator \
google_compute_address.sandbox_internal google_compute_instance.sandbox google_compute_instance_iam_member.sandbox_power \
kubernetes_namespace.engines kubernetes_role.engine_operator kubernetes_role_binding.engine_operator \
kubernetes_role.engine_stopper kubernetes_role_binding.engine_stopper"

# The jq regex of action $2 on slot $1's resources.
slot_actions() {
  printf '^google_compute_(address\\.coordinator_internal|instance\\.coordinator|address\\.sandbox_internal|instance\\.sandbox|instance_iam_member\\.sandbox_power)\\["%s"\\] %s$' "$1" "$2"
}

# The jq regex of action $2 on the engine namespace $1 and the grants in it (gke.tf).
engine_actions() {
  printf '^kubernetes_(namespace\\.engines|role\\.engine_operator|role_binding\\.engine_operator|role\\.engine_stopper|role_binding\\.engine_stopper)\\["%s"\\] %s$' "$1" "$2"
}

# Fails, naming it, when the record has no engine namespace for the slot the release replaces.
old_namespace_recorded() {
  [ -n "$OLD_NAMESPACE" ] \
    || { echo "release: the record names no engine namespace for slot $OLD_SLOT (OLD_NAMESPACE in $RELEASE_STATE)" >&2; return 1; }
}

# A slot's VPC address, from its reserved address.
slot_address() {
  remote_retry "describe address $1" gcloud compute addresses describe "$1" --region "${ZONE%-*}" \
    --project "$PROJECT" --format='value(address)'
}

# The fetched tag $1 is on this machine: a release's module and its demos are read from it. A full
# sha is release-check's commit, which has no tag yet.
fetch_release_tag() {
  local ref="refs/tags/$1:refs/tags/$1"
  [[ ! "$1" =~ ^[0-9a-f]{40}$ ]] || ref="$1"
  git -C "$REPO" fetch -q origin "$ref" \
    || { echo "release: cannot fetch tag $1" >&2; return 1; }
}

# The deployment's var files in CLOUD_TF_DIR, as terraform loads them by itself, linked into the
# tag's module. Before every apply: slots_json replaces SLOTS_FILE, and a first release makes it.
link_deployment_vars() {
  local f
  for f in "$CLOUD_TF_DIR"/terraform.tfvars "$CLOUD_TF_DIR"/terraform.tfvars.json \
    "$CLOUD_TF_DIR"/*.auto.tfvars "$CLOUD_TF_DIR"/*.auto.tfvars.json; do
    [ ! -f "$f" ] || ln -sf "$f" "$1/" || return 1
  done
}

# TF_MODULE_DIR: tag $1's (or release-check's commit's) own terraform/gcp-saas, extracted in $STAGE with the files it reads
# outside itself (sandbox.tf, the front door's link into the splash), on the deployment's state and var files. The state stays the one file
# in CLOUD_TF_DIR, locked and written there (a local backend naming its path), never a copy; the
# providers are the ones initialised there. Each failure is named and returns 1 (callers test it, so
# set -e does not reach in here), and leaves TF_MODULE_DIR empty.
release_module() {
  local tag="$1" ref="refs/tags/$1" src="$STAGE/tag-module" tf="$STAGE/tag-module/terraform/gcp-saas"
  [[ ! "$tag" =~ ^[0-9a-f]{40}$ ]] || ref="$tag"
  TF_MODULE_DIR=""
  # The backend's path and the links are read from the module's own directory.
  [[ "$CLOUD_TF_DIR" = /* ]] || { echo "release: CLOUD_TF_DIR is not an absolute path: $CLOUD_TF_DIR" >&2; return 1; }
  { rm -rf "$src" && mkdir -p "$src"; } || { echo "release: cannot make $src" >&2; return 1; }
  git -C "$REPO" archive "$ref" terraform/gcp-saas scripts/demo_stores.py packaging/linux/demo-stores provisa-ui/splash/binary-streams.js \
    | tar -x -C "$src" \
    || { echo "release: cannot read terraform/gcp-saas at $tag" >&2; return 1; }
  printf 'terraform {\n  backend "local" {\n    path = "%s/terraform.tfstate"\n  }\n}\n' "$CLOUD_TF_DIR" \
    > "$tf/backend_override.tf" || { echo "release: cannot write $tf/backend_override.tf" >&2; return 1; }
  link_deployment_vars "$tf" || { echo "release: cannot link the var files of $CLOUD_TF_DIR into $tf" >&2; return 1; }
  (cd "$tf" && terraform init -input=false -no-color -reconfigure -plugin-dir="$CLOUD_TF_DIR/.terraform/providers") \
    > "$STAGE/tf-init.log" 2>&1 \
    || { echo "release: terraform init of $tag's module failed:" >&2; tail -n 30 "$STAGE/tf-init.log" >&2; return 1; }
  TF_MODULE_DIR="$tf"
}

# tf_apply of the tag's module. A release arm that has not prepared it is refused: tf_apply alone
# would apply whatever module the primary checkout has checked out.
release_apply() {
  [ -n "$TF_MODULE_DIR" ] || { echo "release: the released tag's terraform module is not prepared; nothing applied" >&2; exit 1; }
  link_deployment_vars "$TF_MODULE_DIR" || { echo "release: cannot link the var files of $CLOUD_TF_DIR" >&2; exit 1; }
  tf_apply "$@"
}

# Each variable the tag's module (TF_MODULE_DIR) requires (a variable block with no default) that nothing
# sets, one per line: neither the var files terraform loads there by itself (terraform.tfvars,
# terraform.tfvars.json, *.auto.tfvars, *.auto.tfvars.json: the deployment's, linked) nor a
# TF_VAR_<name> in the environment.
# The plan runs there with no -var-file, so these are every source it reads (the 519
# release's plan stopped on tls_domain, acme_email and askamerica_api_key, 2026-12-19, after its
# test copies were made).
tf_unset_variables() {
  python3 - "$TF_MODULE_DIR" <<'PY'
import glob, json, os, re, sys

tf_dir = sys.argv[1]
required = []
for tf in sorted(glob.glob(os.path.join(tf_dir, "*.tf"))):
    with open(tf, encoding="utf-8") as fh:
        text = fh.read()
    for block in re.finditer(r'^variable "([^"]+)" \{(.*?)^\}', text, re.S | re.M):
        if not re.search(r"^\s*default\s*=", block.group(2), re.M):
            required.append(block.group(1))
given = set()
hcl = [os.path.join(tf_dir, "terraform.tfvars"), *sorted(glob.glob(os.path.join(tf_dir, "*.auto.tfvars")))]
for path in hcl:
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            # Top-level assignments only: a key inside a map value is indented.
            given.update(re.findall(r"^([A-Za-z_][A-Za-z0-9_-]*)\s*=", fh.read(), re.M))
js = [os.path.join(tf_dir, "terraform.tfvars.json"), *sorted(glob.glob(os.path.join(tf_dir, "*.auto.tfvars.json")))]
for path in js:
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            given.update(json.load(fh))
for name in required:
    if name not in given and f"TF_VAR_{name}" not in os.environ:
        print(name)
PY
}

# The value terraform gives variable $1 in CLOUD_TF_DIR, from the sources tf_unset_variables reads,
# in terraform's precedence (the later wins): TF_VAR_<name>, terraform.tfvars, terraform.tfvars.json,
# then the *.auto.tfvars and *.auto.tfvars.json files in lexical order. Only a string assigned at
# the top level is read; none fails.
tf_variable_value() {
  python3 - "$CLOUD_TF_DIR" "$1" <<'PY'
import glob, json, os, re, sys

tf_dir, name = sys.argv[1:]
value = os.environ.get(f"TF_VAR_{name}")
files = [os.path.join(tf_dir, "terraform.tfvars"), os.path.join(tf_dir, "terraform.tfvars.json")]
auto = glob.glob(os.path.join(tf_dir, "*.auto.tfvars")) + glob.glob(os.path.join(tf_dir, "*.auto.tfvars.json"))
files += sorted(auto, key=os.path.basename)
for path in files:
    if not os.path.exists(path):
        continue
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    if path.endswith(".json"):
        data = json.loads(text)
        if name in data:
            value = data[name]
    else:
        for found in re.finditer(rf'^{re.escape(name)}\s*=\s*"([^"]*)"\s*$', text, re.M):
            value = found.group(1)
if not isinstance(value, str):
    sys.exit(1)
print(value)
PY
}

# A value for every variable the tag's module requires, each missing one named. Also before a rollback
# and a finish, which may run in another shell than the release did: TF_VAR_encryption_key unset, the
# plan would fail only once the disks and the front door had moved, or the slot had left SLOTS_FILE.
release_variables_set() {
  local ok=0 name unset
  unset="$(tf_unset_variables)" \
    || { echo "release: cannot read the variables of the module in $TF_MODULE_DIR" >&2; return 1; }
  for name in $unset; do
    echo "release: terraform variable $name has no value: set it in $CLOUD_TF_DIR/terraform.tfvars (or TF_VAR_$name)" >&2
    ok=1
  done
  # A tls_domain with no value is named above.
  if ! grep -qx tls_domain <<<"$unset"; then
    base="$(org_base_domain)" || exit 1
    domain="$(tf_variable_value tls_domain)" \
      || { echo "release: cannot read terraform variable tls_domain in $CLOUD_TF_DIR" >&2; return 1; }
    [ "$domain" = "$base" ] || {
      echo "release: terraform variable tls_domain is '$domain', not '$base', the org base domain of $SITE: the slot would carry VITE_ORG_BASE_DOMAIN=$domain and PROVISA_PUBLIC_URL=https://cloud.$domain" >&2
      ok=1
    }
  fi
  return "$ok"
}

# Whether the tag's module gives each slot its own engines. terraform drops a field its variable does
# not declare without a word, and the slot would be created in the live one's namespace.
release_module_has_slot_engines() {
  grep -Eq '^ *engine_namespace +=' "$TF_MODULE_DIR/variables.tf" \
    || { echo "release: $RELEASE_TAG's terraform module has no engine_namespace for a slot (variables.tf coordinator_slots): its engines would run in the live release's namespace" >&2; return 1; }
}

# The deployment's terraform, as the release's applies run it: its state with initialised
# providers and its terraform.tfvars in CLOUD_TF_DIR, the tag's own module on them (release_module),
# complete (terraform validate, before any test copy is made), and a value for every variable it requires,
# tls_domain the org base domain of $SITE: the new slot's startup derives VITE_ORG_BASE_DOMAIN and
# PROVISA_PUBLIC_URL (https://cloud.<tls_domain>) from it (main.tf base_startup), and the 519 slot,
# created with tls_domain=cloud.provisa.dev, carried cloud.provisa.dev and
# https://cloud.cloud.provisa.dev (2026-12-19).
release_terraform_ready() {
  local ok=0 unset base domain
  [ -f "$CLOUD_TF_DIR/terraform.tfstate" ] && [ -d "$CLOUD_TF_DIR/.terraform/providers" ] \
    || { echo "release: no terraform state with initialised providers in $CLOUD_TF_DIR (CLOUD_TF_DIR)" >&2; ok=1; }
  [ -f "$CLOUD_TF_DIR/terraform.tfvars" ] \
    || { echo "release: no terraform.tfvars in $CLOUD_TF_DIR (CLOUD_TF_DIR): the deployment's variables" >&2; ok=1; }
  { fetch_release_tag "$RELEASE_TAG" && release_module "$RELEASE_TAG"; } || return 1
  (cd "$TF_MODULE_DIR" && terraform validate -no-color) > "$STAGE/tf-validate.log" 2>&1 \
    || { echo "release: $RELEASE_TAG's terraform module is not valid:" >&2; grep -A12 '^Error' "$STAGE/tf-validate.log" >&2; ok=1; }
  release_module_has_slot_engines || ok=1
  release_variables_set || ok=1
  unset="$(tf_unset_variables)" || return 1
  # A tls_domain with no value is named above.
  if ! grep -qx tls_domain <<<"$unset"; then
    base="$(org_base_domain)" || exit 1
    domain="$(tf_variable_value tls_domain)" \
      || { echo "release: cannot read terraform variable tls_domain in $CLOUD_TF_DIR" >&2; return 1; }
    [ "$domain" = "$base" ] || {
      echo "release: terraform variable tls_domain is '$domain', not '$base', the org base domain of $SITE: the slot would carry VITE_ORG_BASE_DOMAIN=$domain and PROVISA_PUBLIC_URL=https://cloud.$domain" >&2
      ok=1
    }
  fi
  return "$ok"
}

# The coordinator's two data disks the release copies (coordinator_test_copies) and moves at the
# cutover, checked before anything is made: each a disk in GCE, a disk in terraform's state (the
# new slot's coordinator is planned on them), and attached to the active coordinator $1. REQ-2421
# makes the control DB leaving the node a prerequisite of the release, not a step of it: a cloud
# whose control DB is still on the coordinator's object-store disk has no control DB disk, and is
# refused here until that move has run once, on its own (docs/ops/control-db-off-node.md,
# scripts/move-control-db.sh). The release never carries the object-store disk alone with the
# control DB inside it: the new coordinator's startup script refuses that layout.
release_disks_ready() {
  local coordinator="$1" ok=0 state pair disk resource user
  # The deployment's state, read through the release's own module as its applies do.
  [ -n "$TF_MODULE_DIR" ] || { echo "release: the disks were not checked: the release's terraform module is not prepared" >&2; return 1; }
  state="$(cd "$TF_MODULE_DIR" && terraform state list)" \
    || { echo "release: cannot list terraform's state in $CLOUD_TF_DIR" >&2; return 1; }
  for pair in "$CONTROL_DB_DISK google_compute_disk.control_db" "$OBJECT_STORE_DISK google_compute_disk.coordinator_data"; do
    disk="${pair% *}" resource="${pair#* }"
    if ! gce_exists disks "$disk" --zone "$ZONE"; then
      if [ "$disk" = "$CONTROL_DB_DISK" ]; then
        echo "release: no disk $disk: the control DB is still on the coordinator's object-store disk; move it to its own disk first, once, apart from any release (docs/ops/control-db-off-node.md: create $resource, attach it, then scripts/move-control-db.sh check and move)" >&2
      else
        echo "release: no disk $disk, the object store the release carries ($resource)" >&2
      fi
      ok=1
      continue
    fi
    grep -qx "$resource" <<<"$state" \
      || { echo "release: disk $disk is not $resource in terraform's state in $CLOUD_TF_DIR: the slot's coordinator is planned on it" >&2; ok=1; continue; }
    user="$(disk_user "$disk")" || exit 1
    [ "$user" = "$coordinator" ] \
      || { echo "release: disk $disk is attached to ${user:-no instance}, not $coordinator, the active coordinator the release copies it from" >&2; ok=1; }
  done
  return "$ok"
}

# What the release arm and release-check both require of the deployment, for the release whose slot is
# $1 (empty for a commit with no tag, which has none): its terraform is where the apply runs, with a
# value for every variable of the release's own module; the front door is there; no other release is
# in flight; the slot is not the active one; and, for a release that has not made its test copies
# yet, both data disks are there to copy, on the active coordinator. Each failure is named and added
# to the caller's $failed. Read-only.
release_deployment_ready() {
  local slot="$1" active
  release_terraform_ready || failed="$failed terraform"
  gce_exists instances "$FRONT_DOOR" --zone "$ZONE" \
    || { echo "release: no front door $FRONT_DOOR" >&2; failed="$failed front-door"; }
  # The release in flight goes on only as the same tag, and not once a rollback has begun.
  if [ -n "$PHASE" ] && [ "$PHASE" != finished ] && { [ "$TAG" != "$RELEASE_TAG" ] || rollback_reached back-closed; }; then
    echo "release: $TAG is in flight at phase $PHASE: run release-finish (or release-rollback) first" >&2
    failed="$failed in-flight"
  fi
  active="$(slots_json active)"
  # The tag's own release in flight is past its activation once it has recorded it.
  if [ "$active" = "$slot" ] && { [ "$TAG" != "$RELEASE_TAG" ] || [ "$PHASE" = finished ]; }; then
    echo "release: $RELEASE_TAG is the active slot already" >&2
    failed="$failed active"
  fi
  # A release in flight that recorded its copies has moved past the disks' first place.
  if [ "$TAG" != "$RELEASE_TAG" ] || [ "$PHASE" = finished ] || [ -z "$CTL_COPY" ]; then
    release_disks_ready "$(slot_coordinator "$active")" || failed="$failed disks"
  fi
}

# Every check before anything is created, all of them, then the refusal: the tag is a published
# release; its engine, Zaychik and demo images are on the registry; and the deployment is ready for
# it (release_deployment_ready). release-check makes the same checks before there is a tag.
release_preflight() {
  local failed="" image slot
  slot="$(release_slot "$RELEASE_TAG")" || exit 2
  echo "== release preflight: $RELEASE_TAG (slot $slot)"
  gh release view "$RELEASE_TAG" --repo "$GITHUB_REPO" --json tagName >/dev/null \
    || { echo "release: $RELEASE_TAG is not a release of $GITHUB_REPO" >&2; failed="$failed release"; }
  for image in $(engine_images "$RELEASE_TAG") "$DEMO_IMAGE_REPO:$RELEASE_TAG"; do
    registry_has "$image" || failed="$failed image"
  done
  release_deployment_ready "$slot"
  [ -z "${CONTROL_DB_CONVERSION:-}" ] || [ -s "$CONTROL_DB_CONVERSION" ] \
    || { echo "release: CONTROL_DB_CONVERSION names no file with statements: $CONTROL_DB_CONVERSION" >&2; failed="$failed conversion"; }
  if [ -n "$failed" ]; then
    echo "release preflight: refused before anything was created; failed:$failed (each named above)" >&2
    exit 1
  fi
}

# The jobs of a dry run of the release build (build-dmg.yml, publish off) that build the images a
# release pushes: the demo image, every demo opened in it, and the Zaychik image. Its engine image is
# built only by a publishing run.
DRY_RUN_IMAGE_JOBS="Prebuilt inputs / Demo image (amd64)
Attach and publish / Publish Arrow Flight SQL proxy image"

# The image checks of a commit that is not published: nothing of it is on the registry, so the green
# dry runs of the release build on that very commit answer for its images.
dry_run_images() {
  local sha="$1" runs id jobs="" job ok=0
  echo "   engine image: not checked; no dry run builds it, the publishing run does"
  runs="$(gh run list --repo "$GITHUB_REPO" --workflow build-dmg.yml --commit "$sha" --status success \
    --limit 100 --json databaseId --jq '.[].databaseId')" \
    || { echo "release-check: cannot list the dry runs of $sha" >&2; return 1; }
  [ -n "$runs" ] || { echo "release-check: no green dry run of build-dmg.yml on $sha: nothing shows its images build" >&2; return 1; }
  for id in $runs; do
    jobs="$jobs$(gh run view "$id" --repo "$GITHUB_REPO" --json jobs --jq '.jobs[] | select(.conclusion == "success") | .name')
" || { echo "release-check: cannot read dry run $id" >&2; return 1; }
  done
  while IFS= read -r job; do
    if grep -qxF "$job" <<<"$jobs"; then
      echo "   $job: built by the dry run of $sha"
    else
      echo "release-check: no green dry run of $sha built \"$job\"" >&2
      ok=1
    fi
  done <<<"$DRY_RUN_IMAGE_JOBS"
  return "$ok"
}

# The commit release-check's argument names: a full sha as it is, a branch as origin has it now
# (never a local branch of that name).
release_check_commit() {
  local answer
  if [[ "$1" =~ ^[0-9a-f]{40}$ ]]; then echo "$1"; return 0; fi
  answer="$(git -C "$REPO" ls-remote --heads origin "refs/heads/$1")" \
    || { echo "release-check: cannot read origin's branches" >&2; return 1; }
  [ -n "$answer" ] || { echo "release-check: origin has no branch $1 (give a branch or a full sha)" >&2; return 1; }
  printf '%s\n' "${answer%%[[:space:]]*}"
}

# release-check <ref>: whether a deploy of this commit would be refused, before it is tagged and
# published (520 was published, then refused by its own deploy's first check, 2026-12-23). What
# needs the published release says so; everything else is the release arm's own checks. The checks
# are this checkout's: scripts/release_cut_gate.py runs it from a checkout of the commit.
release_check() {
  local failed="" ref="$RELEASE_TAG" held
  RELEASE_TAG="$(release_check_commit "$ref")" || exit 1
  echo "== release check: $ref at $RELEASE_TAG (read-only)"
  echo "   published release: not checked; the cut makes it"
  dry_run_images "$RELEASE_TAG" || failed="$failed image"
  release_deployment_ready ""
  if held="$(held_key_fingerprint)"; then
    echo "   encryption key: the secret holds the key with fingerprint $held; not compared with the one the control plane records, which only an awake coordinator answers (the release compares them before it creates anything)"
  else
    failed="$failed encryption-key"
  fi
  if [ -n "$failed" ]; then
    echo "release check: $RELEASE_TAG would be refused; failed:$failed (each named above)" >&2
    exit 1
  fi
  echo "== release check: $RELEASE_TAG passed"
}

# REQ-918 (amended 2026-12-20, ONE DEPLOYMENT KEY OUTSIDE THE VMS): every VM of a slot is given
# the deployment's master encryption key from Secret Manager (terraform/gcp-saas secrets.tf) as
# PROVISA_ENCRYPTION_KEY, and a new slot runs on a copy of the active coordinator's control plane,
# whose vault entries are written under the key its deployment_encryption_key row names. A slot
# given another key refuses at start (secrets_store.require_the_deployments_key_at_start), so the
# two are compared here, before the slot is created: the secret's key against the fingerprint the
# active control plane records. Read-only on both. The key goes from gcloud to python on a pipe and
# is never printed, in an argument or in a variable; only fingerprints are.
ENCRYPTION_KEY_SECRET="provisa-encryption-key"

# The fingerprint of the base64 master key on stdin, as the app computes it
# (provisa/encryption/providers.py master_key_fingerprint): the first 16 hex of SHA-256 over the
# raw 32 bytes. Anything else on stdin fails, naming what it is not, never what it is.
key_fingerprint() {
  python3 -c '
import base64, binascii, hashlib, sys
text = sys.stdin.read().strip()
try:
    raw = base64.b64decode(text, validate=True)
except binascii.Error:
    sys.exit("not base64")
if len(raw) != 32:
    sys.exit(f"{len(raw)} bytes, not a 32-byte key")
print(hashlib.sha256(raw).hexdigest()[:16])
'
}

# The fingerprint the control plane of $1 records for the deployment's key, or "none" when it
# records none (no secret has been stored). Read-only. "none" is the answer's own count of rows,
# never the absence of an answer: anything else the query prints refuses.
recorded_key_fingerprint() {
  local coordinator="$1" answer recorded
  cat > "$STAGE/key_fingerprint.sql" <<'SQL'
SELECT 'recorded=' || count(*) || ':' || coalesce(max(fingerprint), '') AS answer FROM public.deployment_encryption_key WHERE key_id = 'master';
SQL
  answer="$(NODE="$coordinator" run_sql "$STAGE/key_fingerprint.sql" key-fingerprint | tr -d '\r')" \
    || { echo "encryption key: the control plane on $coordinator did not answer which key it records" >&2; return 1; }
  recorded="$(sed -nE 's/^ *recorded=(0:|1:[0-9a-f]{16}) *$/\1/p' <<<"$answer")"
  case "$recorded" in
    0:) echo none ;;
    1:*) echo "${recorded#1:}" ;;
    *) echo "encryption key: the control plane on $coordinator answered '$answer', not the key it records" >&2; return 1 ;;
  esac
}

# The fingerprint of the key the secret holds.
held_key_fingerprint() {
  gcloud secrets versions access latest --secret="$ENCRYPTION_KEY_SECRET" --project="$PROJECT" | key_fingerprint \
    || { echo "release: Secret Manager secret $ENCRYPTION_KEY_SECRET holds no 32-byte base64 key: set it to the deployment's key before the slot is created (docs/ops/release-deploy.md, \"The deployment's encryption key\")" >&2; return 1; }
}

# The secret's key checked against the fingerprint the control plane of $1, the active
# coordinator, records. Nothing recorded: no secret has been stored, and the slot's first stored
# secret records the key it is given.
release_key_matches() {
  local coordinator="$1" held recorded
  echo "== release: the deployment's encryption key"
  held="$(held_key_fingerprint)" || exit 1
  recorded="$(recorded_key_fingerprint "$coordinator")" || { echo "release: nothing was created" >&2; exit 1; }
  if [ "$recorded" = none ]; then
    echo "   encryption key: fingerprint $held; the control plane on $coordinator records none yet"
    return 0
  fi
  if [ "$held" != "$recorded" ]; then
    echo "release: the key in Secret Manager secret $ENCRYPTION_KEY_SECRET (fingerprint $held) is not the one the control plane on $coordinator records (fingerprint $recorded): the slot's VMs would refuse to start. Set the secret to the recorded key (docs/ops/release-deploy.md, \"The deployment's encryption key\"); nothing was created" >&2
    exit 1
  fi
  echo "   encryption key: fingerprint $held, the one the control plane on $coordinator records"
}

# The patch arms' check of the same rule (preflight_release): each node whose stack the arm
# recreates hands its app containers the PROVISA_ENCRYPTION_KEY of its provisa.env, and a
# container started without the recorded key refuses at start. Its fingerprint is computed on the
# node, so only 16 hex characters come back; an empty key is named as none before it is hashed (the
# hash of nothing is a fingerprint too). Read-only.
preflight_encryption_key() {
  local recorded node held ok=0 nodes="$*"
  recorded="$(recorded_key_fingerprint "$NODE")" || return 1
  if [ "$recorded" = none ]; then
    echo "   encryption key: the control plane records none yet"
    return 0
  fi
  for node in $nodes; do
    held="$(NODE="$node" ssh_node "sudo sh -c 'k=\$(sed -n \"s/^PROVISA_ENCRYPTION_KEY=//p\" $ENV_FILE | tail -n 1); if [ -z \"\$k\" ]; then echo key=none; else printf %s \"\$k\" | base64 -d | sha256sum | cut -c1-16 | sed s/^/key=/; fi'" \
      | tr -d '\r' | tail -n 1)" || { echo "encryption key: $node could not be read" >&2; ok=1; continue; }
    case "$held" in
      "key=$recorded") echo "   encryption key: $node holds the key the control plane records (fingerprint $recorded)" ;;
      key=none)
        echo "encryption key: $node's provisa.env holds no PROVISA_ENCRYPTION_KEY, and the control plane records the key with fingerprint $recorded: its recreated containers would refuse to start. A slot created with the deployment's key secret holds it (docs/ops/release-deploy.md, \"The deployment's encryption key\")" >&2
        ok=1 ;;
      key=????????????????)
        echo "encryption key: $node's provisa.env holds the key with fingerprint ${held#key=}, not the one the control plane records (fingerprint $recorded): its recreated containers would refuse to start" >&2
        ok=1 ;;
      *) echo "encryption key: $node answered '$held', not its key's fingerprint" >&2; ok=1 ;;
    esac
  done
  return "$ok"
}

# A new release's record, or the record of the release in flight, which this run goes on with.
release_begin() {
  if [ "$TAG" = "$RELEASE_TAG" ] && [ "$PHASE" != finished ]; then
    echo "== release: $TAG goes on from phase ${PHASE:-none}"
    return 0
  fi
  local old has="" namespace
  old="$(slots_json active)"
  namespace="$(slots_json namespace "$old")" || exit 1
  SANDBOX_NODE="$(slot_sandbox "$old")" NODE="$(slot_coordinator "$old")" sandbox_on_own_vm && has=1
  release_set TAG "$RELEASE_TAG" SLOT "$(release_slot "$RELEASE_TAG")" OLD_SLOT "$old" OLD_NAMESPACE "$namespace" \
    CTL_COPY "" OBJ_COPY "" \
    HAS_SANDBOX "$has" PHASE "" CUTOVER_AT "" TIER_RESET ""
  echo "== release: $TAG, slot $SLOT, replacing slot $OLD_SLOT"
}

# The engines of the release and of the live coordinator $1 in two namespaces, asked of what the live
# one runs with, before anything is created. Its recorded namespace is the one release-finish
# deletes, so a record that says otherwise is refused too.
release_engines_apart() {
  local live want
  want="$(slot_namespace "$SLOT")"
  live="$(engine_namespace_on "$1")" || { echo "release: nothing was created" >&2; exit 1; }
  if [ "$live" = "$want" ]; then
    echo "release: $1 runs its engines in $live, the namespace of the release under test; nothing was created" >&2
    exit 1
  fi
  if [ "$live" != "$OLD_NAMESPACE" ]; then
    echo "release: $1 runs its engines in $live, not in ${OLD_NAMESPACE:-the one recorded (none is)} as recorded; nothing was created" >&2
    exit 1
  fi
  echo "== release: engines of their own: $want, beside the live release's $live"
}

# The test starts only on a pair whose engines are its own. Compared, not only asked for: a node given
# no namespace runs in provisa-engines (first-launch.sh's compose).
verify_engine_namespace() {
  local want running
  want="$(slot_namespace "$SLOT")"
  running="$(engine_namespace_on "$NODE")" || { echo "release: $NODE must run its engines in $want; no test was started" >&2; exit 1; }
  [ "$running" = "$want" ] \
    || { echo "release: $NODE runs its engines in $running, not in $want, its own; no test was started" >&2; exit 1; }
}

# The new pair created on test copies of the old coordinator's data disks (copies made once per
# release: a rerun keeps the ones recorded). Only the new slot's resources may be created; anything
# else the plan would change refuses the apply.
release_create() {
  phase_reached created && return 0
  local copies
  if [ -z "$CTL_COPY" ]; then
    copies="$(coordinator_test_copies)" || exit 1
    release_set CTL_COPY "${copies% *}" OBJ_COPY "${copies#* }"
  fi
  slots_json add "$SLOT" "$TAG" "$CTL_COPY" "$OBJ_COPY" "$(slot_namespace "$SLOT")"
  echo "== release: creating slot $SLOT"
  # shellcheck disable=SC2086  # SLOT_RESOURCES is a list of addresses, one argument each
  release_apply "$(slot_actions "$SLOT" create)|$(engine_actions "$(slot_namespace "$SLOT")" create)" $SLOT_RESOURCES
  release_set PHASE created
}

# The new pair woken and held before any step reaches it over ssh (cloud-node-lib.sh
# wake_slot_and_hold): created by this run, or left by an earlier one that the cost guard and the
# sandbox VM's idle suspend have stopped since. Its hold is let go with every other one, at the
# cutover, the rollback and the rollback window's wait before the finish.
release_wake_slot() {
  local address
  address="$(slot_address "$(slot_coordinator_address "$SLOT")")" || exit 1
  wake_slot_and_hold "$NODE" "$address" ${HAS_SANDBOX:+"$SANDBOX_NODE"}
}

# A kept control database converted once for the release (V1 has no migrations): the statements of the
# file CONTROL_DB_CONVERSION names, run on the control DB of coordinator $1. Unset, nothing runs. A
# release runs them on the new pair's test copy (release_configure) and, just before the front door
# closes, on the database itself (release_cutover); a rerun of either step runs them again. So the
# file is one transaction (BEGIN to COMMIT) that is safe to run twice. Asked again until
# the database answers, since a new node's comes up during its startup script; a statement it refuses
# ends the release at once.
convert_control_db() {
  local i out status
  [ -n "${CONTROL_DB_CONVERSION:-}" ] || return 0
  echo "== control DB of $1: the one-time conversion"
  for i in $(seq 1 160); do
    status=0
    out="$(NODE="$1" REMOTE_ATTEMPTS=1 run_sql "$CONTROL_DB_CONVERSION" control-db-conversion 2>&1)" || status=$?
    if [ "$status" = 0 ] && grep -q '^COMMIT' <<<"$out"; then
      grep -E '^(BEGIN|INSERT|UPDATE|DELETE|COMMIT)' <<<"$out" | sed 's/^/   /'
      return 0
    fi
    [ "$status" != 0 ] || break
    if grep -q 'ERROR:' <<<"$out"; then break; fi
    [ "$i" = 160 ] || sleep 15
  done
  echo "control DB of $1: the conversion did not run to its COMMIT: $(tail -n 3 <<<"$out")" >&2
  exit 1
}

# The new pair's own startup scripts run to their end, then what a release install adds to the
# release's own stack: the engine images and billing keys in the environment the stack is
# recreated with, and the private plugin mounted from the host (push_plugin_mount), so the recreate
# starts it with the plugin and no later recreate drops it. The stack is
# recreated from this checkout's control-plane compose (push_cp_compose), not only the one the
# release's AppImage wrote, so a compose fix on main reaches a slot without a new AppImage. A node
# whose startup stopped at its stack's start goes on from there (wait_for_startup stack): the
# coordinator's run is recorded once its API answers, then the sandbox VM's stack, which reads the
# coordinator's control DB, is started again and its run recorded once the start succeeds
# (record_startup_run). The Stripe secret keys are held back (COMMERCE_HOLD, read by push_commerce_env
# and commerce_env): the pair runs on a copy that names real customers (give_live_credentials).
STRIPE_SECRETS="STRIPE_SECRET_KEY STRIPE_TEST_SECRET_KEY"
release_configure() {
  phase_reached configured && return 0
  local address COMMERCE_HOLD="$STRIPE_SECRETS"
  convert_control_db "$NODE"
  wait_for_startup "$NODE" stack
  [ -z "$HAS_SANDBOX" ] || wait_for_startup "$SANDBOX_NODE" stack
  preflight_plugin
  push_engine_env "$TAG"
  push_commerce_env
  push_cp_compose
  push_plugin_mount
  echo "== recreate: the stack on $NODE"
  ssh_node "sudo systemctl restart provisa" || { echo "recreate: systemctl restart provisa failed on $NODE" >&2; exit 1; }
  address="$(slot_address "$(slot_coordinator_address "$SLOT")")" || exit 1
  open_private_site "$NODE" "$address"
  verify_api
  ! startup_at_stack "$NODE" || record_startup_run "$NODE"
  if [ -n "$HAS_SANDBOX" ] && startup_at_stack "$SANDBOX_NODE"; then
    echo "== start: the stack on $SANDBOX_NODE"
    NODE="$SANDBOX_NODE" ssh_node "sudo systemctl restart provisa" \
      || { echo "start: systemctl restart provisa failed on $SANDBOX_NODE" >&2; exit 1; }
    record_startup_run "$SANDBOX_NODE"
  fi
  preflight_engine
  stage_commerce_compose running
  preflight_commerce
  release_set PHASE configured
}

# The values the new pair's startup derived from tls_domain (site_env_want) brought to $SITE's on
# both VMs, before the verifies: each differing provisa.env value written, and each VM that
# differed anywhere has its stack recreated (the coordinator first: the sandbox VM's tier reads its
# control DB), then read back. A rerun from any phase before verified does it again, and a pair
# whose values are $SITE's changes nothing. Neither VM's startup script runs again: the run each
# recorded (STARTUP_DONE) is of the metadata the slot was created with, which this leaves as it is
# (a slot's metadata is what its release created, main.tf ignore_changes), so first-launch never
# rewrites provisa.env over these values.
# The coordinator's plugin mount is brought to the checkout's the same way, recreated with them
# when it differed, and proven after: a pair configured before the mount (519, whose copied plugin
# this step's recreate dropped) gets it on a resume from configured.
release_site_env() {
  phase_reached verified && return 0
  local node
  SITE_ENV_RESTART=""
  for node in "$NODE" ${HAS_SANDBOX:+"$SANDBOX_NODE"}; do
    NODE="$node" push_site_env
  done
  push_plugin_mount
  if [ -n "$PLUGIN_MOUNT_CHANGED" ] && [[ " $SITE_ENV_RESTART " != *" $NODE "* ]]; then
    SITE_ENV_RESTART="$NODE $SITE_ENV_RESTART"
  fi
  for node in $SITE_ENV_RESTART; do
    echo "== recreate: the stack on $node"
    NODE="$node" ssh_node "sudo systemctl restart provisa" \
      || { echo "recreate: systemctl restart provisa failed on $node" >&2; exit 1; }
  done
  check_plugin_mount
  for node in "$NODE" ${HAS_SANDBOX:+"$SANDBOX_NODE"}; do
    NODE="$node" verify_site_env
  done
}

# What the demo tier wrote into the control DB from another sandbox VM, removed so that the new
# slot's tier writes its own at its start: the regions tier's own two orgs (first-launch.sh ORG_ID),
# whose region stores a release before 521 saved with that VM's generated password (retail, 519:
# sandbox.failed_to_start), and every demo template, whose replacement drops it from those stores
# and is refused by the same password (region_purge); the tier imports each again from its image.
# People's and visitors' sandboxes are left, unlike sandbox-reset, which removes every sbx* org: a
# rollback goes back to the same control DB.
# $1 is the control DB the new pair is on: `copy`, the test copy, before the first walk; `live`, the
# disk itself, once the cutover has moved it, before the second (the copy's reset went with the
# copy). Each once a release (TIER_RESET), so a rerun keeps what the tier has built since. Every step
# runs on $SANDBOX_NODE, the new slot's; the old pair, stopped by the second, is never reached.
DEMO_TIER_ORGS="id LIKE 'sbxtpl%' OR id IN ('sbxrtier', 'sbxrtierwh')"
DEMO_TIER_SCHEMAS="nspname LIKE 'org\_sbxtpl%' OR nspname ~ '^org_sbxrtier(wh)?(_|\$)'"
release_reset_demo_tier() {
  [ "$TIER_RESET" != "$1" ] || return 0
  local containers failed=""
  echo "== demo tier on $SANDBOX_NODE: its templates and the regions tier's orgs reset ($1 control DB)"
  # The stack's start, if the VM's boot is still at it, waited for: it would start what this stops.
  NODE="$SANDBOX_NODE" ssh_node "sudo systemctl start provisa" \
    || { echo "demo tier: provisa.service did not start on $SANDBOX_NODE" >&2; exit 1; }
  containers="$(NODE="$SANDBOX_NODE" sandbox_containers)" \
    || { echo "demo tier: no sandbox tier container on $SANDBOX_NODE" >&2; exit 1; }
  NODE="$SANDBOX_NODE" ssh_node "sudo docker stop $containers >/dev/null"
  drop_demo_tier || failed=1
  # Started again whatever became of the reset.
  NODE="$SANDBOX_NODE" ssh_node "sudo docker start $containers >/dev/null"
  [ -z "$failed" ] || { echo "demo tier: the reset on $SANDBOX_NODE failed" >&2; exit 1; }
  release_set TIER_RESET "$1"
}

# release_reset_demo_tier's removal, the tier stopped: the schemas (one a statement, each its own
# transaction, as reset_sandbox_state) and rows in the control DB, the schemas in the region stores,
# and the folders. Returns 1 at the first that fails.
drop_demo_tier() {
  local drops="SELECT format('DROP SCHEMA IF EXISTS %I CASCADE', nspname) FROM pg_namespace WHERE $DEMO_TIER_SCHEMAS \\gexec"
  printf '%s\n' "$drops" "DELETE FROM public.orgs WHERE $DEMO_TIER_ORGS;" > "$STAGE/reset_demo_tier.sql" || return 1
  printf '%s\n' "$drops" > "$STAGE/reset_demo_tier_store.sql" || return 1
  NODE="$SANDBOX_NODE" API_CONTAINER=compose-provisa-sandbox-1 run_sql "$STAGE/reset_demo_tier.sql" reset-demo-tier || return 1
  NODE="$SANDBOX_NODE" region_stores_sql "$STAGE/reset_demo_tier_store.sql" || return 1
  NODE="$SANDBOX_NODE" ssh_node "sudo sh -c 'rm -rf /root/.provisa/sandbox-data/orgs/sbxtpl* /root/.provisa/sandbox-regions-data/orgs/sbxtpl* /root/.provisa/sandbox-regions-data/orgs/sbxrtier /root/.provisa/sandbox-regions-warehouse-data/orgs/sbxtpl* /root/.provisa/sandbox-regions-warehouse-data/orgs/sbxrtierwh'"
}

# The new sandbox VM's demo stores, waited for. Its startup script starts them after the stack; one
# that stopped at the stack's start (startup_at_stack) never reached that line, and the tier then
# has no published demo (524: all 32 walks answered 404). Started already, this copies and checks again.
release_start_demo_stores() {
  echo "== demo stores on $SANDBOX_NODE: started from the demo image's bundles"
  NODE="$SANDBOX_NODE" ssh_node "sudo systemctl start provisa-demo-stores.service" \
    || { NODE="$SANDBOX_NODE" ssh_node "sudo journalctl -u provisa-demo-stores.service -n 80 --no-pager" >&2; echo "demo stores did not start on $SANDBOX_NODE" >&2; exit 1; }
}

# The deploy's verify steps, against the new pair's private addresses. The cutover is reached only
# when every one of them passed.
release_verify() {
  phase_reached verified && return 0
  local address
  verify_engine_namespace
  if [ -z "$SITE_CONNECT" ]; then
    address="$(slot_address "$(slot_coordinator_address "$SLOT")")" || exit 1
    open_private_site "$NODE" "$address"
  fi
  verify
  verify_api
  verify_engine
  verify_org_base
  verify_commerce
  [ -z "$HAS_SANDBOX" ] || { release_start_demo_stores; release_reset_demo_tier copy; verify_sandbox_demos; }
  close_private_site
  release_set PHASE verified
}

# What the pair was not given while it ran on copies (the mail key on both VMs, the Stripe secret keys
# on the coordinator), written to provisa.env just before the front door closes. Its running
# containers keep the environment they have; the start on the real disks, after the stop that moves
# them, creates containers with these.
give_live_credentials() {
  local node key value
  echo "== live credentials: the mail key and Stripe's secret keys, for the start on the real disks"
  value="$(mail_key)" || exit 1
  for node in "$NODE" ${HAS_SANDBOX:+"$SANDBOX_NODE"}; do
    NODE="$node" set_node_env PROVISA_EMAIL_API_KEY "$value"
  done
  for key in $STRIPE_SECRETS; do
    value="$(repo_env_value "$key")"
    [ -z "$value" ] || set_node_env "$key" "$value"
  done
}

# Refuses a live coordinator whose API container runs without them.
verify_live_credentials() {
  ssh_node "sudo docker exec $API_CONTAINER printenv PROVISA_EMAIL_API_KEY | grep -c ." >/dev/null \
    || { echo "$API_CONTAINER on $NODE has no PROVISA_EMAIL_API_KEY: it would accept invitations it cannot send" >&2; exit 1; }
  stage_commerce_compose running
  preflight_commerce
}

# The front door closed; the old pair and the new sandbox VM stopped; the disks moved to the new
# coordinator, which starts on them; it answers on its private address; then the one switch. A
# failure from the close on is answered by release-rollback.
release_cutover() {
  phase_reached switched && return 0
  local old_c new_c old_s new_s address
  old_c="$(slot_coordinator "$OLD_SLOT")" new_c="$(slot_coordinator "$SLOT")"
  old_s="$(slot_sandbox "$OLD_SLOT")" new_s="$(slot_sandbox "$SLOT")"
  echo "== cutover: $old_c -> $new_c"
  # The old coordinator, whose hold may have outlasted its hours by now, is awake before it is written to.
  if [ -n "${CONTROL_DB_CONVERSION:-}" ] && ! phase_reached closed; then
    wake_and_hold "$old_c"
    convert_control_db "$old_c"
  fi
  phase_reached closed || give_live_credentials
  # The hold asks through the front door, which is closed from here to the switch.
  release_awake
  close_private_site
  front_door_close
  release_set PHASE closed
  if [ -n "$HAS_SANDBOX" ]; then
    gce_zonal instances stop "$old_s"
    # Started again once its coordinator answers on the disks: its tier reads the control DB
    # through it, and its unit fails when the tier is unhealthy at the stack's start (521, after
    # the cutover: provisa-sandbox unhealthy, compose gave up, provisa.service failed).
    gce_zonal instances stop "$new_s"
  fi
  coordinator_disks_cutover "$old_c" "$new_c" "$CTL_COPY" "$OBJ_COPY"
  wake_vm "$new_c"
  address="$(slot_address "$(slot_coordinator_address "$SLOT")")" || exit 1
  open_private_site "$new_c" "$address"
  verify_api
  [ -z "$HAS_SANDBOX" ] || gce_zonal instances start "$new_s"
  close_private_site
  front_door_switch "$new_c" "$address" "${HAS_SANDBOX:+$new_s}" "$(slot_namespace "$SLOT")"
  release_set PHASE switched CUTOVER_AT "$(date +%s)"
  echo "== cutover: $SITE runs $TAG on $new_c; the old pair is stopped and kept until $(clock_time $((CUTOVER_AT + ROLLBACK_WINDOW_SECONDS))) (release-rollback)"
}

# The engines the old pair left running are stopped first: the cost guard watches the new slot's now.
# The site, through the front door, on the disks themselves: the new sandbox VM's tier started
# against them, so every demo is walked again. A failure here is answered by release-rollback, or
# by running the release again once its cause is fixed.
release_verify_live() {
  phase_reached live && return 0
  old_namespace_recorded || exit 1
  stop_slot_engines "$OLD_NAMESPACE"
  if [ -n "$HAS_SANDBOX" ]; then wake_and_hold "$NODE" "$SANDBOX_NODE"; else wake_and_hold "$NODE"; fi
  verify
  verify_api
  verify_live_credentials
  [ -z "$HAS_SANDBOX" ] || { release_reset_demo_tier live; verify_sandbox_demos; }
  release_set PHASE live
}

# The active slot recorded, and the front door's metadata made to say what the switch wrote, for its
# next boot: only the front door may change. The running front door is brought to that metadata
# (front_door_refresh): the tag's proxy.py serves from the record on, not from its next boot.
release_record() {
  phase_reached recorded && return 0
  slots_json activate "$SLOT"
  release_apply '^google_compute_instance\.front_door update$' google_compute_instance.front_door
  front_door_refresh "$TF_MODULE_DIR/front-door/proxy.py"
  release_set PHASE recorded
}

# Until the rollback window has passed since the switch, or a rollback ended the release (whose
# new pair release-finish then deletes when the operator runs it: it is kept for a look).
release_wait_window() {
  local end now
  release_awake
  end=$((CUTOVER_AT + ROLLBACK_WINDOW_SECONDS))
  echo "== rollback window: until $(clock_time "$end"); release-rollback switches back until then"
  while :; do
    release_load
    [ "$PHASE" = recorded ] || { echo "== rollback window: the release is at $PHASE"; return 0; }
    now="$(date +%s)"
    [ "$now" -lt "$end" ] || return 0
    sleep 60
  done
}

# The inactive pair deleted, its addresses and its engines' namespace with it, and each read back gone: after the rollback
# window, or after a rollback (the new pair then, with its test copies). Only that slot's resources
# may be deleted, and only while both disks are on the coordinator that stays. The engine resources are
# targeted whole, as SLOT_RESOURCES says why: a release ended before its create never applied their moves.
release_finish() {
  local doomed namespace keep keep_c coord sandbox
  case "$PHASE" in
    recorded)
      [ "$(date +%s)" -ge $((CUTOVER_AT + ROLLBACK_WINDOW_SECONDS)) ] || {
        echo "release-finish: the rollback window lasts until $(clock_time $((CUTOVER_AT + ROLLBACK_WINDOW_SECONDS))); nothing deleted" >&2
        exit 1
      }
      old_namespace_recorded || { echo "release-finish: nothing deleted" >&2; exit 1; }
      doomed="$OLD_SLOT" namespace="$OLD_NAMESPACE" ;;
    rolled-back) doomed="$SLOT" namespace="$(slot_namespace "$SLOT")" ;;
    finished) echo "== release $TAG: finished"; return 0 ;;
    *) echo "release-finish: release ${TAG:-none} is at phase ${PHASE:-none}: nothing to finish (release goes on, release-rollback ends it)" >&2; exit 1 ;;
  esac
  keep="$(slots_json active)"
  keep_c="$(slot_coordinator "$keep")"
  [ "$doomed" != "$keep" ] || { echo "release-finish: $doomed is the active slot" >&2; exit 1; }
  [ "$namespace" != "$(slots_json namespace "$keep")" ] \
    || { echo "release-finish: $namespace holds the engines of $keep, the active slot; nothing deleted" >&2; exit 1; }
  local disk user
  for disk in "$CONTROL_DB_DISK" "$OBJECT_STORE_DISK"; do
    user="$(disk_user "$disk")" || exit 1
    [ "$user" = "$keep_c" ] \
      || { echo "release-finish: $disk is not on $keep_c, the active coordinator; nothing deleted" >&2; exit 1; }
  done
  { release_module "$TAG" && release_variables_set; } || { echo "release-finish: nothing deleted" >&2; exit 1; }
  coord="$(slot_coordinator "$doomed")" sandbox="$(slot_sandbox "$doomed")"
  echo "== release-finish: deleting slot $doomed ($coord${HAS_SANDBOX:+, $sandbox})"
  slots_json remove "$doomed"
  release_apply "$(slot_actions "$doomed" delete)|$(engine_actions "$namespace" delete)" \
    "google_compute_address.coordinator_internal[\"$doomed\"]" "google_compute_instance.coordinator[\"$doomed\"]" \
    "google_compute_address.sandbox_internal[\"$doomed\"]" "google_compute_instance.sandbox[\"$doomed\"]" \
    "google_compute_instance_iam_member.sandbox_power[\"$doomed\"]" \
    kubernetes_namespace.engines kubernetes_role.engine_operator kubernetes_role_binding.engine_operator \
    kubernetes_role.engine_stopper kubernetes_role_binding.engine_stopper
  # The instances' boot disks carry their names.
  require_gone instances "$coord" --zone "$ZONE"
  require_gone disks "$coord" --zone "$ZONE"
  require_gone addresses "$(slot_coordinator_address "$doomed")" --region "${ZONE%-*}"
  if [ -n "$HAS_SANDBOX" ]; then
    require_gone instances "$sandbox" --zone "$ZONE"
    require_gone disks "$sandbox" --zone "$ZONE"
    require_gone addresses "$(slot_sandbox_address "$doomed")" --region "${ZONE%-*}"
  fi
  require_namespace_gone "$namespace"
  # A rolled-back release's test copies were never moved off its coordinator.
  if [ "$PHASE" = rolled-back ] && [ -n "$CTL_COPY" ]; then
    local snapshot
    snapshot="$(test_copy_snapshot "$CONTROL_DB_DISK" "$CTL_COPY")" || exit 1
    delete_test_copy "$CTL_COPY" "$snapshot"
    snapshot="$(test_copy_snapshot "$OBJECT_STORE_DISK" "$OBJ_COPY")" || exit 1
    delete_test_copy "$OBJ_COPY" "$snapshot"
  fi
  release_set PHASE finished
  echo "== release $TAG: finished; slot $doomed is gone"
}

# Within the window: the front door closed, the disks moved back to the old coordinator with every
# write the new one made, the old pair started, and the front door switched back. Before the close
# nothing has moved, and the release is only ended. After release-finish there is nothing to go back
# to. Each step from the close on records its phase (ROLLBACK_PHASES), and a rerun goes on from the
# one that stopped it: from back-closed the close and the move run again (each move reads where its
# disk is), from back-switched the front door stays as it is.
release_rollback() {
  local old_c new_c old_s new_s address
  case "$PHASE" in
    created | configured | verified | "")
      [ -n "$TAG" ] || { echo "release-rollback: no release in flight" >&2; exit 1; }
      # No cost guard watches them, and the new pair is kept for a look.
      stop_slot_engines "$(slot_namespace "$SLOT")"
      release_set PHASE rolled-back
      echo "== release-rollback: $TAG never took the front door; release-finish deletes its instances"
      return 0 ;;
    closed | switched | live | recorded | back-closed | back-switched | back-live) ;;
    *) echo "release-rollback: release ${TAG:-none} is at phase $PHASE: nothing to roll back" >&2; exit 1 ;;
  esac
  old_c="$(slot_coordinator "$OLD_SLOT")" new_c="$(slot_coordinator "$SLOT")"
  old_s="$(slot_sandbox "$OLD_SLOT")" new_s="$(slot_sandbox "$SLOT")"
  # Before this run moves anything: its last apply needs the module and every variable.
  { old_namespace_recorded && release_module "$TAG" && release_variables_set; } || { echo "release-rollback: nothing was moved by this run" >&2; exit 1; }
  echo "== release-rollback: $new_c -> $old_c${PHASE:+ (from phase $PHASE)}"
  release_awake
  if ! rollback_reached back-switched; then
    close_private_site
    front_door_close
    release_set PHASE back-closed
    [ -z "$HAS_SANDBOX" ] || gce_zonal instances stop "$new_s"
    coordinator_disks_back "$new_c" "$old_c"
    wake_vm "$old_c"
    address="$(slot_address "$(slot_coordinator_address "$OLD_SLOT")")" || exit 1
    open_private_site "$old_c" "$address"
    verify_api
    # Once its coordinator answers, as the cutover starts the new one (release_cutover).
    [ -z "$HAS_SANDBOX" ] || gce_zonal instances start "$old_s"
    close_private_site
    front_door_switch "$old_c" "$address" "${HAS_SANDBOX:+$old_s}" "$OLD_NAMESPACE"
    release_set PHASE back-switched
  fi
  if [ -n "$HAS_SANDBOX" ]; then wake_and_hold "$old_c" "$old_s"; else wake_and_hold "$old_c"; fi
  if ! rollback_reached back-live; then
    # The cost guard watches the old slot's engines again, and the new coordinator is stopped.
    stop_slot_engines "$(slot_namespace "$SLOT")"
    verify
    verify_api
    release_set PHASE back-live
  fi
  slots_json activate "$OLD_SLOT"
  release_apply '^google_compute_instance\.front_door update$' google_compute_instance.front_door
  release_set PHASE rolled-back
  echo "== release-rollback: $SITE runs on $old_c again; release-finish deletes $new_c"
}

# Before any arm's first ssh: the coordinator always, and the sandbox VM for the arms that deploy
# to it (deploy_sandbox_vm: api, cfg, all, patch, sandbox, sandbox-reset) or walks its demos (verify-demos),
# woken and held until exit.
case "$TARGET" in
  ui | reset | commerce) wake_and_hold "$NODE" ;;
  api | cfg | all | patch | sandbox | sandbox-reset | verify-demos)
    if sandbox_on_own_vm; then wake_and_hold "$NODE" "$SANDBOX_NODE"; else wake_and_hold "$NODE"; fi ;;
esac

# The run's record: a stopped run of this target on this tree resumes at the step that stopped it.
# verify-demos changes nothing, so it has nothing to resume. A release keeps its own record, by
# phase (RELEASE_STATE), and its scratch directory beside it.
if [ "$TARGET" = release ] || [ "$TARGET" = release-rollback ] || [ "$TARGET" = release-finish ]; then
  STAGE="$RELEASE_DIR/stage"
  mkdir -p "$STAGE"
  release_load
elif [ "$TARGET" = release-check ]; then
  # It records nothing: a scratch directory of its own (a release in flight has the one above), gone
  # on exit. The record of the release in flight is read.
  STAGE="$(mktemp -d)"
  trap 'release_awake; rm -rf "$STAGE"' EXIT
  release_load
elif [ "$TARGET" != verify-demos ]; then
  begin_run
fi

# shellcheck disable=SC2119  # push_engine_env without a tag pins the checkout's own release
case "$TARGET" in
  ui)
    # Restarts: the pushed UI is served once the restart switches its tree in.
    { sandbox_on_own_vm || preflight_sandbox_ai; }; preflight_plugin; preflight_release; build_ui; seed_overlay; push_ui; push_plugin_tree; push_overlay; restart; verify; verify_api; verify_engine; verify_org_base; verify_commerce ;;
  api)
    # Keeps accounts and orgs: only 'reset' wipes them. verify_demo is a statement about a reset.
    { sandbox_on_own_vm || preflight_sandbox_ai; }; preflight_engine; plan_commerce_env; stage_commerce_compose rendered; preflight_commerce; preflight_inputs; preflight_release; build_api; build_deps; push_commerce_env; push_engine_env; seed_overlay; push_api; push_plugin_tree; push_deps; push_store_env; push_app; push_sandbox_route_env; push_cp_compose; push_unit_restart; push_mail_env; { sandbox_on_own_vm || push_askamerica_env; }; push_obs; push_obs_config; push_demo; push_demo_stores; push_overlay; push_control_db; restart; start_demo_stores; verify; verify_api; verify_engine; verify_org_base; verify_commerce; deploy_sandbox_vm ;;
  cfg)
    # Restarts: the config is read once at startup, so a pushed file is inert until then.
    { sandbox_on_own_vm || preflight_sandbox_ai; }; preflight_engine; plan_commerce_env; stage_commerce_compose rendered; preflight_commerce; preflight_inputs; preflight_release; build_cfg; push_commerce_env; push_engine_env; seed_overlay; push_plugin_tree; push_cfg; clear_dead_engine_files; push_store_env; push_app; push_sandbox_route_env; push_cp_compose; push_unit_restart; push_mail_env; { sandbox_on_own_vm || push_askamerica_env; }; push_obs; push_obs_config; push_demo; push_demo_stores; push_overlay; push_control_db; restart; start_demo_stores; verify; verify_api; verify_engine; verify_org_base; verify_commerce; deploy_sandbox_vm ;;
  all)
    # Keeps accounts and orgs: only 'reset' wipes them. verify_demo is a statement about a reset.
    { sandbox_on_own_vm || preflight_sandbox_ai; }; preflight_engine; plan_commerce_env; stage_commerce_compose rendered; preflight_commerce; preflight_inputs; preflight_release; build_ui; build_api; build_deps; build_cfg; push_commerce_env; push_engine_env; seed_overlay; push_ui; push_api; push_plugin_tree; push_cfg; push_deps; clear_dead_engine_files; push_store_env; push_app; push_sandbox_route_env; push_cp_compose; push_unit_restart; push_mail_env; { sandbox_on_own_vm || push_askamerica_env; }; push_obs; push_obs_config; push_demo; push_demo_stores; push_overlay; push_control_db; restart; start_demo_stores; verify; verify_api; verify_engine; verify_org_base; verify_commerce; deploy_sandbox_vm ;;
  sandbox-reset)
    # No build and no push: the sandbox tier's orgs reset and the tier restarted (its VM's
    # overlay, demo stores and settings are synced as on every deploy that reaches it). It needs
    # the VM; with one, the leading node check is the VM's own (preflight_sandbox_tier), as on every arm.
    { sandbox_on_own_vm || preflight_sandbox_ai; }; sandbox_on_own_vm || { echo "no sandbox VM ($SANDBOX_NODE): the tier runs on $NODE, which 'reset' resets" >&2; exit 2; }; preflight_plugin; preflight_sandbox_tier; preflight_release; deploy_sandbox_vm ;;
  sandbox)
    # The sandbox tier alone, brought to this tree: no build (stage_tree_builds takes the tree's,
    # kept from the code arm that built them), no push to the coordinator and no reset. The rerun
    # of a code arm whose sandbox step failed resumes at that step on its own; this arm is for a
    # tier deployed apart from its coordinator.
    { sandbox_on_own_vm || preflight_sandbox_ai; }; sandbox_on_own_vm || { echo "no sandbox VM ($SANDBOX_NODE): the tier runs on $NODE, which 'patch' deploys" >&2; exit 2; }; preflight_plugin; preflight_sandbox_tier; stage_tree_builds; preflight_release; deploy_sandbox_vm ;;
  reset)
    # No build and no push.
    preflight_engine; plan_commerce_env; stage_commerce_compose installed; preflight_commerce; preflight_release; push_commerce_env; push_engine_env; reset_state; restart; verify; verify_api; verify_demo; verify_engine; verify_org_base; verify_commerce ;;
  patch)
    # verify_demo is skipped, not weakened: it asserts zero accounts, which is a statement
    # about the reset, and 'patch' exists precisely to keep the accounts that are there.
    { sandbox_on_own_vm || preflight_sandbox_ai; }; preflight_engine; plan_commerce_env; stage_commerce_compose rendered; preflight_commerce; preflight_inputs; preflight_release; build_ui; build_api; build_deps; build_cfg; push_commerce_env; push_engine_env; seed_overlay; push_ui; push_api; push_plugin_tree; push_cfg; push_deps; clear_dead_engine_files; push_store_env; push_app; push_sandbox_route_env; push_cp_compose; push_unit_restart; push_mail_env; { sandbox_on_own_vm || push_askamerica_env; }; push_obs; push_obs_config; push_demo; push_demo_stores; push_overlay; push_control_db; restart; start_demo_stores; verify; verify_api; verify_engine; verify_org_base; verify_commerce; deploy_sandbox_vm ;;
  commerce)
    # REQ-2424: the node's STRIPE_ values brought to the deployment's .env (a Stripe account move),
    # nothing else: each differing value replaced, the stack recreated only if one was, then the
    # running container's settings, its engine path and the commercial seam checked. Any failure
    # stops the run.
    preflight_release; push_commerce_replace; commerce_recreate; verify_api; verify_engine; stage_commerce_compose running; preflight_commerce; verify_commerce ;;
  verify-demos)
    # No build, push or restart: the cloud as it is now, its demos walked as a deploy's last step
    # walks them (verify_sandbox_demos), each failed demo named.
    verify_sandbox_demos
    echo "== verified every published demo"
    DEPLOY_DONE=1
    exit 0 ;;
  release)
    # REQ-2421. The old coordinator is held awake while the new pair is built and tested beside it:
    # the cost guard scales its engines to zero once the coordinator it names is down. NODE and
    # SANDBOX_NODE are the new pair's, which every configure and verify step reaches, woken and held
    # (release_wake_slot) before the first of them, until the cutover lets every hold go. No cutover
    # before every verify has passed; no delete before the rollback window has passed.
    release_preflight; release_begin
    phase_reached closed || wake_and_hold "$(slot_coordinator "$OLD_SLOT")"
    phase_reached created || release_engines_apart "$(slot_coordinator "$OLD_SLOT")"
    phase_reached created || mail_key >/dev/null
    phase_reached created || release_key_matches "$(slot_coordinator "$OLD_SLOT")"
    phase_reached created || release_schema_check "$(slot_coordinator "$OLD_SLOT")"
    NODE="$(slot_coordinator "$SLOT")" SANDBOX_NODE="$(slot_sandbox "$SLOT")"
    release_create; { phase_reached closed || release_wake_slot; }; release_configure; release_site_env; release_verify; release_cutover; release_verify_live; release_record
    release_wait_window
    [ "$PHASE" != recorded ] || release_finish ;;
  release-check)
    # Wakes, creates and records nothing: every step is a read.
    release_check
    exit 0 ;;
  release-rollback)
    release_rollback ;;
  release-finish)
    release_finish ;;
esac
DEPLOY_DONE=1
echo "== deployed $TARGET"
