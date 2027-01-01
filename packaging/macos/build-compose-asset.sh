#!/usr/bin/env bash
# Package the Docker tier's compose tree as a release asset (REQ-227): provisa-compose-<version>.tar.gz.
# Provisa.dmg does not carry it; first-launch.sh (stage_compose) takes it from beside the installer,
# else downloads it from the release, when the chosen deployment runs on Docker.
#
# Usage: build-compose-asset.sh <version> <out-dir>
set -euo pipefail

VERSION="${1:?usage: build-compose-asset.sh <version> <out-dir>}"
OUT_DIR="${2:?usage: build-compose-asset.sh <version> <out-dir>}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

tree="$(mktemp -d)"
trap 'rm -rf "$tree"' EXIT

# From the commit, not the working tree: trino/ and config/ collect files at run time that hold
# credentials (.gitignore).
git -C "$REPO_ROOT" archive HEAD \
  docker-compose.core.yml docker-compose.app.yml docker-compose.airgap.yml \
  docker-compose.trino-internal-tls.yml docker-compose.observability.yml docker-compose.demo.yml \
  config db trino observability demo/files | tar -xf - -C "$tree"

# The demo services run the images the demo image tarball holds: there is no build context on the
# user's machine (packaging/windows/build-container.ps1 rewrites the same two lines).
sed -e 's|build: \./demo/petstore_server|image: provisa/petstore-demo:local|' \
    -e 's|build: \./demo/graphql_server|image: provisa/graphql-demo:local|' \
  "${tree}/docker-compose.demo.yml" > "${tree}/demo.yml"
mv "${tree}/demo.yml" "${tree}/docker-compose.demo.yml"
if grep -q 'build:' "${tree}/docker-compose.demo.yml"; then
  echo "docker-compose.demo.yml builds a service the demo image tarball does not hold" >&2
  exit 1
fi

# The plugins are their own release asset (provisa-trino-plugins-<version>.tar.gz).
rm -rf "${tree}/trino/plugins"
# docker-compose.core.yml mounts it, and everything in it is written at run time (.gitignore).
mkdir -p "${tree}/trino/codehost-client"

mkdir -p "$OUT_DIR"
tar -czf "${OUT_DIR}/provisa-compose-${VERSION}.tar.gz" -C "$tree" .
echo "Wrote ${OUT_DIR}/provisa-compose-${VERSION}.tar.gz"
