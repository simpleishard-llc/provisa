# Copyright (c) 2026 Kenneth Stott
# Canary: 87c88210-a4bc-4f64-8e50-e46ff9be6a27
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

import importlib.util
import os
import re
import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch


import pytest
import pytest_asyncio

from tests import source_login
from tests._noauth_config import pin_no_auth_config

# Autouse: a test that leaves the process launch or the process mode changed fails by name
# (tests/region_launch.py). The mode guard is imported second so it is torn down first.
from tests.region_launch import _no_test_leaves_the_launch_changed  # noqa: F401
from tests.region_launch import _no_test_leaves_the_process_mode_changed  # noqa: F401

# Ordered (first match wins) filename patterns splitting tests/integration into 5 logical,
# roughly-balanced groups for local/CI parallelization. See analysis in the conversation that
# introduced this: source connectors and native/federation engines are the two heaviest,
# self-provisioning buckets, so they're kept separate from the lighter protocol/admin/pipeline
# tests. New files that don't match anything fall into group_pipeline (never silently unmarked
# — pytest_collection_modifyitems below asserts every collected item gets exactly one group_*
# marker).
_INTEGRATION_GROUP_PATTERNS: list[tuple[str, re.Pattern]] = [
    (
        "group_sources",
        re.compile(
            r"^test_("
            r".+_source_e2e"
            r"|kafka_source|kafka_publish"
            r"|graphql_remote_source|graphql_remote_integration"
            r"|openapi_source|openapi_pet_by_status|openapi_spec"
            r"|govdata_source|nosql_catalogs|elasticsearch_introspect"
            r"|custom_connectors.*"
            r"|debezium_cdc|debezium_landing_e2e|jsonapi_integration|jsonapi_spec"
            r")\.py$"
        ),
    ),
    (
        "group_engines",
        re.compile(
            r"^test_("
            r".+_federation_engine_e2e"
            r"|duckdb_runtime_e2e|duckdb_clickhouse_http_e2e|duckdb_attach_pgwire.*"
            r"|duckdb_attach_calcite_pgwire"
            r"|files_pgwire_replica"
            r"|sharepoint_duckdb_attach|splunk_duckdb_attach"
            r"|postgres_native_engine_e2e|pg_runtime_e2e|clickhouse_runtime_e2e"
            r"|sqlalchemy_dialect|sqlalchemy_runtime_e2e"
            r"|trino_flight_engine_e2e|trino_fte_exchange|trino_tls_flight_e2e|trino_worker_fanout"
            r"|two_org_trino_isolation"
            r"|embedded_pg_duckdb_engine_e2e|embedded_pg_duckdb_iceberg_e2e|embedded_pg_duckdb_motherduck_e2e"
            r"|embedded_pg_fdw_engine_e2e|embedded_pg_sqlite_fdw_e2e|embedded_pg_clickhouse_fdw_e2e"
            r"|duckdb_sqlite_control_plane_e2e|adbc|cross_vendor_parity_e2e|live_concurrency_cap_e2e"
            r"|engine_runtime_binding|execution_routing|direct_exec|operator_floor_e2e"
            r"|federation_integration|databricks_external_link_e2e"
            r")\.py$"
        ),
    ),
    (
        "group_protocols",
        re.compile(
            r"^test_("
            r"bolt_domain_ceiling|bolt_rel_ids|bolt_server"
            r"|pgwire_column_visibility_integration|pgwire_integration|jdbc_introspection_pgwire"
            r"|grpc_execution|grpc_proxy|graphql_execution"
            r"|cypher_endpoint|cypher_integration_extra|cypher_router_api"
            r"|sparql_exec|sparql_config_persist|neo4j_exec|neo4j_config_persist|pg_schema_upgrade|neo4j_register_table|elasticsearch_native_fetch|redis_native_fetch|cassandra_native_fetch|prometheus_native_fetch|rest_endpoints|sse_subscriptions"
            r"|websocket_rss_integration|live_sse_integration"
            r"|arrow_flight_integration|airport_service_e2e|airport_source_e2e"
            r"|apq_integration|schema_gen|compile_endpoint|nl_endpoint"
            r"|raw_sql_response_cache_e2e|raw_sql_response_cache_direct_e2e"
            r"|raw_sql_response_cache_passthrough_e2e|pgwire_passthrough_event_loops_e2e"
            r"|epoch_temporal_columns_e2e"
            r")\.py$"
        ),
    ),
    (
        "group_auth_org",
        re.compile(
            r"^test_("
            r"auth_integration|api_auth_encryption|audit_auth_integration"
            r"|client_access_integration"
            r"|org_.*|multi_org_onboarding_flow|create_org_onboarding"
            r"|invite_.*|redeem_invite|my_invites"
            r"|first_login_bootstrap_admin|bootstrap_claimant_data_plane|bootstrap_status"
            r"|system_roles_seed"
            r")\.py$"
        ),
    ),
    (
        "group_governance",
        re.compile(
            r"^test_("
            r"admin_api|audit_encryption|abac_hook_endpoint|domain_policy_integration"
            r"|governance_integration|governance_parity_e2e|registration_governance_integration"
            r"|rls_execution|rls_filter_encryption|security_integration_extra"
            r"|rate_limiting_integration|tenancy_role_grants|redirect_encryption_minio"
            r"|settings_router_api|schema_mutation_api|schema_query_api"
            r"|mutations|mutation_parity_integration|mutation_writable_by_preservation"
            r")\.py$"
        ),
    ),
]
_INTEGRATION_GROUP_DEFAULT = "group_pipeline"


def pytest_collection_modifyitems(config, items):
    for item in items:
        path = Path(str(item.fspath))
        if "tests/integration" not in path.as_posix():
            continue
        name = path.name
        group = _INTEGRATION_GROUP_DEFAULT
        for marker_name, pattern in _INTEGRATION_GROUP_PATTERNS:
            if pattern.match(name):
                group = marker_name
                break
        item.add_marker(getattr(pytest.mark, group))


_PG_SERVER_MAJOR = "16"  # matches the PostgreSQL 16 control-plane image (pgvector/pgvector:pg16-trixie) of docker-compose*.yml


def _pg_tool(name: str) -> str:
    """Resolve a PG client binary (pg_dump/pg_restore).

    PATH first — Linux CI and the linux-mem Docker lane ship a pg_* on PATH that matches
    the PostgreSQL 16 server image. On local macOS dev, Homebrew's default pg_dump/pg_restore
    tracks Homebrew's latest major version, which drifts ahead of the pinned server image;
    a client built against a newer major emits syntax (e.g. `SET transaction_timeout = 0`)
    the 16 server rejects on restore. When PATH resolves to a mismatched major and the macOS
    EDB 16 installer is present, prefer that instead — it's version-locked to the server.
    """
    edb_tool = Path(f"/Library/PostgreSQL/{_PG_SERVER_MAJOR}/bin/{name}")
    on_path = shutil.which(name)
    if on_path is None:
        return str(edb_tool)
    version = subprocess.run([on_path, "--version"], capture_output=True, text=True, check=False)
    match = re.search(r"\)\s+(\d+)", version.stdout)
    if match and match.group(1) != _PG_SERVER_MAJOR and edb_tool.exists():
        return str(edb_tool)
    return on_path


_SNAPSHOT_PATH = Path.home() / "provisa-test-db-snapshot.dump"
_LIVE_SERVER_URL = os.environ.get("PROVISA_URL", "http://localhost:8000")


require_stack = pytest.mark.usefixtures()


def _pg_env() -> dict:
    env = os.environ.copy()
    env["PGPASSWORD"] = os.environ.get("PG_PASSWORD", "provisa")
    return env


def _pg_args() -> list[str]:
    return [
        "-h",
        os.environ.get("PG_HOST", "localhost"),
        "-p",
        os.environ.get("PG_PORT", "5432"),
        "-U",
        os.environ.get("PG_USER", "provisa"),
        os.environ.get("PG_DATABASE", "provisa"),
    ]


def _reap_stray_pgserver_processes() -> None:
    """Stop postgres processes leaked by pgserver-backed tests in prior sessions.

    pgserver's teardown is registered via atexit (postgres_server.py), which never
    fires when a test session is killed by SIGTERM (e.g. a shell `timeout` wrapper or
    a hard-killed CI job) rather than exiting normally. Leaked instances accumulate
    across sessions and exhaust macOS's small default SysV shared-memory pool
    (kern.sysv.shmall/shmmax), causing unrelated pgserver-based tests deep in a later
    suite run to fail with a shared-memory allocation error. Since this fixture runs
    before this session starts any pgserver instance of its own, any matching process
    found here is necessarily a leftover from a previous session — safe to stop.

    No-ops where pgserver itself is absent (the linux-mem lane's container: pgserver ships no
    linux/aarch64 wheel, which is why that lane exists at all). Nothing there can leak a pgserver
    instance, so there is nothing to reap. psutil is imported only after that check because it
    reaches this process as a pgserver dependency — if pgserver is installed and psutil is not,
    that is a broken environment and must raise rather than silently skip the reap.
    """
    if importlib.util.find_spec("pixeltable_pgserver") is None:
        return

    import psutil

    for proc in psutil.process_iter(["name", "cmdline"]):
        try:
            name = proc.info["name"] or ""
            cmdline = proc.info["cmdline"] or []
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        if "postgres" not in name:
            continue
        joined = " ".join(cmdline)
        if "pytest-of-" not in joined:
            continue
        pgdata = None
        for i, arg in enumerate(cmdline):
            if arg == "-D" and i + 1 < len(cmdline):
                pgdata = cmdline[i + 1]
                break
        if pgdata is None:
            continue
        result = subprocess.run(
            [_pg_tool("pg_ctl"), "-D", pgdata, "stop", "-m", "fast"],
            capture_output=True,
            check=False,
        )
        if result.returncode != 0:
            try:
                proc.kill()
                proc.wait(timeout=10)
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.TimeoutExpired):
                pass
            # Its System V segment outlives a kill; its data directory is removed with the test's
            # tmp tree, and the segment with it unless released here (pg_shared_memory).
            from provisa.core.pg_shared_memory import release_segment

            release_segment(pgdata)


@pytest.fixture(scope="session", autouse=True)
def _reap_stray_pgserver():
    _reap_stray_pgserver_processes()
    yield


@pytest.fixture(scope="session", autouse=True)
def _db_snapshot_restore(request):
    """Snapshot the PG DB before the test session and restore it after.

    Tests are free to corrupt DB state — it will be restored at session end.
    After restore the live server is told to rebuild its schema so its in-memory
    state matches the restored DB.
    """
    import time

    from tests.conftest import _needs_shared_stack

    # No isolated stack was provisioned (PYTEST_NO_DOCKER — e.g. the linux-mem lane runs a single
    # pgserver-backed suite in a bare container — or a session of only local_platform tests, which
    # bring their own Postgres). There is no app PG at PG_HOST:PG_PORT to snapshot, and pg_dump
    # may be absent — nothing to protect.
    if os.environ.get("PYTEST_NO_DOCKER") or not _needs_shared_stack(request.session.items):
        yield
        return

    # Retry pg_dump up to 5 times — live server DDL may hold AccessExclusiveLock
    # briefly at startup, causing pg_dump's AccessShareLock to deadlock/fail.
    result = None
    for attempt in range(5):
        result = subprocess.run(
            [
                _pg_tool("pg_dump"),
                "--format=custom",
                "--no-acl",
                "--no-owner",
                "-f",
                str(_SNAPSHOT_PATH),
            ]
            + _pg_args(),
            env=_pg_env(),
            check=False,
        )
        if result.returncode == 0:
            break
        if attempt < 4:
            time.sleep(3)
    else:
        code = result.returncode if result is not None else "unknown"
        raise RuntimeError(f"pg_dump failed after 5 attempts (exit code {code})")

    yield

    subprocess.run(
        [
            _pg_tool("pg_restore"),
            "--clean",
            "--if-exists",
            "--no-acl",
            "--no-owner",
            "--single-transaction",
            "-h",
            os.environ.get("PG_HOST", "localhost"),
            "-p",
            os.environ.get("PG_PORT", "5432"),
            "-U",
            os.environ.get("PG_USER", "provisa"),
            "-d",
            os.environ.get("PG_DATABASE", "provisa"),
            str(_SNAPSHOT_PATH),
        ],
        env=_pg_env(),
        check=False,
    )

    # Tell the live server to rebuild its in-memory schema from the restored DB
    try:
        import httpx

        httpx.post(
            f"{_LIVE_SERVER_URL}/admin/graphql",
            json={"query": "mutation { rebuildSchemas { success } }"},
            timeout=30,
        )
    except Exception:
        pass


@pytest.fixture(scope="session", autouse=True)
def _require_stack():
    """Docker services are started by _DockerServiceManager before tests run."""
    yield


@pytest.fixture(scope="session", autouse=True)
def _disable_auth_for_integration(tmp_path_factory):
    """Integration tests build the in-process app and call it with a `role` but no
    bearer token; force auth off so create_app() does not install AuthMiddleware."""
    yield from pin_no_auth_config(tmp_path_factory.mktemp("noauth-cfg"))


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "unbound: run with no org bound -- for entrypoints that bind one themselves (REQ-1266)",
    )
    config.addinivalue_line(
        "markers",
        "deployment_org(org_id): the app state serves org_id as its own org, bound for the test",
    )


@pytest.fixture(autouse=True)
def _deployment_org_bound(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    """Integration tests run as work for the deployment's own org (REQ-1266), as the unit harness
    does: a test that drives a core path directly (apply_config, a resolver, a repository) stands in
    for the boot or the request that binds it. An entrypoint under test binds for itself either way;
    ``@pytest.mark.unbound`` runs a test with nothing bound. It asks for ``monkeypatch`` itself, so
    monkeypatch is torn down after it: the teardown below undoes it while the org is bound."""
    if request.node.get_closest_marker("unbound") is not None:
        yield
        return
    import provisa.api.app as app_mod
    from provisa.core import org_files
    from tests.conftest import as_deployment_org

    served = request.node.get_closest_marker("deployment_org")
    if served is not None:
        # The app's own org is re-pointed BEFORE it is bound (its runtime moves with it,
        # AppState.org_id), here in the test's own context: a binding made inside an async fixture
        # stays in that fixture's task.
        monkeypatch.setattr(app_mod.state, "org_id", served.args[0], raising=False)
    # REQ-1992: the deployment org's folder, as its runtime's build makes it ready on a node.
    org_files.folder(app_mod.state.org_id).mkdir(parents=True, exist_ok=True)
    with as_deployment_org():
        yield
        # A routed AppState attribute monkeypatch replaced is put back while the org is bound.
        monkeypatch.undo()


@pytest.fixture(autouse=True, scope="module")
def _each_boot_seeds_its_own_deployment(request: pytest.FixtureRequest):
    """REQ-1919: see ``tests.boot_seeds_its_own_deployment``."""
    from tests.boot_seeds_its_own_deployment import each_boot_seeds_its_own_deployment

    yield from each_boot_seeds_its_own_deployment(request)


@pytest.fixture(autouse=True, scope="module")
def _coordinator_starts_seen_end_with_their_module():
    """REQ-2073: the coordinator starts a process has seen (engine_wake._start_generations) are
    process-wide; in production the process ends with its application. A module that boots an app
    on a live Trino records that coordinator's start, and every later module's query path then
    asked its own terminal for its coordinator's start -- a stand-in state's MagicMock connection
    address, retried as a restarting coordinator until the request timed out. A module-scoped
    autouse fixture is set up before the module's own module-scoped boots and torn down after
    them, so this puts back what was seen before the module."""
    from provisa.federation import engine_wake

    seen = dict(engine_wake._start_generations)
    yield
    engine_wake._start_generations.clear()
    engine_wake._start_generations.update(seen)


@pytest.fixture(autouse=True, scope="module")
def _reset_app_state():
    """Reset global app state between test modules.

    The module-level `state` singleton in provisa.api.app keeps the auth of whichever
    module-scoped lifespan ran last: its config, and the flag that says a sign-in is configured.
    Both are put back together, as the boot binds them. The flag left True made a later module's
    unsecured request a caller nobody signed in as, refused with 401 (REQ-1265).
    """
    from provisa.api import app as _app_module
    from provisa.auth.wiring import bind_auth_config

    bind_auth_config(_app_module.state, None)
    yield
    bind_auth_config(_app_module.state, None)


# --- Real-Postgres-backed pgwire server (REQ-883) ------------------------------
# Shared by test_duckdb_attach_pgwire_real_backend and test_jdbc_introspection_pgwire:
# a live ProvisaServer with a REAL catalog AND a REAL Postgres source — nothing stubbed.
# The scan runs the DIRECT pipeline (execute_direct → asyncpg) against a real table.

from tests.pgwire_pg_model import (  # noqa: E402  the model the server below serves
    ROWS as _PGW_ROWS,
    SCHEMA as _PGW_SCHEMA,
    SOURCE_ID as _PGW_SOURCE_ID,
    TABLE as _PGW_TABLE,
    build_state as _pgw_build_state,
    meta_catalog as _pgw_meta_catalog,
    no_replica_routes as no_replica_routes,  # re-exported: integration tests import it here
)


def _pgw_params() -> dict:
    return {
        "host": os.environ.get("PG_HOST", "localhost"),
        "port": int(os.environ.get("PG_PORT", "5432")),
        "database": os.environ.get("PG_DATABASE", "provisa"),
        "user": os.environ.get("PG_USER", "provisa"),
        "password": os.environ.get("PG_PASSWORD", "provisa"),
    }


def _pgw_free_port() -> int:
    from provisa.core.port_lease import lease_port

    return lease_port()


async def _pgw_connect(asyncpg, p: dict):
    return await asyncpg.connect(
        host=p["host"],
        port=p["port"],
        database=p["database"],
        user=p["user"],
        password=p["password"],
    )


async def _pgw_seed(asyncpg, p: dict) -> None:
    conn = await _pgw_connect(asyncpg, p)
    try:
        await conn.execute(f"DROP TABLE IF EXISTS {_PGW_SCHEMA}.{_PGW_TABLE}")
        await conn.execute(
            f"CREATE TABLE {_PGW_SCHEMA}.{_PGW_TABLE} "
            "(id integer NOT NULL, amount double precision, region varchar)"
        )
        await conn.executemany(
            f"INSERT INTO {_PGW_SCHEMA}.{_PGW_TABLE} (id, amount, region) VALUES ($1, $2, $3)",
            _PGW_ROWS,
        )
    finally:
        await conn.close()


async def _pgw_drop(asyncpg, p: dict) -> None:
    conn = await _pgw_connect(asyncpg, p)
    try:
        await conn.execute(f"DROP TABLE IF EXISTS {_PGW_SCHEMA}.{_PGW_TABLE}")
    finally:
        await conn.close()


@pytest.fixture()
def pgwire_pg_backend(docker_postgres):
    """Live ProvisaServer with a REAL catalog AND a REAL Postgres source — nothing stubbed.

    Yields a dict: ``{port, state, schema, table, rows}``. The scan runs the real DIRECT
    pipeline (govern → route → transpile → execute_direct → asyncpg) against a real table.
    """
    import asyncio
    import socket
    import threading
    import time

    asyncpg = pytest.importorskip("asyncpg", reason="postgres source driver requires asyncpg")

    from provisa.executor.pool import SourcePool
    from provisa.pgwire.server import ProvisaConnection, ProvisaServer
    import provisa.pgwire.server as _srv

    pg = _pgw_params()
    port = _pgw_free_port()
    conn = ProvisaConnection()
    server = ProvisaServer(("127.0.0.1", port), conn)

    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()

    asyncio.run_coroutine_threadsafe(_pgw_seed(asyncpg, pg), loop).result(timeout=30)

    pool = SourcePool()
    asyncio.run_coroutine_threadsafe(
        pool.add(
            source_id=_PGW_SOURCE_ID,
            source_type="postgresql",
            host=pg["host"],
            port=pg["port"],
            database=pg["database"],
            # REQ-2387: the source signs in as the source login, not the control plane's.
            user=source_login.USER,
            password=source_login.password(),
            made_at=0,
        ),
        loop,
    ).result(timeout=30)

    # REQ-883, REQ-2190: DuckDB's postgres extension opens its catalog scan with catalog queries
    # (pg_namespace, pg_class, pg_attribute, pg_type, pg_index, pg_constraint). Each is addressed to
    # the meta domain's catalog views, governed as a read of them, and read off state.model_db on
    # the provisa-admin terminal. The model registers those views as meta tables, as the product's
    # seed does; the audit-only tenant_db has no meta.* views, so a real control plane serves them.
    from provisa.core.database import Database
    from tests.pg_control_plane import fresh_control_plane
    from tests.unit.pgwire.catalog_plane import (
        grant_catalog_client,
        plane_engine,
        write_model as _write_catalog_model,
    )

    _cp = fresh_control_plane()
    _cp_engine = plane_engine(_cp)
    # The admin terminal runs the client's catalog SQL as the client role (SET LOCAL ROLE), which
    # reads only what the seed grants it; ungranted, every catalog read is "permission denied for
    # schema org_default".
    grant_catalog_client(_cp_engine)
    model_db = Database(_cp_engine, name="model")
    meta_tables, meta_col_types = _pgw_meta_catalog(model_db, loop)

    state = _pgw_build_state(pool, meta_tables, meta_col_types)
    _write_catalog_model(_cp_engine, "admin", state)
    state.model_db = model_db

    # REQ-074/REQ-1386: the executed statement writes an audit row, and that row lands in the org's
    # tenant schema — so the state serving a real query carries a real tenant database. A throwaway
    # org id gives it a schema of its own, dropped with the rest of the fixture.
    import uuid as _uuid

    from provisa.audit.query_log import init_audit_schema
    from provisa.core.database import create_engine_from_url

    audit_org = f"pgw{_uuid.uuid4().hex[:8]}"
    audit_engine = create_engine_from_url(
        f"postgresql+psycopg://{pg['user']}:{pg['password']}@{pg['host']}:{pg['port']}"
        f"/{pg['database']}",
        pool_size=2,
    )
    tenant_db = Database(audit_engine, name="tenant", search_path=f"org_{audit_org}")
    asyncio.run_coroutine_threadsafe(init_audit_schema(tenant_db, org_id=audit_org), loop).result(
        timeout=30
    )
    state.tenant_db = tenant_db
    state.record_db = state.tenant_db
    # The audit row's tenant_id is `current_org.get() or state.org_id`, and nothing binds the
    # ContextVar on this transport — so the org id has to be a real string here, or asyncpg is
    # handed a MagicMock for a VARCHAR parameter. It is the org whose schema the row lands in.
    state.org_id = audit_org
    # REQ-1914: the audit row records the stamp of the model that served the statement, an
    # integer the boot reads off the model store. This harness has no model store; its model is
    # the first one, stamp 1. A bare MagicMock here cannot be written to the BIGINT column.
    state.model_stamp = 1
    # REQ-1454 meters the active hour off state.admin_db. This harness is the pgwire server against
    # a bare Postgres: there is no control plane behind it, which is what `None` says.
    state.admin_db = None

    with (
        patch("provisa.api.app.state", state),
        patch.object(_srv, "state", state, create=True),
    ):
        threading.Thread(target=server.serve_forever, daemon=True).start()
        _deadline = time.time() + 30
        while time.time() < _deadline:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=1):
                    break
            except OSError:
                time.sleep(0.1)
        else:
            raise RuntimeError(f"pgwire server did not accept connections on {port} within 30s")
        try:
            yield {
                "port": port,
                "state": state,
                "schema": _PGW_SCHEMA,
                "table": _PGW_TABLE,
                "rows": _PGW_ROWS,
            }
        finally:
            server.shutdown()
            _cp.close()

            async def _drop_audit() -> None:
                async with tenant_db.acquire() as conn:
                    await conn.execute(f"DROP SCHEMA IF EXISTS org_{audit_org} CASCADE")
                audit_engine.dispose()

            asyncio.run_coroutine_threadsafe(_drop_audit(), loop).result(timeout=30)
            asyncio.run_coroutine_threadsafe(pool.close_all(), loop).result(timeout=10)
            asyncio.run_coroutine_threadsafe(_pgw_drop(asyncpg, pg), loop).result(timeout=10)
            loop.call_soon_threadsafe(loop.stop)


@pytest_asyncio.fixture(scope="module")
async def platform_admin_db():
    """Bind ``state.admin_db`` to a real platform control-plane Database for the module.

    ``apply_config`` → ``_upsert_sources`` (REQ-1730) always binds the request org so a
    control-plane-only source's ``${secret:...}`` password can resolve, and that bind reads the
    org's vault from ``state.admin_db`` (``provisa/api/app.py`` ``_request_org_for_secrets``) even
    when no source uses a secret. A test that calls ``apply_config`` depends on this fixture instead
    of on whatever an earlier test left in ``state.admin_db``.
    """
    import provisa.api.app as app_mod
    from provisa.core.database import Database, create_engine_from_url
    from provisa.core.schema_admin import init_registry_schema

    engine = create_engine_from_url(os.environ["PLATFORM_DATABASE_URL"], pool_size=2)
    db = Database(engine, name="platform")
    await init_registry_schema(db, "root")
    previous = app_mod.state.admin_db
    app_mod.state.admin_db = db
    try:
        yield db
    finally:
        app_mod.state.admin_db = previous
        await db.close()


@pytest.fixture
def role_probe_events(monkeypatch):
    """REQ-2076: a role named that the caller does not hold is recorded through the platform
    plane (security.role_probe.record). A harness that serves without one collects the events
    here, for the test to read; the recording itself is tests/unit/test_role_probe.py's."""
    from provisa.security import role_probe

    events: list = []

    async def _collect(probe):
        events.append(probe)
        return role_probe.suspension(probe)

    monkeypatch.setattr(role_probe, "record", _collect)
    return events
