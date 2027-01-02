#!/usr/bin/env bash
# First-launch setup. Native tier: stage the prebuilt runtime shipped on the DMG (a
# python-build-standalone interpreter with provisa already installed) — a copy, fully
# offline. Docker tier: bring up the stack on the user's own Docker (Docker Desktop /
# colima) — no VM.
# Called by provisa-launcher on first run only.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Provisa.app itself: this script is Provisa.app/Contents/MacOS/first-launch.sh, so the directory
# holding the app is where files placed beside the installer are.
BUNDLE_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"
RESOURCES="${BUNDLE_DIR}/Contents/Resources"
PROVISA_HOME="${PROVISA_INSTALL_DIR:-${HOME}/.provisa}"
SENTINEL="${PROVISA_HOME}/.first-launch-complete"

ARCH="$(uname -m)"
case "$ARCH" in
  arm64)  BIN_ARCH="arm64" ;;
  *)
    printf "[provisa] Unsupported architecture: %s (Provisa for macOS requires Apple Silicon)\n" "$ARCH" >&2
    exit 1
    ;;
esac

# Release version baked into the bundle (Resources/VERSION): the staged runtime's version
# (restaged when it differs) and the release assets fetched for this build.
PROVISA_VERSION="${PROVISA_VERSION:-$(cat "${RESOURCES}/VERSION" 2>/dev/null || true)}"

RED='\033[0;31m'; GREEN='\033[0;32m'; CYAN='\033[0;36m'; BOLD='\033[1m'; DIM='\033[2m'; NC='\033[0m'
info() { printf "${CYAN}[provisa]${NC} %s\n" "$*"; }
ok()   { printf "${GREEN}[provisa]${NC} %s\n" "$*"; }
err()  { printf "${RED}[provisa]${NC} %s\n" "$*" >&2; }
# macOS ships /bin/bash 3.2 (ScriptRunner invokes /bin/bash), which lacks the
# ${var,,} lowercase expansion — use this helper instead.
_lc() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]'; }
# ── Stage this release's images ──────────────────────────────────────────────
# A directory of image tarballs (images, obs-images, demo-images) records two things: .version, the
# release its files are from, written once they are all there, and .loaded, written once Docker has
# them all. One of another release, or with no .version, is emptied and staged again: an upgrade
# must not run the old release's images.
images_staged() { [ -f "$1/.version" ] && [ "$(cat "$1/.version")" = "$PROVISA_VERSION" ]; }
images_loaded() { images_staged "$1" && [ -f "$1/.loaded" ]; }

# The Trino engine image is its own release asset, the Hive metastore, MinIO and its client are
# another, and the core images are one asset each. Called plainly, never in a condition, where bash
# would go on past a failed copy.
stage_images() {
  local staged="${PROVISA_HOME}/images" tier="${PROVISA_HOME}/trino-tier-images-download"
  if images_staged "$staged"; then return 0; fi
  unpack_release_asset "Trino engine image" "provisa-trino-image-${PROVISA_VERSION}.tar.gz" "$staged"
  unpack_release_asset "Hive metastore and MinIO images" "provisa-trino-tier-images-${PROVISA_VERSION}.tar.gz" "$tier"
  mv "$tier"/*.tar.gz "$staged/"
  rm -rf "$tier"
  acquire_core_images "$PROVISA_VERSION" "$staged"
  printf '%s' "$PROVISA_VERSION" > "${staged}/.version"
}

# ── Put a release asset's files in a directory (local-first, else download) ───
# Empties <dir> and extracts this release's asset <filename> into it: the copy beside the installer
# (_core_asset_local), which needs no network, else one downloaded from the release. Exits, naming
# the file, when neither has it; <dir> is untouched then.
# Usage: unpack_release_asset <label> <filename> <dir>
unpack_release_asset() {
  local label="$1" filename="$2" dir="$3" src downloaded=""
  if src="$(_core_asset_local "$filename")"; then
    info "Extracting ${label} from ${src} (offline)..."
  else
    src="${PROVISA_HOME}/${filename}"
    downloaded="$src"
    info "Downloading ${filename}..."
    if ! download_release_asset simpleishard-llc/provisa "$PROVISA_VERSION" "$filename" "$src"; then
      rm -f "$src"
      err "${label} not found. Place ${filename} beside the installer, or connect to the network, and re-run."
      exit 1
    fi
  fi
  rm -rf "$dir"
  mkdir -p "$dir"
  tar -xzf "$src" -C "$dir"
  if [ -n "$downloaded" ]; then rm -f "$downloaded"; fi
}

# ── Stage the Trino plugins into the compose tree ────────────────────────────
# docker-compose.core.yml mounts ./trino/plugins/<name> into the engine, and Trino does not start on
# an empty plugin directory ("No service providers of type io.trino.spi.Plugin"). The plugins are
# their own release asset. Runs after stage_compose, which creates compose/trino.
stage_trino_plugins() {
  local dir="${PROVISA_HOME}/compose/trino/plugins"
  if [ -f "${dir}/.version" ] && [ "$(cat "${dir}/.version")" = "$PROVISA_VERSION" ]; then
    return 0
  fi
  unpack_release_asset "Trino plugins" "provisa-trino-plugins-${PROVISA_VERSION}.tar.gz" "$dir"
  printf '%s' "$PROVISA_VERSION" > "${dir}/.version"
  ok "Trino plugins staged to ${dir}"
}

# ── Self-install to /Applications when running from DMG ──────────────────────
install_to_applications() {
  local app_dst="/Applications/Provisa.app"
  # Only auto-install when launched directly from a mounted DMG volume
  if [[ "$BUNDLE_DIR" != /Volumes/* ]]; then
    return 0
  fi
  if [ -d "$app_dst" ]; then
    info "Updating existing installation at ${app_dst}..."
    rm -rf "$app_dst"
  else
    info "Installing Provisa to /Applications..."
  fi
  if cp -rp "$BUNDLE_DIR" "$app_dst" 2>/dev/null; then
    ok "Installed to /Applications/Provisa.app"
  else
    osascript -e "do shell script \"cp -rp '$BUNDLE_DIR' '$app_dst'\" with administrator privileges"
    ok "Installed to /Applications/Provisa.app"
  fi
}

# ── Prompt for hostname ───────────────────────────────────────────────────────
ask_hostname() {
  local default="localhost"
  local hostname=""

  hostname=$(osascript <<APPLESCRIPT 2>/dev/null
    set defaultHost to "localhost"
    set result to display dialog "What hostname should Provisa use?" ¬
      default answer defaultHost ¬
      with title "Provisa Setup" ¬
      buttons {"Cancel", "Continue"} ¬
      default button "Continue"
    return text returned of result
APPLESCRIPT
  ) || hostname="$default"

  hostname="${hostname//[[:space:]]/}"
  [ -z "$hostname" ] && hostname="$default"
  echo "$hostname"
}

# ── Check if a TCP port is free on the host ──────────────────────────────────
check_port_free() {
  local port="$1"
  ! lsof -iTCP:"$port" -sTCP:LISTEN -t &>/dev/null
}

# ── Generic port prompt with conflict check ───────────────────────────────────
_ask_port() {
  local label="$1"
  local default="$2"
  local dialog_text="$3"
  local port=""

  port=$(osascript <<APPLESCRIPT 2>/dev/null
    set result to display dialog "${dialog_text}" ¬
      default answer "${default}" ¬
      with title "Provisa Setup" ¬
      buttons {"Cancel", "Continue"} ¬
      default button "Continue"
    return text returned of result
APPLESCRIPT
  ) || port="$default"

  port="${port//[[:space:]]/}"

  if ! [[ "$port" =~ ^[0-9]+$ ]] || [ "$port" -lt 1024 ] || [ "$port" -gt 65535 ]; then
    info "Invalid port '${port}' — defaulting to ${default}."
    port="$default"
  fi

  if ! check_port_free "$port"; then
    info "Port ${port} is already in use — defaulting to ${default}."
    if ! check_port_free "$default"; then
      err "Default ${label} port ${default} is also in use. Edit ~/.provisa/config.yaml after setup."
    fi
    port="$default"
  fi

  echo "$port"
}

# ── Prompt for UI port ────────────────────────────────────────────────────────
ask_ui_port() {
  _ask_port "UI" "3000" "Which port should the Provisa web UI listen on?"
}

# ── Prompt for API port ───────────────────────────────────────────────────────
ask_api_port() {
  _ask_port "API" "8000" "Which port should the Provisa API listen on?"
}

# ── Prompt for Flight port ────────────────────────────────────────────────────
ask_flight_port() {
  _ask_port "Flight" "8815" "Which port should the Provisa Arrow Flight server listen on?"
}

# ── Stage compose files into ~/.provisa/compose/ ─────────────────────────────
# The Docker tier runs `docker compose -f ~/.provisa/compose/...` on the user's
# own Docker; the compose files + observability/ config live here (project_dir).
# They come from the release asset provisa-compose-<version>.tar.gz (build-compose-asset.sh), once
# per release: Provisa.dmg carries the native tier only.
stage_compose() {
  local dest="${PROVISA_HOME}/compose"
  mkdir -p "$dest"
  if [ ! -f "${dest}/.version" ] || [ "$(cat "${dest}/.version")" != "$PROVISA_VERSION" ]; then
    local tree="${PROVISA_HOME}/compose-download" d
    unpack_release_asset "The Docker tier's compose files" "provisa-compose-${PROVISA_VERSION}.tar.gz" "$tree"
    # Always overwrite compose YAMLs — never allow stale files from a prior install
    cp "$tree"/docker-compose.*.yml "$dest/"
    # Stage support dirs only if not present (preserve user edits). Docker creates a bind mount's
    # missing directory empty, so an empty one holds no edits.
    for d in config db trino observability demo/files; do
      if [ -z "$(ls -A "${dest}/${d}" 2>/dev/null)" ]; then
        mkdir -p "${dest}/${d}"
        cp -R "${tree}/${d}/." "${dest}/${d}/"
      fi
    done
    rm -rf "$tree"
    printf '%s' "$PROVISA_VERSION" > "${dest}/.version"
  fi
  # dest_otel used below for OTel jar detection
  local dest_otel="${dest}/observability/trino-otel"
  mkdir -p "$dest_otel"
  # Write TRINO_JAVA_TOOL_OPTIONS to compose .env when the jar is present.
  # docker-compose.yml passes this to Trino: JAVA_TOOL_OPTIONS: "${TRINO_JAVA_TOOL_OPTIONS:-}"
  local env_file="${dest}/.env"
  local otel_jar="${dest_otel}/opentelemetry-javaagent.jar"
  if [ -f "$otel_jar" ]; then
    if ! grep -q "TRINO_JAVA_TOOL_OPTIONS" "$env_file" 2>/dev/null; then
      printf '\nTRINO_JAVA_TOOL_OPTIONS=-javaagent:/etc/trino/otel/opentelemetry-javaagent.jar -Dotel.service.name=trino\n' \
        >> "$env_file"
    fi
  fi

  # Write port variables so docker-compose.prod.yml can substitute them.
  # These are read from config.yaml (written before stage_compose is called).
  local cfg="${PROVISA_HOME}/config.yaml"
  if [ -f "$cfg" ]; then
    local _api _ui _flight
    _api="$(grep -E '^api_port:' "$cfg" | awk '{print $2}' | tr -d '[:space:]')"
    _ui="$(grep -E '^ui_port:' "$cfg" | awk '{print $2}' | tr -d '[:space:]')"
    _flight="$(grep -E '^flight_port:' "$cfg" | awk '{print $2}' | tr -d '[:space:]')"
    [ -n "$_api" ]    && { grep -q "^API_PORT="    "$env_file" 2>/dev/null || printf 'API_PORT=%s\n'    "$_api"    >> "$env_file"; }
    [ -n "$_ui" ]     && { grep -q "^UI_PORT="     "$env_file" 2>/dev/null || printf 'UI_PORT=%s\n'     "$_ui"     >> "$env_file"; }
    [ -n "$_flight" ] && { grep -q "^FLIGHT_PORT=" "$env_file" 2>/dev/null || printf 'FLIGHT_PORT=%s\n' "$_flight" >> "$env_file"; }
  fi

  ok "Compose files staged to ${dest}"
}

# ── Write config ──────────────────────────────────────────────────────────────
# Runs only while setup is not complete (main), so a config already there is a stopped setup's:
# the choices just made replace it.
write_config() {
  mkdir -p "$PROVISA_HOME"

  local hostname ui_port api_port flight_port

  # Non-interactive mode: read from env vars (set by SwiftUI wizard)
  if [[ -n "${PROVISA_NONINTERACTIVE:-}" ]]; then
    hostname="${PROVISA_HOSTNAME:-localhost}"
    ui_port="${PROVISA_UI_PORT:-3000}"
    api_port="${PROVISA_API_PORT:-8000}"
    flight_port="${PROVISA_FLIGHT_PORT:-8815}"
  else
    hostname="$(ask_hostname)"
    ui_port="$(ask_ui_port)"
    api_port="$(ask_api_port)"
    flight_port="$(ask_flight_port)"
  fi

  info "Hostname: ${hostname}  |  UI: ${ui_port}  |  API: ${api_port}  |  Flight: ${flight_port}"

  # Deployment fields (resolve_deployment ran first). Native tier runs the venv
  # directly; the Docker tier runs docker compose on the user's own Docker.
  # image_source records how the Docker tier's images were obtained: `build`
  # (host `docker compose build`) or `tarball` (airgapped `docker load` — the CLI
  # then adds docker-compose.airgap.yml so build: services resolve to loaded tags).
  local runtime demo_flag
  if [ "${NEEDS_DOCKER:-false}" = false ]; then
    runtime="native"
  else
    runtime="docker"
  fi
  [ "${INSTALL_DEMO:-n}" = "y" ] || [ "${INSTALL_DEMO:-n}" = "Y" ] && demo_flag=true || demo_flag=false

  cat > "${PROVISA_HOME}/config.yaml" <<YAML
# Provisa configuration — generated by installer
# version records the release that wrote this config; the launcher compares it to
# the bundle's Resources/VERSION and offers to overwrite a config from an earlier
# release (whose shape may predate keys the current CLI requires, e.g. runtime).
version: ${PROVISA_VERSION:-dev}
# project_dir holds the compose files for the Docker tier (docker compose -f ...).
project_dir: "${PROVISA_HOME}/compose"
hostname: ${hostname}
ui_port: ${ui_port}
api_port: ${api_port}
flight_port: ${flight_port}
auto_open_browser: true
runtime: ${runtime}
image_source: ${IMAGE_SOURCE:-build}
federation_workers: ${FED_WORKERS:-0}
# Deployment (REQ-972..979): the CLI starts the app with this engine env; when demo
# is true it opens the UI at ?tour=1 to auto-start the guided tour.
engine: ${DEPLOY_ENGINE:-duckdb}
engine_url: "${PROVISA_ENGINE_URL:-}"
materialize_url: "${PROVISA_MATERIALIZE_URL:-}"
trino_host: "${PROVISA_TRINO_HOST:-}"
trino_port: "${PROVISA_TRINO_PORT:-}"
obs_mode: ${OBS_MODE:-none}
otlp_endpoint: "${PROVISA_OTLP_ENDPOINT:-}"
demo: ${demo_flag}
# REQ-1443: the optional external data-quality checker (none|soda|gx). scripts/provisa turns it into
# the PROVISA_EXTRAS docker build arg; the native venv installs the matching pyproject extra.
dq_checker: ${DQ_CHECKER:-none}
YAML
  ok "Config written to ${PROVISA_HOME}/config.yaml"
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

# ── Resolve the deployment the wizard chose into install globals ─────────────
# Reads wizard env (SwiftUI wizard / non-interactive install). Everything defaults
# to the self-contained NATIVE tier; Docker is provisioned only when a choice needs it.
#   PROVISA_ENGINE       duckdb (default, native) | trino (Docker) | <external engine key>
#   PROVISA_OBS_MODE     none (default) | docker (bundled collector+prometheus+grafana
#                        integration demo) | collector (redirect OTLP to an existing collector)
#   PROVISA_INSTALL_DEMO n (default) | y
#   PROVISA_DEMO_MODE    native (default — host mock servers) | docker
#   PROVISA_DQ_CHECKER   none (default) | soda | gx — REQ-1443's external data-quality checker,
#                        installed as a pyproject extra only when the operator names one
# Sets globals: DEPLOY_ENGINE OBS_MODE INSTALL_DEMO DEMO_MODE NEEDS_DOCKER DQ_CHECKER
resolve_deployment() {
  DEPLOY_ENGINE="${PROVISA_ENGINE:-duckdb}"
  OBS_MODE="${PROVISA_OBS_MODE:-none}"
  INSTALL_DEMO="${PROVISA_INSTALL_DEMO:-n}"
  DEMO_MODE="${PROVISA_DEMO_MODE:-native}"
  DQ_CHECKER="${PROVISA_DQ_CHECKER:-none}"
  NEEDS_DOCKER=false
  [ "$DEPLOY_ENGINE" = "trino" ] && NEEDS_DOCKER=true
  [ "$OBS_MODE" = "docker" ] && NEEDS_DOCKER=true
  { [ "$(_lc "$INSTALL_DEMO")" = "y" ] && [ "$DEMO_MODE" = "docker" ]; } && NEEDS_DOCKER=true
  apply_demo_checker_default
  ok "Deployment: engine=${DEPLOY_ENGINE} obs=${OBS_MODE} demo=${INSTALL_DEMO}/${DEMO_MODE} docker=${NEEDS_DOCKER} dq=${DQ_CHECKER}"
}

# ── Download a release asset ──────────────────────────────────────────────────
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

# ── Acquire an add-on image set: local-first, download last (airgap seam) ─────
# Discovery order — the first four are OFFLINE. An enterprise builds a fully
# airgapped install by pre-staging the tarball beside the installer:
#   1. installer-adjacent dir (next to the .app / DMG root)  ← the airgap seam
#   2. this script's dir
#   3. ~/Downloads/
#   4. any mounted volume (/Volumes/*)
#   5. GitHub release download (only if nothing staged AND the add-on was selected)
# Usage: acquire_addon <label> <filename> <dest_dir> <selected: y|n>
acquire_addon() {
  local label="$1" filename="$2" dest_dir="$3" selected="$4"

  if images_staged "$dest_dir"; then
    info "${label} already present — skipping."
    return 0
  fi
  rm -rf "$dest_dir"
  mkdir -p "$dest_dir"

  local src="" cand
  for cand in \
    "$(dirname "$BUNDLE_DIR")/${filename}" \
    "${SCRIPT_DIR}/${filename}" \
    "${HOME}/Downloads/${filename}"; do
    [ -f "$cand" ] && src="$cand" && break
  done
  if [ -z "$src" ]; then
    for cand in "/Volumes/"*"/${filename}"; do
      [ -f "$cand" ] && src="$cand" && break
    done
  fi

  if [ -n "$src" ]; then
    info "Extracting ${label} from ${src} (offline)..."
    tar -xzf "$src" -C "$dest_dir"
    printf '%s' "$PROVISA_VERSION" > "${dest_dir}/.version"
    ok "${label} extracted."
    return 0
  fi

  # Not staged locally — offer/download from GitHub only when selected.
  local version=""
  version="${PROVISA_VERSION:-}"
  if [ -z "$version" ] && command -v provisa &>/dev/null; then
    version="$(provisa version 2>/dev/null | head -1 | awk '{print $NF}')" || version=""
  fi

  local answer=""
  if [[ -n "${PROVISA_NONINTERACTIVE:-}" ]]; then
    answer="$selected"
  elif [ -n "$version" ]; then
    printf "\n${BOLD}%s${NC}\nNot found locally. Download from GitHub? (~1–2 GB) [y/N]: " "$label"
    read -r answer
  else
    printf "(Place %s beside the installer and re-run to install %s offline.)\n" "$filename" "$label"
    answer="n"
  fi

  if [ "$(_lc "$answer")" = "y" ] && [ -n "$version" ]; then
    info "Downloading ${filename}..."
    local tmp="${PROVISA_HOME}/${filename}"
    if download_release_asset simpleishard-llc/provisa "$version" "$filename" "$tmp"; then
      tar -xzf "$tmp" -C "$dest_dir"; rm -f "$tmp"
      printf '%s' "$PROVISA_VERSION" > "${dest_dir}/.version"
      ok "${label} downloaded and extracted."
    else
      err "Download failed. Place ${filename} beside the installer and re-run."
      rm -rf "$dest_dir"
    fi
  else
    info "Skipping ${label}. Install later: place ${filename} beside the installer and re-run."
    rm -d "$dest_dir" 2>/dev/null || true
  fi
}

# ── Acquire the core images: one asset per image, listed in a manifest ────────
# The release publishes each core image (gzipped `docker save` tarball) as its own asset,
# an image of 1 GiB or more as numbered parts, each under GitHub's 2 GiB per-asset limit,
# and lists them with their sha256 in provisa-core-images-arm64-<version>.sha256
# (scripts/ci/package_core_images.sh). The manifest and each asset it lists are found
# where acquire_addon looks (offline first), else downloaded from the release.
# Usage: acquire_core_images <version> <dest_dir>
acquire_core_images() {
  local version="$1" dest_dir="$2"
  local manifest="provisa-core-images-arm64-${version}.sha256"
  local dl="${PROVISA_HOME}/core-images-download" m sum asset file name
  CORE_IMAGES_DOWNLOAD=""
  rm -rf "$dl"
  m="$(_core_asset_local "$manifest")" || {
    m="${dl}/${manifest}"
    _core_asset_download "$manifest" "$version" "$dl" || {
      err "Core images not found. Place ${manifest} and the assets it lists beside the installer and re-run."
      rm -rf "$dl"
      return 1
    }
  }
  info "Assembling core images from ${manifest}..."
  # The manifest on fd 3: the download prompt reads stdin.
  while read -r sum asset <&3; do
    file="$(_core_asset_local "$asset")" || {
      file="${dl}/${asset}"
      _core_asset_download "$asset" "$version" "$dl" || {
        err "Core image asset ${asset} (listed in ${manifest}) not found. Place it beside the installer and re-run."
        rm -f "$dest_dir"/*.tar.gz; rm -rf "$dl"
        return 1
      }
    }
    if [ "$(shasum -a 256 "$file" | awk '{print $1}')" != "$sum" ]; then
      err "Core image asset ${file} does not match its sha256 in ${manifest}. Remove it and re-run."
      rm -f "$dest_dir"/*.tar.gz; rm -rf "$dl"
      return 1
    fi
    # provisa-core-image-<name>-arm64-<version>.tar.gz[.partN] -> <name>.tar.gz; parts are
    # listed in order, so appending them rebuilds the image's tarball.
    name="${asset#provisa-core-image-}"
    name="${name%-arm64-"${version}".tar.gz*}"
    cat "$file" >> "${dest_dir}/${name}.tar.gz"
  done 3< "$m"
  rm -rf "$dl"
  ok "Core images assembled."
}

# Prints the path of a release asset staged offline: installer-adjacent, this script's dir,
# ~/Downloads or a mounted volume. Fails when it is in none.
# Usage: _core_asset_local <asset>
_core_asset_local() {
  local cand
  for cand in \
    "$(dirname "$BUNDLE_DIR")/$1" \
    "${SCRIPT_DIR}/$1" \
    "${HOME}/Downloads/$1" \
    "/Volumes/"*"/$1"; do
    [ -f "$cand" ] && { printf '%s\n' "$cand"; return 0; }
  done
  return 1
}

# Downloads a release asset into <dl_dir>. The first download asks once (unless
# PROVISA_NONINTERACTIVE), and the answer (CORE_IMAGES_DOWNLOAD) holds for the rest.
# Usage: _core_asset_download <asset> <version> <dl_dir>
_core_asset_download() {
  local asset="$1" version="$2" dl="$3"
  [ -n "$version" ] || return 1
  if [ -z "$CORE_IMAGES_DOWNLOAD" ]; then
    if [[ -n "${PROVISA_NONINTERACTIVE:-}" ]]; then
      CORE_IMAGES_DOWNLOAD="y"
    else
      printf "\n${BOLD}Core images${NC}\nNot found locally. Download from GitHub? (~3–4 GB) [y/N]: "
      read -r CORE_IMAGES_DOWNLOAD
    fi
  fi
  [ "$(_lc "$CORE_IMAGES_DOWNLOAD")" = "y" ] || return 1
  mkdir -p "$dl"
  info "Downloading ${asset}..."
  download_release_asset simpleishard-llc/provisa "$version" "$asset" "${dl}/${asset}"
}

# ── Acquire only the add-on image sets the chosen deployment needs ────────────
install_addons() {
  local version="${PROVISA_VERSION:-}"
  if [ -z "$version" ] && command -v provisa &>/dev/null; then
    version="$(provisa version 2>/dev/null | head -1 | awk '{print $NF}')" || version=""
  fi
  # Note: every image of the stack itself (postgres/trino/hive/minio/zaychik/redis/pgbouncer) is
  # acquired by stage_images for ANY Docker tier (slim base ships no images in the DMG).
  # Observability integration demo (collector+prometheus+grafana) — only in docker mode.
  if [ "$OBS_MODE" = "docker" ]; then
    acquire_addon "Observability integration demo" "provisa-obs-images-${version}.tar.gz" "${PROVISA_HOME}/obs-images" "y"
  fi
  # Demo images — only when installing the demo on Docker (native demo uses host mock servers).
  if [ "$(_lc "$INSTALL_DEMO")" = "y" ] && [ "$DEMO_MODE" = "docker" ]; then
    acquire_addon "Demo" "provisa-demo-images-${version}.tar.gz" "${PROVISA_HOME}/demo-images" "y"
  fi
}

# ── Turn a compose extension on or off (REQ-633) ──────────────────────────────
# scripts/provisa adds every ~/.provisa/extensions/*/docker-compose.*.yml to the stack it starts. An
# extension is on when the deployment chose it and its images were acquired (install_addons, which
# reports a failure); otherwise its file is removed.
# Usage: set_extension <observability|demo> <images_dir> <chosen: y|n>
set_extension() {
  local file="${PROVISA_HOME}/extensions/$1/docker-compose.$1.yml"
  if [ "$3" != "y" ] || [ ! -d "$2" ]; then
    rm -f "$file"
    return 0
  fi
  load_images "$2"
  mkdir -p "$(dirname "$file")"
  cp "${PROVISA_HOME}/compose/docker-compose.$1.yml" "$file"
  ok "$1 services added to the Docker stack."
}

# ── Locate a bundled hidden-DMG payload dir by name (next to .app or on a volume) ─
# The prebuilt native runtime ships as hidden DMG content (like images/): discovered
# beside the .app (running from the mounted DMG) or on any mounted volume.
_find_payload() {
  local name="$1" test_glob="$2" bundle_parent cand
  bundle_parent="$(dirname "$BUNDLE_DIR")"
  for cand in "${bundle_parent}/${name}" "${bundle_parent}/.${name}" \
              /Volumes/*/"${name}" /Volumes/*/".${name}"; do
    if [ -d "$cand" ] && ( [ -z "$test_glob" ] || ls "$cand"/$test_glob >/dev/null 2>&1 ); then
      printf '%s' "$cand"; return 0
    fi
  done
  return 1
}

# ── Stop the native tier's servers before an upgrade replaces their runtime ───
# The API and UI servers, then the control plane's PostgreSQL, which `provisa stop` leaves running.
# `provisa start` uses servers that are running, so the old release's would go on.
# Usage: stop_native_servers <venv>
stop_native_servers() {
  local venv="$1"
  # INT ends PostgreSQL without waiting for its clients to leave; it still shuts down cleanly.
  stop_servers_of "$venv" TERM "${PROVISA_HOME}/.native.pid"
  rm -f "${PROVISA_HOME}/.native.pid"
  stop_servers_of "$venv" INT "${PROVISA_HOME}/native/control-pg/postmaster.pid"
}

# A pid file's first line holds the pids. The file outlives a restart of the Mac, and its numbers are
# then other programs': only a process whose command is in <venv> is signalled.
# Usage: stop_servers_of <venv> <signal> <pid_file>
stop_servers_of() {
  local venv="$1" signal="$2" file="$3" pids pid tries
  [ -f "$file" ] || return 0
  pids="$(head -n 1 "$file")"
  for pid in $pids; do
    # One that has just ended by itself is what is wanted.
    if runs_from "$venv" "$pid"; then kill -s "$signal" "$pid" 2>/dev/null || true; fi
  done
  for pid in $pids; do
    tries=0
    while runs_from "$venv" "$pid"; do
      tries=$((tries + 1))
      if [ "$tries" -gt 150 ]; then
        err "Provisa is still running (process ${pid}) and did not stop. Stop it, then re-open Provisa.app."
        exit 1
      fi
      sleep 0.2
    done
  done
}

runs_from() {
  case "$(ps -ww -o command= -p "$2" || true)" in "$1"/*) return 0 ;; esac
  return 1
}

# ── Native tier: stage the prebuilt runtime (REQ-979) ────────────────────────
# The DMG ships `runtime/` — a python-build-standalone interpreter with provisa[embedded],
# uvicorn, mcp-proxy, and the built UI ALREADY installed (build-dmg.sh does the pip work).
# Install here is a copy: no venv creation, no pip, no PyPI. Mirrors the Windows installer
# (packaging/windows/first-launch-native.ps1 Stage-Runtime).
#
# It lands at ~/.provisa/venv — the path scripts/provisa resolves bin/python3 from.
stage_native_runtime() {
  local venv="${PROVISA_HOME}/venv"
  local bundle_ver="${PROVISA_VERSION:-dev}"
  local staged_ver=""
  [ -f "${venv}/.runtime-version" ] && staged_ver="$(cat "${venv}/.runtime-version")"

  # Up to date: a working runtime at the bundle's version -> keep it. A version mismatch
  # ALWAYS restages: an install that shipped a fixed dependency has to actually take.
  if [ -x "${venv}/bin/python3" ] \
     && "${venv}/bin/python3" -c "import provisa" 2>/dev/null \
     && [ "$staged_ver" = "$bundle_ver" ]; then
    ok "Native runtime already staged (${staged_ver})."
    return 0
  fi

  local src
  src="$(_find_payload runtime bin/python3)" || {
    err "Bundled Python runtime not found. Keep the Provisa DMG mounted and re-open Provisa.app."
    exit 1
  }

  info "Staging Python runtime..."
  stop_native_servers "$venv"
  rm -rf "$venv"
  mkdir -p "$venv"
  cp -R "$src"/. "${venv}/"
  # The copied stamp would mark a runtime whose assets are not staged yet as up to date: it is
  # written only once the stage command and the checker's install below have succeeded.
  rm -f "${venv}/.runtime-version"
  # Gatekeeper: everything copied off a downloaded DMG carries com.apple.quarantine, and a
  # quarantined .dylib/.so inside the runtime is refused at load time, not just at launch.
  xattr -dr com.apple.quarantine "$venv" 2>/dev/null || true
  codesign --force --sign - "${venv}/bin/python3" 2>/dev/null || true

  # REQ-294: the one stage command fills these from the machine's configured package index, once;
  # a directory already filled is used without fetching. scripts/provisa points the runtime at them
  # (PROVISA_DUCKDB_EXT_DIR, PROVISA_RUNTIME_DEPS_CACHE).
  info "Staging connector bundles and DuckDB extensions..."
  "${venv}/bin/python3" -I -m provisa.runtime_deps.stage_assets "$PROVISA_HOME" || {
    err "The connector bundles and DuckDB extensions did not stage (see above)."
    exit 1
  }
  install_dq_checker
  printf '%s' "$bundle_ver" > "${venv}/.runtime-version"
  ok "Native runtime ready."
}

# ── REQ-1443: the operator's chosen data-quality checker ─────────────────────
# Not baked into the shipped runtime: soda-core is Elastic License 2.0 and is never
# vendored. `none` (the default) installs nothing, so a default install is fully offline.
# We install the extra's own requirements rather than `provisa[soda]` so pip cannot swap
# the bundled build for a PyPI one.
install_dq_checker() {
  local extra
  case "${DQ_CHECKER:-none}" in
    none) return 0 ;;
    soda) extra="soda" ;;
    gx)   extra="gx" ;;
    *) err "Unknown data-quality checker '${DQ_CHECKER}' (expected none|soda|gx)."; exit 1 ;;
  esac

  local py="${PROVISA_HOME}/venv/bin/python3"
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
    err "Could not install the ${extra} checker. It is not bundled (Elastic License 2.0) and needs network access."
    exit 1
  }
}

# ── Docker tier helpers (user's own Docker — no VM) ──────────────────────────
require_docker() {
  if ! command -v docker >/dev/null 2>&1; then
    err "Docker is required for this deployment (Trino engine and/or Docker observability)."
    err "Install Docker Desktop or colima, start it, then re-open Provisa.app."
    exit 1
  fi
  if ! docker info >/dev/null 2>&1; then
    err "Docker is installed but not running. Start Docker Desktop (or colima) and re-open Provisa.app."
    exit 1
  fi
}

# docker load every saved-image tarball in a dir (docker load handles gzip streams).
load_images() {
  local dir="$1" f
  [ -d "$dir" ] || return 0
  for f in "$dir"/*.tar.gz "$dir"/*.tar; do
    [ -f "$f" ] || continue
    info "  docker load $(basename "$f")"
    docker load -i "$f" >/dev/null
  done
  touch "${dir}/.loaded"
}

# ── Upgrade the Docker tier of a completed install ───────────────────────────
# Once per release: the images, compose files and plugins the install runs are replaced by this
# release's. The images are fetched before the compose files change, so a launch that stops for a
# missing one leaves a stack that still starts. Containers and volumes are not touched.
upgrade_docker_tier() {
  local dirs="images" exts="" ext dir
  if [ -f "${PROVISA_HOME}/extensions/observability/docker-compose.observability.yml" ]; then
    exts="observability"; dirs="$dirs obs-images"
  fi
  if [ -f "${PROVISA_HOME}/extensions/demo/docker-compose.demo.yml" ]; then
    exts="$exts demo"; dirs="$dirs demo-images"
  fi
  for dir in $dirs; do
    if images_loaded "${PROVISA_HOME}/${dir}"; then continue; fi
    require_docker
    if [ "$dir" = images ]; then
      stage_images
    elif ! images_staged "${PROVISA_HOME}/${dir}"; then
      unpack_release_asset "The ${dir}" "provisa-${dir}-${PROVISA_VERSION}.tar.gz" "${PROVISA_HOME}/${dir}"
      printf '%s' "$PROVISA_VERSION" > "${PROVISA_HOME}/${dir}/.version"
    fi
  done
  stage_compose
  stage_trino_plugins
  for ext in $exts; do
    cp "${PROVISA_HOME}/compose/docker-compose.${ext}.yml" "${PROVISA_HOME}/extensions/${ext}/"
  done
  for dir in $dirs; do
    if ! images_loaded "${PROVISA_HOME}/${dir}"; then load_images "${PROVISA_HOME}/${dir}"; fi
  done
}

# ── Install CLI symlink ───────────────────────────────────────────────────────
install_cli() {
  local cli_src="${RESOURCES}/provisa-cli"
  local cli_dst="/usr/local/bin/provisa"
  # The copy may ask for an administrator's password: only when there is something to install.
  if [ -x "$cli_dst" ] && cmp -s "$cli_src" "$cli_dst"; then return 0; fi
  info "Installing provisa CLI to /usr/local/bin/..."
  if [ -w /usr/local/bin ]; then
    cp "$cli_src" "$cli_dst"
    chmod +x "$cli_dst"
  else
    osascript -e "do shell script \"cp '${cli_src}' '${cli_dst}' && chmod +x '${cli_dst}'\" with administrator privileges"
  fi
  ok "CLI installed."
}

# ── Main ──────────────────────────────────────────────────────────────────────
main() {
  info "Install directory: ${PROVISA_HOME}"
  printf '%s' "${PROVISA_HOME}" > "${HOME}/.provisa_home"
  if [ -f "$SENTINEL" ]; then
    # Already set up — update bundle, CLI, and compose YAMLs to latest version
    echo "PROGRESS:staging"
    # An upgrade re-opens a NEWER DMG over an existing install, and each tier the install has
    # stays on the old release until this restages it (no-op when the versions already match).
    # The Docker tier's files may have to be downloaded: before the app is replaced.
    # A config that names no runtime is an earlier release's: scripts/provisa runs it on Docker.
    if ! grep -q '^runtime: native' "${PROVISA_HOME}/config.yaml"; then
      upgrade_docker_tier
    fi
    install_to_applications
    if [ -d "${PROVISA_HOME}/venv" ]; then
      # The checker lives in the runtime being replaced. scripts/provisa reads no key as none.
      DQ_CHECKER="$(sed -n 's/^dq_checker: *//p' "${PROVISA_HOME}/config.yaml")"
      stage_native_runtime
    fi
    echo "PROGRESS:finalize"
    install_cli
    exit 0
  fi

  FED_WORKERS="${PROVISA_WORKERS:-0}"

  printf "\n${BOLD}Provisa — First Launch Setup${NC}\n"
  printf "═══════════════════════════════════════════\n\n"

  mkdir -p "$PROVISA_HOME"
  resolve_deployment      # sets DEPLOY_ENGINE OBS_MODE INSTALL_DEMO DEMO_MODE NEEDS_DOCKER

  # ── Native tier (default): a Python venv, no Docker ──
  if [ "$NEEDS_DOCKER" = false ]; then
    IMAGE_SOURCE=build
    write_config
    echo "PROGRESS:staging"
    stage_native_runtime    # copy the prebuilt interpreter (provisa already installed) to ~/.provisa/venv
    install_to_applications # self-installs to /Applications if running from DMG
    echo "PROGRESS:extensions"
    install_addons          # native demo (host mock servers) needs no images; no-op unless selected
    echo "PROGRESS:finalize"
    install_cli
    touch "$SENTINEL"
    ok "First-launch setup complete (native — no Docker)."
    printf "\n${GREEN}${BOLD}Provisa is ready.${NC}\n"
    if [[ "$BUNDLE_DIR" == /Volumes/* ]]; then
      printf "\nOpening Provisa from /Applications...\n"
      open /Applications/Provisa.app
    else
      printf "Run: ${BOLD}provisa start${NC}\n\n"
    fi
    return 0
  fi

  # ── Docker tier: Trino engine and/or Docker obs/demo, on the user's own Docker ──
  # The Provisa app images (provisa/provisa:local, provisa-ui, zaychik) are built from
  # source at DMG-build time and shipped in the core-images tarball; we docker load them
  # (image_source=tarball → the CLI adds docker-compose.airgap.yml so build: services
  # resolve to the loaded tags). The registry images (postgres/trino/hive/redis/minio) are
  # loaded from the release's assets too, so `docker compose up` pulls nothing.
  require_docker
  IMAGE_SOURCE=tarball
  write_config

  echo "PROGRESS:staging"
  stage_compose           # compose files + config → ~/.provisa/compose/
  stage_trino_plugins     # Trino connector plugins → ~/.provisa/compose/trino/plugins/
  install_to_applications # self-installs to /Applications if running from DMG

  echo "PROGRESS:build"
  stage_images            # acquire the core image assets (local-first, else download)

  echo "PROGRESS:images"
  load_images "${PROVISA_HOME}/images"   # docker load app + core images from the tarball

  echo "PROGRESS:extensions"
  install_addons          # acquire obs/demo image tarballs for the chosen deployment
  local obs_docker=n demo_docker=n
  if [ "$OBS_MODE" = "docker" ]; then obs_docker=y; fi
  if [ "$(_lc "$INSTALL_DEMO")" = "y" ] && [ "$DEMO_MODE" = "docker" ]; then demo_docker=y; fi
  set_extension observability "${PROVISA_HOME}/obs-images" "$obs_docker"
  set_extension demo "${PROVISA_HOME}/demo-images" "$demo_docker"

  echo "PROGRESS:finalize"
  install_cli

  touch "$SENTINEL"
  ok "First-launch setup complete."
  printf "\n${GREEN}${BOLD}Provisa is ready.${NC}\n"

  if [[ "$BUNDLE_DIR" == /Volumes/* ]]; then
    printf "\nOpening Provisa from /Applications...\n"
    open /Applications/Provisa.app
  else
    printf "Run: ${BOLD}provisa start${NC}\n\n"
  fi
}

main "$@"
