#!/usr/bin/env bash
# Vendor the Splunk Common Information Model add-on (Splunk_SA_CIM 8.9.0) into .splunk-cim/,
# which docker-compose.test.yml bind-mounts onto /opt/splunk/etc/apps/Splunk_SA_CIM.
#
# Why vendor it: splunk/splunk:latest ships only the core apps, so a stock container exposes just
# its two sample data models (internal_audit_logs, internal_server). The CIM add-on's models —
# Authentication, Web, Network_Traffic, Endpoint, … — are what a real Splunk deployment queries,
# and one data model is one Calcite/Trino table (TrinoSplunkConnector, no customTables, so the
# adapter's dynamic-discovery path enumerates GET /services/data/models). Vendoring rather than
# setting SPLUNK_APPS_URL keeps container boot off the network; the already-420s start_period has
# no room for a download.
#
# CIM models ship UNACCELERATED, which is correct here: acceleration only backs `tstats`, and the
# Calcite adapter issues `| datamodel <model> <object> search`, which reads the raw events.
#
# Where it comes from (maintainer 2026-12-16): the licensed archive is held in a private image,
# ghcr.io/simpleishard-llc/splunk-cim, pinned here by digest. The image is FROM scratch with one
# file, /splunk-cim.tgz, whose single top-level directory is Splunk_SA_CIM/. Reading it needs a
# `docker login ghcr.io` whose token can read the package (CI: GITHUB_TOKEN with packages: read;
# a developer: a personal token with read:packages).
set -euo pipefail
cd "$(dirname "$0")/.."

VERSION="8.9.0"
IMAGE="ghcr.io/simpleishard-llc/splunk-cim@sha256:ecf4323481ae45eb0f923e63a8ff95f8a3eaff54d60b39ac1118d2a4207f06ef"
DEST=".splunk-cim/Splunk_SA_CIM"
CACHE="${PROVISA_SPLUNK_CIM_CACHE:-$HOME/.cache/provisa-splunk-cim}"

# Idempotence is keyed on the extracted models the tests actually read, never on the directory or
# the tarball existing. A half-extracted tree or an empty mount point must re-fetch, not report
# success — a marker-path probe that answers "present" for a broken tree turns a real failure into
# a silent skip downstream. The version is checked too, so a tree vendored from an older release is
# replaced.
if [ -f "$DEST/default/data/models/Authentication.json" ] \
   && [ -f "$DEST/default/data/models/Web.json" ] \
   && [ -f "$DEST/default/data/models/Network_Traffic.json" ] \
   && grep -q "^version *= *$VERSION\$" "$DEST/default/app.conf" 2>/dev/null; then
  echo "Splunk_SA_CIM $VERSION already vendored at $DEST ($(ls "$DEST/default/data/models"/*.json | wc -l | tr -d ' ') data models)"
  exit 0
fi

mkdir -p "$CACHE"
TARBALL="$CACHE/Splunk_SA_CIM-$VERSION.tgz"

if [ ! -s "$TARBALL" ]; then
  echo "Pulling Splunk_SA_CIM $VERSION from $IMAGE"
  # The image is built for linux/amd64 only; naming the platform lets an arm64 host read it too.
  # The command is never run (a scratch image has none): create only gives docker cp a container.
  CID=$(docker create --platform linux/amd64 "$IMAGE" /splunk-cim)
  trap 'docker rm -f "$CID" >/dev/null' EXIT
  docker cp "$CID:/splunk-cim.tgz" "$TARBALL.part"
  if ! tar tzf "$TARBALL.part" >/dev/null 2>&1; then
    echo "FAIL: /splunk-cim.tgz in $IMAGE is not a gzip tarball" >&2
    rm -f "$TARBALL.part"
    exit 1
  fi
  mv "$TARBALL.part" "$TARBALL"
fi

echo "Extracting to $DEST"
rm -rf .splunk-cim
mkdir -p .splunk-cim
# The tarball's single top-level directory is the app name; strip nothing, it already unpacks to
# Splunk_SA_CIM/.
tar xzf "$TARBALL" -C .splunk-cim

MODELS="$DEST/default/data/models"
[ -d "$MODELS" ] || { echo "FAIL: no $MODELS in the extracted add-on — tarball layout changed" >&2; exit 1; }
COUNT=$(ls "$MODELS"/*.json 2>/dev/null | wc -l | tr -d ' ')
[ "$COUNT" -gt 0 ] || { echo "FAIL: $MODELS contains no data models" >&2; exit 1; }
grep -q "^version *= *$VERSION\$" "$DEST/default/app.conf" \
  || { echo "FAIL: $DEST/default/app.conf does not name version $VERSION" >&2; exit 1; }

# Splunk writes local/ and metadata/local.meta into an app directory at load, so the bind mount is
# read-write; pre-create them here so the container never has to mkdir into the mount root.
mkdir -p "$DEST/local" "$DEST/metadata"

echo "Vendored Splunk_SA_CIM $VERSION — $COUNT data models at $MODELS"
