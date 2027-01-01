#!/usr/bin/env bash
# Start Provisa UI (frontend) and backend API server
# Backend logs go to ./.logs/server.log
# Needs cargo: provisa._encoders (the Rust encoders) is built from rust/ with rust/build-local.sh
# when provisa/_encoders.so is missing or older than its Rust sources, before the API starts.

set -euo pipefail

SEED_DATA=false
OBSERVABILITY=true
KEEP_DOCKER=false
DEMO=false
RESET_VOLUMES=false
IDP=""
for arg in "$@"; do
  case "$arg" in
    --seed-data) SEED_DATA=true ;;
    --no-observability) OBSERVABILITY=false ;;
    --keep-docker) KEEP_DOCKER=true ;;
    --demo) DEMO=true ;;
    --reset-volumes) RESET_VOLUMES=true ;;
    --idp=*) IDP="${arg#--idp=}" ;;
    *) echo "Unknown option: $arg"; echo "Usage: $0 [--seed-data] [--no-observability] [--keep-docker] [--demo] [--reset-volumes] [--idp=basic|firebase]"; exit 1 ;;
  esac
done
if [ -n "$IDP" ] && [ "$IDP" != "basic" ] && [ "$IDP" != "firebase" ]; then
  echo "Unknown IDP: $IDP. Must be 'basic' or 'firebase'"; exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# REQ-2223: a virtual environment out of step with uv.lock stops the start here.
"$SCRIPT_DIR/scripts/ensure-venv-in-step.sh" "$SCRIPT_DIR" || exit 1
OWN_CHECKOUT="$SCRIPT_DIR"
. "$SCRIPT_DIR/scripts/own-processes.sh"
LOG_DIR="$SCRIPT_DIR/.logs"
mkdir -p "$LOG_DIR"

# Load .env if present
if [ -f "$SCRIPT_DIR/.env" ]; then
  set -a
  . "$SCRIPT_DIR/.env"
  set +a
fi

# Ensure required env vars are set
# The development stack's credentials (docker-compose.core.yml sets none of its own).
. "$SCRIPT_DIR/scripts/dev-store-credentials.sh"
export PETSTORE_BASE_URL="${PETSTORE_BASE_URL:-http://localhost:18080/api/v3}"
export GRAPHQL_DEMO_URL="${GRAPHQL_DEMO_URL:-http://localhost:4000/graphql}"
export GRAPHQL_DEMO_ENABLED="${GRAPHQL_DEMO_ENABLED:-$DEMO}"
export PROVISA_DEMO="${DEMO}"
export PROVISA_ENABLE_TEST_ENDPOINTS="${PROVISA_ENABLE_TEST_ENDPOINTS:-$DEMO}"
export PROVISA_IDP="${IDP}"
export PROVISA_REDIRECT_ENABLED="${PROVISA_REDIRECT_ENABLED:-true}"
export PROVISA_REDIRECT_ENDPOINT="${PROVISA_REDIRECT_ENDPOINT:-http://localhost:9000}"
export PROVISA_REDIRECT_BUCKET="${PROVISA_REDIRECT_BUCKET:-provisa-results}"
export PROVISA_CHANGE_EVENT_BOOTSTRAP="${PROVISA_CHANGE_EVENT_BOOTSTRAP:-localhost:9092}"
export KAFKA_BOOTSTRAP_SERVERS="${KAFKA_BOOTSTRAP_SERVERS:-localhost:9092}"
export QUERY_ENGINE_CONTAINER="${QUERY_ENGINE_CONTAINER:-provisa-trino-1}"
export PROVISA_API_PORT="${PROVISA_API_PORT:-8001}"
# The backend's gRPC and Arrow Flight ports (server.grpc_port / server.flight_port, REQ-1913), set
# here so the startup banner prints the port the backend binds.
export GRPC_PORT="${GRPC_PORT:-50051}"
export FLIGHT_PORT="${FLIGHT_PORT:-8815}"
# REQ-1494: the platform fake key directory, written by this uvicorn and mounted into Trino.
export PROVISA_FAKE_KEY_DIR="${PROVISA_FAKE_KEY_DIR:-$SCRIPT_DIR/.provisa/fake-key}"
export PROVISA_UI_PORT="${PROVISA_UI_PORT:-3000}"

# End this checkout's previous backend and UI. A port held by anything else stops the start here,
# before the volumes below are reset.
stop_previous_servers() {
  own_end_recorded
  own_free_port "$PROVISA_API_PORT" "the backend's, PROVISA_API_PORT" || return 1
  own_free_port "$PROVISA_UI_PORT" "the UI's, PROVISA_UI_PORT" || return 1
}
stop_previous_servers || exit 1

# Compose files for dev: core services + dev overlay (ports, kafka, mongo, elasticsearch)
# The development stack's host mounts (docker-compose.e2e-mounts.yml; #201). The overlay has no
# defaults, so they are named here: directories of THIS checkout, which the e2e specs write
# under and Trino must see at the same absolute path.
export PROVISA_E2E_FILE_LAKE_HOST="${PROVISA_E2E_FILE_LAKE_HOST:-$SCRIPT_DIR/.e2e-file-lake}"
export PROVISA_E2E_HIVE_WAREHOUSE_HOST="${PROVISA_E2E_HIVE_WAREHOUSE_HOST:-$SCRIPT_DIR/.e2e-hive-warehouse}"
export PROVISA_E2E_SHAREPOINT_CERT_HOST="${PROVISA_E2E_SHAREPOINT_CERT_HOST:-$SCRIPT_DIR/sharepoint.pfx}"
# The warehouse is a bind-backed volume, which does not create a missing host directory.
mkdir -p "$PROVISA_E2E_FILE_LAKE_HOST" "$PROVISA_E2E_HIVE_WAREHOUSE_HOST"
COMPOSE_FILES="-f docker-compose.core.yml -f docker-compose.dev.yml -f docker-compose.e2e-mounts.yml"
if [ "$OBSERVABILITY" = true ]; then
  # docker-compose.dev.yml only carries port overrides for prometheus/otlp2parquet;
  # this overlay supplies their image/build definitions.
  COMPOSE_FILES="$COMPOSE_FILES -f docker-compose.observability.yml"
fi
if [ "$DEMO" = true ]; then
  # Demo servers (petstore-mock, graphql-demo) run as host processes, not Docker.
  echo "Resetting volumes for pristine demo environment..."
  docker compose $COMPOSE_FILES down -v 2>/dev/null || true
  if [ -f "$SCRIPT_DIR/demo/files/create_demo_files.py" ]; then
    echo "Generating demo files..."
    "$SCRIPT_DIR/.venv/bin/python" "$SCRIPT_DIR/demo/files/create_demo_files.py" 2>/dev/null || true
  fi
elif [ "$RESET_VOLUMES" = true ]; then
  echo "Resetting volumes for crash recovery..."
  docker compose $COMPOSE_FILES down -v 2>/dev/null || true
fi

# Start infrastructure services via Docker Compose
echo "Starting Docker Compose services..."
cd "$SCRIPT_DIR"
JVM_CONFIG_PATCHED=false
if [ "$OBSERVABILITY" = true ]; then
  # Download OTel Java agent for Trino if not already present
  OTEL_AGENT="$SCRIPT_DIR/observability/trino-otel/opentelemetry-javaagent.jar"
  if [ ! -f "$OTEL_AGENT" ]; then
    echo "Downloading OTel Java agent for Trino..."
    curl -sL "https://github.com/open-telemetry/opentelemetry-java-instrumentation/releases/latest/download/opentelemetry-javaagent.jar" \
      -o "$OTEL_AGENT"
  fi
  # Patch jvm.config so the agent loads inside Trino's JVM (JAVA_TOOL_OPTIONS breaks Vector API)
  JVM_CFG="$SCRIPT_DIR/trino/etc/jvm.config"
  if [ -f "$OTEL_AGENT" ] && ! grep -q "opentelemetry-javaagent" "$JVM_CFG"; then
    cp "$JVM_CFG" "${JVM_CFG}.bak"
    printf '\n-javaagent:/etc/trino/otel/opentelemetry-javaagent.jar\n-Dotel.service.name=trino\n-Dotel.exporter.otlp.endpoint=http://otel-collector:4317\n-Dotel.exporter.otlp.protocol=grpc\n' >> "$JVM_CFG"
    JVM_CONFIG_PATCHED=true
  fi
fi

# Run compose up; suppress exit code — Docker bug: a zombie "dead" postgres container
# (no files on disk, stuck in daemon memory) causes compose to fail and leaves
# dependent services (pgbouncer, debezium, trino, zaychik) in Created state.
docker compose $COMPOSE_FILES up -d 2>&1 || true

# Second pass: start any services still in Created state using --no-deps so the
# zombie postgres dependency check is bypassed.
CREATED=$(docker ps -a --filter "label=com.docker.compose.project=provisa" \
  --filter "status=created" \
  --format '{{.Label "com.docker.compose.service"}}' 2>/dev/null | sort -u | tr '\n' ' ')
if [ -n "$CREATED" ]; then
  echo "Starting remaining services: $CREATED"
  # shellcheck disable=SC2086
  docker compose $COMPOSE_FILES up -d --no-deps $CREATED 2>&1 || true
fi

# Wait for critical services to be healthy
echo -n "Waiting for infrastructure services"
for i in $(seq 1 120); do
  PG_OK=$(docker inspect --format '{{.State.Health.Status}}' provisa-postgres-1 2>/dev/null || true)
  REDIS_OK=$(docker inspect --format '{{.State.Health.Status}}' provisa-redis-1 2>/dev/null || true)
  if [ "$PG_OK" = "healthy" ] && [ "$REDIS_OK" = "healthy" ]; then
    echo " OK"
    break
  fi
  if [ "$i" -eq 120 ]; then
    echo " TIMEOUT"
    echo "Critical services did not become healthy. postgres=$PG_OK redis=$REDIS_OK"
    exit 1
  fi
  echo -n "."
  sleep 2
done
echo "Docker Compose services are healthy."
if [ "$OBSERVABILITY" = true ]; then
  echo "  Grafana: http://localhost:3100"
fi

if [ "$DEMO" = true ]; then
  "$SCRIPT_DIR/demo/run-demo-servers.sh" start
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
  if [ "$_petstore_ready" = true ]; then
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
  fi
fi

# Seed Kafka with demo data (only if --seed-data flag passed)
if [ "$SEED_DATA" = true ] && [ -f "$SCRIPT_DIR/scripts/seed-kafka.py" ] && \
   docker compose $COMPOSE_FILES ps kafka --status running 2>/dev/null | grep -q kafka; then
  echo "Seeding Kafka..."
  "$SCRIPT_DIR/.venv/bin/python" "$SCRIPT_DIR/scripts/seed-kafka.py" 2>/dev/null || true
fi

# REQ-2071: provisa-notebook (the Data Science area's Python) installed and its assets built.
# A failure leaves the rest of the app running; the Data Science area then says the notebook
# assets are missing.
"$SCRIPT_DIR/scripts/ensure-notebook.sh" "$SCRIPT_DIR" \
  || echo "Warning: provisa-notebook could not be prepared; the Data Science area will say so"

# provisa._encoders (the Rust encoders pgwire, gRPC and JSON use, with no Python fallback) built for
# this checkout before the API starts: rust/ensure-local-build.sh runs rust/build-local.sh when
# provisa/_encoders.so is missing or older than its Rust sources. No cargo, or a failed build, stops
# the start here.
"$SCRIPT_DIR/rust/ensure-local-build.sh" || exit 1

# The firebase provider needs the firebase-admin SDK (the [firebase] extra, not a
# base dependency). Without it, _load_and_build → FirebaseAuthProvider raises
# ImportError and the backend never boots. Synced from uv.lock on demand for the firebase lane,
# as every start path installs (never pip from PyPI, whose Linux torch is the CUDA build).
if [ "$IDP" = "firebase" ] && [ -d "$SCRIPT_DIR/.venv" ]; then
  if ! "$SCRIPT_DIR/.venv/bin/python" -c "import firebase_admin" 2>/dev/null; then
    echo "Installing firebase-admin for the firebase IDP lane..."
    (cd "$SCRIPT_DIR" && UV_PROJECT_ENVIRONMENT=.venv uv sync --locked --inexact --no-install-project --extra firebase) || exit 1
  fi
fi

# Again just before the launch: the steps above can take minutes, and a server that took a port
# meanwhile would answer the health checks below in place of this start's.
stop_previous_servers || exit 1

# Print one line per query surface the backend serves (the startup banner). The HTTP paths are
# system_health.HTTP_SURFACES (tests/unit/test_startup_banner_surfaces.py holds them equal); a
# listener whose port is 0 or unset is not started, so it has no line.
print_query_surfaces() {
  [ "${PROVISA_PGWIRE_PORT:-0}" != 0 ] && echo "  pgwire:  postgresql://admin:ignored@localhost:${PROVISA_PGWIRE_PORT}/provisa  (username = role)"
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
  if [ "${PROVISA_MCP_PORT:-0}" != 0 ]; then
    # The scheme the MCP server answers on: its TLS is opt-in and may serve plain HTTP (REQ-1106).
    local scheme=http
    curl -s -o /dev/null --max-time 2 "http://localhost:$PROVISA_MCP_PORT/mcp" 2>/dev/null \
      || { curl -sk -o /dev/null --max-time 2 "https://localhost:$PROVISA_MCP_PORT/mcp" 2>/dev/null && scheme=https; }
    echo "  mcp:     ${scheme}://localhost:${PROVISA_MCP_PORT}/mcp  (Model Context Protocol; role via OAuth or PROVISA_MCP_ROLE)"
  fi
}

# Truncate old log
> "$LOG_DIR/server.log"

_start_backend() {
  # The DuckDB connection to the control plane loads postgres from the 'provisa' repository
  # (provisa/federation/duckdb_extensions.py PATCHED_EXTENSIONS); a checkout stages it here, before
  # the backend starts, and again only when its pin moves. One that cannot be staged ends the start.
  "$SCRIPT_DIR/.venv/bin/python" "$SCRIPT_DIR/scripts/stage_duckdb_extensions.py" --patched \
    || { echo "ERROR: staging the patched DuckDB extensions failed (above)."; exit 1; }
  # REQ-294: the runtime never fetches the others either: what this DuckDB lacks is staged here, and
  # nothing once it is there. One that cannot be staged is named with the command, and ends the start
  # only when it is a core one or a source of this start's config loads it.
  : "${PROVISA_CONFIG:?names the config file the backend loads; set it in .env or the environment}"
  "$SCRIPT_DIR/.venv/bin/python" "$SCRIPT_DIR/scripts/stage_duckdb_extensions.py" --missing --config "$PROVISA_CONFIG" \
    || { echo "ERROR: staging the missing DuckDB extensions failed (above)."; exit 1; }
  if [ "$OBSERVABILITY" = true ]; then
    export OTEL_EXPORTER_OTLP_ENDPOINT="${OTEL_EXPORTER_OTLP_ENDPOINT:-http://localhost:4317}"
    export OTEL_SERVICE_NAME="${OTEL_SERVICE_NAME:-provisa}"
  fi
  "$SCRIPT_DIR/.venv/bin/python" "$SCRIPT_DIR/scripts/serve_backend.py" uvicorn main:app --reload --reload-dir provisa --reload-dir config --host 0.0.0.0 --port "$PROVISA_API_PORT" --timeout-graceful-shutdown 10 \
    >> "$LOG_DIR/server.log" 2>&1 &
  BACKEND_PID=$!
  own_record backend "$BACKEND_PID"
}

restart_backend() {
  echo ""
  echo "Restarting backend (Ctrl-R)..."
  kill "$BACKEND_PID" 2>/dev/null || true
  wait "$BACKEND_PID" 2>/dev/null || true
  rm -f "$LOG_DIR/server.log"
  cd "$SCRIPT_DIR"
  _start_backend
  echo "Backend restarted (PID $BACKEND_PID)"
}
trap restart_backend USR1

echo "Starting Provisa backend on port $PROVISA_API_PORT..."
cd "$SCRIPT_DIR"
_start_backend

# Wait for backend to be healthy
echo -n "  Waiting for backend"
for i in $(seq 1 60); do
  if curl -sf "http://localhost:$PROVISA_API_PORT/health" > /dev/null 2>&1; then
    echo " OK (PID $BACKEND_PID)"
    break
  fi
  # Check if process died
  if ! kill -0 $BACKEND_PID 2>/dev/null; then
    echo " FAILED"
    echo "Backend crashed. Last 20 lines of log:"
    tail -20 "$LOG_DIR/server.log"
    exit 1
  fi
  echo -n "."
  sleep 1
done

# Final check
if ! curl -sf "http://localhost:$PROVISA_API_PORT/health" > /dev/null 2>&1; then
  echo " TIMEOUT"
  echo "Backend did not become healthy. Last 20 lines of log:"
  tail -20 "$LOG_DIR/server.log"
  exit 1
fi

echo "Starting Provisa UI on port $PROVISA_UI_PORT..."
cd "$SCRIPT_DIR/provisa-ui"
npx vite --host 0.0.0.0 &
UI_PID=$!
own_record ui "$UI_PID"

# Wait for UI to be reachable
echo -n "  Waiting for UI"
for i in $(seq 1 15); do
  if curl -sf "http://localhost:$PROVISA_UI_PORT" > /dev/null 2>&1; then
    echo " OK (PID $UI_PID)"
    break
  fi
  if ! kill -0 $UI_PID 2>/dev/null; then
    echo " FAILED"
    echo "UI dev server crashed."
    exit 1
  fi
  echo -n "."
  sleep 1
done

echo ""
if [ "$DEMO" = true ]; then
  echo "Provisa running (demo mode):"
  echo "  Backend: http://localhost:$PROVISA_API_PORT  (logs: $LOG_DIR/server.log)"
  echo "  UI:      http://localhost:$PROVISA_UI_PORT"
  print_query_surfaces
  echo ""
  echo "Demo sources:"
  echo "  - pet-store-pg       (PostgreSQL, pet_store schema)"
  echo "  - petstore-api       (OpenAPI, host process, http://localhost:18080/api/v3)"
  echo "  - inquiries-sqlite   (SQLite, demo/files/inquiries.sqlite)"
  echo "  - graphql-demo       (GraphQL remote, http://localhost:4000/graphql)"
else
  echo "Provisa running:"
  echo "  Backend: http://localhost:$PROVISA_API_PORT  (logs: $LOG_DIR/server.log)"
  echo "  UI:      http://localhost:$PROVISA_UI_PORT"
  print_query_surfaces
fi
echo ""
echo "Press Ctrl+C to stop. Press Ctrl+R to restart backend."

cleanup() {
  echo ""
  echo "Shutting down..."
  kill $BACKEND_PID $UI_PID "${KEY_READER_PID:-}" 2>/dev/null || true
  wait $BACKEND_PID $UI_PID 2>/dev/null || true
  if [ "$DEMO" = true ]; then
    "$SCRIPT_DIR/demo/run-demo-servers.sh" stop 2>/dev/null || true
  fi
  if [ "$KEEP_DOCKER" = true ]; then
    echo "Leaving Docker Compose services running (--keep-docker)."
  else
    echo "Stopping Docker Compose services..."
    cd "$SCRIPT_DIR"
    docker compose $COMPOSE_FILES down --remove-orphans
  fi
  if [ "$JVM_CONFIG_PATCHED" = true ]; then
    mv "${SCRIPT_DIR}/trino/etc/jvm.config.bak" "${SCRIPT_DIR}/trino/etc/jvm.config"
  fi
  echo "Done."
}
trap cleanup EXIT INT TERM

_key_reader() {
  local key
  while true; do
    IFS= read -rsn1 -t 0.5 key </dev/tty 2>/dev/null || continue
    [[ "$key" == $'\x12' ]] && kill -USR1 $$ 2>/dev/null || true
  done
}
_key_reader &
KEY_READER_PID=$!

while true; do
  wait || true
done
