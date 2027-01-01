#!/usr/bin/env bash
# First-launch setup for Linux AppImage.
# Loads bundled Docker images and installs the provisa CLI.
# Uses the bundled rootless dockerd unless told otherwise (PROVISA_DOCKER_MODE; NixOS: system).
set -euo pipefail

APPDIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
IMAGES_DIR="${APPDIR}/images"
COMPOSE_DIR="${APPDIR}/compose"
CORE_COMPOSE="${COMPOSE_DIR}/core.yml"
OBS_COMPOSE="${COMPOSE_DIR}/observability.yml"
PROVISA_HOME="${HOME}/.provisa"
SENTINEL="${PROVISA_HOME}/.first-launch-complete"
LOCAL_BIN="${HOME}/.local/bin"

BUNDLED_ROOTLESS="${APPDIR}/bin/dockerd-rootless.sh"
BUNDLED_SOCKET="${PROVISA_HOME}/run/docker.sock"
BUNDLED_DATA="${PROVISA_HOME}/docker-data"
BUNDLED_PID="${PROVISA_HOME}/run/dockerd.pid"

# Docker runtime selector. `bundled` (default): rootless dockerd shipped in the
# AppImage — right for the desktop, where we run as an unprivileged user with no
# sudo. `system`: an already-running rootful Docker daemon (its socket) — set by
# the cloud/VM startup (PROVISA_DOCKER_MODE=system), where the script runs as root
# and rootless dockerd refuses to start. The socket feeds DOCKER_HOST, the config
# docker_host, and the systemd unit.
# On NixOS the default is `system`: the host's settings (nixos/preinstall.nix) enable the
# system daemon, and the bundled rootless one needs subordinate-id setup NixOS gives no user.
if [ -e /etc/NIXOS ]; then
  DOCKER_MODE="${PROVISA_DOCKER_MODE:-system}"
else
  DOCKER_MODE="${PROVISA_DOCKER_MODE:-bundled}"
fi
if [ "$DOCKER_MODE" = system ]; then
  DOCKER_SOCKET="${PROVISA_DOCKER_SOCKET:-/var/run/docker.sock}"
else
  DOCKER_SOCKET="$BUNDLED_SOCKET"
fi

# Release version baked into the AppDir (VERSION): names the release assets (airgap images,
# Trino plugins) fetched for this build and stamps the install sentinel.
PROVISA_VERSION="${PROVISA_VERSION:-$(cat "${APPDIR}/VERSION" 2>/dev/null || true)}"

# Globals set during setup
# control-plane is the hosted SaaS role (REQ-1451): the app tier plus redis/minio,
# with the control-plane DB on Cloud SQL and every query engine a pod on the GKE
# cluster. It is set by terraform, never offered by the interactive prompt.
ROLE=""          # "primary" | "secondary" | "control-plane"
PRIMARY_IP=""    # set when ROLE=secondary
TRINO_WORKERS=0

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; CYAN='\033[0;36m'; BOLD='\033[1m'; NC='\033[0m'
info()  { printf "${CYAN}[provisa]${NC} %s\n" "$*"; }
ok()    { printf "${GREEN}[provisa]${NC} %s\n" "$*"; }
warn()  { printf "${YELLOW}[provisa]${NC} %s\n" "$*"; }
err()   { printf "${RED}[provisa]${NC} %s\n" "$*" >&2; }
_lc()   { printf '%s' "$1" | tr '[:upper:]' '[:lower:]'; }

# The NixOS check install.sh makes too (is_nixos, nixos_preinstall): one file, carried in the
# AppDir beside the settings it hands out.
# shellcheck source=../nixos/preinstall-check.sh
. "${APPDIR}/nixos/preinstall-check.sh"

# ── Argument parsing ──────────────────────────────────────────────────────────
# Supports non-interactive invocation from Terraform / cloud-init:
#   first-launch.sh --role primary --ram-gb 32 --non-interactive
#   first-launch.sh --role secondary --primary-ip 10.0.0.4 --ram-gb 0 --non-interactive
NON_INTERACTIVE=false
CLI_ROLE=""
CLI_PRIMARY_IP=""
CLI_RAM_GB=""
# --refresh-env: rewrite the systemd EnvironmentFile from the environment this script was
# invoked with, then restart the stack — no image load, no compose restage. AppRun uses it on
# the same-version fast path, because settings that terraform can change without a release
# (the engine cluster's location/mode/zone, REQ-1465) reach the node only through that file.
# Without it a metadata edit is invisible until the next version bump.
REFRESH_ENV=false

while [[ $# -gt 0 ]]; do
  case "$1" in
    --refresh-env)     REFRESH_ENV=true; shift ;;
    --non-interactive) NON_INTERACTIVE=true; shift ;;
    --role)            CLI_ROLE="$2"; shift 2 ;;
    --primary-ip)      CLI_PRIMARY_IP="$2"; shift 2 ;;
    --ram-gb)          CLI_RAM_GB="$2"; shift 2 ;;
    *) shift ;;
  esac
done

# ── Role selection ────────────────────────────────────────────────────────────
ask_role() {
  if [ -n "$CLI_ROLE" ]; then
    case "$CLI_ROLE" in
      primary|secondary|control-plane) ;;
      *) err "Unknown --role ${CLI_ROLE} (primary|secondary|control-plane)."; exit 1 ;;
    esac
    ROLE="$CLI_ROLE"
    ok "Role: ${ROLE} (from --role flag)"
    if [ "$ROLE" = "control-plane" ]; then
      # The control-plane compose's profiles: "control" and "sandbox" both, unless the node is
      # set up for one (a sandbox node: COMPOSE_PROFILES=sandbox; a control plane whose sandbox
      # tier runs on a sandbox node: COMPOSE_PROFILES=control). Every service there names a
      # profile, so a node that named none would start nothing.
      export COMPOSE_PROFILES="${COMPOSE_PROFILES:-control,sandbox}"
      ok "Compose profiles: ${COMPOSE_PROFILES}"
    fi
    return
  fi

  printf "\n${BOLD}Node Role${NC}\n"
  printf "  [1] Primary   — runs all services (API, databases, object store, query engine)\n"
  printf "  [2] Secondary — runs API + query workers only; connects to an existing primary\n"
  printf "\n"

  local choice
  while true; do
    printf "Enter choice [1-2]: "
    read -r choice
    case "$choice" in
      1) ROLE=primary;   break ;;
      2) ROLE=secondary; break ;;
      *) printf "Enter 1 or 2.\n" ;;
    esac
  done
  ok "Role: ${ROLE}"
}

# ── Primary IP (secondary only) ───────────────────────────────────────────────
ask_primary_ip() {
  local ip=""
  if [ -n "$CLI_PRIMARY_IP" ]; then
    ip="$CLI_PRIMARY_IP"
  else
    while true; do
      printf "Primary node IP or hostname: "
      read -r ip
      ip="${ip//[[:space:]]/}"
      [ -n "$ip" ] && break
      printf "Required.\n"
    done
  fi

  # Verify reachability before proceeding
  info "Checking connectivity to ${ip}:8000 ..."
  if curl -fsS --max-time 5 "http://${ip}:8000/health" >/dev/null 2>&1; then
    ok "Primary reachable."
  else
    warn "Could not reach http://${ip}:8000/health — check firewall rules."
    warn "Continuing anyway; services will retry at startup."
  fi

  PRIMARY_IP="$ip"
}

# ── Derive Trino worker count from RAM budget ─────────────────────────────────
_workers_from_budget() {
  local gb="$1"
  if   [ "$gb" -ge 96 ]; then echo 4
  elif [ "$gb" -ge 48 ]; then echo 2
  elif [ "$gb" -ge 24 ]; then echo 1
  else echo 0
  fi
}

ask_ram_budget() {
  local total_gb
  total_gb="$(awk '/MemTotal/ {printf "%d", $2/1024/1024}' /proc/meminfo)"

  # Non-interactive: --ram-gb 0 means use all available RAM
  if [ -n "$CLI_RAM_GB" ]; then
    local budget_gb
    if [ "$CLI_RAM_GB" -eq 0 ]; then
      budget_gb="$total_gb"
    else
      budget_gb="$CLI_RAM_GB"
    fi
    TRINO_WORKERS="$(_workers_from_budget "$budget_gb")"
    ok "RAM budget: ${budget_gb}GB → Trino workers: ${TRINO_WORKERS} (from --ram-gb flag)"
    return
  fi

  printf "\n${BOLD}RAM Budget${NC}\n"
  printf "How much RAM should Provisa use? (host total: %dGB)\n\n" "$total_gb"

  local options=()
  for size in 4 8 16 32 64 128; do
    [ "$size" -le "$total_gb" ] && options+=("${size}GB")
  done
  options+=("All (${total_gb}GB)")

  local i=1
  for opt in "${options[@]}"; do
    printf "  [%d] %s\n" "$i" "$opt"
    i=$((i + 1))
  done
  printf "\n"

  local choice
  while true; do
    printf "Enter choice [1-%d]: " "${#options[@]}"
    read -r choice
    if [[ "$choice" =~ ^[0-9]+$ ]] && [ "$choice" -ge 1 ] && [ "$choice" -le "${#options[@]}" ]; then
      break
    fi
    printf "Invalid choice. Try again.\n"
  done

  local selected="${options[$((choice - 1))]}"
  local budget_gb
  if [[ "$selected" == All* ]]; then
    budget_gb="$total_gb"
  else
    budget_gb="${selected%GB}"
  fi

  TRINO_WORKERS="$(_workers_from_budget "$budget_gb")"
  ok "RAM budget: ${budget_gb}GB → Trino workers: ${TRINO_WORKERS}"
}

# ── Start / attach Docker ─────────────────────────────────────────────────────
start_docker() {
  if [ "$DOCKER_MODE" = system ]; then
    export DOCKER_HOST="unix://${DOCKER_SOCKET}"
    if ! docker info >/dev/null 2>&1; then
      err "System Docker not reachable at ${DOCKER_SOCKET}. Start the docker service and re-run."
      exit 1
    fi
    ok "Using system Docker (${DOCKER_SOCKET})."
    return
  fi

  if [ ! -x "$BUNDLED_ROOTLESS" ]; then
    err "Bundled Docker runtime not found at ${APPDIR}/bin/ — reinstall Provisa."
    exit 1
  fi

  mkdir -p "${PROVISA_HOME}/run" "$BUNDLED_DATA"
  export XDG_RUNTIME_DIR="${PROVISA_HOME}/run"
  export DOCKER_HOST="unix://${BUNDLED_SOCKET}"
  export PATH="${APPDIR}/bin:${PATH}"

  info "Starting bundled Docker runtime..."
  "$BUNDLED_ROOTLESS" \
    --data-root "$BUNDLED_DATA" \
    --host "unix://${BUNDLED_SOCKET}" \
    --pidfile "$BUNDLED_PID" \
    --log-level error \
    >/dev/null 2>&1 &

  local retries=30
  while [ $retries -gt 0 ]; do
    docker info &>/dev/null 2>&1 && break
    sleep 1
    retries=$((retries - 1))
  done
  if [ $retries -eq 0 ]; then
    err "Bundled Docker failed to start within 30 seconds."
    exit 1
  fi
  ok "Docker started."
}

# ── Acquire + load images (slim AppImage ships none — get them on demand) ─────
# The release publishes each core image (registry images + zaychik + provisa app, gzipped
# `docker save` tarballs) as its own asset, an image of 1 GiB or more as numbered parts,
# each under GitHub's 2 GiB per-asset limit, and lists them with their sha256 in
# provisa-core-images-amd64-<version>.sha256 (scripts/ci/package_core_images.sh).
# Discovery, for the manifest and then each asset it lists: local-first (beside the
# AppImage / ~/Downloads / cwd) for airgap, else downloaded from the release.
# A release asset is downloaded through the GitHub REST API, never from its github.com
# release-download address: github.com's edge caches the 302 of that address to the asset's signed
# URL, and release-assets.githubusercontent.com answers a stale entry with HTTP 618 (jwt:expired).
# The asset's API url answers a 302 minted for the request. GITHUB_TOKEN authenticates the API
# requests when it is set; the asset host never receives it (curl drops it on the redirect).
_github_api_curl() {
  if [ -n "${GITHUB_TOKEN:-}" ]; then
    curl -H "Authorization: Bearer ${GITHUB_TOKEN}" "$@"
  else
    curl "$@"
  fi
}

download_release_asset() {
  # $1 repo (<owner>/<name>), $2 tag, $3 asset name, $4 destination file.
  # Every request gives up on a connection not made in 30 s or a transfer under 1 KiB/s for 60 s;
  # curl retries that, a dropped connection and a 5xx, and still fails when they persist.
  local release assets_url listing api_url="" page=1
  release="$(_github_api_curl -fsSL --retry 3 --connect-timeout 30 --speed-limit 1024 --speed-time 60 \
    -H 'Accept: application/vnd.github+json' \
    "https://api.github.com/repos/$1/releases/tags/$2")" || return 1
  assets_url="$(printf '%s\n' "$release" | tr ',' '\n' |
    sed -n -E 's/^[[:space:]]*"assets_url"[[:space:]]*:[[:space:]]*"([^"]+)".*/\1/p')"
  if [ -z "$assets_url" ]; then
    echo "release $2 of $1 names no assets_url" >&2
    return 1
  fi
  while [ -z "$api_url" ]; do
    listing="$(_github_api_curl -fsSL --retry 3 --connect-timeout 30 --speed-limit 1024 --speed-time 60 \
      -H 'Accept: application/vnd.github+json' \
      "${assets_url}?per_page=100&page=${page}")" || return 1
    case "$listing" in
      *'/releases/assets/'*) ;;
      *) break ;;
    esac
    api_url="$(printf '%s\n' "$listing" | tr ',' '\n' | awk -v want="$3" '
      /"url"[[:space:]]*:[[:space:]]*"[^"]*\/releases\/assets\/[0-9]+"/ {
        u = $0; sub(/.*"url"[[:space:]]*:[[:space:]]*"/, "", u); sub(/".*/, "", u); next }
      /"name"[[:space:]]*:/ {
        n = $0; sub(/.*"name"[[:space:]]*:[[:space:]]*"/, "", n); sub(/".*/, "", n)
        if (n == want && u != "" && found == "") found = u }
      END { print found }')"
    page=$((page + 1))
  done
  if [ -z "$api_url" ]; then
    echo "release $2 of $1 has no asset $3" >&2
    return 1
  fi
  _github_api_curl -fL --retry 3 --retry-delay 5 --connect-timeout 30 --speed-limit 1024 --speed-time 60 \
    -H 'Accept: application/octet-stream' \
    -o "$4" "$api_url"
}

_find_core_asset() {
  # $1 release asset name, $2 the AppImage's directory, $3 the download directory. Prints the path
  # of the asset: beside the AppImage, in ~/Downloads or in the cwd (airgap), else downloaded
  # from the release into $3. Fails when it is in none and cannot be downloaded.
  local cand
  for cand in "$2/$1" "${HOME}/Downloads/$1" "${PWD}/$1"; do
    [ -f "$cand" ] && { printf '%s\n' "$cand"; return 0; }
  done
  [ -n "$PROVISA_VERSION" ] || return 1
  mkdir -p "$3"
  info "Downloading $1..." >&2
  download_release_asset simpleishard-llc/provisa "$PROVISA_VERSION" "$1" "$3/$1" >&2 || return 1
  printf '%s\n' "$3/$1"
}

_assemble_core_images() {
  # $1 the staging dir, $2 the AppImage's directory. Writes each core image's tarball
  # (<name>.tar.gz) into $1 from the assets the manifest lists, each checked against its sha256.
  local staged="$1" appdir_parent="$2"
  local manifest="provisa-core-images-amd64-${PROVISA_VERSION}.sha256"
  local dl="${PROVISA_HOME}/core-images-download"
  local manifest_src="" sum asset file name
  rm -rf "$dl"
  manifest_src="$(_find_core_asset "$manifest" "$appdir_parent" "$dl")" || {
    err "Core images not found. Place ${manifest} and the assets it lists beside the AppImage (airgap) or connect to the network, then re-run."
    exit 1
  }
  info "Assembling core images..."
  rm -f "${staged}"/*.tar.gz
  while read -r sum asset; do
    file="$(_find_core_asset "$asset" "$appdir_parent" "$dl")" || {
      err "Core image asset ${asset} (listed in ${manifest}) not found. Place it beside the AppImage (airgap) or connect to the network, then re-run."
      exit 1
    }
    if ! printf '%s  %s\n' "$sum" "$file" | sha256sum -c --quiet - >/dev/null; then
      err "Core image asset ${file} does not match its sha256 in ${manifest}. Remove it and re-run."
      exit 1
    fi
    # provisa-core-image-<name>-amd64-<version>.tar.gz[.partN] -> <name>.tar.gz; parts are
    # listed in order, so appending them rebuilds the image's tarball.
    name="${asset#provisa-core-image-}"
    name="${name%-amd64-"${PROVISA_VERSION}".tar.gz*}"
    cat "$file" >> "${staged}/${name}.tar.gz"
  done < "$manifest_src"
  rm -rf "$dl"
}

load_images() {
  local staged="${PROVISA_HOME}/images"
  local marker="${staged}/.version"
  mkdir -p "$staged"

  # Re-extract when staging is empty OR holds a different version's tarballs. A reset
  # that bumps PROVISA_VERSION must replace the airgap images, not reload the stale
  # ones already sitting here (the tarball names are version-independent, so a plain
  # presence check would silently load the old build forever).
  local staged_version=""; [ -f "$marker" ] && staged_version="$(cat "$marker")"
  if ! ls "${staged}"/*.tar.gz >/dev/null 2>&1 || [ "$staged_version" != "$PROVISA_VERSION" ]; then
    local appdir_parent cand
    appdir_parent="$(dirname "$APPDIR")"
    _assemble_core_images "$staged" "$appdir_parent"
    # The Trino engine ships as its own release asset — bundled it pushed the zip past
    # GitHub's 2 GiB per-asset limit. It is an outer tar.gz wrapping the docker-save
    # tarball; extracting drops trino-481.tar.gz into the same staging dir the image
    # loop below already loads from.
    local trino="provisa-trino-image-amd64-${PROVISA_VERSION}.tar.gz"
    local trino_src=""
    # The control plane runs no Trino at all — every engine is a pod on the GKE
    # cluster (REQ-1451). Downloading a 1.5 GiB engine image it will never start
    # would also make a missing asset fatal for a node that does not need it.
    if [ "$ROLE" = "control-plane" ]; then
      trino=""
    fi
    if [ -n "$trino" ]; then
      for cand in "${appdir_parent}/${trino}" "${HOME}/Downloads/${trino}" "${PWD}/${trino}"; do
        [ -f "$cand" ] && { trino_src="$cand"; break; }
      done
      if [ -z "$trino_src" ] && [ -n "$PROVISA_VERSION" ]; then
        info "Downloading Trino engine image (${trino})..."
        if download_release_asset simpleishard-llc/provisa "$PROVISA_VERSION" "$trino" "${PROVISA_HOME}/${trino}"; then
          trino_src="${PROVISA_HOME}/${trino}"
        fi
      fi
      if [ -z "$trino_src" ]; then
        err "Trino engine image not found. Place ${trino} beside the AppImage (airgap) or connect to the network, then re-run."
        exit 1
      fi
      tar -xzf "$trino_src" -C "$staged"
      [ "$trino_src" = "${PROVISA_HOME}/${trino}" ] && rm -f "$trino_src"
    fi
    printf '%s' "$PROVISA_VERSION" > "$marker"
  fi

  # Secondary nodes skip database/store images — they don't run them. The control
  # plane keeps redis/minio (it runs both) but never postgres — Cloud SQL holds the
  # control plane — and never Trino, which is the cluster's (REQ-1451).
  local skip_pattern=""
  [ "$ROLE" = "secondary" ] && skip_pattern="postgres|pgbouncer|minio|redis"
  [ "$ROLE" = "control-plane" ] && skip_pattern="postgres|pgbouncer|trino"

  local count=0
  for tar_file in "${staged}"/*.tar.gz; do
    [ -f "$tar_file" ] || continue
    local name; name="$(basename "$tar_file")"
    if [ -n "$skip_pattern" ] && echo "$name" | grep -qE "$skip_pattern"; then
      continue
    fi
    info "  Loading: ${name}"
    gunzip -c "$tar_file" | docker load
    count=$((count + 1))
  done
  ok "Loaded ${count} images."
}

# ── Stage compose out of the AppImage into a persistent, writable location ─────
# The AppImage self-mounts at /tmp/.mount_ProvisXXXX — read-only AND ephemeral
# (the mount vanishes when this first-launch process exits, and its path changes
# every launch). But `provisa start` runs later under systemd, long after the
# AppImage is gone, and resolves compose files from project_dir. Recording the
# mount path there leaves the daemon with a dangling directory. It is also
# read-only, so load_trino_plugins cannot extract into compose/trino/plugins.
# Copy the whole compose tree into ${PROVISA_HOME}/compose once and repoint
# COMPOSE_DIR at it: plugin extraction, project_dir, and the systemd service all
# then reference a stable path that outlives the AppImage.
stage_compose() {
  local dest="${PROVISA_HOME}/compose"
  info "Staging compose files to ${dest}..."
  mkdir -p "$dest"
  cp -a "${COMPOSE_DIR}/." "$dest/"
  COMPOSE_DIR="$dest"
  ok "Compose staged to ${COMPOSE_DIR}."
}

# ── Acquire Trino custom-connector plugins ────────────────────────────────────
# The slim AppImage ships compose/trino WITHOUT plugins/ (build-appimage.sh excludes
# it to stay under GitHub's 2 GB asset limit). The custom connectors (trino-file,
# trino-sharepoint, trino-splunk, …) ride the separate release asset
# provisa-trino-plugins-<version>.tar.gz. docker-compose.core.yml bind-mounts
# ./trino/plugins/<name> into /usr/lib/trino/plugin/<name>; without the jars Docker
# auto-creates an EMPTY source dir and Trino aborts on startup ("No service providers
# of type io.trino.spi.Plugin"). Extract the tarball into compose/trino/plugins/ so
# every mount resolves. Discovery mirrors load_images: local-first for airgap, else
# download from the pinned release.
load_trino_plugins() {
  # The control plane runs no Trino; the connector plugins are baked into the engine
  # image the cluster pulls (docker/trino-engine.Dockerfile), not mounted here.
  if [ "$ROLE" = "control-plane" ]; then
    ok "Control plane runs no Trino — plugins are baked into the engine image."
    return
  fi
  local dest="${COMPOSE_DIR}/trino/plugins"
  # Idempotent: the AppImage never ships this dir, so its presence means a prior run
  # already extracted the plugins.
  if ls "${dest}/trino-file/"*.jar >/dev/null 2>&1; then
    ok "Trino plugins already present."
    return
  fi
  mkdir -p "$dest"

  local tarball="provisa-trino-plugins-${PROVISA_VERSION}.tar.gz"
  local src="" cand appdir_parent
  appdir_parent="$(dirname "$APPDIR")"
  for cand in "${appdir_parent}/${tarball}" "${HOME}/Downloads/${tarball}" "${PWD}/${tarball}"; do
    [ -f "$cand" ] && { src="$cand"; break; }
  done
  if [ -z "$src" ] && [ -n "$PROVISA_VERSION" ]; then
    info "Downloading Trino plugins (${tarball})..."
    if download_release_asset simpleishard-llc/provisa "$PROVISA_VERSION" "$tarball" "${PROVISA_HOME}/${tarball}"; then
      src="${PROVISA_HOME}/${tarball}"
    fi
  fi
  if [ -z "$src" ]; then
    err "Trino plugins not found. Place ${tarball} beside the AppImage (airgap) or connect to the network, then re-run."
    exit 1
  fi
  info "Extracting Trino plugins..."
  tar -xzf "$src" -C "$dest"
  [ "$src" = "${PROVISA_HOME}/${tarball}" ] && rm -f "$src"
  ok "Trino plugins installed to ${dest}."
}

# ── Protocol overlay (opt-in wire protocols) ──────────────────────────────────
# docker-compose.app.yml publishes only the always-on ports (API 8000, UI 3000,
# Flight 8815). The opt-in wire protocols — pgwire, Bolt, MCP, gRPC — are gated by
# env vars the cloud/VM startup exports (PROVISA_PGWIRE_PORT, PROVISA_BOLT_PORT,
# PROVISA_MCP_PORT, GRPC_PORT). The app image never publishes those container ports
# on its own, so emit an extension overlay that publishes each enabled port and
# passes the listener env through. scripts/provisa auto-includes every
# ~/.provisa/extensions/*/docker-compose.*.yml, so `provisa start` picks it up.
# app_startup binds each listener on 0.0.0.0:<port> inside the container, so the
# host:container mapping is 1:1.
write_protocol_overlay() {
  local dir="${PROVISA_HOME}/extensions/protocols"
  local file="${dir}/docker-compose.protocols.yml"
  local ports="" env=""
  # $1 host/container port, $2 env var name (its value is the port)
  _proto() {
    ports="${ports}      - \"${1}:${1}\""$'\n'
    env="${env}      ${2}: \"${1}\""$'\n'
  }
  [ "${PROVISA_PGWIRE_PORT:-0}" != 0 ] && _proto "$PROVISA_PGWIRE_PORT" PROVISA_PGWIRE_PORT
  [ "${PROVISA_BOLT_PORT:-0}" != 0 ] && _proto "$PROVISA_BOLT_PORT" PROVISA_BOLT_PORT
  [ "${GRPC_PORT:-0}" != 0 ] && _proto "$GRPC_PORT" GRPC_PORT
  if [ "${PROVISA_MCP_PORT:-0}" != 0 ]; then
    _proto "$PROVISA_MCP_PORT" PROVISA_MCP_PORT
    # MCP must bind 0.0.0.0 to be reachable from outside the container; role picks
    # the query identity (defaults set by the deploy env).
    env="${env}      PROVISA_MCP_HOST: \"0.0.0.0\""$'\n'
    env="${env}      PROVISA_MCP_ROLE: \"${PROVISA_MCP_ROLE:-org_admin}\""$'\n'
  fi

  if [ -z "$ports" ]; then
    rm -f "$file" 2>/dev/null || true
    return
  fi

  mkdir -p "$dir"
  {
    printf '# Auto-generated by first-launch.sh — opt-in wire protocols.\n'
    printf 'services:\n  provisa:\n    ports:\n%s    environment:\n%s' "$ports" "$env"
  } > "$file"
  ok "Protocol overlay written: ${file}"
}

# ── Demo overlay (Docker tier) ────────────────────────────────────────────────
# The app container runs `uvicorn main:app` and loads the config PROVISA_CONFIG points
# at (app.py). The base compose points it at the wizard skeleton, so an unmodified deploy
# comes up in the first-run setup wizard. A demo deploy must instead load the complete,
# pre-federated demo config baked into the image.
# Mirror native launch f7289d27: export PROVISA_CONFIG (the baked demo config),
# PROVISA_DEMO=1 (guided tour + wizard suppression), and PROVISA_DEMO_DIR (the baked
# SQLite sample data the demo config resolves ${env:PROVISA_DEMO_DIR} against). Paths
# live under /app/config, which no compose bind-mount shadows. scripts/provisa
# auto-includes every ~/.provisa/extensions/*/docker-compose.*.yml, so `provisa start`
# picks this up alongside the protocol overlay.
write_demo_overlay() {
  local dir="${PROVISA_HOME}/extensions/demo"
  local file="${dir}/docker-compose.demo.yml"

  # Every node in the cluster must load the identical config — app.py loads config from
  # the local file PROVISA_CONFIG points at and early-returns when that file is absent
  # (app.py:318-320), so a fileless secondary builds no schemas and drops into the setup
  # wizard. There is no runtime "pull shared config from the primary's PostgreSQL" path in
  # the code today. The demo config is static and baked identically into every image, so
  # pinning all roles to the same baked file keeps the whole cluster consistent.
  if [ "$(_lc "${INSTALL_DEMO:-n}")" != "y" ]; then
    rm -f "$file" 2>/dev/null || true
    return
  fi

  mkdir -p "$dir"
  cat > "$file" <<'YAML'
# Auto-generated by first-launch.sh — demo deploy (loads the baked demo config,
# suppresses the first-run setup wizard).
services:
  provisa:
    environment:
      PROVISA_CONFIG: "/app/config/provisa-install.yaml"
      PROVISA_DEMO: "1"
      PROVISA_DEMO_DIR: "/app/config/demo/files"
      # The demo's grpc-kind commands (enrich_grpc_set, random_grpc_set) default their target to
      # localhost:50071 — correct for a native run, wrong inside compose, where the demo server
      # is its own service. Point them at it.
      DEMO_GRPC_TARGET: "grpc-demo:50071"
    # Provisa introspects graphql-demo once at boot (app_startup._auto_register_graphql_demo) and
    # loads petstore-mock's OpenAPI spec once: it starts only after each mock answers.
    depends_on:
      petstore-mock:
        condition: service_healthy
      graphql-demo:
        condition: service_healthy
      grpc-demo:
        condition: service_healthy
  # The demo config registers an OpenAPI source at http://petstore-mock:8080/api/v3 and a
  # GraphQL source at http://graphql-demo:4000/graphql (config/provisa-install.yaml:278-300).
  # A demo deploy that ships neither leaves those sources unresolvable, so both mocks run as
  # first-class services. They use the provisa image — their deps (starlette, uvicorn,
  # strawberry) are already installed there and the sources are baked at
  # /app/config/demo/servers — so no extra image is pulled or built.
  petstore-mock:
    image: provisa/provisa:local
    restart: unless-stopped
    working_dir: /app/config/demo/servers/petstore
    command: ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8080"]
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://localhost:8080/api/v3/pet/findByStatus?status=available', timeout=3)"]
      interval: 5s
      timeout: 5s
      retries: 12
      start_period: 20s
      start_interval: 1s
  graphql-demo:
    image: provisa/provisa:local
    restart: unless-stopped
    working_dir: /app/config/demo/servers/graphql
    command: ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "4000"]
    # The request Provisa's registration makes: an introspection POST.
    healthcheck:
      test: ["CMD", "python", "-c", "import json, urllib.request; urllib.request.urlopen(urllib.request.Request('http://localhost:4000/graphql', data=json.dumps({'query': '{ __schema { queryType { name } } }'}).encode(), headers={'Content-Type': 'application/json'}), timeout=3)"]
      interval: 5s
      timeout: 5s
      retries: 12
      start_period: 20s
      start_interval: 1s
  grpc-demo:
    image: provisa/provisa:local
    restart: unless-stopped
    working_dir: /app/config/demo/servers/grpc
    command: ["python", "server.py"]
    # gRPC has no HTTP health endpoint; the port accepting a connection is the answer.
    healthcheck:
      test: ["CMD", "python", "-c", "import socket; socket.create_connection(('localhost', 50071), timeout=3).close()"]
      interval: 5s
      timeout: 5s
      retries: 12
      start_period: 20s
      start_interval: 1s
YAML
  ok "Demo overlay written: ${file}"
}

# ── TLS certificates (all protocol endpoints, REQ-1226) ───────────────────────
# Every Provisa protocol listener — API, UI, pgwire, Bolt, Flight, gRPC, MCP — is
# served over TLS. When the operator supplies a pair via PROVISA_TLS_CERT/KEY,
# adopt it; otherwise generate a self-signed pair. Certs live under
# ${PROVISA_HOME}/certs (persisted across restarts) and are bind-mounted read-only
# into the app containers at /app/certs. app_startup's _resolve_tls falls back to
# PROVISA_TLS_CERT/KEY for every wire protocol, so one node cert covers them all.
CERT_DIR="${PROVISA_HOME}/certs"
CERT_HOST="${CERT_DIR}/provisa.crt"
KEY_HOST="${CERT_DIR}/provisa.key"
ensure_tls_certs() {
  mkdir -p "$CERT_DIR"
  chmod 700 "$CERT_DIR"
  # Operator-supplied pair wins — copy into the canonical mount dir so the
  # container path is uniform regardless of source.
  if [ -n "${PROVISA_TLS_CERT:-}" ] && [ -n "${PROVISA_TLS_KEY:-}" ]; then
    if [ ! -f "${PROVISA_TLS_CERT}" ] || [ ! -f "${PROVISA_TLS_KEY}" ]; then
      err "PROVISA_TLS_CERT/PROVISA_TLS_KEY set but the referenced files are missing."
      exit 1
    fi
    cp "$PROVISA_TLS_CERT" "$CERT_HOST"
    cp "$PROVISA_TLS_KEY" "$KEY_HOST"
    chmod 600 "$KEY_HOST"
    ok "TLS certificate installed from PROVISA_TLS_CERT/KEY."
    return
  fi
  # Idempotent: reuse an existing generated pair (survives restarts / re-runs).
  if [ -f "$CERT_HOST" ] && [ -f "$KEY_HOST" ]; then
    ok "TLS certificate already present at ${CERT_HOST}."
    return
  fi
  if ! command -v openssl >/dev/null 2>&1; then
    err "openssl not found — cannot generate a TLS certificate. Install openssl or supply PROVISA_TLS_CERT/KEY."
    exit 1
  fi
  local cn ip_san=""
  cn="$(hostname -I 2>/dev/null | awk '{print $1}')"
  cn="${cn:-localhost}"
  # A secondary knows the primary's address; add it as a SAN so a client that
  # reaches this node via the primary hostname/IP still validates.
  [ -n "$PRIMARY_IP" ] && [[ "$PRIMARY_IP" =~ ^[0-9]+(\.[0-9]+){3}$ ]] && ip_san=",IP:${PRIMARY_IP}"
  local san
  if [[ "$cn" =~ ^[0-9]+(\.[0-9]+){3}$ ]]; then
    san="DNS:localhost,DNS:primary.provisa.internal,IP:127.0.0.1,IP:${cn}${ip_san}"
  else
    san="DNS:localhost,DNS:primary.provisa.internal,DNS:${cn},IP:127.0.0.1${ip_san}"
  fi
  info "Generating self-signed TLS certificate (CN=${cn})..."
  openssl req -x509 -newkey rsa:2048 -nodes -days 3650 \
    -keyout "$KEY_HOST" -out "$CERT_HOST" \
    -subj "/CN=${cn}" -addext "subjectAltName=${san}"
  chmod 600 "$KEY_HOST"
  ok "TLS certificate generated at ${CERT_HOST}."
}

# ── Node overlay: TLS + cluster role (primary) ────────────────────────────────
# The primary runs the full core+app stack; this additive overlay serves the API
# and UI over TLS (uvicorn --ssl-*), mounts the node cert, and pins PROVISA_ROLE.
# scripts/provisa auto-includes ~/.provisa/extensions/*/docker-compose.*.yml.
# The secondary is NOT an overlay — it needs a different service SET (no local
# postgres/redis/minio/trino), which compose cannot express by merging onto app.yml
# because depends_on unions rather than removes; write_secondary_compose emits a
# standalone base instead.
write_node_overlay() {
  local dir="${PROVISA_HOME}/extensions/node"
  local file="${dir}/docker-compose.node.yml"
  if [ "$ROLE" != "primary" ]; then
    rm -f "$file" 2>/dev/null || true
    return
  fi
  mkdir -p "$dir"
  cat > "$file" <<YAML
# Auto-generated by first-launch.sh — REQ-1226: TLS on every endpoint + cluster role.
services:
  provisa:
    command: ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--ssl-certfile", "/app/certs/provisa.crt", "--ssl-keyfile", "/app/certs/provisa.key", "--timeout-keep-alive", "620", "--timeout-graceful-shutdown", "10"]
    volumes:
      - ${CERT_DIR}:/app/certs:ro
    environment:
      PROVISA_ROLE: "primary"
      PROVISA_TLS_CERT: "/app/certs/provisa.crt"
      PROVISA_TLS_KEY: "/app/certs/provisa.key"
      PROVISA_MCP_TLS: "1"
      # REQ-1266: forward the IdP selection + Firebase backend vars into the API
      # container so setup_router._auto_configure_idp wires the provider. Interpolated
      # (not baked) so the secret service-account key stays in the 600 systemd env_file
      # (${PROVISA_HOME}/provisa.env) that \`provisa start\` runs under.
      PROVISA_IDP: "\${PROVISA_IDP:-}"
      FIREBASE_PROJECT_ID: "\${FIREBASE_PROJECT_ID:-}"
      FIREBASE_SERVICE_ACCOUNT_KEY: "\${FIREBASE_SERVICE_ACCOUNT_KEY:-}"
      # REQ-125: break-glass superuser. The auth.superuser block written by
      # _auto_configure_idp resolves these by \${env:...}, so they must be in the container.
      PROVISA_SUPERUSER_USERNAME: "\${PROVISA_SUPERUSER_USERNAME:-}"
      PROVISA_SUPERUSER_PASSWORD: "\${PROVISA_SUPERUSER_PASSWORD:-}"
      # REQ-1266: multitenant onboarding gate. setup_router._auto_configure_idp reads
      # PROVISA_MULTITENANCY at first config to promote the deployment from single-admin
      # bootstrap to invite-based multi-org. Absent/empty (enterprise default) keeps the
      # single-administrator REQ-1266 mode. Interpolated from the 600 systemd env_file.
      PROVISA_MULTITENANCY: "\${PROVISA_MULTITENANCY:-}"
      # REQ-1296: the bootstrap org id, written as root into the env_file by write_env_file.
      ORG_ID: "\${ORG_ID:-}"
      # REQ-1276: the base domain org subdomains live under. The API reads an org from a Host
      # only under it (provisa/security/sni.py); unset, no host names an org.
      VITE_ORG_BASE_DOMAIN: "\${VITE_ORG_BASE_DOMAIN:-}"
      # REQ-2135: the deployment's public address; each org's subject IRIs start with it
      # addressed to the org's own host (provisa/gql/iri.py). Unset, IRIs are refused.
      PROVISA_PUBLIC_URL: "\${PROVISA_PUBLIC_URL:-}"
      # REQ-972..979: the deployment's federation-engine selection. resolve_deployment writes
      # it to config.yaml (\`engine:\`) for the node tier, but the API process selects its engine
      # from \$PROVISA_ENGINE / \$PROVISA_ENGINE_URL / \$PROVISA_MATERIALIZE_URL
      # (federation/engine.py:build_engine, configured_engine_url, configured_materialize_url) —
      # unforwarded, a Trino deployment booted the shipped provisa-install.yaml default (duckdb).
      # Empty (enterprise zero-config) leaves the persisted federation_engine field in charge.
      PROVISA_ENGINE: "\${PROVISA_ENGINE:-}"
      PROVISA_ENGINE_URL: "\${PROVISA_ENGINE_URL:-}"
      PROVISA_MATERIALIZE_URL: "\${PROVISA_MATERIALIZE_URL:-}"
      # REQ-1330: outbound-mail provider selection for the EmailSender port. The
      # provisa-install.yaml mail: section interpolates these; the Resend key stays
      # in the 600 systemd env_file. Empty (enterprise default) leaves the SMTP
      # adapter unconfigured — the multitenancy gate stops sending anyway.
      PROVISA_MAIL_PROVIDER: "\${PROVISA_MAIL_PROVIDER:-}"
      PROVISA_EMAIL_API_KEY: "\${PROVISA_EMAIL_API_KEY:-}"
      PROVISA_MAIL_FROM: "\${PROVISA_MAIL_FROM:-}"
      PROVISA_MAIL_BASE_URL: "\${PROVISA_MAIL_BASE_URL:-}"
  provisa-ui:
    command: ["uvicorn", "provisa.ui_server:app", "--host", "0.0.0.0", "--port", "3000", "--ssl-certfile", "/app/certs/provisa.crt", "--ssl-keyfile", "/app/certs/provisa.key", "--timeout-keep-alive", "620"]
    volumes:
      - ${CERT_DIR}:/app/certs:ro
    environment:
      # REQ-1226: the API now serves TLS on 8000, so the UI's reverse-proxy hop
      # must use https — a plaintext http:// hop to a TLS port dies with ReadError.
      PROVISA_API_URL: "https://provisa:8000"
      # REQ-1266: the SPA's Firebase web config (public client keys) — ui_server
      # serves these at /firebase-config.js so the login page's Google sign-in works.
      VITE_FIREBASE_API_KEY: "\${VITE_FIREBASE_API_KEY:-}"
      VITE_FIREBASE_AUTH_DOMAIN: "\${VITE_FIREBASE_AUTH_DOMAIN:-}"
      VITE_FIREBASE_PROJECT_ID: "\${VITE_FIREBASE_PROJECT_ID:-}"
YAML
  ok "Node overlay written: ${file}"
}

# ── Secondary base compose (standalone) ───────────────────────────────────────
# A secondary runs ONLY the app tier (provisa API/UI + its in-process protocol
# listeners) and shares the primary's control plane and query engine. It does not
# run postgres/redis/minio/trino — those are primary singletons reached over the
# intra-cluster network. Every control-plane and store endpoint is repointed at the
# primary so the node joins the SAME shared schema (single-writer invariant: the
# app.py guard already forces load_config replace=OFF off the primary). This is a
# base, not an overlay — scripts/provisa selects it in place of core+app for a
# secondary because compose cannot remove app.yml's depends_on by merging.
write_secondary_compose() {
  local file="${PROVISA_HOME}/compose-secondary.yml"
  if [ "$ROLE" != "secondary" ]; then
    rm -f "$file" 2>/dev/null || true
    return
  fi
  # The primary's PG/Redis/MinIO credentials are the deployment's own (terraform's random_password,
  # in provisa.env on every node); compose reads them from the environment when the node starts.
  cat > "$file" <<YAML
# Auto-generated by first-launch.sh — secondary node (app tier only).
# Control plane (PostgreSQL), cache (Redis), object store (MinIO) and query engine
# (Trino coordinator) all live on the primary; this node connects to them over the
# intra-cluster network at ${PRIMARY_IP}. REQ-1226: all endpoints served over TLS.
services:
  provisa:
    restart: unless-stopped
    image: provisa/provisa:local
    command: ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--ssl-certfile", "/app/certs/provisa.crt", "--ssl-keyfile", "/app/certs/provisa.key", "--timeout-keep-alive", "620", "--timeout-graceful-shutdown", "10"]
    ports:
      - "8000:8000"
      - "8815:8815"
    volumes:
      - ${CERT_DIR}:/app/certs:ro
    environment:
      PROVISA_ROLE: "secondary"
      # REQ-1276: the base domain org subdomains live under. The API reads an org from a Host
      # only under it (provisa/security/sni.py); unset, no host names an org.
      VITE_ORG_BASE_DOMAIN: "\${VITE_ORG_BASE_DOMAIN:-}"
      # REQ-2135: the deployment's public address; each org's subject IRIs start with it
      # addressed to the org's own host (provisa/gql/iri.py). Unset, IRIs are refused.
      PROVISA_PUBLIC_URL: "\${PROVISA_PUBLIC_URL:-}"
      PROVISA_TLS_CERT: "/app/certs/provisa.crt"
      PROVISA_TLS_KEY: "/app/certs/provisa.key"
      PROVISA_MCP_TLS: "1"
      PG_HOST: "${PRIMARY_IP}"
      PG_PORT: "5432"
      PG_DATABASE: "provisa"
      PG_USER: "provisa"
      PG_PASSWORD: "\${PROVISA_PG_PASSWORD:?the primary's database password}"
      TENANT_DATABASE_URL: "postgresql+psycopg://provisa:\${PROVISA_PG_PASSWORD:?the primary's database password}@${PRIMARY_IP}:5432/provisa"
      PLATFORM_DATABASE_URL: "postgresql+psycopg://provisa:\${PROVISA_PG_PASSWORD:?the primary's database password}@${PRIMARY_IP}:5432/provisa"
      REDIS_URL: "redis://:\${PROVISA_REDIS_PASSWORD:?the primary's Redis password}@${PRIMARY_IP}:6379"
      TRINO_HOST: "${PRIMARY_IP}"
      TRINO_PORT: "8080"
      # Arrow Flight SQL proxy — a primary singleton, like Trino itself
      # (trino_lifecycle.connect_infra reads ZAYCHIK_HOST/ZAYCHIK_PORT).
      ZAYCHIK_HOST: "${PRIMARY_IP}"
      ZAYCHIK_PORT: "8480"
      FLIGHT_PORT: "8815"
      PROVISA_OTEL_S3_ENDPOINT: "http://${PRIMARY_IP}:9000"
      PROVISA_OTEL_S3_ACCESS_KEY: provisa
      PROVISA_OTEL_S3_SECRET_KEY: "\${PROVISA_MINIO_ROOT_PASSWORD:?the primary's MinIO root password}"
      # REQ-1266: forward the IdP selection + Firebase backend vars into the API
      # container (the secondary auto-configures the same provider as the primary).
      PROVISA_IDP: "\${PROVISA_IDP:-}"
      FIREBASE_PROJECT_ID: "\${FIREBASE_PROJECT_ID:-}"
      FIREBASE_SERVICE_ACCOUNT_KEY: "\${FIREBASE_SERVICE_ACCOUNT_KEY:-}"
      # REQ-125: break-glass superuser. The auth.superuser block written by
      # _auto_configure_idp resolves these by \${env:...}, so they must be in the container.
      PROVISA_SUPERUSER_USERNAME: "\${PROVISA_SUPERUSER_USERNAME:-}"
      PROVISA_SUPERUSER_PASSWORD: "\${PROVISA_SUPERUSER_PASSWORD:-}"
  provisa-ui:
    restart: unless-stopped
    image: provisa/provisa:local
    command: ["uvicorn", "provisa.ui_server:app", "--host", "0.0.0.0", "--port", "3000", "--ssl-certfile", "/app/certs/provisa.crt", "--ssl-keyfile", "/app/certs/provisa.key", "--timeout-keep-alive", "620"]
    ports:
      # Publish on the deployment's UI port (scripts/provisa exports UI_PORT from
      # config.yaml ui_port), matching the primary's ${UI_PORT}:3000. Cloud sets
      # ui_port: 443 and the shared TCP LB forwards ALL ports to every node, so a
      # secondary that only bound :3000 refuses the LB's :443 traffic (the browser
      # sees ERR_CONNECTION_REFUSED on round-robined asset requests).
      - "\${UI_PORT:-3000}:3000"
    volumes:
      - ${CERT_DIR}:/app/certs:ro
    environment:
      # REQ-1226: the API now serves TLS on 8000, so the UI's reverse-proxy hop
      # must use https — a plaintext http:// hop to a TLS port dies with ReadError.
      PROVISA_API_URL: "https://provisa:8000"
      # REQ-1266: the SPA's Firebase web config (public client keys), served at
      # /firebase-config.js so the login page's Google sign-in works.
      VITE_FIREBASE_API_KEY: "\${VITE_FIREBASE_API_KEY:-}"
      VITE_FIREBASE_AUTH_DOMAIN: "\${VITE_FIREBASE_AUTH_DOMAIN:-}"
      VITE_FIREBASE_PROJECT_ID: "\${VITE_FIREBASE_PROJECT_ID:-}"
    depends_on:
      - provisa
YAML
  ok "Secondary base compose written: ${file}"
}

# ── Control-plane base compose (standalone) ───────────────────────────────────
# The hosted SaaS role (REQ-1451). It runs the app tier plus the two stateful
# singletons that stay on this VM (redis, minio) and the Flight proxy, and NOTHING
# of the query engine: every coordinator is a pod on the GKE cluster, dialed by
# name through the cluster's VPC-scoped Cloud DNS domain. The control-plane
# database is Cloud SQL, reached over the PSA-peered VPC, so postgres and pgbouncer
# are absent too.
#
# Standalone rather than an overlay for the same reason as the secondary: compose
# unions depends_on rather than removing it, so app.yml's `trino: service_healthy`
# would survive any overlay and hold the app down forever on a node that has no
# trino service at all.
# Rendered where $1 says by scripts/deploy-cloud.sh (push_compose): the configs a deploy pushes name
# what this file sets, and this script runs only when a release changes.
write_control_plane_compose() {
  local file="${1:-${PROVISA_HOME}/compose-control-plane.yml}"
  if [ "$ROLE" != "control-plane" ]; then
    rm -f "$file" 2>/dev/null || true
    return
  fi
  # Every ${...} below is escaped: these resolve at `provisa start` from the 600
  # systemd env_file, not here. CONFIG_DB_* names Cloud SQL and is required (`:?`)
  # rather than defaulted — a control plane that silently fell back to a local
  # postgres would come up healthy against the wrong data plane, which is the failure
  # nothing catches. The engine is not named here at all: it is a shard pod the
  # control plane resolves through the Kubernetes API on each wake (REQ-1448).
  cat > "$file" <<YAML
# Auto-generated by first-launch.sh — control-plane node (REQ-1451).
# Control plane (PostgreSQL) is Cloud SQL; every query engine is a pod on the GKE
# engine cluster. This node runs the API, the UI, redis, minio and the Flight proxy.
services:
  provisa:
    # Profiles (COMPOSE_PROFILES in provisa.env): "control" is the control plane -- the API, the
    # UI, redis and minio -- and "sandbox" the sandbox tier. A node runs both; a sandbox node
    # (the sandbox tier on a VM of its own) runs "sandbox" alone, and reaches the control plane's
    # database, redis and minio at the hosts CONFIG_DB_HOST, PROVISA_REDIS_HOST and
    # PROVISA_MINIO_HOST name -- the compose services, unless set.
    profiles: ["control"]
    restart: unless-stopped
    image: provisa/provisa:local
    command: ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--ssl-certfile", "/app/certs/provisa.crt", "--ssl-keyfile", "/app/certs/provisa.key", "--timeout-keep-alive", "620", "--timeout-graceful-shutdown", "10"]
    ports:
      - "8000:8000"
      - "8815:8815"
    volumes:
      - ${CERT_DIR}:/app/certs:ro
    environment: &provisa_env
      PROVISA_ROLE: "control-plane"
      # The config the app loads (REQ-528). It has no default in code, and the image bakes no
      # config/provisa.yaml, so a container without this boots into a startup error. REQ-2387:
      # without the demo this role loads the control-plane base -- the shared base
      # (provisa-install-base.yaml) without its sample PostgreSQL source, whose source login this
      # node never sets (its database is Cloud SQL, the platform's control plane). A demo
      # install's overlay overrides it with the pre-federated demo config.
      PROVISA_CONFIG: "/app/config/provisa-control-plane-base.yaml"
      PROVISA_TLS_CERT: "/app/certs/provisa.crt"
      PROVISA_TLS_KEY: "/app/certs/provisa.key"
      PROVISA_MCP_TLS: "1"
      PROVISA_MULTITENANCY: "\${PROVISA_MULTITENANCY:?the SaaS control plane is multitenant}"
      # REQ-1276: the base domain org subdomains live under. The API reads an org from a Host
      # only under it (provisa/security/sni.py); unset, no host names an org.
      VITE_ORG_BASE_DOMAIN: "\${VITE_ORG_BASE_DOMAIN:-}"
      # REQ-2135: the deployment's public address; each org's subject IRIs start with it
      # addressed to the org's own host (provisa/gql/iri.py). Unset, IRIs are refused.
      PROVISA_PUBLIC_URL: "\${PROVISA_PUBLIC_URL:-}"
      # Cloud SQL over the PSA-peered VPC.
      PG_HOST: "\${CONFIG_DB_HOST:?Cloud SQL private IP}"
      PG_PORT: "\${CONFIG_DB_PORT:-5432}"
      PG_DATABASE: "\${CONFIG_DB_NAME:-provisa}"
      PG_USER: "\${CONFIG_DB_USER:-provisa}"
      PG_PASSWORD: "\${CONFIG_DB_PASSWORD:?Cloud SQL password}"
      TENANT_DATABASE_URL: "postgresql+psycopg://\${CONFIG_DB_USER:-provisa}:\${CONFIG_DB_PASSWORD}@\${CONFIG_DB_HOST}:\${CONFIG_DB_PORT:-5432}/\${CONFIG_DB_NAME:-provisa}"
      PLATFORM_DATABASE_URL: "postgresql+psycopg://\${CONFIG_DB_USER:-provisa}:\${CONFIG_DB_PASSWORD}@\${CONFIG_DB_HOST}:\${CONFIG_DB_PORT:-5432}/\${CONFIG_DB_NAME:-provisa}"
      PROVISA_EXTERNAL_CONTROL_DB: "\${PROVISA_EXTERNAL_CONTROL_DB:-1}"
      # The engine every Starter org queries is a shard POD on the cluster, created on
      # wake and gone on idle, so there is no hostname to pass here: the control plane
      # reads the ready pod's address off the Kubernetes API each time (REQ-1448).
      # TRINO_HOST is still forwarded for a deployment that names a static engine it
      # does not operate, and is empty on this one.
      PROVISA_ENGINE: "trino"
      TRINO_HOST: "\${TRINO_HOST:-}"
      TRINO_PORT: "\${TRINO_PORT:-8080}"
      # Where an isolated (Pro) engine is dialed, and — separately — what this
      # process needs to CREATE one on the cluster (k8s_provisioner).
      PROVISA_ISOLATED_ENGINE_HOST_TEMPLATE: "\${PROVISA_ISOLATED_ENGINE_HOST_TEMPLATE:-}"
      PROVISA_ISOLATED_ENGINE_PORT: "\${PROVISA_ISOLATED_ENGINE_PORT:-8080}"
      PROVISA_ENGINE_CLUSTER_PROJECT: "\${PROVISA_ENGINE_CLUSTER_PROJECT:-}"
      PROVISA_ENGINE_CLUSTER_LOCATION: "\${PROVISA_ENGINE_CLUSTER_LOCATION:-}"
      PROVISA_ENGINE_CLUSTER_NAME: "\${PROVISA_ENGINE_CLUSTER_NAME:-}"
      # Which cluster topology is deployed (autopilot|standard) and the zone a shard
      # pod must land in — an autopilot cluster is regional, so the zone is not
      # implied by the location (REQ-1465).
      PROVISA_ENGINE_CLUSTER_MODE: "\${PROVISA_ENGINE_CLUSTER_MODE:-}"
      PROVISA_ENGINE_CLUSTER_ZONE: "\${PROVISA_ENGINE_CLUSTER_ZONE:-}"
      PROVISA_ENGINE_NAMESPACE: "\${PROVISA_ENGINE_NAMESPACE:-provisa-engines}"
      PROVISA_ENGINE_IMAGE: "\${PROVISA_ENGINE_IMAGE:-}"
      # Which shard this control plane's own terminal is bound to, so boot can wake it
      # when it is found at zero replicas, and the port its coordinator listens on.
      PROVISA_ENGINE_SHARD: "\${PROVISA_ENGINE_SHARD:-}"
      PROVISA_ENGINE_PORT: "\${PROVISA_ENGINE_PORT:-8080}"
      # How long a shard may sit unqueried before the reaper scales it to zero. Terraform
      # derives it from the front door's idle window, because the reaper runs in THIS
      # process: a VM stopped before it fires leaves a pod billing with nothing left that
      # can stop it (REQ-1629). The 900 here is engine_wake's own default, so a deployment
      # that does not set the variable behaves exactly as the app would unaided.
      PROVISA_ENGINE_IDLE_SECONDS: "\${PROVISA_ENGINE_IDLE_SECONDS:-900}"
      # No ZAYCHIK_HOST/ZAYCHIK_PORT on this role: the Flight SQL proxy runs as a
      # sidecar in the shard's own pod, so the control plane reads its address off
      # the same ready pod it dials for HTTP (shard_flight_endpoint, REQ-1448).
      PROVISA_ZAYCHIK_IMAGE: "\${PROVISA_ZAYCHIK_IMAGE:-}"
      FLIGHT_PORT: "8815"
      REDIS_URL: "redis://:\${PROVISA_REDIS_PASSWORD:?the deployment Redis password}@\${PROVISA_REDIS_HOST:-redis}:6379"
      # This base REPLACES docker-compose.app.yml, so the collector endpoint app.yml declares
      # has to be declared again here or it never reaches the container: scripts/provisa
      # exports it when the resolved compose set includes an observability overlay, but an
      # env var only enters a service that names it. Without these two lines the control
      # plane exported no telemetry at all and every ops report read zero rows while the
      # collector on the same node sat idle. Empty default = telemetry stays local.
      OTEL_EXPORTER_OTLP_ENDPOINT: "\${OTEL_EXPORTER_OTLP_ENDPOINT:-}"
      OTEL_SERVICE_NAME: "\${OTEL_SERVICE_NAME:-provisa}"
      PROVISA_OTEL_S3_ENDPOINT: "http://\${PROVISA_MINIO_HOST:-minio}:9000"
      # The same store as Trino sees it. The engine reads the OTel Iceberg tables itself,
      # from pods in the GKE cluster where the compose service name "minio" resolves to
      # nothing (UnknownHostException: minio), so the catalog it is handed carries the
      # coordinator's VPC address instead (engine_visible_s3_endpoint, REQ-1451).
      PROVISA_ENGINE_OTEL_S3_ENDPOINT: "\${PROVISA_ENGINE_OTEL_S3_ENDPOINT:?the coordinator's VPC address for MinIO}"
      PROVISA_OTEL_S3_ACCESS_KEY: provisa
      PROVISA_OTEL_S3_SECRET_KEY: "\${PROVISA_MINIO_ROOT_PASSWORD:?the deployment MinIO root password}"
      PROVISA_OTEL_BUCKET: "\${PROVISA_OTEL_BUCKET:-provisa-otel}"
      PROVISA_IDP: "\${PROVISA_IDP:-}"
      FIREBASE_PROJECT_ID: "\${FIREBASE_PROJECT_ID:-}"
      FIREBASE_SERVICE_ACCOUNT_KEY: "\${FIREBASE_SERVICE_ACCOUNT_KEY:-}"
      # REQ-125: break-glass superuser. The auth.superuser block written by
      # _auto_configure_idp resolves these by \${env:...}, so they must be in the container.
      PROVISA_SUPERUSER_USERNAME: "\${PROVISA_SUPERUSER_USERNAME:-}"
      PROVISA_SUPERUSER_PASSWORD: "\${PROVISA_SUPERUSER_PASSWORD:-}"
      PROVISA_MAIL_PROVIDER: "\${PROVISA_MAIL_PROVIDER:-}"
      PROVISA_EMAIL_API_KEY: "\${PROVISA_EMAIL_API_KEY:-}"
      PROVISA_MAIL_FROM: "\${PROVISA_MAIL_FROM:-}"
      PROVISA_MAIL_BASE_URL: "\${PROVISA_MAIL_BASE_URL:-}"
      # REQ-918 (amended 2026-12-20, ONE DEPLOYMENT KEY OUTSIDE THE VMS): the deployment's master
      # encryption key (terraform/gcp-saas: the provisa-encryption-key secret, persisted into
      # provisa.env by write_env_file), the one key every app container of every VM holds, the
      # sandbox and regions tiers included (they merge this anchor). Passed through with no value:
      # unset on the node, it stays unset in the container, and an app whose control plane records
      # a key's fingerprint refuses at start (secrets_store.require_the_deployments_key_at_start).
      PROVISA_ENCRYPTION_KEY:
      # REQ-1455/REQ-1474: the merchant of record, Stripe. This base REPLACES docker-compose.app.yml
      # and forwards no variable it does not name, so the commercial plugin's settings have to be
      # listed here or they never enter the container — provisa.env holding them is not enough.
      # STRIPE_MODE selects the credentials: "test" reads the STRIPE_TEST_ pair, anything else the
      # live pair, so both are forwarded and the mode decides which is read. STRIPE_BASE_URL is
      # not forwarded: it points the plugin at a stub in tests and has no production value.
      STRIPE_MODE: "\${STRIPE_MODE:-}"
      STRIPE_SECRET_KEY: "\${STRIPE_SECRET_KEY:-}"
      STRIPE_PUBLISHABLE_KEY: "\${STRIPE_PUBLISHABLE_KEY:-}"
      STRIPE_TEST_SECRET_KEY: "\${STRIPE_TEST_SECRET_KEY:-}"
      STRIPE_TEST_PUBLISHABLE_KEY: "\${STRIPE_TEST_PUBLISHABLE_KEY:-}"
      STRIPE_WEBHOOK_SECRET: "\${STRIPE_WEBHOOK_SECRET:-}"
      STRIPE_PRICE_STARTER: "\${STRIPE_PRICE_STARTER:-}"
      STRIPE_PRICE_PRO_S: "\${STRIPE_PRICE_PRO_S:-}"
      STRIPE_PRICE_PRO_M: "\${STRIPE_PRICE_PRO_M:-}"
      STRIPE_PRICE_PRO_L: "\${STRIPE_PRICE_PRO_L:-}"
      # REQ-1482: each plan's one subscription carries a second, data transfer price.
      STRIPE_PRICE_EGRESS_STARTER: "\${STRIPE_PRICE_EGRESS_STARTER:-}"
      STRIPE_PRICE_EGRESS_PRO_S: "\${STRIPE_PRICE_EGRESS_PRO_S:-}"
      STRIPE_PRICE_EGRESS_PRO_M: "\${STRIPE_PRICE_EGRESS_PRO_M:-}"
      STRIPE_PRICE_EGRESS_PRO_L: "\${STRIPE_PRICE_EGRESS_PRO_L:-}"
    depends_on: &provisa_depends
      redis:
        condition: service_healthy
      minio:
        condition: service_healthy
  # REQ-2006 (amended 2026-11-30): the sandbox tier. The demo sandboxes run on in-process DuckDB
  # files, and exactly one process may open each, so each demo's template and each visitor's
  # sandbox runs in a single-worker API process of its own (a child): the same image and settings
  # as the API above, serving only its own org (provisa/api/sandbox_tier.py). The supervisor on
  # 8000 (provisa/sandbox_supervisor.py) starts each on a port of PROVISA_SANDBOX_PORTS; the UI
  # server asks it which port serves an org (PROVISA_SANDBOX_SUPERVISOR_URL) and reaches the child
  # there directly. Its data directory holds the demo templates and the sandboxes' folders, and
  # survives a container replacement.
  provisa-sandbox:
    profiles: ["sandbox"]
    restart: unless-stopped
    image: provisa/provisa:local
    command: ["uvicorn", "provisa.sandbox_supervisor:deployment_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--ssl-certfile", "/app/certs/provisa.crt", "--ssl-keyfile", "/app/certs/provisa.key", "--timeout-keep-alive", "620"]
    # On a sandbox VM the coordinator's UI server reaches the supervisor and the children at the
    # VM's VPC address (PROVISA_SANDBOX_PUBLISH=<address>:8000, PROVISA_SANDBOX_BIND_IP=<address>,
    # terraform/gcp-saas/sandbox.tf). On a node running both profiles provisa holds host 8000 and
    # the UI server reaches the tier by service name, its children's ports on the compose network;
    # a compose port cannot be left out by a variable, so there both are published on loopback only.
    ports:
      - "\${PROVISA_SANDBOX_PUBLISH:-127.0.0.1:18000}:8000"
      - "\${PROVISA_SANDBOX_BIND_IP:-127.0.0.1}:18200-18247:18200-18247"
    volumes:
      - ${CERT_DIR}:/app/certs:ro
      # A host directory, not a named volume: the node's demo stores unit
      # (packaging/linux/demo-stores/provisa-demo-stores.service) copies the demo image's bundles
      # into demo-bundles/ under it and writes each one's stores.env there.
      - ${PROVISA_HOME}/sandbox-data:/var/lib/provisa
    environment:
      <<: *provisa_env
      PROVISA_SANDBOX_TIER: "true"
      # The supervisor's children: a port each of this range (published above), listening on the
      # container's every address, with the deployment's certificate. As many as every demo the
      # tier offers (PROVISA_DEMO_BUNDLES), whose template's process is kept, and
      # sandbox.max_concurrent sandboxes, each in one of its own, need, with room for a few more
      # demos (tests/unit/test_sandbox_supervisor_deploy.py); past it a start is refused (503).
      PROVISA_SANDBOX_PORTS: "18200-18247"
      PROVISA_SANDBOX_MAX_PROCESSES: "48"
      # How many of them may be starting at once (their interpreter and imports, CPU-bound): the
      # CPUs the supervisor may run on. Past it a start waits its turn, a visitor's ahead of the
      # templates' background starts; ~31 started at once on 8 vCPUs took over 3 minutes each to
      # reach their app's startup (provisa/sandbox_supervisor.py, starts_at_once_from_env).
      PROVISA_SANDBOX_STARTS_AT_ONCE: "cpus"
      # The children's connector servers (a code source's pgwire sidecar, a connector's Calcite
      # server): this range carved into a block of 16 ports per child port above (8 servers), each child
      # given its own as PROVISA_PGWIRE_PORTS, so two children starting at once never pick the
      # same port (provisa/sandbox_supervisor.py, CHILD_PGWIRE_PORTS). Inside the container on
      # its loopback: never published.
      PROVISA_SANDBOX_PGWIRE_PORTS: "19000-19767"
      # REQ-2006: the control-plane connections the children hold together, divided over the
      # processes above (provisa/core/sandbox_pg_budget.py): 36 each, a pool of 10 per handle,
      # the least a child runs its open, its background loops and its requests at once in
      # (CHILD_POOL_FLOOR). Under the control-db's max_connections
      # (terraform/gcp-saas/control-db.compose.yml.tftpl) with room for the coordinator's API and
      # UI server and the regions tier's nodes (tests/unit/test_sandbox_supervisor_deploy.py).
      PROVISA_SANDBOX_PG_CONNECTIONS: "1728"
      PROVISA_SANDBOX_CHILD_HOST: "0.0.0.0"
      PROVISA_SANDBOX_TLS_CERT: "/app/certs/provisa.crt"
      PROVISA_SANDBOX_TLS_KEY: "/app/certs/provisa.key"
      # Where a child reaches its supervisor: in this container. A template's process asks it for
      # a sandbox's own (provisa/api/sandbox_process.py).
      PROVISA_SANDBOX_SUPERVISOR_URL: "https://127.0.0.1:8000"
      PROVISA_DATA_DIR: /var/lib/provisa
      # REQ-862: its own trace records (each MV refresh's lineage among them) on the data volume,
      # where the engine reads them as "ops"."traces" and they survive a container replacement.
      PROVISA_TELEMETRY_DIR: /var/lib/provisa/telemetry
      # Its own engine is DuckDB (each sandbox's is anyway): it never wakes a Trino shard.
      PROVISA_ENGINE: "duckdb"
      # REQ-2049, REQ-2006: the demos it offers. The node's demo stores unit starts every demo's
      # stores once, at the node's start and at each deploy, from the bundles baked into this
      # image (demo-bundles/demo-image.json names each one's version); the tier serves that
      # version. A demo's logs are read live from its bundle there.
      PROVISA_DEMO_BUNDLES: "starthere,weblogs,files,sonnets,reviews,quality,insider,testdata,datavault,profiling,vulnerabilities,agriculture,streaming,storefront,churn,provisioning,hasuramigration,insurance,worldcup,cloudpolicy,churnprod,dataroom,reproduce,opioids,pharma,groupexposure,agentdata,banksecrecy,audit,affirmation,realcustomers"
      PROVISA_LOGS_ALLOWED_ROOTS: /var/lib/provisa/demo-bundles
      # This tier builds the deployment's org at startup too, from the control plane, and the
      # demo config's SQLite sources resolve \${env:PROVISA_DEMO_DIR} there: without it they
      # pointed at ./demo/files, which is not in the image, and every attach of them failed.
      PROVISA_DEMO_DIR: "/app/config/demo/files"
      # On a sandbox node: its own Compute Engine instance, which it stops once no sandbox has
      # been used for PROVISA_SANDBOX_IDLE_STOP_SECONDS (provisa.scheduler.jobs). Empty here
      # otherwise, and nothing is stopped.
      PROVISA_SANDBOX_INSTANCE: "\${PROVISA_SANDBOX_INSTANCE:-}"
      PROVISA_SANDBOX_IDLE_STOP_SECONDS: "\${PROVISA_SANDBOX_IDLE_STOP_SECONDS:-}"
      # REQ-2379: the live govdata demos read AskAmerica at run time with this key, which their
      # configs reference as \${env:ASKAMERICA_API_KEY} (terraform/gcp-saas: askamerica_api_key,
      # persisted into provisa.env by write_env_file). Passed through with no value: unset on the
      # node, it stays unset in the container, and such a demo fails naming the variable.
      ASKAMERICA_API_KEY:
    # Healthy once the API serves (/live answers only after the app's startup has run). The
    # regions tier's nodes wait on it (service_healthy below), so on a boot this tier, which
    # serves most demos, has the VM to itself instead of sharing it with their startups. The
    # certificate names the deployment's domain, not localhost, so it is not verified here.
    healthcheck:
      test: ["CMD", "python", "-c", "import ssl, urllib.request; urllib.request.urlopen('https://localhost:8000/live', context=ssl._create_unverified_context(), timeout=3)"]
      interval: 5s
      timeout: 5s
      retries: 30
      start_period: 180s
    # On a sandbox node redis and minio are the control plane's, not services of this file.
    depends_on:
      redis:
        condition: service_healthy
        required: false
      minio:
        condition: service_healthy
        required: false
  # REQ-2068: the regions sandbox tier -- the demos whose models select regions. A single-worker
  # API, as provisa-sandbox's, per visitor region, each under the tier's deployment config
  # (config/provisa-sandbox-regions.yaml: the platform's regions and its own boot org, never the
  # deployment's): this one, region us, serves retail (eu headless); provisa-sandbox-regions-warehouse
  # below, region warehouse, serves banking (ledger headless). Each region keeps what it holds in a
  # PostgreSQL database of its own: eu and ledger in region-pg-eu, us and warehouse in region-pg-us
  # (below). A headless region's is landed from the bundle, and no node of it runs. The UI server
  # reaches each node by PROVISA_SANDBOX_REGIONS_NODES. Of the "sandbox" profile on purpose: a node
  # with no sandbox VM runs both profiles, and so every sandbox tier, these and their PostgreSQL
  # stores included.
  provisa-sandbox-regions: &regions_node
    profiles: ["sandbox"]
    restart: unless-stopped
    image: provisa/provisa:local
    command: ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8100", "--ssl-certfile", "/app/certs/provisa.crt", "--ssl-keyfile", "/app/certs/provisa.key", "--timeout-keep-alive", "620", "--timeout-graceful-shutdown", "10", "--workers", "1"]
    # As provisa-sandbox's: the VM's VPC address there (PROVISA_SANDBOX_REGIONS_PUBLISH), loopback
    # on a node running both profiles, where the UI server reaches it by service name.
    ports:
      - "\${PROVISA_SANDBOX_REGIONS_PUBLISH:-127.0.0.1:18100}:8100"
    volumes:
      - ${CERT_DIR}:/app/certs:ro
      - ${PROVISA_HOME}/sandbox-regions-data:/var/lib/provisa
      # The node's demo stores unit copies every bundle of the demo image into provisa-sandbox's
      # demo-bundles/; this tier serves its demos from there.
      - ${PROVISA_HOME}/sandbox-data/demo-bundles:/var/lib/provisa/demo-bundles
    environment: &regions_env
      <<: *provisa_env
      ORG_ID: "sbxrtier"
      PROVISA_CONFIG: "/app/config/provisa-sandbox-regions.yaml"
      PROVISA_REGION: "us"
      # Unpublished, on this compose network only, as minio's credentials above.
      PROVISA_DEMO_EU_PG_URL: "postgresql+psycopg://provisa:\${PROVISA_PG_PASSWORD:?the deployment database password}@region-pg-eu:5432/provisa"
      PROVISA_DEMO_US_PG_URL: "postgresql+psycopg://provisa:\${PROVISA_PG_PASSWORD:?the deployment database password}@region-pg-us:5432/provisa"
      PROVISA_DEMO_LEDGER_PG_URL: "postgresql+psycopg://provisa:\${PROVISA_PG_PASSWORD:?the deployment database password}@region-pg-eu:5432/ledger"
      PROVISA_DEMO_WAREHOUSE_PG_URL: "postgresql+psycopg://provisa:\${PROVISA_PG_PASSWORD:?the deployment database password}@region-pg-us:5432/warehouse"
      PROVISA_SANDBOX_TIER: "true"
      PROVISA_DATA_DIR: /var/lib/provisa
      PROVISA_ENGINE: "duckdb"
      PROVISA_DEMO_BUNDLES: "retail"
      PROVISA_LOGS_ALLOWED_ROOTS: /var/lib/provisa/demo-bundles
      PROVISA_SANDBOX_INSTANCE: "\${PROVISA_SANDBOX_INSTANCE:-}"
      PROVISA_SANDBOX_IDLE_STOP_SECONDS: "\${PROVISA_SANDBOX_IDLE_STOP_SECONDS:-}"
    depends_on:
      # Started once provisa-sandbox serves (its healthcheck): the tier with most of the demos
      # boots first, and these two after it. Of the same profile, so always in the file with it.
      provisa-sandbox:
        condition: service_healthy
      region-pg-eu:
        condition: service_healthy
      region-pg-us:
        condition: service_healthy
      redis:
        condition: service_healthy
        required: false
  # banking's visitor region (demo/named/banking/demo.yaml regions.visitor): a node serves its demo
  # only in the region it runs as (core/repositories/region.require_serves_here), so banking's
  # template and sandboxes are built here, on a store of their own. The UI server reaches it at
  # PROVISA_SANDBOX_REGIONS_NODES' warehouse entry.
  provisa-sandbox-regions-warehouse:
    <<: *regions_node
    ports:
      - "\${PROVISA_SANDBOX_REGIONS_WAREHOUSE_PUBLISH:-127.0.0.1:18101}:8100"
    volumes:
      - ${CERT_DIR}:/app/certs:ro
      - ${PROVISA_HOME}/sandbox-regions-warehouse-data:/var/lib/provisa
      - ${PROVISA_HOME}/sandbox-data/demo-bundles:/var/lib/provisa/demo-bundles
    environment:
      <<: *regions_env
      ORG_ID: "sbxrtierwh"
      PROVISA_REGION: "warehouse"
      PROVISA_DEMO_BUNDLES: "banking"
  region-pg-eu: &region_pg
    profiles: ["sandbox"]
    restart: unless-stopped
    # REQ-2185: a region's store holds org schemas, whose reference library needs pgvector.
    image: pgvector/pgvector:pg16-trixie
    # /dev/shm, parallel query's dynamic shared memory: 64 MiB + 2 MiB x max_connections (the
    # default 100 here); Docker's own 64 MiB runs out (tests/unit/test_postgres_shm_size.py).
    shm_size: 264m
    environment:
      POSTGRES_USER: provisa
      POSTGRES_PASSWORD: "\${PROVISA_PG_PASSWORD:?the deployment database password}"
      POSTGRES_DB: provisa
      # The database of the second region this server keeps (ledger here, warehouse in
      # region-pg-us), made by the healthcheck below when the volume has none: the volume may have
      # been initialised before the region was.
      REGION_PG_ALSO: ledger
    volumes:
      - region_pg_eu:/var/lib/postgresql/data
    healthcheck:
      # Healthy once it serves THIS deployment's password: a volume initialised under another one
      # keeps that one, so it is set again, over the local socket, whenever signing in with the
      # current one fails. And once its second region's database exists. Everything that signs in
      # waits on this (service_healthy).
      test:
        - CMD-SHELL
        - >-
          pg_isready -U provisa &&
          { PGPASSWORD="\$\$POSTGRES_PASSWORD" psql -h 127.0.0.1 -U provisa -d provisa -tAc 'select 1' >/dev/null 2>&1 ||
          printf '%s\\n' "ALTER ROLE provisa PASSWORD :'pw';" | psql -v ON_ERROR_STOP=1 -q -U provisa -d provisa -v pw="\$\$POSTGRES_PASSWORD"; } &&
          { psql -U provisa -d provisa -tAc "SELECT 1 FROM pg_database WHERE datname = '\$\$REGION_PG_ALSO'" | grep -q 1 ||
          createdb -U provisa "\$\$REGION_PG_ALSO"; }
      interval: 5s
      timeout: 5s
      retries: 30
  region-pg-us:
    <<: *region_pg
    environment:
      POSTGRES_USER: provisa
      POSTGRES_PASSWORD: "\${PROVISA_PG_PASSWORD:?the deployment database password}"
      POSTGRES_DB: provisa
      REGION_PG_ALSO: warehouse
    volumes:
      - region_pg_us:/var/lib/postgresql/data
  provisa-ui:
    profiles: ["control"]
    restart: unless-stopped
    image: provisa/provisa:local
    command: ["uvicorn", "provisa.ui_server:app", "--host", "0.0.0.0", "--port", "3000", "--ssl-certfile", "/app/certs/provisa.crt", "--ssl-keyfile", "/app/certs/provisa.key", "--timeout-keep-alive", "620"]
    ports:
      - "\${UI_PORT:-3000}:3000"
    volumes:
      - ${CERT_DIR}:/app/certs:ro
    environment:
      PROVISA_API_URL: "https://provisa:8000"
      # The sandbox tier's supervisor: this node's, or a sandbox node's (https://<its address>:8000).
      # Each template's and sandbox's process is reached at the supervisor's host, on its own port.
      PROVISA_SANDBOX_SUPERVISOR_URL: "\${PROVISA_SANDBOX_SUPERVISOR_URL:-https://provisa-sandbox:8000}"
      # REQ-2068: the regions sandbox tier's nodes, by region, and the node each demo is served by.
      PROVISA_SANDBOX_REGIONS_NODES: "\${PROVISA_SANDBOX_REGIONS_NODES:-us=https://provisa-sandbox-regions:8100,warehouse=https://provisa-sandbox-regions-warehouse:8100}"
      PROVISA_SANDBOX_REGIONS_DEMOS: "retail=us,banking=warehouse"
      # Its Compute Engine instance, which the UI server starts when it finds the tier down
      # (provisa/sandbox_wake.py); empty for a tier on this node.
      PROVISA_SANDBOX_INSTANCE: "\${PROVISA_SANDBOX_INSTANCE:-}"
      # REQ-1276: the base domain org subdomains live under, served to the UI at
      # /deployment-config.js. Unset, the UI reads no org from its host.
      VITE_ORG_BASE_DOMAIN: "\${VITE_ORG_BASE_DOMAIN:-}"
      VITE_FIREBASE_API_KEY: "\${VITE_FIREBASE_API_KEY:-}"
      VITE_FIREBASE_AUTH_DOMAIN: "\${VITE_FIREBASE_AUTH_DOMAIN:-}"
      VITE_FIREBASE_PROJECT_ID: "\${VITE_FIREBASE_PROJECT_ID:-}"
    depends_on:
      provisa:
        condition: service_started
      provisa-sandbox:
        condition: service_started
        required: false
  redis:
    profiles: ["control"]
    restart: unless-stopped
    image: redis:7-alpine
    # REQ-2399: bounded as docker-compose.core.yml's redis is, from the same variable: maxmemory is
    # 75% of the container's limit (Compose cannot compute it, so the shell does), so an answer too
    # large for it streams uncached instead of getting Redis killed for memory.
    mem_limit: "\${PROVISA_REDIS_MEMORY_MB:-1024}m"
    entrypoint: ["sh", "-c", "exec docker-entrypoint.sh \"\$\$@\" --maxmemory \$\$((PROVISA_REDIS_MEMORY_MB * 75 / 100))mb", "redis"]
    command: ["redis-server", "--requirepass", "\${PROVISA_REDIS_PASSWORD:?the deployment Redis password}", "--maxmemory-policy", "noeviction"]
    environment:
      PROVISA_REDIS_MEMORY_MB: "\${PROVISA_REDIS_MEMORY_MB:-1024}"
      REDISCLI_AUTH: "\${PROVISA_REDIS_PASSWORD:?the deployment Redis password}"
    # On the VPC address only, as minio below: a sandbox node's tier reaches it there.
    ports:
      - "\${PROVISA_MINIO_BIND_IP:?the node's VPC-internal address}:6379:6379"
    volumes:
      - redis_data:/data
    healthcheck:
      test: ["CMD", "redis-cli", "ping"]
      interval: 5s
      timeout: 5s
      retries: 30
      start_period: 60s
  minio:
    profiles: ["control"]
    restart: unless-stopped
    # REQ-1837: quay.io/minio/minio and docker.io/minio/minio deny anonymous pulls on every tag,
    # and no release stages MinIO, so a node pulls it: bitnamilegacy/minio is the anonymous
    # mirror REQ-1837 chose (the 519 blue/green node failed at boot on quay.io's 401).
    image: bitnamilegacy/minio:latest
    # Root, as quay.io's image ran: the object-store disk an older node wrote is root-owned, and
    # the image's default uid 1001 could not write it. "server" in the command makes the image's
    # entrypoint exec minio directly, skipping Bitnami's setup.sh (which would chown the data).
    user: "0:0"
    # Published, but only on the VPC address: the engine pods run outside this VM and read
    # the OTel Iceberg tables straight from here, so the port has to leave the compose
    # network. Binding to the node's internal IP rather than 0.0.0.0 keeps it off the
    # external interface, and the firewall admits only the cluster's pod range.
    ports:
      - "\${PROVISA_MINIO_BIND_IP:?the node's VPC-internal address}:9000:9000"
    environment:
      MINIO_ROOT_USER: provisa
      MINIO_ROOT_PASSWORD: "\${PROVISA_MINIO_ROOT_PASSWORD:?the deployment MinIO root password}"
    command: server /data --console-address ":9001"
    volumes:
      # A host path, not a named volume: the Iceberg metastore for otel/results is a table in
      # the external control DB, which outlives this VM, so the warehouse it points at has to
      # outlive it too. A named volume sits on the boot disk and dies with the instance, and
      # every iceberg_tables row then names a metadata object that no longer exists
      # (ICEBERG_MISSING_METADATA on every ops query). The deployment mounts a disk of its own
      # here and passes the path.
      - "\${PROVISA_OBJECT_STORE_DIR:?the object store's data directory}:/data"
    healthcheck:
      test: ["CMD", "mc", "ready", "local"]
      interval: 5s
      timeout: 5s
      retries: 30
      start_period: 60s
  minio-init:
    profiles: ["control"]
    # REQ-1837: quay.io/minio/mc denies anonymous pulls; bitnamilegacy/minio-client is the mirror.
    image: bitnamilegacy/minio-client:latest
    depends_on:
      minio:
        condition: service_healthy
    environment:
      MINIO_ROOT_PASSWORD: "\${PROVISA_MINIO_ROOT_PASSWORD:?the deployment MinIO root password}"
    entrypoint: >
      /bin/sh -c "
        mc alias set local http://minio:9000 provisa \\"\$\$MINIO_ROOT_PASSWORD\\" &&
        mc mb --ignore-existing local/\${PROVISA_OTEL_BUCKET:-provisa-otel} &&
        mc mb --ignore-existing local/provisa-results &&
        mc mb --ignore-existing local/provisa-hive-s3
      "
  # No zaychik service on this role. The Arrow Flight SQL proxy holds a JDBC
  # connection to Trino, so it belongs to the engine's lifetime, not this one: it runs
  # as a sidecar in the shard pod, where it is created, woken and destroyed with the
  # coordinator it fronts and reaches it at localhost (k8s_provisioner, REQ-1448).

volumes:
  redis_data:
  region_pg_eu:
  region_pg_us:
YAML
  ok "Control-plane base compose written: ${file}"
}

# ── Ask hostname ──────────────────────────────────────────────────────────────
ask_hostname() {
  local default
  default="$(hostname -I 2>/dev/null | awk '{print $1}')"
  default="${default:-localhost}"
  if [ "$NON_INTERACTIVE" = true ]; then
    echo "$default"
    return
  fi
  # The answer is this function's output (its caller captures it), so the question goes to
  # stderr: on stdout it became part of the answer.
  printf "This node's hostname or IP [${default}]: " >&2
  local input
  read -r input
  input="${input//[[:space:]]/}"
  echo "${input:-$default}"
}

# ── Ask API port ──────────────────────────────────────────────────────────────
ask_api_port() {
  if [ "$NON_INTERACTIVE" = true ]; then
    echo "8000"
    return
  fi
  local default=8000
  local port=""
  while true; do
    printf "API port [${default}]: " >&2  # stderr: stdout is the answer (see ask_hostname)
    read -r port
    port="${port//[[:space:]]/}"
    port="${port:-$default}"
    if [[ "$port" =~ ^[0-9]+$ ]] && [ "$port" -ge 1024 ] && [ "$port" -le 65535 ]; then
      break
    fi
    printf "Invalid port. Enter a number between 1024 and 65535.\n" >&2
  done
  echo "$port"
}

# ── The systemd EnvironmentFile ───────────────────────────────────────────────
# Writes the settings this run was given into the file and keeps every line already in it whose key
# this run does not set: a key another tool added (scripts/deploy-cloud.sh adds the store bind
# address, the telemetry object store, Grafana's admin password and the billing keys) survives a
# reset or a version bump, and a key this run sets takes this run's value. The file is replaced in
# one rename, mode 600, so the service never reads half of it.
write_env_file() {
  local env_file="$1" merged var line key set_keys=" "
  merged="$(mktemp "${env_file}.XXXXXX")"
  chmod 600 "$merged"
  # CONFIG_DB_* / PROVISA_EXTERNAL_CONTROL_DB: external control-plane database mode
  # (terraform/gcp-saas — Cloud SQL). docker-compose.app.yml interpolates PG_* /
  # PLATFORM_DATABASE_URL / TENANT_DATABASE_URL from CONFIG_DB_*, so persisting them
  # here points the coordinator's control plane at the managed DB instead of the
  # bundled postgres. Absent (enterprise), the compose defaults resolve to the
  # in-stack postgres service.
  # PROVISA_SUPERUSER_*: REQ-125 break-glass account. The config's auth.superuser block
  # references these by ${env:...}, so they must reach the container's environment or the
  # placeholder resolves to nothing and the account cannot authenticate.
  for var in PROVISA_IDP FIREBASE_PROJECT_ID FIREBASE_SERVICE_ACCOUNT_KEY \
             PROVISA_SUPERUSER_USERNAME PROVISA_SUPERUSER_PASSWORD \
             VITE_FIREBASE_API_KEY VITE_FIREBASE_AUTH_DOMAIN VITE_FIREBASE_PROJECT_ID \
             VITE_ORG_BASE_DOMAIN PROVISA_PUBLIC_URL \
             KEYCLOAK_URL KEYCLOAK_REALM KEYCLOAK_CLIENT_ID \
             OAUTH_ISSUER OAUTH_CLIENT_ID OAUTH_CLIENT_SECRET \
             PROVISA_PGWIRE_PORT PROVISA_BOLT_PORT PROVISA_MCP_PORT \
             PROVISA_MCP_HOST PROVISA_MCP_ROLE GRPC_PORT \
             PROVISA_MULTITENANCY \
             PROVISA_ENGINE PROVISA_ENGINE_URL PROVISA_MATERIALIZE_URL \
             PROVISA_MAIL_PROVIDER PROVISA_EMAIL_API_KEY PROVISA_MAIL_FROM PROVISA_MAIL_BASE_URL \
             PROVISA_EXTERNAL_CONTROL_DB \
             CONFIG_DB_HOST CONFIG_DB_PORT CONFIG_DB_NAME CONFIG_DB_USER CONFIG_DB_PASSWORD \
             PROVISA_ENGINE_CLUSTER_PROJECT PROVISA_ENGINE_CLUSTER_LOCATION \
             PROVISA_ENGINE_CLUSTER_NAME \
             PROVISA_ENGINE_CLUSTER_MODE PROVISA_ENGINE_CLUSTER_ZONE \
             PROVISA_ENGINE_NAMESPACE PROVISA_ENGINE_IMAGE PROVISA_ZAYCHIK_IMAGE \
             PROVISA_ENGINE_SHARD \
             PROVISA_ENGINE_PORT \
             PROVISA_ENGINE_IDLE_SECONDS \
             PROVISA_MINIO_BIND_IP PROVISA_ENGINE_OTEL_S3_ENDPOINT PROVISA_OBJECT_STORE_DIR \
             PROVISA_PG_PASSWORD PROVISA_SOURCE_PG_PASSWORD PROVISA_REDIS_PASSWORD \
             PROVISA_REDIS_MEMORY_MB PROVISA_MINIO_ROOT_PASSWORD \
             PROVISA_GRAFANA_ADMIN_PASSWORD PROVISA_TRINO_SHARED_SECRET PROVISA_STORE_BIND_IP \
             COMPOSE_PROFILES PROVISA_REDIS_HOST PROVISA_MINIO_HOST PROVISA_SANDBOX_SUPERVISOR_URL PROVISA_SANDBOX_PUBLISH PROVISA_SANDBOX_BIND_IP \
             PROVISA_SANDBOX_REGIONS_API_URL PROVISA_SANDBOX_REGIONS_NODES \
             PROVISA_SANDBOX_REGIONS_PUBLISH PROVISA_SANDBOX_REGIONS_WAREHOUSE_PUBLISH \
             PROVISA_SANDBOX_INSTANCE PROVISA_SANDBOX_IDLE_STOP_SECONDS \
             ASKAMERICA_API_KEY \
             PROVISA_ENCRYPTION_KEY \
             TRINO_HOST TRINO_PORT \
             PROVISA_ISOLATED_ENGINE_HOST_TEMPLATE PROVISA_ISOLATED_ENGINE_PORT; do
    if [ -n "${!var:-}" ]; then
      printf '%s=%s\n' "$var" "${!var}" >> "$merged"
      set_keys+="${var} "
    fi
  done
  # REQ-1296: a new install's bootstrap org id is 'root'. An env file that already has an ORG_ID
  # line keeps it: an existing install keeps its org (maintainer decision 2026-11-27).
  if [ ! -f "$env_file" ] || ! grep -q '^ORG_ID=' "$env_file"; then
    printf 'ORG_ID=root\n' >> "$merged"
    set_keys+="ORG_ID "
  fi
  if [ -f "$env_file" ]; then
    while IFS= read -r line || [ -n "$line" ]; do
      key="${line%%=*}"
      if [[ "$line" == *=* ]] && [[ "$set_keys" == *" ${key} "* ]]; then
        continue
      fi
      printf '%s\n' "$line" >> "$merged"
    done < "$env_file"
  fi
  mv -f "$merged" "$env_file"
}

# The unit's restart policy, a drop-in beside it (REQ-2006: after a reboot every service comes
# back by itself). A start that fails -- docker not yet serving, a compose error, the start timing
# out -- is tried again every 30 seconds, with no limit on how often: without it one failed start at
# boot left the node with no stack until someone acted, as `provisa stop` at shutdown removes the
# containers, so no docker restart policy brings them back. Its own function, so that
# scripts/deploy-cloud.sh renders and pushes it to nodes set up before it existed.
write_unit_restart() {
  local dir="${1:?the drop-in directory of the unit}"
  mkdir -p "$dir"
  cat > "$dir/restart.conf" <<'CONF'
# Written by first-launch.sh (write_unit_restart); scripts/deploy-cloud.sh keeps it current.
[Unit]
StartLimitIntervalSec=0

[Service]
Restart=on-failure
RestartSec=30
CONF
  chmod 644 "$dir/restart.conf"
}

# ── Install systemd service (non-interactive / cloud deployments) ─────────────
install_systemd() {
  local unit="/etc/systemd/system/provisa.service"
  local env_file="${PROVISA_HOME}/provisa.env"
  # Persist auth env (PROVISA_IDP + provider secrets) so the server, running
  # under systemd rather than this first-launch process, auto-configures the IdP
  # and can resolve ${env:...} secret placeholders at runtime.
  write_env_file "$env_file"
  # $USER is not exported under the GCE metadata runner / systemd-run; resolve it.
  local run_user; run_user="$(id -un)"
  # System Docker runs as its own systemd service — order after it and skip the
  # rootless XDG_RUNTIME_DIR (only meaningful for the bundled per-user daemon).
  local after="network-online.target" wants="network-online.target" xdg_line=""
  if [ "$DOCKER_MODE" = system ]; then
    after="network-online.target docker.service"
    wants="network-online.target docker.service"
  else
    xdg_line="Environment=XDG_RUNTIME_DIR=${PROVISA_HOME}/run"
  fi
  # Rendered beside the unit and moved into place, so a failure never leaves it empty.
  local unit_tmp; unit_tmp="$(mktemp "${unit}.XXXXXX")"
  cat > "$unit_tmp" <<UNIT
[Unit]
Description=Provisa Data Platform
After=${after}
Wants=${wants}

[Service]
# oneshot + RemainAfterExit: \`provisa start\` brings the stack up detached
# (compose up -d for the Docker tier, background uvicorn for native) and returns.
# With Type=simple systemd would treat that return as the service exiting and fire
# ExecStop, tearing the stack down. oneshot keeps the unit active after ExecStart
# returns, so ExecStop runs only on an explicit stop/restart.
Type=oneshot
RemainAfterExit=yes
User=${run_user}
Environment=DOCKER_HOST=unix://${DOCKER_SOCKET}
${xdg_line}
EnvironmentFile=-${env_file}
ExecStart=${LOCAL_BIN}/provisa start
ExecStop=${LOCAL_BIN}/provisa stop
TimeoutStartSec=300

[Install]
WantedBy=multi-user.target
UNIT
  chmod 644 "$unit_tmp"
  mv -f "$unit_tmp" "$unit"
  write_unit_restart "${unit}.d"
  systemctl daemon-reload
  systemctl enable provisa
  # restart, not `enable --now`: on a version-change re-provision the stack is already
  # up from boot (WantedBy=multi-user.target), so `--now` is a no-op and the old
  # containers keep running on the previous image. restart forces `provisa stop`+`start`
  # (compose down+up) under the EnvironmentFile, recreating from the freshly-loaded image.
  systemctl restart provisa
  ok "systemd unit installed and started: ${unit}"
}

# ── Resolve deployment (parity with macOS wizard / install.sh, REQ-972..979) ──
# Non-interactive (Terraform / cloud-init exports the env) reads the wizard vars;
# interactive prompts. Only the primary node carries these fields — secondaries
# pull shared config from the primary DB at runtime.
# Sets globals: DEPLOY_ENGINE ENGINE_URL MATERIALIZE_URL OBS_MODE OTLP_ENDPOINT
#               INSTALL_DEMO DEMO_MODE NEEDS_DOCKER
# NEEDS_DOCKER is false (native tier) only for the self-contained DuckDB default:
# engine=duckdb AND obs!=docker AND not (demo on docker); else the Docker tier.
_compute_needs_docker() {
  DEMO_MODE="${PROVISA_DEMO_MODE:-native}"
  NEEDS_DOCKER=false
  # if-form, not `[ cond ] && VAR=true`: under `set -e` a false single-line test
  # makes the statement return non-zero and aborts the whole script.
  if [ "$DEPLOY_ENGINE" != "duckdb" ]; then NEEDS_DOCKER=true; fi
  if [ "$OBS_MODE" = "docker" ]; then NEEDS_DOCKER=true; fi
  if [ "$(_lc "$INSTALL_DEMO")" = "y" ] && [ "$DEMO_MODE" = "docker" ]; then NEEDS_DOCKER=true; fi
}
# REQ-1443: the demo config registers a Great Expectations suite over the pet inventory, so the
# quality scorecard has data only when GX is installed. A demo install that named no checker takes
# GX (Apache 2.0, no hosted-service bar) rather than shipping a demo whose scan cannot run.
apply_demo_checker_default() {
  if [ "$(_lc "$INSTALL_DEMO")" = "y" ] && [ "$DQ_CHECKER" = "none" ]; then
    DQ_CHECKER="gx"
    info "Demo selected: installing Great Expectations (Apache 2.0) so the quality scorecard has data."
  fi
}

resolve_deployment() {
  if [ "$NON_INTERACTIVE" = true ]; then
    DEPLOY_ENGINE="${PROVISA_ENGINE:-duckdb}"
    ENGINE_URL="${PROVISA_ENGINE_URL:-}"
    MATERIALIZE_URL="${PROVISA_MATERIALIZE_URL:-}"
    OBS_MODE="${PROVISA_OBS_MODE:-none}"
    OTLP_ENDPOINT="${PROVISA_OTLP_ENDPOINT:-}"
    INSTALL_DEMO="${PROVISA_INSTALL_DEMO:-n}"
    # REQ-1443: none | soda | gx. Default none — a checker is an external, out-of-process
    # component; it is never installed unless the operator asks for it by name.
    DQ_CHECKER="${PROVISA_DQ_CHECKER:-none}"
    _compute_needs_docker
    apply_demo_checker_default
  ok "Deployment: engine=${DEPLOY_ENGINE} obs=${OBS_MODE} demo=${INSTALL_DEMO}/${DEMO_MODE} docker=${NEEDS_DOCKER}"
    return
  fi

  printf "\n${BOLD}Federation engine${NC}\n"
  printf "  1) DuckDB — native (recommended)\n  2) Trino\n  3) External engine\n"
  local ec; read -rp "$(printf "${CYAN}[provisa]${NC} Choose 1-3 [1]: ")" ec
  case "$ec" in 2) DEPLOY_ENGINE="trino" ;; 3) DEPLOY_ENGINE="sqlalchemy" ;; *) DEPLOY_ENGINE="duckdb" ;; esac
  ENGINE_URL=""; MATERIALIZE_URL=""
  if [ "$DEPLOY_ENGINE" = "sqlalchemy" ]; then
    read -rp "$(printf "${CYAN}[provisa]${NC} External engine URL: ")" ENGINE_URL
    read -rp "$(printf "${CYAN}[provisa]${NC} Materialization store URL (optional): ")" MATERIALIZE_URL
  fi

  printf "\n${BOLD}Observability integration${NC}\n"
  printf "  1) Built-in only\n  2) In-cluster Grafana/Prometheus stack\n  3) Export to my collector\n"
  local oc; read -rp "$(printf "${CYAN}[provisa]${NC} Choose 1-3 [1]: ")" oc
  case "$oc" in 2) OBS_MODE="docker" ;; 3) OBS_MODE="collector" ;; *) OBS_MODE="none" ;; esac
  OTLP_ENDPOINT=""
  if [ "$OBS_MODE" = "collector" ]; then
    read -rp "$(printf "${CYAN}[provisa]${NC} OTLP collector endpoint: ")" OTLP_ENDPOINT
  fi

  printf "${CYAN}[provisa]${NC} The demo is a complete, fully functional install — pick it with confidence; nothing is limited.\n"
  printf "${CYAN}[provisa]${NC} To reconfigure with other options later, just run this setup again.\n"
  local dm; read -rp "$(printf "${CYAN}[provisa]${NC} Install the demo dataset with guided tour (y/N): ")" dm
  case "$dm" in [yY]|[yY][eE][sS]) INSTALL_DEMO="y" ;; *) INSTALL_DEMO="n" ;; esac

  # ── Data quality checker (REQ-1443, optional) ──
  # An external process aimed at Provisa's own pgwire endpoint; its scan results land as ordinary
  # source rows. Soda is Elastic License 2.0 — self-hosted only, never the hosted cloud plane.
  printf "\n${BOLD}Data quality checker (optional)${NC}\n"
  printf "  1) none  — skip (default)\n  2) soda  — Soda Core contracts (Elastic License 2.0; self-hosted only)\n  3) gx    — Great Expectations suites (Apache 2.0)\n"
  local qc; read -rp "$(printf "${CYAN}[provisa]${NC} Choose 1-3 [1]: ")" qc
  case "$qc" in 2) DQ_CHECKER="soda" ;; 3) DQ_CHECKER="gx" ;; *) DQ_CHECKER="none" ;; esac
  _compute_needs_docker
  apply_demo_checker_default
  ok "Deployment: engine=${DEPLOY_ENGINE} obs=${OBS_MODE} demo=${INSTALL_DEMO}/${DEMO_MODE} docker=${NEEDS_DOCKER} dq=${DQ_CHECKER}"
}

# ── REQ-1443: the operator's chosen data-quality checker ─────────────────────
# Not in the wheelhouse: soda-core is Elastic License 2.0 and is never vendored. `none` (the
# default) installs nothing, so a default install is fully offline. The extra's own requirements
# are installed (third-party packages, from the index), never `provisa[soda]`, so pip cannot swap
# the bundled build for another. Mirrors packaging/macos/first-launch.sh install_dq_checker.
install_dq_checker() {
  local py="$1" extra
  case "${DQ_CHECKER:-none}" in
    none) return 0 ;;
    soda) extra="soda" ;;
    gx)   extra="gx" ;;
    *) err "Unknown data-quality checker '${DQ_CHECKER}' (expected none|soda|gx)."; exit 1 ;;
  esac
  # Requires-Dist lines carry the extra in their environment marker:
  #   soda-core-postgres>=3.3; extra == "soda"
  local script='
import re, sys
from importlib.metadata import requires
want = sys.argv[1]
pat = re.compile("extra\\s*==\\s*[\x27\"]%s[\x27\"]" % re.escape(want))
for spec in requires("provisa") or []:
    head, _, marker = spec.partition(";")
    if marker and pat.search(marker):
        print(head.strip())
'
  local reqs
  reqs="$("$py" -c "$script" "$extra")"
  if [ -z "$reqs" ]; then
    err "The '${extra}' extra declares no requirements in the installed provisa metadata."
    exit 1
  fi
  info "Installing the ${extra} data-quality checker..."
  # shellcheck disable=SC2086 — one requirement per line, none contain spaces.
  "$py" -m pip install --quiet $reqs || {
    err "Could not install the ${extra} checker. It is not bundled and needs network access."
    exit 1
  }
}

# ── Locate a native-tier payload dir bundled inside the AppDir ────────────────
# The bare interpreter (python-base/), wheelhouse (wheels/) and built UI
# (ui-dist/) are staged into the AppDir at build time.
_find_payload() {
  # Two statements: a declaration's words are all expanded before any of it is assigned, so
  # `local name="$1" cand="${APPDIR}/${name}"` reads a `name` that is not there yet.
  local name="$1" test_glob="$2"
  local cand="${APPDIR}/${name}"
  if [ -d "$cand" ] && { [ -z "$test_glob" ] || ls "$cand"/$test_glob >/dev/null 2>&1; }; then
    printf '%s' "$cand"; return 0
  fi
  return 1
}

# ── Native tier: build a Python venv from the bundled interpreter + wheelhouse ─
# Provisa always installs from the wheelhouse this AppImage carries (--no-index),
# online or not: the build that was downloaded. The wheelhouse holds every dependency, the CPU-only
# torch among them (build-appimage.sh fetches it from PyTorch's CPU index), so no index is used.
setup_native_venv() {
  local venv="${PROVISA_HOME}/venv"
  # -I: vm-run cds to ~/provisa before every command; without -I, python -c would import the
  # checkout's provisa/ (no compiled _encoders.so) instead of the venv's.  Same fix as
  # dc53c8fd1a applied to the macOS and Windows installers.  REQ-2194.
  if [ -x "${venv}/bin/python3" ] && "${venv}/bin/python3" -I -c "import provisa" 2>/dev/null; then
    return 0
  fi

  local base_src
  base_src="$(_find_payload python-base bin/python3)" || {
    err "Bundled Python interpreter not found in the AppImage — reinstall Provisa."
    exit 1
  }

  # Stage the interpreter into ~/.provisa (no codesign/xattr — that's macOS-only).
  local base="${PROVISA_HOME}/python-base"
  if [ ! -x "${base}/bin/python3" ]; then
    info "Staging Python interpreter..."
    mkdir -p "$base"; cp -R "$base_src"/. "$base/"
    chmod -R u+rwX "$base"
    chmod +x "${base}/bin/"* 2>/dev/null || true
  fi

  info "Creating Python environment..."
  "${base}/bin/python3" -m venv "$venv"
  local pip="${venv}/bin/pip"

  local wheels
  wheels="$(_find_payload wheels '*.whl')" || {
    err "Bundled wheels not found in the AppImage — reinstall Provisa."
    exit 1
  }
  info "Installing Provisa from the bundled wheels..."
  # The wheelhouse is exactly uv.lock's set for this platform plus provisa and provisa-notebook
  # (build-appimage.sh): every wheel in it is installed as it is, its locked pip among them, and
  # nothing is resolved. The embedded extra carries the vector extra (the default config's
  # embedding model). pip check proves the set is whole.
  "$pip" install --quiet --no-index --no-deps "$wheels"/*.whl
  "$pip" check || {
    err "The bundled wheels do not make a consistent environment — reinstall Provisa."
    exit 1
  }
  # REQ-2194: provisa's encoders are compiled into it; an install without them is a broken install.
  # -I: isolate from cwd (vm-run cds to ~/provisa; the checkout's provisa/ has no compiled .so).
  "${venv}/bin/python3" -I -c "import os, provisa._encoders.pgwire; \
from provisa.codesource.connectors import PROGRAM; assert os.access(PROGRAM, os.X_OK), PROGRAM" || {
    err "Provisa's compiled encoders (provisa._encoders) or connectors (provisa-connectors) did not install — reinstall Provisa."
    exit 1
  }
  # The default config's embedding model runs on sentence-transformers over CPU-only torch.
  "${venv}/bin/python3" -c "import sentence_transformers, torch; assert torch.version.cuda is None" || {
    err "The embedding library (sentence-transformers on CPU-only torch) did not install — reinstall Provisa."
    exit 1
  }
  install_dq_checker "${venv}/bin/python3"

  # Place the built UI where ui_server resolves it (<site-packages>/static).
  local ui_src; ui_src="$(_find_payload ui-dist '' || true)"
  if [ -n "$ui_src" ]; then
    local site; site="$("${venv}/bin/python3" -c 'import sysconfig;print(sysconfig.get_paths()["purelib"])')"
    mkdir -p "${site}/static"; cp -R "$ui_src"/. "${site}/static/"
  fi
  ok "Native environment ready."
}

# ── REQ-294: the connector bundles and DuckDB extensions, from the package index ────
# Under PROVISA_HOME, where scripts/provisa points the runtime at them (PROVISA_DUCKDB_EXT_DIR,
# PROVISA_RUNTIME_DEPS_CACHE). The one stage command runs once; a directory already filled, as a
# devops step does for an air-gapped site, is used without fetching.
stage_native_assets() {
  info "Staging connector bundles and DuckDB extensions..."
  "${PROVISA_HOME}/venv/bin/python3" -I -m provisa.runtime_deps.stage_assets "$PROVISA_HOME" || {
    err "The connector bundles and DuckDB extensions did not stage (see above)."
    exit 1
  }
}

# ── Write config ───────────────────────────────────────────────────────────────
write_config() {
  mkdir -p "$PROVISA_HOME"
  # An existing config is kept only while it describes the same role this run was
  # told to install. A node re-installed as --role control-plane over an earlier
  # primary install kept `role: primary` here, and the CLI then started the whole
  # primary stack — local Trino, local postgres, TRINO_HOST: trino — while the
  # systemd env file named a GKE shard the app never dialed (REQ-1451). Role is
  # deployment identity, so a mismatch rewrites rather than silently persisting.
  if [ -f "${PROVISA_HOME}/config.yaml" ]; then
    local existing_role
    existing_role="$(awk '$1 == "role:" {print $2; exit}' "${PROVISA_HOME}/config.yaml")"
    if [ "$existing_role" = "$ROLE" ]; then
      return
    fi
    warn "config.yaml says role: ${existing_role}, installing role: ${ROLE} — rewriting."
    mv "${PROVISA_HOME}/config.yaml" "${PROVISA_HOME}/config.yaml.bak-${existing_role}"
  fi

  local hostname api_port ui_port
  hostname="$(ask_hostname)"
  api_port="$(ask_api_port)"
  # UI host-publish port. The container always listens on 3000; the base compose
  # publishes ${ui_port}:3000. Cloud deploys export UI_PORT=443 so the shared LB
  # fronts the UI with no port suffix; desktop keeps the 3000 default (REQ-1254).
  # The provisa CLI reads every port from config.yaml (read_config), so this must
  # land here — an exported UI_PORT alone is clobbered at CLI line 41.
  ui_port="${UI_PORT:-3000}"

  local demo_flag
  case "${INSTALL_DEMO:-n}" in [yY]|[yY][eE][sS]) demo_flag=true ;; *) demo_flag=false ;; esac

  # runtime: `native` (Python venv, no Docker) vs `bundled` (rootless dockerd).
  # image_source: tarball on the Docker tier so the shared CLI adds the airgap
  # overlay (docker-compose.airgap.yml) — belt-and-suspenders alongside runtime.
  local runtime img_src_line=""
  if [ "${NEEDS_DOCKER:-true}" = false ]; then
    runtime="native"
  else
    runtime="bundled"
    img_src_line="image_source: tarball"
  fi

  if [ "$ROLE" = "primary" ]; then
    cat > "${PROVISA_HOME}/config.yaml" <<YAML
# Provisa configuration — primary node
#
# Machine-specific (this node only — do not copy to secondaries):
#   hostname, api_port, federation_workers, runtime, docker_host, project_dir
#
# Shared state (lives in PostgreSQL on this node — secondaries connect to it):
#   Data source definitions, semantic model, security policies,
#   role mappings, masking rules, Trino catalog properties.
#   Secondaries pull shared config at runtime via the database connection —
#   no manual sync required.
#
# Singleton services on this node (secondaries point here, never run their own):
#   PostgreSQL  — shared schema, config, semantic model
#   Redis       — shared query result cache and subscription state
#   MinIO       — shared object store for redirect results and MV snapshots
#   Trino coordinator — all workers (primary + secondary nodes) register here

role: primary
hostname: ${hostname}
api_port: ${api_port}
ui_port: ${ui_port}
runtime: ${runtime}
${img_src_line}
docker_host: "unix://${DOCKER_SOCKET}"
project_dir: "${COMPOSE_DIR}"
federation_workers: ${TRINO_WORKERS}
# Deployment (REQ-972..979): parity with the desktop wizard.
engine: ${DEPLOY_ENGINE:-duckdb}
engine_url: "${ENGINE_URL:-}"
materialize_url: "${MATERIALIZE_URL:-}"
obs_mode: ${OBS_MODE:-none}
otlp_endpoint: "${OTLP_ENDPOINT:-}"
demo: ${demo_flag}
# REQ-1443: the optional external data-quality checker (none|soda|gx). scripts/provisa turns it into
# the PROVISA_EXTRAS docker build arg; the native venv installs the matching pyproject extra.
dq_checker: ${DQ_CHECKER:-none}
YAML

  elif [ "$ROLE" = "control-plane" ]; then
    cat > "${PROVISA_HOME}/config.yaml" <<YAML
# Provisa configuration — control-plane node (hosted SaaS, REQ-1451)
#
# This node runs the API, the UI, Redis, MinIO and the Flight proxy. It does NOT
# run PostgreSQL (Cloud SQL holds the control plane) and it does NOT run Trino:
# every federation engine is a pod on the GKE engine cluster, dialed by Service
# name through the cluster's VPC-scoped Cloud DNS domain. Engine addressing lives
# in the systemd env file, not here — nothing in this file selects a shard.

role: control-plane
hostname: ${hostname}
api_port: ${api_port}
ui_port: ${ui_port}
runtime: ${runtime}
${img_src_line}
docker_host: "unix://${DOCKER_SOCKET}"
project_dir: "${COMPOSE_DIR}"
# No local query engine: federation_workers is the count of Trino workers this node
# starts, and it starts none.
federation_workers: 0
engine: trino
engine_url: "${ENGINE_URL:-}"
materialize_url: "${MATERIALIZE_URL:-}"
obs_mode: ${OBS_MODE:-none}
otlp_endpoint: "${OTLP_ENDPOINT:-}"
demo: ${demo_flag}
dq_checker: ${DQ_CHECKER:-none}
YAML

  else
    cat > "${PROVISA_HOME}/config.yaml" <<YAML
# Provisa configuration — secondary node
#
# Machine-specific (this node only):
#   hostname, api_port, federation_workers, runtime, docker_host, project_dir
#
# This node does NOT run PostgreSQL, Redis, MinIO, or Trino coordinator.
# Those are singletons on the primary — shared across the entire cluster.
# Shared application config (data sources, policies, semantic model) is read
# from PostgreSQL on the primary at runtime; nothing needs to be copied here.

role: secondary
hostname: ${hostname}
api_port: ${api_port}
ui_port: ${ui_port}
runtime: ${runtime}
${img_src_line}
docker_host: "unix://${DOCKER_SOCKET}"
project_dir: "${COMPOSE_DIR}"
federation_workers: ${TRINO_WORKERS}

# Singleton services — primary node endpoints
# These are intentionally single-instance. Do not run local copies.
pg_host: ${PRIMARY_IP}          # shared schema and application config
redis_host: ${PRIMARY_IP}       # shared cache and subscription state
minio_host: ${PRIMARY_IP}       # shared object store
trino_coordinator_host: ${PRIMARY_IP}  # all Trino workers register here
YAML
  fi

  ok "Config written to ${PROVISA_HOME}/config.yaml"
}

# ── Install CLI ────────────────────────────────────────────────────────────────
install_cli() {
  mkdir -p "$LOCAL_BIN"
  cp "${APPDIR}/provisa-cli" "${LOCAL_BIN}/provisa"
  chmod +x "${LOCAL_BIN}/provisa"
  ok "CLI installed to ${LOCAL_BIN}/provisa"

  for rc in "${HOME}/.bashrc" "${HOME}/.zshrc"; do
    [ -f "$rc" ] || continue
    if ! grep -q "PROVISA_DOCKER_HOST" "$rc" 2>/dev/null; then
      printf '\n# Provisa Docker runtime\nexport DOCKER_HOST="%s"\n' \
        "unix://${DOCKER_SOCKET}" >> "$rc"
    fi
  done

  case ":${PATH}:" in
    *":${LOCAL_BIN}:"*) ;;
    *)
      printf "\n${CYAN}[provisa]${NC} Add %s to your PATH:\n" "$LOCAL_BIN"
      printf "  echo 'export PATH=\"\$HOME/.local/bin:\$PATH\"' >> ~/.bashrc\n"
      printf "  source ~/.bashrc\n\n"
      ;;
  esac
}

# ── Load balancer guidance (printed after primary setup) ──────────────────────
print_lb_guidance() {
  local hostname api_port
  hostname="$(grep '^hostname:' "${PROVISA_HOME}/config.yaml" | awk '{print $2}')"
  api_port="$(grep '^api_port:' "${PROVISA_HOME}/config.yaml" | awk '{print $2}')"

  printf "\n${BOLD}Horizontal Scaling${NC}\n"
  printf "To add capacity, install Provisa on additional machines and choose ${BOLD}Secondary${NC}.\n"
  printf "Provide this node's IP when prompted: ${BOLD}%s${NC}\n\n" "$hostname"
  printf "Once secondaries are running, place all nodes behind a load balancer.\n"
  printf "Example nginx upstream block:\n\n"
  printf "${CYAN}"
  cat <<NGINX
  upstream provisa {
      least_conn;
      server ${hostname}:${api_port};   # primary
      # server <secondary-1-ip>:${api_port};
      # server <secondary-2-ip>:${api_port};
      keepalive 32;
  }

  server {
      listen 80;
      location / {
          proxy_pass         http://provisa;
          proxy_http_version 1.1;
          proxy_set_header   Connection "";
          proxy_set_header   Host \$host;
          proxy_set_header   X-Real-IP \$remote_addr;
      }
      # Arrow Flight (gRPC) — separate listener, TCP passthrough
      listen 8815;
      location / {
          grpc_pass grpc://provisa;
      }
  }
NGINX
  printf "${NC}"
  printf "\nFirewall: secondaries need inbound 8000 (API) and 8815 (Flight).\n"
  printf "Primary needs inbound 5432 (PG), 6379 (Redis), 9000 (MinIO), 8080 (Trino) from secondaries only.\n\n"
}

# ── Main ───────────────────────────────────────────────────────────────────────
main() {
  printf "\n${BOLD}Provisa — First Launch Setup${NC}\n"
  printf "═══════════════════════════════════════════\n\n"

  mkdir -p "$PROVISA_HOME"

  # Env-only refresh: the node is already provisioned at this version, so the only thing that
  # can have changed is the environment the caller exported. Rewriting the EnvironmentFile and
  # restarting is the whole job.
  if [ "$REFRESH_ENV" = true ]; then
    install_systemd
    ok "Environment refreshed from the current startup environment."
    return
  fi

  # NixOS: its settings come before anything is asked or written. Docker is asked for below,
  # once the answers say whether this install runs under it.
  if is_nixos; then
    nixos_preinstall "${APPDIR}/nixos/preinstall.nix" false
  fi

  resolve_deployment   # sets DEPLOY_ENGINE OBS_MODE INSTALL_DEMO DEMO_MODE NEEDS_DOCKER

  if is_nixos && [ "$NEEDS_DOCKER" = true ]; then
    nixos_preinstall "${APPDIR}/nixos/preinstall.nix" true
  fi

  # ── Native tier (default): a Python venv, no Docker ──
  # Single-node — no primary/secondary role prompt; the venv serves everything.
  if [ "$NEEDS_DOCKER" = false ]; then
    # The native tier is single-node. A multi-node deploy (Terraform passes
    # --role secondary) only makes sense on the Trino/Docker tier, so fail loud
    # rather than silently degrading a secondary into a standalone primary.
    if [ "$CLI_ROLE" = "secondary" ] || [ "$CLI_ROLE" = "control-plane" ]; then
      err "engine=${DEPLOY_ENGINE} runs the single-node native tier, which has no ${CLI_ROLE} role."
      err "For a multi-node cluster set PROVISA_ENGINE=trino (the Docker tier)."
      exit 1
    fi
    info "Setting up Provisa (native — no Docker)..."
    ROLE=primary
    setup_native_venv
    stage_native_assets
    write_config          # runtime=native
    install_cli

    if [ "$NON_INTERACTIVE" = true ]; then
      install_systemd
    fi

    printf '%s' "$PROVISA_VERSION" > "$SENTINEL"
    ok "First-launch setup complete (native — no Docker)."

    if [ "$NON_INTERACTIVE" = true ]; then
      ok "Node configured (native). systemd service enabled and started."
      return
    fi
    printf "\n${GREEN}${BOLD}Provisa is ready.${NC}\n"
    printf "Run: ${BOLD}provisa start${NC}\n\n"
    return
  fi

  # ── Docker tier: bundled rootless dockerd + airgap image tarballs ──
  info "Setting up Provisa (no internet required)..."

  start_docker
  ask_role

  if [ "$ROLE" = "secondary" ]; then
    ask_primary_ip
  fi

  ask_ram_budget
  load_images
  stage_compose
  load_trino_plugins
  write_protocol_overlay
  write_demo_overlay
  ensure_tls_certs
  write_node_overlay
  write_secondary_compose
  write_control_plane_compose
  write_config
  install_cli

  if [ "$NON_INTERACTIVE" = true ]; then
    install_systemd
  fi

  printf '%s' "$PROVISA_VERSION" > "$SENTINEL"
  ok "First-launch setup complete."

  if [ "$NON_INTERACTIVE" = true ]; then
    ok "Node configured as ${ROLE}. systemd service enabled and started."
    return
  fi

  if [ "$ROLE" = "primary" ]; then
    printf "\n${GREEN}${BOLD}Provisa primary node is ready.${NC}\n"
    printf "Run: ${BOLD}provisa start${NC}\n"
    print_lb_guidance
  elif [ "$ROLE" = "control-plane" ]; then
    printf "\n${GREEN}${BOLD}Provisa control plane is ready.${NC}\n"
    printf "Run: ${BOLD}provisa start${NC}\n\n"
    printf "Control-plane database: Cloud SQL. Query engines: the GKE engine cluster.\n\n"
  else
    printf "\n${GREEN}${BOLD}Provisa secondary node is ready.${NC}\n"
    printf "Run: ${BOLD}provisa start${NC}\n\n"
    printf "This node will serve API traffic and Trino workers.\n"
    printf "Data plane (PostgreSQL, Redis, MinIO) is on the primary at ${BOLD}%s${NC}.\n\n" "$PRIMARY_IP"
  fi
}

main "$@"
