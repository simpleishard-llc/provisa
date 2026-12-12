#!/usr/bin/env bash
# Start Provisa using the install-time configuration (core services only, no dev extras).
# Simulates the installed product: postgres + trino + redis, no kafka/mongo/observability.
# Backend runs locally via uvicorn. UI runs on the host via vite.
# Needs cargo: provisa._encoders (the Rust encoders) is built from rust/ with rust/build-local.sh
# when provisa/_encoders.so is missing or older than its Rust sources, before the API starts.

set -euo pipefail

KEEP_DOCKER=false
FAST=false
KEEP_DATA=false  # --keep-data: a named demo reuses its seeded data instead of reseeding from empty
FAULTHANDLER=false  # --faulthandler: backend dumps every thread's stack on kill -USR1 (diagnose a hang)
DEMO=false
DEMO_NAME=""  # "" = standard demo; a name (e.g. "perf") selects a named demo variant
DEMO_FROM_SOURCE=false  # --from-source: a published demo is run from this checkout's demo/named/<name>/
NATIVE=false
IDP=""
SOURCES=()  # optional demo sources (demo/sources/<name>): --source=neo4j --source=mongodb ...
_ARGV=("$@")
_i=0
while [ "$_i" -lt "${#_ARGV[@]}" ]; do
  arg="${_ARGV[$_i]}"
  case "$arg" in
    --keep-docker) KEEP_DOCKER=true ;;
    --fast) FAST=true; KEEP_DOCKER=true ;;
    # --demo is always native: no Docker, in-process engine + embedded PostgreSQL control plane. An optional
    # following bare word (not itself a flag) names a demo variant, e.g. `--demo perf` — the same
    # standard demo machinery, but with a named variant's own data/source setup spliced in below.
    --demo)
      DEMO=true; NATIVE=true
      _next=$((_i + 1))
      if [ "$_next" -lt "${#_ARGV[@]}" ]; then
        case "${_ARGV[$_next]}" in
          --*) ;;
          *) DEMO_NAME="${_ARGV[$_next]}"; _i=$_next ;;
        esac
      fi
      ;;
    --keep-data) KEEP_DATA=true ;;
    --faulthandler) FAULTHANDLER=true ;;
    # The demos this checkout can run: each demo/named/<name>/demo.yaml's title, and whether it is
    # published (pulled as its bundle) or runs from this checkout's demo/named/<name>/.
    --list-demos)
      _here="$(cd "$(dirname "$0")" && pwd)"
      printf '%-18s %-12s %s\n' "NAME" "STATUS" "TITLE"
      # A demo.yaml's order puts it first, lowest first; the rest follow by name.
      for _spec in "$_here"/demo/named/*/demo.yaml; do
        _name="$(basename "$(dirname "$_spec")")"
        _title="$(sed -n 's/^title: *//p' "$_spec" | head -1)"
        _order="$(sed -n 's/^order: *//p' "$_spec" | head -1)"
        if grep -q '^published: *true' "$_spec"; then _status=published; else _status=unpublished; fi
        printf '%s\t%s\t%-18s %-12s %s\n' "${_order:-999999}" "$_name" "$_name" "$_status" "$_title"
      done | sort -t "$(printf '\t')" -k1,1n -k2,2 | cut -f3-
      echo
      echo "Run one:  $0 --demo <name>   (a published demo is pulled as its bundle; the others run from this checkout)"
      exit 0
      ;;
    --from-source) DEMO_FROM_SOURCE=true ;;
    --native) NATIVE=true ;;
    --idp=*) IDP="${arg#--idp=}" ;;
    --source=*) SOURCES+=("${arg#--source=}") ;;
    *) echo "Unknown option: $arg"; echo "Usage: $0 [--keep-docker] [--fast] [--keep-data] [--faulthandler] [--demo [name[@version]]] [--list-demos] [--from-source] [--native] [--idp=basic|firebase] [--source=<name>]..."; echo "  --demo [name[@version]]: standard demo, or a named demo variant (e.g. 'perf' — see demo/named/<name>/). A published demo is pulled as its bundle: its latest, or the version named"; echo "  --list-demos: list the demos this checkout can run"; echo "  --from-source: run a published demo from this checkout's demo/named/<name>/, built here (development)"; echo "  --keep-data: with a named demo, reuse its seeded data; without it the demo is reseeded from empty on every start"; echo "  --faulthandler: run the backend with PYTHONFAULTHANDLER=1 and SIGUSR1 registered; kill -USR1 <backend pid> writes every thread's stack to the backend log without stopping it"; echo "  --source=<name>: provision demo/sources/<name> (a Docker container, primed with data) and include its config fragment"; exit 1 ;;
  esac
  _i=$((_i + 1))
done
if [ -n "$IDP" ] && [ "$IDP" != "basic" ] && [ "$IDP" != "firebase" ]; then
  echo "Unknown IDP: $IDP. Must be 'basic' or 'firebase'"; exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# REQ-2223: a virtual environment out of step with uv.lock stops the start here.
"$SCRIPT_DIR/scripts/ensure-venv-in-step.sh" "$SCRIPT_DIR" || exit 1
# A named demo's directory: this checkout's demo/named/<name>/, or -- for a published demo (REQ-2049)
# -- its bundle, pulled from where the project publishes demos (PROVISA_DEMO_REGISTRY names another)
# into $PROVISA_HOME/demos/<name>/<version>: `--demo weblogs` pulls its latest, `--demo
# weblogs@<version>` that version. A bundle was built once, with its data in it, so its data stores'
# builders (seeder, traffic) do not run here; --from-source builds the demo from the checkout instead.
_DEMO_VERSION=""
case "$DEMO_NAME" in *@*) _DEMO_VERSION="${DEMO_NAME#*@}"; DEMO_NAME="${DEMO_NAME%%@*}" ;; esac
_DEMO_BUNDLED=false
_DEMO_DIR=""
if [ -n "$DEMO_NAME" ]; then
  if [ "$DEMO_FROM_SOURCE" = true ] && [ -n "$_DEMO_VERSION" ]; then
    echo "--demo $DEMO_NAME@$_DEMO_VERSION names a published version; --from-source runs the checkout's. Choose one."; exit 1
  fi
  if [ -n "$_DEMO_VERSION" ]; then
    _DEMO_BUNDLED=true
  elif [ "$DEMO_FROM_SOURCE" = false ] && [ -f "$SCRIPT_DIR/demo/named/$DEMO_NAME/demo.yaml" ] \
      && grep -qx 'published: true' "$SCRIPT_DIR/demo/named/$DEMO_NAME/demo.yaml"; then
    _DEMO_BUNDLED=true
  fi
  if [ "$_DEMO_BUNDLED" = true ]; then
    _PULL_SPEC="$DEMO_NAME${_DEMO_VERSION:+@$_DEMO_VERSION}"
    echo "Named demo '$DEMO_NAME': pulling its bundle ($_PULL_SPEC)..."
    _DEMO_DIR="$("$SCRIPT_DIR/.venv/bin/python" "$SCRIPT_DIR/scripts/demo_bundle.py" pull "$_PULL_SPEC" \
      --into "${PROVISA_HOME:-$HOME/.provisa}/demos" ${PROVISA_DEMO_REGISTRY:+--registry "$PROVISA_DEMO_REGISTRY"})"
    echo "Named demo '$DEMO_NAME': bundle $(basename "$_DEMO_DIR") at $_DEMO_DIR"
  else
    _DEMO_DIR="$SCRIPT_DIR/demo/named/$DEMO_NAME"
  fi
fi
if [ -n "$DEMO_NAME" ] && [ ! -d "$_DEMO_DIR" ]; then
  echo "Unknown demo name: $DEMO_NAME. No demo/named/$DEMO_NAME/ directory."; exit 1
fi
# A named demo's configuration is demo/named/<name>/config.yaml, a WHOLE config used in place of the
# standard demo config (REQ-1858), or — for a small addition to the pet store — demo/named/<name>/
# fragment.yaml, which is overlaid on the standard demo config. Exactly one of the two.
_NAMED_WHOLE=false
if [ -n "$DEMO_NAME" ]; then
  _NC="$_DEMO_DIR/config.yaml"
  _NF="$_DEMO_DIR/fragment.yaml"
  if [ -f "$_NC" ] && [ -f "$_NF" ]; then
    echo "--demo $DEMO_NAME has both config.yaml and fragment.yaml in demo/named/$DEMO_NAME/. Keep one: config.yaml (a whole config) or fragment.yaml (an overlay on the standard demo config)."; exit 1
  fi
  if [ ! -f "$_NC" ] && [ ! -f "$_NF" ]; then
    echo "--demo $DEMO_NAME has no config.yaml (and no fragment.yaml) in demo/named/$DEMO_NAME/ to register it with."; exit 1
  fi
  [ -f "$_NC" ] && _NAMED_WHOLE=true
fi
LOG_DIR="$SCRIPT_DIR/.logs"
mkdir -p "$LOG_DIR"

# Print PIDs holding a TCP port. macOS ships no `timeout` binary and `lsof -i`
# can block while scanning a process whose fds are stuck on a hung mount — such
# an lsof enters uninterruptible (U) state and ignores SIGKILL, so we must NOT
# `wait` on it. Poll for completion up to ~3s, then move on (empty on timeout),
# leaking the stuck lsof rather than hanging the script.
lsof_pids() {
  local port="$1" tmp lp _w
  tmp=$(mktemp 2>/dev/null) || tmp="${TMPDIR:-/tmp}/.provisa-lsof.$$"
  # -S 2: bound lsof's own kernel stat/readlink calls with a 2s alarm so a stalled
  # network mount (smbfs) can't wedge it in uninterruptible (U) state — without this,
  # lsof scanning a process with an fd on a hung SMB share becomes an unkillable zombie.
  lsof -S 2 -bnP -i ":$port" -t >"$tmp" 2>/dev/null &
  lp=$!
  for _w in $(seq 1 6); do
    kill -0 "$lp" 2>/dev/null || break
    sleep 0.5
  done
  kill -9 "$lp" 2>/dev/null || true   # may be uninterruptible; never wait on it
  cat "$tmp" 2>/dev/null || true
  rm -f "$tmp" 2>/dev/null || true
}

# True (0) if something is listening on 127.0.0.1:$1. Uses an `nc -z` connect probe
# (1s timeout) — it touches only the loopback socket, never the process/fd table, so
# a stalled network mount (smbfs) cannot wedge it the way `lsof -i` can. This is the
# preferred "is the port free yet?" check; lsof_pids() is reserved for the rare case
# where we must map a still-occupied port to an unknown PID to evict it.
port_in_use() {
  local port="$1"
  nc -z -G 1 127.0.0.1 "$port" >/dev/null 2>&1
}

# Wait up to $2 seconds for port $1 to become free, probing once per second without
# scanning fds. Returns 0 when free, 1 on timeout.
wait_port_free() {
  local port="$1" secs="$2" _i
  for _i in $(seq 1 "$secs"); do
    port_in_use "$port" || return 0
    sleep 1
  done
  ! port_in_use "$port"
}

# Running under WSL? (Windows kernel string leaks into /proc/version). This matters because Claude
# Desktop runs on the Windows side, across the WSL VM boundary.
is_wsl() { grep -qiE "microsoft|wsl" /proc/version 2>/dev/null; }

# Probe the MCP port's REAL scheme — never guess from env. The runtime scheme depends on more than
# PROVISA_MCP_TLS (TLS also needs a cert to have been created, else the server falls back to http),
# so the only truth is what's listening. Plain HTTP is asked first: a TLS ClientHello sent to the
# plain-HTTP server (the usual setup) made uvicorn log "Invalid HTTP request received." on every
# start. Any HTTP status back => http; otherwise a successful TLS handshake => https.
_mcp_scheme() {
  local port="$1" code
  code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 "http://localhost:$port/mcp" 2>/dev/null)
  if [ -n "$code" ] && [ "$code" != "000" ]; then
    echo http
  elif curl -sk -o /dev/null --max-time 2 "https://localhost:$port/mcp" 2>/dev/null; then
    echo https
  else
    echo http
  fi
}

# Print one line per query surface the backend serves (the startup banner). The HTTP paths are
# system_health.HTTP_SURFACES (tests/unit/test_startup_banner_surfaces.py holds them equal); a
# listener whose port is 0 or unset is not started, so it has no line.
print_query_surfaces() {
  echo "  pgwire:  postgresql://admin:ignored@localhost:5439/provisa  (username = role)"
  [ "${PROVISA_BOLT_PORT:-0}" != 0 ] && echo "  bolt:    bolt://localhost:${PROVISA_BOLT_PORT}  (username = role)"
  [ "${PROVISA_MINTED_PGWIRE_PORT:-0}" != 0 ] && echo "  minted:  postgresql://localhost:${PROVISA_MINTED_PGWIRE_PORT}/provisa  (tokens minted for one code-source call only)"
  echo "  sparql:  http://localhost:$PROVISA_API_PORT/data/sparql  (SPARQL 1.1 Protocol; role via sign-in or X-Provisa-Role)"
  echo "  graphql: http://localhost:$PROVISA_API_PORT/data/graphql  (GraphQL over HTTP; role via sign-in or X-Provisa-Role)"
  echo "  cypher:  http://localhost:$PROVISA_API_PORT/data/cypher  (Cypher over HTTP; role via sign-in or X-Provisa-Role)"
  echo "  rest:    http://localhost:$PROVISA_API_PORT/data/rest  (REST, a path per table; role via sign-in or X-Provisa-Role)"
  echo "  jsonapi: http://localhost:$PROVISA_API_PORT/data/jsonapi  (JSON:API, a path per table; role via sign-in or X-Provisa-Role)"
  echo "  odata:   http://localhost:$PROVISA_API_PORT/data/odata  (OData service root; role via sign-in or X-Provisa-Role)"
  echo "  grpc:    localhost:$GRPC_PORT  (gRPC; role via bearer token or x-provisa-role metadata)"
  echo "  flight:  grpc://localhost:$FLIGHT_PORT  (Arrow Flight; role via bearer token or x-provisa-role header)"
  print_mcp_info
}

# Print the MCP connect line + (under WSL) the explanation the WSL/Windows split demands.
print_mcp_info() {
  [ "${PROVISA_MCP_PORT:-0}" != 0 ] || return 0
  local port="$PROVISA_MCP_PORT" scheme host
  scheme=$(_mcp_scheme "$port")
  if is_wsl; then
    # The backend runs in the WSL VM; Claude Desktop runs on Windows. Windows CANNOT reliably reach
    # a WSL server over `localhost` — the WSL2 localhost relay accepts the TCP connect but drops
    # MCP's streamed (SSE) response (connect-then-ReadError). So the backend binds 0.0.0.0 (see
    # PROVISA_MCP_HOST default below) and Windows must connect to the WSL VM IP directly.
    host=$(hostname -I 2>/dev/null | awk '{print $1}'); host="${host:-<wsl-ip>}"
    echo "  mcp:     ${scheme}://${host}:${port}/mcp   ← use this WSL IP, NOT localhost"
    echo ""
    echo "  Connect Claude Desktop (Windows) to this WSL backend:"
    echo "    1. On Windows, install a bridge:  pip install mcp-proxy   (needs Windows Python)"
    echo "    2. Edit %APPDATA%\\Claude\\claude_desktop_config.json (Claude → Settings → Developer →"
    echo "       Edit Config), then restart Claude:"
    echo "         {\"mcpServers\":{\"provisa\":{"
    echo "           \"command\":\"C:\\\\path\\\\to\\\\python.exe\","
    echo "           \"args\":[\"-m\",\"mcp_proxy\",\"--transport\",\"streamablehttp\",\"${scheme}://${host}:${port}/mcp\"]}}}"
    echo "    Notes: use the ABSOLUTE python.exe path (the 'python3' Store alias fails to spawn);"
    echo "           the WSL IP changes on WSL restart (re-check: wsl hostname -I);"
    echo "           localhost DOES work here inside WSL but NOT from Windows Claude Desktop."
    echo "    The native Windows installer needs none of this — it runs on Windows (127.0.0.1)."
  else
    echo "  mcp:     ${scheme}://localhost:${port}/mcp  (Model Context Protocol; role via OAuth or PROVISA_MCP_ROLE)"
  fi
}

# True if the given path lives on an exFAT volume (where macOS AppleDouble "._*"
# files are created and break Docker build contexts). APFS/HFS+ don't need cleanup.
is_exfat() {
  case "$(uname -s)" in
    Darwin)
      local dev
      dev=$(df "$1" 2>/dev/null | awk 'NR==2 {print $1}')
      [ -n "$dev" ] && diskutil info "$dev" 2>/dev/null | grep -qiE "Personality:.*ExFAT|Bundle\): *exfat"
      ;;
    *)
      # Linux/BSD: GNU stat reports the filesystem type name directly.
      [ "$(stat -f -c %T "$1" 2>/dev/null)" = "exfat" ]
      ;;
  esac
}

# Singleton: a second copy of this script would share ~/.provisa-server-version,
# and each instance's version watcher cross-triggers backend restarts in the others
# (restart storm). Kill any previous instance and the process group it owns
# (backend + UI + watchers) before starting. A previous instance is a shell running this script
# ("bash ./start-ui-install.sh --demo", as the shebang starts it), not any command line that only
# mentions it: a `bash -c` launcher that starts the script (devcontainer-smoke's runCmd) has the
# name in its arguments, and killing it killed the launcher (exit 137) before the script printed.
_instance_re='^[^ ]*sh( -[^ c]+)* [^ ]*start-ui-install\.sh( |$)'
for _other in $(pgrep -f "$_instance_re" 2>/dev/null); do
  [ "$_other" = "$$" ] && continue
  echo "Stopping previous start-ui-install.sh instance (PID $_other) and its services..."
  kill -CONT "-$_other" 2>/dev/null || true   # un-stop the process group if suspended
  kill -9 "-$_other" 2>/dev/null || true       # kill whole group: script + uvicorn + vite + watchers
  kill -9 "$_other" 2>/dev/null || true         # and the leader directly, if not a group leader
done

# Load .env if present
if [ -f "$SCRIPT_DIR/.env" ]; then
  set -a
  . "$SCRIPT_DIR/.env"
  set +a
fi

# provisa._encoders (the Rust encoders pgwire, gRPC and JSON use, with no Python fallback) built for
# this checkout before the API starts: rust/ensure-local-build.sh runs rust/build-local.sh when
# the module Python would import is missing or older than its Rust sources, and removes a stale one
# that would hide the build. No cargo, or a failed build, stops the start here.
"$SCRIPT_DIR/rust/ensure-local-build.sh" || exit 1

export PROVISA_API_PORT="${PROVISA_API_PORT:-8001}"
# The backend's gRPC, Arrow Flight and MCP ports (server.grpc_port / server.flight_port / mcp.port,
# REQ-1913), set here so the startup banner prints the port the backend binds. MCP is on by
# default in dev too (parity with the native tier) so the Explore -> MCP panel and the
# config-file/mcp-proxy bridge work here.
export GRPC_PORT="${GRPC_PORT:-50051}"
export FLIGHT_PORT="${FLIGHT_PORT:-8815}"
export PROVISA_MCP_PORT="${PROVISA_MCP_PORT:-8009}"
# REQ-2135: a local install's public address. The boot stores this as server.public_url, the
# operator setting in Deployment settings, when nothing sets it, so SPARQL works on a fresh start.
export PROVISA_LOCAL_ADDRESS="http://localhost:$PROVISA_API_PORT"
# REQ-1494: the platform fake key directory, written by this uvicorn and mounted into Trino.
export PROVISA_FAKE_KEY_DIR="${PROVISA_FAKE_KEY_DIR:-$SCRIPT_DIR/.provisa/fake-key}"
export PG_PASSWORD="${PG_PASSWORD:-provisa}"
# REQ-2073: this uvicorn runs as you beside Trino's container and gives the engine's secret files
# (Kafka client settings, a code host's client key) to the engine's group, of which you must be a
# member. On macOS, Docker Desktop's bind mounts do not carry the file's owner or group to the
# container, so any group of yours serves: your own. On Linux, the container's gid 1000 is the
# default, and you must be in it.
if [ "$(uname -s)" = Darwin ]; then
  export PROVISA_ENGINE_FILES_GID="${PROVISA_ENGINE_FILES_GID:-$(id -g)}"
fi
export PETSTORE_BASE_URL="${PETSTORE_BASE_URL:-http://localhost:18080/api/v3}"
# The pet store's GraphQL demo source is registered into the standard demo alone (its shelter
# domain is the standard demo config's); a named demo is exactly what its own config lists.
if [ -n "$DEMO_NAME" ]; then
  export GRAPHQL_DEMO_ENABLED=false
else
  export GRAPHQL_DEMO_ENABLED="${GRAPHQL_DEMO_ENABLED:-$DEMO}"
fi
export PROVISA_DEMO="${DEMO}"
export PROVISA_ENABLE_TEST_ENDPOINTS="${PROVISA_ENABLE_TEST_ENDPOINTS:-$DEMO}"
export PROVISA_IDP="${IDP}"
if [ "$_NAMED_WHOLE" = true ]; then
  # The named demo's own whole config, relative to the repository root like the standard one. A
  # --source fragment below overlays it exactly as it would the standard config.
  export PROVISA_CONFIG="$_DEMO_DIR/config.yaml"
elif [ "$DEMO" = true ]; then
  export PROVISA_CONFIG="config/provisa-install.yaml"
else
  export PROVISA_CONFIG="config/provisa-install-base.yaml"
fi

# Optional sources (REQ-1669): each demo/sources/<name> is its own compose project, primed by
# its prime.py, and its fragment.yaml is spliced into the config through a wrapper file whose
# `includes:` lists the base config first. The wrapper lives beside the demo control plane so a
# demo reset never touches the checked-in config. A source the native engine cannot read
# (demo/sources/<name>/engine names another engine) is refused rather than registered dead.
if [ "${#SOURCES[@]}" -gt 0 ]; then
  _SRC_WRAPPER="${PROVISA_HOME:-$HOME/.provisa}/demo/provisa-with-sources.yaml"
  mkdir -p "$(dirname "$_SRC_WRAPPER")"
  {
    echo "# Written by start-ui-install.sh --source=...: the base config plus one fragment per source."
    echo "includes:"
    echo "  - $SCRIPT_DIR/$PROVISA_CONFIG"
  } > "$_SRC_WRAPPER"
  # demo/sources/provision.py starts, waits on and primes each source — the same entry point the
  # source-to-query e2e uses (provisa-ui/e2e/demo-source-containers.ts), under the demo project
  # prefix. It refuses a source the engine of this start cannot read.
  # Under a Docker start the coordinator is a container on the core stack's network, so each
  # source joins that network and is registered at <name>:<container port>.
  if [ "$NATIVE" = true ]; then
    _SRC_ENGINE=duckdb; _SRC_NET=()
  else
    _SRC_ENGINE=trino; _SRC_NET=(--network provisa_default)
    export PROVISA_DEMO_ES_SOURCE_HOST=elasticsearch PROVISA_DEMO_ES_SOURCE_PORT=9200
    export PROVISA_DEMO_REDIS_SOURCE_HOST=redis PROVISA_DEMO_REDIS_SOURCE_PORT=6379
    export PROVISA_DEMO_CASSANDRA_SOURCE_HOST=cassandra PROVISA_DEMO_CASSANDRA_SOURCE_PORT=9042
    export PROVISA_DEMO_SPARQL_SOURCE_URL=http://sparql:3030/provisa/query
    export PROVISA_DEMO_PROMETHEUS_SOURCE_URL=http://prometheus:9090
    export PROVISA_DEMO_SPLUNK_SOURCE_HOST=splunk PROVISA_DEMO_SPLUNK_SOURCE_PORT=8089
  fi
  "$SCRIPT_DIR/.venv/bin/python" "$SCRIPT_DIR/demo/sources/provision.py" up \
    --prefix provisa-demo --engine "$_SRC_ENGINE" ${_SRC_NET[@]+"${_SRC_NET[@]}"} "${SOURCES[@]}"
  for _src in "${SOURCES[@]}"; do
    # The splunk fragment authenticates as the demo container's own admin account, whose password
    # is fixed by demo/sources/splunk/compose.yml (SPLUNK_PASSWORD) and repeated in prime.py. The
    # fragment reads it as ${env:PROVISA_DEMO_SPLUNK_PASSWORD} (REQ-1694).
    if [ "$_src" = splunk ]; then
      export PROVISA_DEMO_SPLUNK_PASSWORD='Provisa_2026!'
    fi
    _src_dir="$SCRIPT_DIR/demo/sources/$_src"
    if [ ! -f "$_src_dir/fragment.yaml" ]; then
      echo "--source=$_src has no $_src_dir/fragment.yaml to register it with"
      exit 1
    fi
    echo "  - $_src_dir/fragment.yaml" >> "$_SRC_WRAPPER"
  done
  export PROVISA_CONFIG="$_SRC_WRAPPER"
  echo "Config with sources: $PROVISA_CONFIG"
fi

# Named demo (demo/named/<name>/, e.g. "perf"): every named demo is a self-contained Docker stack
# in this fixed layout — docker-compose.yml (+ Dockerfile.seeder, seed.py) + fragment.yaml. Its
# fragment is spliced in the same way --source=<name> splices demo/sources/*/fragment.yaml above,
# generically regardless of name. `--demo <name>` brings the stack up itself (below). By default a
# start is pristine: the stack is torn down with its volumes and its ./data directory deleted, so
# the seeder reseeds from empty. With --keep-data the stack is only brought up: `docker compose up -d`
# is idempotent, and the `seeder` service is too (a marker file on the bind-mounted data volume —
# see seed.py), so a restart never re-seeds data meant to survive — what a demo too large to
# regenerate each time (perf) needs. This start fails fast if the fragment doesn't exist.
# stop_other_demo_stores <this demo's compose file>: stop every named demo's stores compose project
# (provisa-demo-*) but this demo's own -- containers stopped and removed, volumes kept, so a later
# --keep-data start of that demo still finds its data. A bundle build's own stack
# (provisa-demo-bundle-*, scripts/demo_bundle.py) is not a demo's stores, and is left to finish.
stop_other_demo_stores() {
  local own="" project
  if [ -f "$1" ]; then
    own="$(docker compose -f "$1" config --format json | python3 -c 'import json,sys; print(json.load(sys.stdin)["name"])')"
  fi
  for project in $(docker compose ls -a --format json \
      | python3 -c 'import json,sys; print("\n".join(p["Name"] for p in json.load(sys.stdin)))'); do
    case "$project" in
      provisa-demo-bundle-*) ;;
      provisa-demo-*)
        if [ "$project" != "$own" ]; then
          echo "Named demo '$DEMO_NAME': stopping another demo's stores ($project)..."
          docker compose -p "$project" down
        fi
        ;;
    esac
  done
}

if [ -n "$DEMO_NAME" ]; then
  _NAMED_DIR="$_DEMO_DIR"
  _NAMED_FRAGMENT="$_NAMED_DIR/fragment.yaml"
  # The demo's directory, for its config and compose file to name paths under (a Logs source's
  # glob must be a full path). A demo with a logs/ directory writes its containers' logs there for
  # its Logs sources (REQ-1996) to read, so logs/ is added to the directories they may read; a
  # pristine start empties it, keeping what the demo ships (its .gitignore files).
  export PROVISA_NAMED_DEMO_DIR="$_NAMED_DIR"
  if [ -d "$_NAMED_DIR/logs" ]; then
    export PROVISA_LOGS_ALLOWED_ROOTS="${PROVISA_LOGS_ALLOWED_ROOTS:+$PROVISA_LOGS_ALLOWED_ROOTS,}$_NAMED_DIR/logs"
    # A bundle's logs are its data, written once by its build: never emptied here.
    if [ "$KEEP_DATA" = false ] && [ "$_DEMO_BUNDLED" = false ]; then
      find "$_NAMED_DIR/logs" -type f ! -name .gitignore -delete
    fi
  fi
  # The names its stores' data has here. Every name config.yaml gives a store's data (a database,
  # an index) ends with the variable that store's com.provisa.demo.ns_env label names; here, where
  # the demo runs its stores alone, each is empty. The sandbox tier's node sets them for its
  # shared stores (scripts/demo_stores.py).
  if [ -f "$_NAMED_DIR/docker-compose.run.yml" ]; then
    for _ns_env in $(sed -n 's/^ *com\.provisa\.demo\.ns_env: *\([A-Z0-9_]*\) *$/\1/p' "$_NAMED_DIR/docker-compose.run.yml"); do
      export "$_ns_env="
    done
  fi
  # Exactly one demo's stores run here: whatever another named demo left up -- a bundle's run-time
  # stores or a checkout-built stack -- is stopped first (its volumes kept), or the next one cannot
  # bind the ports they hold (28432: weblogs' shop database, bundled or not).
  if [ "$_DEMO_BUNDLED" = true ]; then
    stop_other_demo_stores "$_NAMED_DIR/docker-compose.run.yml"
  else
    stop_other_demo_stores "$_NAMED_DIR/docker-compose.yml"
  fi
  if [ "$_DEMO_BUNDLED" = true ]; then
    # Only what reading the bundle needs: its run-time compose file (a database loaded from the
    # dump its build wrote), when it has one. Pristine unless --keep-data, as below.
    if [ -f "$_NAMED_DIR/docker-compose.run.yml" ]; then
      if [ "$KEEP_DATA" = false ]; then
        docker compose -f "$_NAMED_DIR/docker-compose.run.yml" down -v
      fi
      echo "Named demo '$DEMO_NAME': bringing up its run-time stores (docker compose -f $_NAMED_DIR/docker-compose.run.yml up -d --wait)..."
      docker compose -f "$_NAMED_DIR/docker-compose.run.yml" up -d --wait
    fi
  elif [ -f "$_NAMED_DIR/docker-compose.yml" ]; then
    # A pristine start is the default, as it is for the control plane below: the stack's containers
    # and volumes are removed and its bind-mounted ./data directory (databases and the seeder's
    # marker) deleted, so the seeder runs from empty. --keep-data skips this and keeps the marker,
    # so the seeder is a no-op — what a demo too large to regenerate on every start (perf) needs.
    if [ "$KEEP_DATA" = false ]; then
      echo "Named demo '$DEMO_NAME': removing its containers, volumes and data/ for a pristine reseed (--keep-data skips this)..."
      docker compose -f "$_NAMED_DIR/docker-compose.yml" down -v
      rm -rf "${_NAMED_DIR:?}/data"
    fi
    echo "Named demo '$DEMO_NAME': bringing up its data stack (docker compose -f $_NAMED_DIR/docker-compose.yml up -d)..."
    docker compose -f "$_NAMED_DIR/docker-compose.yml" up -d --build
    if docker compose -f "$_NAMED_DIR/docker-compose.yml" config --services | grep -qx seeder; then
      # `up -d` above already started the seeder; `wait` returns its exit code whether it is still
      # running or already exited. An attached `up seeder` hangs on a seeder that exited first.
      echo "Named demo '$DEMO_NAME': waiting for its seeder (no-op if already seeded; can take a while on first run)..."
      if ! docker compose -f "$_NAMED_DIR/docker-compose.yml" wait seeder; then
        echo "Named demo '$DEMO_NAME': its seeder failed; its log follows." >&2
        docker compose -f "$_NAMED_DIR/docker-compose.yml" logs seeder >&2
        exit 1
      fi
    fi
  fi
  # REQ-2016: the optional dependency groups the demo's demo.yaml names (extras:), synced for
  # this demo alone from uv.lock; any other start installs nothing more. Through the lock, torch
  # comes from PyTorch's CPU-only index on Linux ([tool.uv.sources]), never PyPI's CUDA build.
  # --inexact keeps what is already installed; --no-install-project leaves provisa's own build to
  # rust/ensure-local-build.sh.
  if [ -f "$_NAMED_DIR/demo.yaml" ]; then
    _DEMO_EXTRAS="$("$SCRIPT_DIR/.venv/bin/python" "$SCRIPT_DIR/scripts/demo_extras.py" --groups "$_NAMED_DIR")" || exit 1
    if [ -n "$_DEMO_EXTRAS" ]; then
      _DEMO_EXTRA_ARGS=()
      for _extra in $_DEMO_EXTRAS; do _DEMO_EXTRA_ARGS+=(--extra "$_extra"); done
      echo "Named demo '$DEMO_NAME': syncing the extras it needs: $(echo $_DEMO_EXTRAS)"
      (cd "$SCRIPT_DIR" && UV_PROJECT_ENVIRONMENT=.venv uv sync --locked --inexact --no-install-project \
        "${_DEMO_EXTRA_ARGS[@]}") || exit 1
    fi
  fi
  if [ "$_NAMED_WHOLE" = true ]; then
    # config.yaml is the whole config and already PROVISA_CONFIG (or the --source wrapper over it).
    echo "Config for named demo '$DEMO_NAME': $PROVISA_CONFIG"
  else
    _NAMED_WRAPPER="${PROVISA_HOME:-$HOME/.provisa}/demo/provisa-with-$DEMO_NAME.yaml"
    mkdir -p "$(dirname "$_NAMED_WRAPPER")"
    {
      echo "# Written by start-ui-install.sh --demo $DEMO_NAME: the base/sourced config plus its fragment."
      echo "includes:"
      echo "  - $SCRIPT_DIR/$PROVISA_CONFIG"
      echo "  - $_NAMED_FRAGMENT"
    } > "$_NAMED_WRAPPER"
    export PROVISA_CONFIG="$_NAMED_WRAPPER"
    echo "Config with named demo '$DEMO_NAME' sources: $PROVISA_CONFIG"
  fi
fi

# Core + install overlay (port bindings only — no kafka/mongo/elasticsearch/observability)
# The development stack's host mounts (docker-compose.e2e-mounts.yml; #201). The overlay has no
# defaults, so they are named here: directories of THIS checkout, which the e2e specs write
# under and Trino must see at the same absolute path.
export PROVISA_E2E_FILE_LAKE_HOST="${PROVISA_E2E_FILE_LAKE_HOST:-$SCRIPT_DIR/.e2e-file-lake}"
export PROVISA_E2E_HIVE_WAREHOUSE_HOST="${PROVISA_E2E_HIVE_WAREHOUSE_HOST:-$SCRIPT_DIR/.e2e-hive-warehouse}"
export PROVISA_E2E_SHAREPOINT_CERT_HOST="${PROVISA_E2E_SHAREPOINT_CERT_HOST:-$SCRIPT_DIR/sharepoint.pfx}"
# The warehouse is a bind-backed volume, which does not create a missing host directory.
mkdir -p "$PROVISA_E2E_FILE_LAKE_HOST" "$PROVISA_E2E_HIVE_WAREHOUSE_HOST"
COMPOSE_FILES="-f docker-compose.core.yml -f docker-compose.dev-install.yml -f docker-compose.e2e-mounts.yml"

# Kill any previously running backend BEFORE resetting the control-plane database.  The singleton
# killer above (`kill -9 "-$_other"`) targets the old script's process GROUP, which only covers
# it when the script IS the group leader (PGID == PID).  When launched from a non-interactive
# shell (`nohup … & disown`), PGID belongs to the parent, so the group kill fails silently and
# the old uvicorn survives into the demo-reset block below.  If reset then runs while that old
# uvicorn is alive, `control_plane_pg reset` terminates its backend connections, the SQLAlchemy
# pool reconnects to the freshly-created but uninitialised database, and the very next query
# (`sources` table lookup during "reconcile landed tables") fails with
#   asyncpg.exceptions.UndefinedTableError: relation "sources" does not exist
# followed by `Application startup failed. Exiting.`
# Unconditional (no port_in_use guard): pkill is a no-op when nothing matches, and the guard
# `nc -z -G 1` is macOS-only — on Linux it errors out and always returns "not in use".
pkill -CONT -f "uvicorn main:app" 2>/dev/null || true
for _pre_uvicorn in $(pgrep -f "uvicorn main:app" 2>/dev/null); do
  pkill -9 -P "$_pre_uvicorn" 2>/dev/null || true
  kill -9 "$_pre_uvicorn" 2>/dev/null || true
done

if [ "$DEMO" = true ]; then
  # A demo is native and touches no Docker; its servers (petstore-mock, graphql-demo) run as host
  # processes.
  # The demo control plane is the embedded PostgreSQL (REQ-1535) — REQ-1535 itself says a pristine
  # demo start "drops the database instead of deleting files" (V1 has no migrations, so pristine
  # means rebuilt at the current schema, not a from-scratch cluster). The directory-deletion form
  # this block used to use directly contradicted that: it required STOPPING the postmaster first
  # (pgserver keeps it alive across runs — cleanup_mode=None — precisely so a normal
  # start/stop/start cycle reuses one running server), and control_plane_pg.py's own `stop()` was
  # `_server(datadir).cleanup()`, which is a NO-OP under cleanup_mode=None (pgserver's _cleanup()
  # returns before touching the process when cleanup_mode is None) — so `rm -rf` ran against a data
  # directory a live postmaster still held open. Confirmed live, repeatedly, in one session: the
  # NEXT start's fresh initdb hit pgserver's own "assert not proc.is_running()" against that
  # orphaned process and silently fell back to reusing it, with whatever stale config/rows it had
  # BEFORE the reset that was supposed to remove them. `reset` (DROP DATABASE over a live
  # connection, server never stops) is what REQ-1535 actually specifies, and has none of this: no
  # process to orphan, no directory to race, no dependence on `stop()` working at all. Org-level
  # ADMIN SETTINGS (org_settings: metadata-export target, AI keys, …) are the exception: they are
  # operator configuration, not demo model state, so they are dumped across the wipe and restored
  # once the backend has recreated the schema.
  _DEMO_CP_DIR="${PROVISA_HOME:-$HOME/.provisa}/demo/control-pg"
  _DEMO_SETTINGS_BAK="${PROVISA_HOME:-$HOME/.provisa}/demo/org_settings.restore.sql"
  # The demo's own data directory, beside its control plane: its organisations' folders (their files
  # and model repositories) are the demo's alone, so its reset never touches a native install's,
  # which keeps ~/.provisa. Exported, so the backend and every step below read it.
  export PROVISA_DATA_DIR="${PROVISA_HOME:-$HOME/.provisa}/demo"
  rm -f "$_DEMO_SETTINGS_BAK"
  if [ -d "$_DEMO_CP_DIR" ]; then
    "$SCRIPT_DIR/.venv/bin/python" -m provisa.core.control_plane_pg dump-table "$_DEMO_CP_DIR" \
      --table org_settings --out "$_DEMO_SETTINGS_BAK" >/dev/null
    "$SCRIPT_DIR/.venv/bin/python" -m provisa.core.control_plane_pg reset "$_DEMO_CP_DIR"
    echo "Dropped and will rebuild the demo control-plane database — this start reinitializes it."
  fi
  # Every environment went with the database; their branches go with them (REQ-1554).
  "$SCRIPT_DIR/scripts/demo_reset_model_history.sh" "$PROVISA_DATA_DIR"
  # Ensure demo files exist (SQLite inquiries DB, etc.)
  if [ -f "$SCRIPT_DIR/demo/files/create_demo_files.py" ]; then
    echo "Generating demo files..."
    "$SCRIPT_DIR/.venv/bin/python" "$SCRIPT_DIR/demo/files/create_demo_files.py" 2>/dev/null || true
  fi
fi

# Remove macOS AppleDouble metadata files that break Docker builds — only on exFAT
# volumes, where they're created. Skips the (slow) recursive find on APFS/HFS+.
if is_exfat "$SCRIPT_DIR"; then
  echo "exFAT volume detected — clearing AppleDouble (._*) files from build contexts..."
  for _build_ctx in "$SCRIPT_DIR" "$SCRIPT_DIR/zaychik"; do
    [ -d "$_build_ctx" ] && find "$_build_ctx" -name "._*" -not -path "*/.git/*" -not -path "*/.claude/*" -not -path "*/node_modules/*" -maxdepth 5 -delete 2>/dev/null || true
  done
fi

if [ "$NATIVE" = true ]; then
  echo "Native mode (--native): no Docker — embedded control-plane PG + DuckDB engine + fakeredis."
fi
if [ "$NATIVE" = false ]; then
# The development stack's credentials (docker-compose.core.yml sets none of its own). Sourced on
# this Docker path alone: a native or demo start runs no compose stack.
. "$SCRIPT_DIR/scripts/dev-store-credentials.sh"
echo "Starting Docker Compose services (core only)..."
cd "$SCRIPT_DIR"
# shellcheck disable=SC2086
docker compose $COMPOSE_FILES up -d || true

CREATED=$(docker ps -a --filter "label=com.docker.compose.project=provisa" \
  --filter "status=created" \
  --format '{{.Label "com.docker.compose.service"}}' 2>/dev/null | sort -u | tr '\n' ' ')
if [ -n "$CREATED" ]; then
  echo "Starting remaining services: $CREATED"
  # shellcheck disable=SC2086
  docker compose $COMPOSE_FILES up -d --no-deps $CREATED || true
fi

echo -n "Waiting for infrastructure services"
for i in $(seq 1 120); do
  PG_OK=$(docker inspect --format '{{.State.Health.Status}}' provisa-postgres-1 2>/dev/null || echo "missing")
  REDIS_OK=$(docker inspect --format '{{.State.Health.Status}}' provisa-redis-1 2>/dev/null || echo "missing")
  if [ "$PG_OK" = "healthy" ] && [ "$REDIS_OK" = "healthy" ]; then
    echo " OK"
    break
  fi
  if [ "$i" -eq 120 ]; then
    echo " TIMEOUT"
    echo "Services did not become healthy. postgres=$PG_OK redis=$REDIS_OK"
    exit 1
  fi
  echo -n "."
  sleep 2
done

# REQ-2387: the one-shot postgres-source-login service gives the source login its role and grants;
# the app signs in as that login, so it starts only after the service exits 0. `up -d` above already
# started it; `wait` returns its exit code whether it is still running or already exited.
echo "Waiting for postgres-source-login (the source login's role and grants)..."
# shellcheck disable=SC2086
if ! docker compose $COMPOSE_FILES wait postgres-source-login; then
  echo "postgres-source-login failed; its log follows." >&2
  # shellcheck disable=SC2086
  docker compose $COMPOSE_FILES logs postgres-source-login >&2
  exit 1
fi

echo -n "Waiting for Trino"
for i in $(seq 1 270); do
  TRINO_OK=$(docker inspect --format '{{.State.Health.Status}}' provisa-trino-1 2>/dev/null || echo "missing")
  if [ "$TRINO_OK" = "healthy" ]; then
    echo " OK"
    break
  fi
  if [ "$i" -eq 270 ]; then
    echo " TIMEOUT (continuing anyway)"
    break
  fi
  echo -n "."
  sleep 2
done

echo "Docker Compose services ready."

# On demo reset, MinIO data is deleted but the Iceberg JDBC catalog in Postgres retains
# stale table entries. Clear them so Trino recreates the tables against the fresh bucket.
if [ "$DEMO" = true ]; then
  docker exec provisa-postgres-1 psql -U provisa -d provisa -c "
    DELETE FROM iceberg_tables WHERE catalog_name = 'otel';
    DELETE FROM iceberg_namespace_properties WHERE catalog_name = 'otel';
  " 2>/dev/null || true
fi

# Ensure pet_store schema exists (idempotent — init.sql only runs on first volume creation)
docker exec provisa-postgres-1 psql -U provisa -d provisa -c "
  CREATE SCHEMA IF NOT EXISTS pet_store;
  CREATE TABLE IF NOT EXISTS pet_store.pets (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    species VARCHAR(50) NOT NULL,
    breed_name VARCHAR(100) NOT NULL,
    price NUMERIC(10, 2) NOT NULL,
    available BOOLEAN NOT NULL DEFAULT TRUE
  );
  CREATE TABLE IF NOT EXISTS pet_store.pet_companions (
    id SERIAL PRIMARY KEY,
    pet_id INTEGER NOT NULL REFERENCES pet_store.pets(id),
    companion_pet_id INTEGER NOT NULL REFERENCES pet_store.pets(id),
    relation_type VARCHAR(50) NOT NULL,
    since DATE NOT NULL,
    note VARCHAR(200) NOT NULL
  );
  TRUNCATE pet_store.pet_companions, pet_store.pets RESTART IDENTITY;
  INSERT INTO pet_store.pets (name, species, breed_name, price, available)
  VALUES
    ('Cat 1',    'cat',    'Siamese',          380.00, TRUE),
    ('Cat 2',    'cat',    'Maine Coon',        450.00, TRUE),
    ('Dog 1',    'dog',    'Golden Retriever',  800.00, TRUE),
    ('Lion 1',   'lion',   'African Lion',     1500.00, FALSE),
    ('Lion 2',   'lion',   'African Lion',     1500.00, TRUE),
    ('Lion 3',   'lion',   'Barbary Lion',     1600.00, TRUE),
    ('Rabbit 1', 'rabbit', 'Holland Lop',       150.00, TRUE);
  INSERT INTO pet_store.pet_companions (pet_id, companion_pet_id, relation_type, since, note)
  VALUES
    (1, 2, 'littermate',       '2024-03-11', 'Same litter, rehomed together'),
    (4, 5, 'bonded pair',      '2023-07-02', 'Will not settle when separated'),
    (5, 6, 'shares enclosure', '2025-01-20', 'Rotating access to the outdoor run'),
    (2, 3, 'bonded pair',      '2024-11-05', 'Cat grooms the dog daily'),
    (3, 7, 'shares enclosure', '2025-04-18', 'Supervised yard time only'),
    (4, 6, 'littermate',       '2023-07-02', 'Half-siblings, same sire');
" 2>/dev/null || echo "pet_store schema setup skipped (will retry on next start)"
fi  # end NATIVE=false Docker block

# The pet store's users and orders, seeded into the mock each time it starts (it keeps them in memory).
_seed_petstore() {
  _petstore_ready=true
  if [ "$_petstore_ready" = true ]; then
    _users_seeded=false
    for _attempt in 1 2 3; do
      if curl -sf -X POST "${PETSTORE_BASE_URL}/user/createWithList" \
        -H "Content-Type: application/json" \
        -d '[
          {"id":101,"username":"Sara Kim","firstName":"Sara","lastName":"Kim","email":"sara.kim@example.com","password":"demo","phone":"555-0101","userStatus":1},
          {"id":102,"username":"Tom Evans","firstName":"Tom","lastName":"Evans","email":"tom.evans@example.com","password":"demo","phone":"555-0102","userStatus":1},
          {"id":103,"username":"Amy Zhao","firstName":"Amy","lastName":"Zhao","email":"amy.zhao@example.com","password":"demo","phone":"555-0103","userStatus":1},
          {"id":104,"username":"Carlos Ruiz","firstName":"Carlos","lastName":"Ruiz","email":"carlos.ruiz@example.com","password":"demo","phone":"555-0104","userStatus":1},
          {"id":105,"username":"Nina Patel","firstName":"Nina","lastName":"Patel","email":"nina.patel@example.com","password":"demo","phone":"555-0105","userStatus":1},
          {"id":106,"username":"James Park","firstName":"James","lastName":"Park","email":"james.park@example.com","password":"demo","phone":"555-0106","userStatus":1},
          {"id":107,"username":"Lisa Chen","firstName":"Lisa","lastName":"Chen","email":"lisa.chen@example.com","password":"demo","phone":"555-0107","userStatus":1},
          {"id":108,"username":"Mark Torres","firstName":"Mark","lastName":"Torres","email":"mark.torres@example.com","password":"demo","phone":"555-0108","userStatus":1},
          {"id":109,"username":"Jen Wu","firstName":"Jen","lastName":"Wu","email":"jen.wu@example.com","password":"demo","phone":"555-0109","userStatus":1},
          {"id":110,"username":"Derek Hall","firstName":"Derek","lastName":"Hall","email":"derek.hall@example.com","password":"demo","phone":"555-0110","userStatus":1},
          {"id":111,"username":"Rachel Scott","firstName":"Rachel","lastName":"Scott","email":"rachel.scott@example.com","password":"demo","phone":"555-0111","userStatus":1}
        ]' > /dev/null 2>&1; then
        echo "Petstore users seeded."
        _users_seeded=true
        break
      fi
      sleep 2
    done
    [ "$_users_seeded" = false ] && echo "Petstore user seed skipped."
  fi

  # Seed one order per pet — each animal is unique, so one sale per pet makes sense.
  if [ "$_petstore_ready" = true ] && curl -sf "${PETSTORE_BASE_URL}/pet/findByStatus?status=available" > /dev/null 2>&1; then
    for i in 1 2 3 4 5 6 7 8 9 10; do
      curl -s -X DELETE "${PETSTORE_BASE_URL}/store/order/$i" > /dev/null 2>&1 || true
    done
    for order in \
      '{"id":1,"petId":1,"quantity":1,"status":"delivered","complete":true}' \
      '{"id":2,"petId":2,"quantity":1,"status":"delivered","complete":true}' \
      '{"id":3,"petId":4,"quantity":1,"status":"approved","complete":false}' \
      '{"id":4,"petId":7,"quantity":1,"status":"placed","complete":false}' \
      '{"id":5,"petId":8,"quantity":1,"status":"placed","complete":false}' \
      '{"id":6,"petId":9,"quantity":1,"status":"approved","complete":false}' \
      '{"id":7,"petId":10,"quantity":1,"status":"delivered","complete":true}' \
    ; do
      curl -s -X POST "${PETSTORE_BASE_URL}/store/order" \
        -H "Content-Type: application/json" \
        -d "$order" > /dev/null 2>&1
    done
    echo "Petstore orders seeded."
  else
    echo "Petstore order seed skipped."
  fi
}

if [ "$DEMO" = true ]; then
  "$SCRIPT_DIR/demo/run-demo-servers.sh" start
  _seed_petstore
fi

# Kill any existing UI and backend processes.
# uvicorn --reload spawns a reloader parent + a multiprocessing-forked worker child.
# The worker has a different cmdline so pattern-kill on "uvicorn main:app" misses it.
# If the reloader is already dead the worker is re-parented to PID 1 — must kill by port.
echo -n "Stopping any previous UI/backend processes (ports 3000/$PROVISA_API_PORT)"
# A prior run suspended with Ctrl-Z leaves its backend + reload worker STOPPED
# (T state) but still bound to port $PROVISA_API_PORT. SIGCONT first so they can actually
# die, then kill every reloader AND its worker children (there may be several).
pkill -CONT -f "uvicorn main:app" 2>/dev/null || true
for _pid in $(pgrep -f "uvicorn main:app" 2>/dev/null); do
  pkill -9 -P "$_pid" 2>/dev/null || true   # multiprocessing worker children
  kill -9 "$_pid" 2>/dev/null || true       # the reloader itself
done
# Un-stop and kill any prior Vite/UI process group holding port 3000 by name (no fd
# scan). Only fall back to the lsof PID-by-port lookup if the port is STILL held —
# i.e. an orphan we can't match by command — so a normal restart never scans SMB.
pkill -CONT -f "node.*vite" 2>/dev/null || true
pkill -9 -f "node.*vite" 2>/dev/null || true
port_in_use 3000 && lsof_pids 3000 | xargs kill -9 2>/dev/null || true
# Same for the backend port: the uvicorn pattern-kill above handles the common case;
# only probe-then-lsof if a straggler (e.g. a reload worker re-parented to PID 1) lingers.
port_in_use "$PROVISA_API_PORT" && lsof_pids "$PROVISA_API_PORT" | xargs kill -9 2>/dev/null || true
for _i in $(seq 1 10); do
  port_in_use "$PROVISA_API_PORT" || break
  echo -n "."
  sleep 1
done
echo " OK"

# Telemetry (ops) store — default embedded DuckDB (no separate process, no
# startup delay). Set PROVISA_OPS_DB_URL to point telemetry at another store
# (e.g. the embedded PostgreSQL via `provisa.observability.telemetry_pg start`,
# or a warehouse) when volume warrants.
TELEM_OPS_URL="${PROVISA_OPS_DB_URL:-}"
if [ -n "$TELEM_OPS_URL" ]; then
  echo "Telemetry store: $TELEM_OPS_URL (PROVISA_OPS_DB_URL)"
else
  echo "Telemetry store: DuckDB default (embedded)"
fi

# Native (no-Docker) tier: the control plane is an embedded PostgreSQL (pgserver),
# the federation engine is in-process DuckDB, and the cache is embedded fakeredis —
# no postgres/trino/redis/zaychik/minio containers. Backend PG env points at the
# embedded instance's unix socket. Defaults (Docker mode) are localhost:5432.
CP_PG_HOST=localhost
CP_PG_PORT=5432
# Human-readable control-plane store, reported on startup.
CP_STORE_DESC=""
if [ "$DEMO" = true ] || [ "$NATIVE" = true ]; then
  # REQ-1535: both self-contained tiers run the embedded PostgreSQL control plane (pgserver). SQLite
  # has no schemas and REQ-1488 makes an environment a schema, so a SQLite plane could hold prod and
  # nothing else — the demo would be unable to show the feature it is demonstrating. Demo keeps its
  # own control plane here, and its own data dir (PROVISA_DATA_DIR, set at the demo reset), so a
  # demo reset never touches the native install's.
  if [ "$DEMO" = true ]; then
    CP_PG_DIR="${PROVISA_HOME:-$HOME/.provisa}/demo/control-pg"
  else
    CP_PG_DIR="${PROVISA_HOME:-$HOME/.provisa}/control-pg"
  fi
  echo -n "Booting embedded control-plane PostgreSQL ($CP_PG_DIR)... "
  if _CP_OUT="$("$SCRIPT_DIR/.venv/bin/python" -m provisa.core.control_plane_pg start "$CP_PG_DIR" --init-sql db/init.sql 2>>"$LOG_DIR/control-plane-pg.log")"; then
    CP_PG_HOST="$(echo "$_CP_OUT" | sed -n 's/^PG_HOST=//p')"
    CP_PG_PORT="$(echo "$_CP_OUT" | sed -n 's/^PG_PORT=//p')"
    CP_PG_PASSWORD="$(echo "$_CP_OUT" | sed -n 's/^PG_PASSWORD=//p')"
    # REQ-2387: the demo's PostgreSQL source (pet-store-pg) signs in as the source login
    # db/source_login.sql creates, with the data directory's own password, never as the control
    # plane's login.
    PROVISA_SOURCE_PG_PASSWORD="$(echo "$_CP_OUT" | sed -n 's/^PG_SOURCE_PASSWORD=//p')"
    export PROVISA_SOURCE_PG_PASSWORD
    echo "OK (socket $CP_PG_HOST:$CP_PG_PORT)"
    # Both SQLAlchemy control planes (tenant + platform) connect to the embedded
    # instance over its unix socket — the directory travels in ?host=. The tenant
    # and platform planes share this one embedded database (single-tenant desktop).
    export TENANT_DATABASE_URL="postgresql+psycopg://provisa:${CP_PG_PASSWORD}@/provisa?host=${CP_PG_HOST}&port=${CP_PG_PORT}"
    export PLATFORM_DATABASE_URL="postgresql+psycopg://provisa:${CP_PG_PASSWORD}@/provisa?host=${CP_PG_HOST}&port=${CP_PG_PORT}"
    CP_STORE_DESC="embedded PostgreSQL (pgserver, socket $CP_PG_HOST:$CP_PG_PORT)"
  else
    echo "FAILED — see $LOG_DIR/control-plane-pg.log"
    echo "Embedded control plane did not start. Last error in $LOG_DIR/control-plane-pg.log:"
    tail -n 5 "$LOG_DIR/control-plane-pg.log"
    echo "Aborting."
    exit 1
  fi
else
  CP_STORE_DESC="PostgreSQL container (localhost:${CP_PG_PORT})"
fi

BACKEND_PID=""
# REQ-2035: a named demo that runs in regions (demo.yaml `regions`) runs a node per region on the
# one control plane: the visitor's node, and a headless node (API only) for each other region, which
# lands that region's tables and builds its views in its own store.
DEMO_VISITOR_REGION=""
DEMO_HEADLESS_REGIONS=()
HEADLESS_PIDS=()
DEMO_REDIS_PID=""
if [ -n "${DEMO_NAME:-}" ] && [ -f "$_DEMO_DIR/demo.yaml" ]; then
  _DEMO_REGIONS="$("$SCRIPT_DIR/.venv/bin/python" -c '
import sys, yaml
regions = (yaml.safe_load(open(sys.argv[1])) or {}).get("regions") or {}
if regions:
    print(regions["visitor"], *regions["headless"])
' "$_DEMO_DIR/demo.yaml")"
  if [ -n "$_DEMO_REGIONS" ]; then
    read -r DEMO_VISITOR_REGION _rest <<<"$_DEMO_REGIONS"
    read -r -a DEMO_HEADLESS_REGIONS <<<"$_rest"
    # The nodes share one cache, so a fakeredis server of its own, not each node's in-process one.
    _DEMO_REDIS_PORT="$("$SCRIPT_DIR/.venv/bin/python" -c '
import socket
s = socket.socket()
s.bind(("127.0.0.1", 0))
print(s.getsockname()[1])
')"
    "$SCRIPT_DIR/.venv/bin/python" -c '
import sys, fakeredis
fakeredis.TcpFakeServer(("127.0.0.1", int(sys.argv[1])), server_type="redis").serve_forever()
' "$_DEMO_REDIS_PORT" >>"$LOG_DIR/demo-redis.log" 2>&1 &
    DEMO_REDIS_PID=$!
    export PROVISA_SHARED_REDIS_URL="redis://127.0.0.1:$_DEMO_REDIS_PORT/0"
    # REQ-2068: each region keeps its replicas, views, build state and record in a captive
    # PostgreSQL of its own under the demo's data/ (PROVISA_DEMO_<REGION>_PG_URL); its DuckDB
    # engine in a file there.
    mkdir -p "$PROVISA_NAMED_DEMO_DIR/data"
    for _r in "$DEMO_VISITOR_REGION" "${DEMO_HEADLESS_REGIONS[@]}"; do
      _rid_upper="$(echo "$_r" | tr '[:lower:]' '[:upper:]')"
      _RPG_OUT="$("$SCRIPT_DIR/.venv/bin/python" -m provisa.core.control_plane_pg start \
        "$PROVISA_NAMED_DEMO_DIR/data/region-pg/$_r" 2>>"$LOG_DIR/region-pg-$_r.log")" || {
        echo "ERROR: region $_r's PostgreSQL did not start (see $LOG_DIR/region-pg-$_r.log)" >&2
        exit 1
      }
      _RPG_HOST="$(sed -n 's/^PG_HOST=//p' <<<"$_RPG_OUT")"
      _RPG_PORT="$(sed -n 's/^PG_PORT=//p' <<<"$_RPG_OUT")"
      _RPG_PW="$(sed -n 's/^PG_PASSWORD=//p' <<<"$_RPG_OUT")"
      export "PROVISA_DEMO_${_rid_upper}_PG_URL=postgresql+psycopg://provisa:$_RPG_PW@/provisa?host=$_RPG_HOST&port=$_RPG_PORT"
    done
    _rid_upper="$(echo "$DEMO_VISITOR_REGION" | tr '[:lower:]' '[:upper:]')"
    export "PROVISA_DEMO_${_rid_upper}_ADDRESS=http://127.0.0.1:$PROVISA_API_PORT"
    _i=0
    for _r in "${DEMO_HEADLESS_REGIONS[@]}"; do
      _i=$((_i + 1))
      _rid_upper="$(echo "$_r" | tr '[:lower:]' '[:upper:]')"
      export "PROVISA_DEMO_${_rid_upper}_ADDRESS=http://127.0.0.1:$((PROVISA_API_PORT + _i))"
    done
    echo "Named demo '$DEMO_NAME': regions ${DEMO_VISITOR_REGION} (yours) and ${DEMO_HEADLESS_REGIONS[*]} (headless)"
  fi
fi

start_headless_nodes() {
  # Each on its own API port, with the protocol servers of the visitor's node off or moved: the
  # visitor reaches only the visitor's node.
  local _i=0
  for _r in "${DEMO_HEADLESS_REGIONS[@]}"; do
    _i=$((_i + 1))
    env "${_BACKEND_ENV[@]}" PROVISA_REGION="$_r" \
      PROVISA_PGWIRE_PORT=0 PROVISA_MCP_PORT=0 PROVISA_BOLT_PORT=0 PROVISA_AIRPORT_PORT=0 \
      GRPC_PORT="$((50051 + 100 * _i))" FLIGHT_PORT="$((8815 + 100 * _i))" \
      "$SCRIPT_DIR/.venv/bin/uvicorn" main:app --host 127.0.0.1 --port "$((PROVISA_API_PORT + _i))" \
        >> "$LOG_DIR/backend-$_r.log" 2>&1 &
    HEADLESS_PIDS+=($!)
  done
}

start_backend() {
  cd "$SCRIPT_DIR"
  # REQ-1100: Provisa starts only once the demo servers answer -- at the launch (above) and at every
  # restart of the backend (Ctrl-R, ~/.provisa-server-version). Its boot registers graphql-demo and
  # reads the pet store's API document once, and replica builds of both read them, so a server that
  # died since the launch is started again here, before the backend, never found missing by the boot.
  if [ "$DEMO" = true ] && ! "$SCRIPT_DIR/demo/run-demo-servers.sh" check; then
    echo "Starting the demo servers again before the backend..."
    "$SCRIPT_DIR/demo/run-demo-servers.sh" start
    _seed_petstore
  fi
  # REQ-294: the runtime never fetches a connector bundle, so when the calcite pin moves (a pull, a
  # merge) the bundles this machine staged at the older release are staged at the new one before
  # the backend starts. Without it the File Crawler's server could not start and its tables were
  # not listed. Nothing never staged here is fetched; a bundle that cannot be staged ends the start.
  "$SCRIPT_DIR/.venv/bin/python" -m provisa.runtime_deps.stage_pgwire_bundles --moved \
    || { echo "ERROR: staging the moved pgwire bundles failed (above)."; exit 1; }
  # The DuckDB connection to the control plane loads postgres from the 'provisa' repository
  # (provisa/federation/duckdb_extensions.py PATCHED_EXTENSIONS); a checkout stages it here, before
  # the backend starts, and again only when its pin moves. One that cannot be staged ends the start.
  "$SCRIPT_DIR/.venv/bin/python" "$SCRIPT_DIR/scripts/stage_duckdb_extensions.py" --patched \
    || { echo "ERROR: staging the patched DuckDB extensions failed (above)."; exit 1; }
  # The Docker path's redis requires its password (scripts/dev-store-credentials.sh); a native
  # start's redis is the one it always dialled.
  if [ "$NATIVE" = false ]; then
    _BACKEND_REDIS_URL="$REDIS_URL"
  else
    _BACKEND_REDIS_URL="redis://localhost:6379"
  fi
  _BACKEND_ENV=(
    PG_HOST="$CP_PG_HOST"
    PG_PORT="$CP_PG_PORT"
    PG_DATABASE=provisa
    PG_USER=provisa
    PG_PASSWORD="${PG_PASSWORD:-provisa}"
    POSTGRES_HOST="$CP_PG_HOST"
    PROVISA_SOURCE_PG_PASSWORD="${PROVISA_SOURCE_PG_PASSWORD:?the source login password: the embedded control plane or scripts/dev-store-credentials.sh sets it}"
    TRINO_HOST=localhost
    TRINO_PORT=8080
    TRINO_FLIGHT_PORT=8480
    REDIS_URL="${_BACKEND_REDIS_URL}"
    REDIS_HOST=localhost
    PETSTORE_BASE_URL="${PETSTORE_BASE_URL:-http://localhost:18080/api/v3}"
    GRAPHQL_DEMO_ENABLED="${GRAPHQL_DEMO_ENABLED:-false}"
    PROVISA_DEMO="${DEMO}"
    PROVISA_ENABLE_TEST_ENDPOINTS="${PROVISA_ENABLE_TEST_ENDPOINTS:-$DEMO}"
    PROVISA_IDP="${IDP}"
    GRAPHQL_DEMO_URL="http://localhost:4000/graphql"
    PROVISA_CONFIG="${PROVISA_CONFIG}"
    PROVISA_CONFIG_REPLACE="true"
    PROVISA_PGWIRE_PORT=5439
    PROVISA_MINTED_PGWIRE_PORT="${PROVISA_MINTED_PGWIRE_PORT:-5440}"
    GRPC_PORT="$GRPC_PORT"
    FLIGHT_PORT="$FLIGHT_PORT"
    # MCP over plain HTTP: Claude Desktop reaches a local server only via the stdio bridge (works
    # over http); its custom-connector URL path is brokered from Anthropic (public HTTPS only). TLS
    # stays opt-in via PROVISA_MCP_TLS=1. All overridable via env/.env.
    PROVISA_MCP_PORT="$PROVISA_MCP_PORT"
    # Bind 0.0.0.0 under WSL so Windows Claude Desktop can reach the backend via the WSL VM IP
    # (the localhost relay drops MCP's streamed response); loopback-only otherwise.
    PROVISA_MCP_HOST="${PROVISA_MCP_HOST:-$(is_wsl && echo 0.0.0.0 || echo 127.0.0.1)}"
    PROVISA_MCP_ROLE="${PROVISA_MCP_ROLE:-org_admin}"
    PROVISA_MCP_BRIDGE_COMMAND="${PROVISA_MCP_BRIDGE_COMMAND:-$SCRIPT_DIR/.venv/bin/python}"
  )
  # Native tier: in-process DuckDB engine + embedded fakeredis, so no Trino/Redis
  # server is contacted. (Docker mode keeps the Trino engine and real Redis above.)
  # A caller that names an engine keeps it (the perf benchmark starts one server per engine;
  # forcing duckdb here made every "pg"/"trino" run a DuckDB run). A caller that names a Redis
  # (PROVISA_SHARED_REDIS_URL) gets that server instead of fakeredis: fakeredis lives inside one
  # process, so several worker processes would each keep a private cache and miss each other's
  # invalidations.
  if [ "$NATIVE" = true ]; then
    _BACKEND_ENV+=( PROVISA_ENGINE="${PROVISA_ENGINE:-duckdb}" )
    if [ -n "${PROVISA_SHARED_REDIS_URL:-}" ]; then
      _BACKEND_ENV+=( REDIS_URL="$PROVISA_SHARED_REDIS_URL" )
    else
      _BACKEND_ENV+=( PROVISA_REDIS_EMBEDDED=1 )
    fi
  fi
  # Telemetry lands in its own embedded-pg instance when available.
  [ -n "${TELEM_OPS_URL:-}" ] && _BACKEND_ENV+=( PROVISA_OPS_DB_URL="$TELEM_OPS_URL" )
  # REQ-2035: the visitor's node of a named demo that runs in regions is its region's node.
  [ -n "$DEMO_VISITOR_REGION" ] && _BACKEND_ENV+=( PROVISA_REGION="$DEMO_VISITOR_REGION" )
  # A demo runs native: it starts no MinIO and no OTel receiver, so it names neither -- no
  # result redirect, no OTel object store, no exporter endpoint.
  # One auto-reloading process for development. PROVISA_WORKERS=N runs N worker processes
  # instead (uvicorn cannot combine --reload with --workers): one Python process executes on one
  # core at a time, so a load test on a multi-core host needs a worker per core to use them.
  local _serve_args=( --reload --reload-dir provisa --reload-dir config )
  if [ -n "${PROVISA_WORKERS:-}" ]; then
    _serve_args=( --workers "$PROVISA_WORKERS" )
    # The launch's identity and worker count, inherited by every worker (REQ-1900): the first
    # worker does the once-per-launch boot work (schema DDL, seeds, config apply) and records it
    # under this id, the others skip to their per-worker half and all start at the same time;
    # /health reports workers.ready / workers.expected from it. A new id per start; a restart
    # skips that work when nothing it is done from has changed.
    _BACKEND_ENV+=( PROVISA_WORKERS="$PROVISA_WORKERS" PROVISA_LAUNCH_ID="$(uuidgen)" )
  fi
  # Where HTTP is accepted. One process, or macOS: uvicorn's own socket on the public port.
  # Several workers on Linux: each worker opens its OWN SO_REUSEPORT socket on the public port
  # (PROVISA_HTTP_LISTEN, provisa/api/http_listener.py) so the kernel spreads connections over
  # them — on uvicorn's one shared socket a few workers take most connections and the rest idle
  # (REQ-1900). uvicorn's supervisor still needs a socket of its own; it gets a unix socket nobody
  # dials. Not on macOS: its kernel gives every connection on a shared port to ONE listener.
  local _bind_args=( --host 0.0.0.0 --port "$PROVISA_API_PORT" )
  if [ "${PROVISA_WORKERS:-1}" -gt 1 ] && [ "$(uname -s)" = "Linux" ]; then
    _BACKEND_ENV+=( PROVISA_HTTP_LISTEN="0.0.0.0:$PROVISA_API_PORT" )
    _bind_args=( --uds "${TMPDIR:-/tmp}/provisa-supervisor-$$.sock" )
  fi
  if [ "$FAULTHANDLER" = true ]; then
    _BACKEND_ENV+=( PYTHONFAULTHANDLER=1 PROVISA_FAULTHANDLER=1 )
  fi
  # scripts/serve_backend.py: with --reload, a failed first start ends this process, which the
  # wait below sees; plain uvicorn's reloader would keep running with no server under it.
  env "${_BACKEND_ENV[@]}" \
    "$SCRIPT_DIR/.venv/bin/python" "$SCRIPT_DIR/scripts/serve_backend.py" uvicorn main:app \
      "${_serve_args[@]}" \
      "${_bind_args[@]}" \
      >> "$LOG_DIR/backend.log" 2>&1 &
  BACKEND_PID=$!
  if [ "$FAULTHANDLER" = true ]; then
    echo "Backend pid $BACKEND_PID: kill -USR1 $BACKEND_PID dumps all thread stacks to $LOG_DIR/backend.log (reload children log their own pid there)"
  fi
}

restart_backend() {
  echo ""
  echo "Restarting backend (Ctrl-R)..."
  pkill -9 -P "$BACKEND_PID" 2>/dev/null || true
  kill -9 "$BACKEND_PID" 2>/dev/null || true
  wait "$BACKEND_PID" 2>/dev/null || true
  # We just killed BACKEND_PID and its workers by PID above; only reach for the
  # fd-scanning lsof lookup if the backend port is somehow still held (orphan
  # re-parented to PID 1). Probe with /dev/tcp first so the common path never scans SMB.
  port_in_use "$PROVISA_API_PORT" && lsof_pids "$PROVISA_API_PORT" | xargs kill -9 2>/dev/null || true
  wait_port_free "$PROVISA_API_PORT" 10 || true
  start_backend
  echo "Backend restarted (PID $BACKEND_PID)."
}
trap restart_backend USR1

echo "Starting Provisa backend on port $PROVISA_API_PORT..."
start_backend
if [ "${#DEMO_HEADLESS_REGIONS[@]}" -gt 0 ]; then
  echo "Starting the headless node of region(s) ${DEMO_HEADLESS_REGIONS[*]}..."
  start_headless_nodes
fi

# Stream the backend's startup-phase log lines to the console so the wait isn't a
# silent black box (the backend logs to backend.log, not this terminal).
echo "Waiting for Provisa backend — startup phases:"
# Reap any follower orphaned by an earlier interrupted run. Without this, each
# surviving `tail -f backend.log | grep` re-prints every appended startup line, so
# the console shows one copy per leaked follower.
pkill -f "tail -n0 -f ${LOG_DIR}/backend.log" 2>/dev/null || true
# Wrap the tail|grep pipeline in a subshell so $! is the subshell (the pipeline's
# parent). `$!` on a bare `tail | grep &` captures grep, not tail — leaking the tail
# follower as a live child that the final `wait` then blocks on forever. Killing the
# subshell's children (below) reaps both tail and grep.
( tail -n0 -f "$LOG_DIR/backend.log" 2>/dev/null \
  | grep --line-buffered -E "startup phase|introspect_tables|Catalog .* not yet ready|Application startup complete" ) &
BACKEND_TAIL_PID=$!
_backend_ok=false
for i in $(seq 1 90); do
  if curl -sf "http://localhost:$PROVISA_API_PORT/health" > /dev/null 2>&1; then
    _backend_ok=true
    break
  fi
  if ! kill -0 "$BACKEND_PID" 2>/dev/null; then
    pkill -P "$BACKEND_TAIL_PID" 2>/dev/null || true
    kill "$BACKEND_TAIL_PID" 2>/dev/null || true
    echo "Backend crashed. Last logs:"
    tail -20 "$LOG_DIR/backend.log"
    exit 1
  fi
  sleep 2
done
pkill -P "$BACKEND_TAIL_PID" 2>/dev/null || true   # reap the tail+grep inside the subshell
kill "$BACKEND_TAIL_PID" 2>/dev/null || true
wait "$BACKEND_TAIL_PID" 2>/dev/null || true
BACKEND_TAIL_PID=""
# Restore retained org settings into the freshly-initialized demo control plane (see the
# demo-wipe block): the backend has created the schema by the time /health answers.
if [ "$DEMO" = true ] && [ "$_backend_ok" = true ] && [ -s "${_DEMO_SETTINGS_BAK:-}" ]; then
  if "$SCRIPT_DIR/.venv/bin/python" -m provisa.core.control_plane_pg apply "$CP_PG_DIR" \
       --file "$_DEMO_SETTINGS_BAK" >/dev/null 2>&1; then
    echo "Restored retained org settings (metadata export, admin config) into the demo control plane."
  else
    echo "WARNING: could not restore retained org settings from $_DEMO_SETTINGS_BAK — re-enter them in Admin."
  fi
fi
if [ "$_backend_ok" = true ]; then
  echo "Backend healthy (PID $BACKEND_PID)"
else
  echo "Backend did not become healthy. Last logs:"
  tail -20 "$LOG_DIR/backend.log"
  exit 1
fi
# REQ-2016: a named demo's setup.yaml (its commands and view builds) runs once against this
# control plane, now that the server answers. A step that fails stops the start, naming it. A
# bundled demo was set up when its bundle was built: what its setup wrote is in the bundle's stores
# -- all but its environments (REQ-2053), branches of the model in this control plane, which are
# made here.
if [ -n "$DEMO_NAME" ] && [ -f "$_NAMED_DIR/setup.yaml" ]; then
  _SETUP_SCOPE=""
  if [ "$_DEMO_BUNDLED" = true ]; then _SETUP_SCOPE="--environments-only"; fi
  echo "Named demo '$DEMO_NAME': running its setup (once per control plane)..."
  # shellcheck disable=SC2086  # empty, or the one flag: split on purpose
  # --flight: where a client step of the setup reads the server (the visitor's node's Flight).
  if ! "$SCRIPT_DIR/.venv/bin/python" "$SCRIPT_DIR/scripts/run_demo_setup.py" \
       "$_NAMED_DIR" --url "http://localhost:$PROVISA_API_PORT" \
       --flight "grpc://localhost:$FLIGHT_PORT" $_SETUP_SCOPE; then
    echo "Named demo '$DEMO_NAME': its setup failed (above). Backend log: $LOG_DIR/backend.log"
    exit 1
  fi
fi

echo "Starting Provisa UI on port 3000..."
is_exfat "$SCRIPT_DIR/provisa-ui" && find "$SCRIPT_DIR/provisa-ui" -name "._*" -delete 2>/dev/null || true
# Load nvm and switch to the Node version .nvmrc pins, installing it when it is missing.
export NVM_DIR="${NVM_DIR:-$HOME/.nvm}"
# shellcheck disable=SC1091
[ -s "$NVM_DIR/nvm.sh" ] && . "$NVM_DIR/nvm.sh"
if command -v nvm >/dev/null 2>&1; then
  (cd "$SCRIPT_DIR" && nvm install >/dev/null) \
    || { echo "nvm could not install the Node version in $SCRIPT_DIR/.nvmrc" >&2; exit 1; }
  nvm use "$(cat "$SCRIPT_DIR/.nvmrc")" >/dev/null
fi
# REQ-2071: provisa-notebook (the Data Science area's Python) installed and its assets built,
# before vite serves them. A failure leaves the rest of the app running; the Data Science area
# then says the notebook assets are missing.
"$SCRIPT_DIR/scripts/ensure-notebook.sh" "$SCRIPT_DIR" \
  || echo "Warning: provisa-notebook could not be prepared; the Data Science area will say so"

start_ui() {
  cd "$SCRIPT_DIR/provisa-ui"
  : > "$LOG_DIR/ui.log"
  VITE_AUTH_ENABLED="${IDP:+true}" npx vite --host 0.0.0.0 \
    >> "$LOG_DIR/ui.log" 2>&1 &
  UI_PID=$!
}

# Stream Vite's build output live while polling port 3000. Returns 0 when the
# dev server answers, 1 if the process died, 2 on timeout (still building).
wait_for_ui() {
  echo "Building UI with Vite (live output below)..."
  tail -n +1 -f "$LOG_DIR/ui.log" 2>/dev/null &
  UI_TAIL_PID=$!
  local rc=2
  for _i in $(seq 1 60); do
    if curl -sf http://localhost:3000 > /dev/null 2>&1; then rc=0; break; fi
    if ! kill -0 "$UI_PID" 2>/dev/null; then rc=1; break; fi
    sleep 1
  done
  kill "$UI_TAIL_PID" 2>/dev/null || true
  wait "$UI_TAIL_PID" 2>/dev/null || true
  UI_TAIL_PID=""
  case "$rc" in
    0) echo "UI ready on http://localhost:3000 (PID $UI_PID)" ;;
    1) echo "UI dev server crashed — see $LOG_DIR/ui.log" ;;
    2) echo "UI still building after 60s — continuing; see $LOG_DIR/ui.log" ;;
  esac
  return "$rc"
}

restart_ui() {
  echo ""
  echo "Restarting UI with clean Vite cache (Ctrl-U)..."
  kill "$UI_PID" 2>/dev/null || true
  wait "$UI_PID" 2>/dev/null || true
  pkill -9 -f "node.*vite" 2>/dev/null || true
  # Only scan fds (lsof) if the port is still held after the name-based kill above.
  port_in_use 3000 && lsof_pids 3000 | xargs kill -9 2>/dev/null || true
  # Clear Vite's compiled-config temp and dep-optimization cache so the next
  # start recompiles vite.config.ts and re-bundles deps from scratch.
  rm -rf "$SCRIPT_DIR/provisa-ui/node_modules/.vite-temp" \
         "$SCRIPT_DIR/provisa-ui/node_modules/.vite"
  echo "Vite cache cleared."
  start_ui
  wait_for_ui || true
}
trap restart_ui USR2

start_ui
_ui_rc=0
wait_for_ui || _ui_rc=$?
[ "$_ui_rc" -eq 1 ] && exit 1

echo ""
if [ "$DEMO" = true ]; then
  echo "Provisa running (demo mode):"
  echo "  Backend: http://localhost:$PROVISA_API_PORT  (logs: tail -f $LOG_DIR/backend.log)"
  echo "  UI:      http://localhost:3000"
  echo "  Control plane (platform + tenant registries): ${CP_STORE_DESC:-unknown}"
  print_query_surfaces
  echo ""
  echo "Demo sources:"
  echo "  - pet-store-pg       (PostgreSQL, pet_store schema)"
  echo "  - petstore-api       (OpenAPI, host process, http://localhost:18080/api/v3)"
  echo "  - inquiries-sqlite   (SQLite, demo/files/inquiries.sqlite)"
  echo "  - graphql-demo       (GraphQL remote, http://localhost:4000/graphql)"
else
  echo "Provisa running (install mode):"
  echo "  Backend: http://localhost:$PROVISA_API_PORT  (logs: tail -f $LOG_DIR/backend.log)"
  echo "  UI:      http://localhost:3000"
  echo "  Control plane (platform + tenant registries): ${CP_STORE_DESC:-unknown}"
  print_query_surfaces
  echo ""
  echo "No demo services started. Use --demo to include petstore-mock, graphql-demo, and SQLite ETL."
fi
echo ""
echo "Press Ctrl+C to stop (and tear down Docker). Press Ctrl+E to stop the Python + UI servers but leave Docker running. Press Ctrl+R to restart backend. Press Ctrl+U to clear the Vite cache and restart the UI. Run 'touch ~/.provisa-server-version' to restart after Python edits."

cleanup() {
  trap - EXIT INT TERM
  echo ""
  echo "Shutting down..."
  # Reap children of the backend-tail subshell (tail+grep) before killing it, else
  # the `tail -f` follower survives as an orphan.
  [ -n "${BACKEND_TAIL_PID:-}" ] && pkill -P "$BACKEND_TAIL_PID" 2>/dev/null || true
  kill $UI_PID "${UI_TAIL_PID:-}" "${BACKEND_TAIL_PID:-}" "${KEY_READER_PID:-}" "${VERSION_WATCHER_PID:-}" "$BACKEND_PID" 2>/dev/null || true
  # REQ-2035: a regional named demo's headless nodes and its shared cache.
  # macOS bash 3.2 treats an empty array's "${a[@]}" as unbound under set -u; the +-form expands
  # to nothing when no headless node was started.
  for _pid in ${HEADLESS_PIDS[@]+"${HEADLESS_PIDS[@]}"} ${DEMO_REDIS_PID:+"$DEMO_REDIS_PID"}; do
    kill "$_pid" 2>/dev/null || true
  done
  wait $UI_PID "$BACKEND_PID" 2>/dev/null || true
  if [ "$DEMO" = true ]; then
    "$SCRIPT_DIR/demo/run-demo-servers.sh" stop 2>/dev/null || true
  fi
  if [ "$NATIVE" = true ]; then
    # Embedded control-plane + telemetry PostgreSQL are persistent (reused next run);
    # leave them running. No Docker to tear down.
    echo "Native mode: leaving embedded PostgreSQL instances running for next start."
  elif [ "$KEEP_DOCKER" = true ]; then
    echo "Leaving Docker Compose services running (--keep-docker)."
  else
    echo "Stopping Docker Compose services..."
    cd "$SCRIPT_DIR"
    # shellcheck disable=SC2086
    docker compose $COMPOSE_FILES down --remove-orphans
  fi
  echo "Done."
  exit 0
}
trap cleanup EXIT INT TERM

# Ctrl-E: stop the Python + UI servers but leave the Docker services running.
# Sets KEEP_DOCKER so the EXIT trap (cleanup) skips `docker compose down`.
stop_servers_keep_docker() {
  echo ""
  echo "Stopping Python + UI servers (Ctrl-E), leaving Docker services running..."
  KEEP_DOCKER=true
  exit 0
}
trap stop_servers_keep_docker HUP

_key_reader() {
  local key
  while true; do
    IFS= read -rsn1 -t 1 key </dev/tty 2>/dev/null || continue
    case "$key" in
      $'\x12') kill -USR1 $$ 2>/dev/null || true ;;  # Ctrl-R: restart backend
      $'\x15') kill -USR2 $$ 2>/dev/null || true ;;  # Ctrl-U: clear Vite cache + restart UI
      $'\x05') kill -HUP  $$ 2>/dev/null || true ;;  # Ctrl-E: stop servers, keep Docker
    esac
  done
}
# Only when there's a real controlling terminal: with no TTY (backgrounded/non-interactive —
# nohup, CI, or a driver script like demo/named/perf/bench/orchestrate.sh), `read ... </dev/tty`
# fails INSTANTLY instead of waiting out its 1s timeout, turning `|| continue` into an
# unthrottled busy-loop that pegs a CPU core indefinitely for no purpose (no one is there to
# press a hotkey). Confirmed live: 96%+ CPU sustained for 25+ minutes, starving the actual
# backend of scheduling time.
if [ -t 0 ]; then
  _key_reader &
  KEY_READER_PID=$!
fi

# Watch ~/.provisa-server-version for mtime changes and send USR1 to restart backend.
# Developer workflow: `touch ~/.provisa-server-version` after editing Python files on T9.
_VERSION_FILE="${HOME}/.provisa-server-version"
touch "$_VERSION_FILE" 2>/dev/null || true
# mtime lookup MUST be portable: `stat -f %m` is BSD/macOS. On Linux `stat -f` means
# --file-system and prints filesystem info (Free/Available block counts) that fluctuate under any
# disk activity — so on Linux it "changed" every poll and USR1-restarted the backend every 2s
# whenever the demo was writing to disk. Try GNU (`-c %Y`) first, then fall back to BSD (`-f %m`).
_mtime() { stat -c "%Y" "$1" 2>/dev/null || stat -f "%m" "$1" 2>/dev/null || echo 0; }
(
  _LAST_MTIME=$(_mtime "$_VERSION_FILE")
  while sleep 2; do
    _CURR_MTIME=$(_mtime "$_VERSION_FILE")
    if [ "$_CURR_MTIME" != "$_LAST_MTIME" ]; then
      _LAST_MTIME="$_CURR_MTIME"
      echo "~/.provisa-server-version changed — restarting backend..."
      kill -USR1 $$ 2>/dev/null || true
    fi
  done
) &
VERSION_WATCHER_PID=$!

while true; do
  wait || true
done
