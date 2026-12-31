# Copyright (c) 2026 Kenneth Stott
# Canary: 0af7033b-7200-40ea-ab3a-7740fad6b1f3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

import json
import logging
import contextlib
import os
import subprocess
import sys
import time
from typing import Any

import asyncpg
import pytest
import pytest_asyncio
import trino

from provisa.compiler import naming as _naming
from tests import store_credentials, workflow_log, workflow_log_plugin
from tests.env_creds import credential_values, key_file_secrets, load_provider_creds
from tests.itest_stack import (
    COMPOSE_ARGS,
    acquire_stack_slot,
    install_abnormal_exit_teardown,
    reap_orphaned_projects,
    reap_orphaned_server_processes,
    release_stack_slot,
)
from tests.compose_pull_retry import pull_images_with_retry
from tests.launched_server import launch_server
from tests.otlp_receiver import start_discarding_receiver
from provisa.core.port_lease import lease_port, lease_ports

# The test instance's store credentials, before any compose command runs (tests/store_credentials.py).
store_credentials.apply()

# Instance isolation (test vs local-dev): the encryption master key is read from the OS keyring,
# then $PROVISA_DATA_DIR/encryption (default ~/.provisa), before PROVISA_ENCRYPTION_KEY (REQ-684,
# REQ-1802), and a generated key is WRITTEN to the keyring. Without this, tests read — and could
# overwrite — the maintainer's local-dev key store. Forced (not setdefault): a PROVISA_DATA_DIR
# exported for local-dev in the calling shell must not reach the tests. Set in os.environ so test
# subprocesses (isolated servers) inherit the same isolation. The keyring is process-local memory
# (tests/_memory_keyring.py), not keyring's null backend: null drops writes, so a key a test
# stores (POST /admin/encryption/generate-key) could never be read back.
os.environ["PYTHON_KEYRING_BACKEND"] = "tests._memory_keyring.MemoryKeyring"
os.environ["PROVISA_DATA_DIR"] = __import__("tempfile").mkdtemp(prefix="provisa-test-data-")
# The same isolation for the Provisa HOME (the ops store and the MCP certificates default to it)
# and for licensing, which persists its trial anchors and high-water mark on every server start.
# Without this every test server — in-process or spawned — wrote ~/.provisa and the per-user
# anchor: the maintainer's own installation. Licensing is not moved by PROVISA_HOME (that would
# be a way to restart a trial); it has a sandbox directory, under which it still reads the real
# trial clock but writes only the sandbox (provisa/licensing/home.py). Forced, and inherited by
# subprocesses, for the same reasons as PROVISA_DATA_DIR. Guarded by
# tests/unit/test_tests_do_not_write_local_dev_home.py.
os.environ["PROVISA_HOME"] = os.environ["PROVISA_DATA_DIR"]
os.environ["PROVISA_LICENSING_SANDBOX_DIR"] = os.path.join(
    os.environ["PROVISA_DATA_DIR"], "licensing"
)
os.makedirs(os.environ["PROVISA_LICENSING_SANDBOX_DIR"], exist_ok=True)
# The telemetry folder, where a native engine lands its traces, defaults to ~/.provisa/telemetry
# whatever PROVISA_HOME says when PROVISA_TELEMETRY_DIR is exported for local-dev in the calling
# shell. Forced, for the same reasons as PROVISA_DATA_DIR; a server a test spawns names its own.
os.environ["PROVISA_TELEMETRY_DIR"] = os.path.join(os.environ["PROVISA_DATA_DIR"], "telemetry")
# The trial clock too: pinned to the session's start, so no test changes behaviour on the date
# the developer's machine was first seen (provisa/licensing/anchors.py _pinned_first_seen). A
# test that needs the post-trial notice pins an earlier date for its own server.
os.environ["PROVISA_LICENSING_FIRST_SEEN"] = __import__("datetime").date.today().isoformat()

# Telemetry gets the same isolation. An application built in this process resolves its OTLP
# endpoint from the environment and then from PROVISA_CONFIG, and the session's default config
# (below) is the dev-local one, whose endpoint is local-dev's collector on localhost:4319 — so a
# test run exported its spans, metrics and logs toward the maintainer's own instance whenever that
# collector was up. The session owns its endpoint instead: a receiver in this process that accepts
# every export and keeps nothing. Forced, and inherited by subprocesses, for the same reasons as
# PROVISA_DATA_DIR; a test that measures what a server exports starts its own receiver and names it
# in that server's environment. Guarded by tests/unit/test_tests_do_not_write_local_dev_home.py.
os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"] = start_discarding_receiver(lease_ports(1)[0])
# The transport is declared, never read off the URL (REQ-549), and the receiver speaks OTLP/HTTP.
os.environ["OTEL_EXPORTER_OTLP_PROTOCOL"] = "http/protobuf"
# A source's pgwire server (and its Calcite child) is given ports leased for this session, never
# the default scan up from 5433, which reaches ports another instance on the machine listens on
# (local-dev's pgwire, 5439). Inherited by every server a test starts.
os.environ["PROVISA_PGWIRE_PORTS"] = ",".join(str(p) for p in lease_ports(20))

# Before ANY test module is imported: the cloud-DW e2es gate on os.environ inside module-level
# skipif conditions evaluated at collection time, so live .env creds must be present now or those
# tests report as skipped while the credentials sit unused on disk. See tests/env_creds.py.
load_provider_creds()

# REQ-528: PROVISA_CONFIG names the config the process runs on and has no default — every launcher
# sets it, and the test suite is one. The repo's dev-local config is what an in-process create_app()
# reads unless a test pins its own; setdefault so an explicit outer value wins.
os.environ.setdefault("PROVISA_CONFIG", "config/provisa.yaml")
# REQ-1494: each test Provisa writes its platform fake key to <PROVISA_FAKE_KEY_DIR>/<fingerprint>.key,
# the directory the session's isolated Trino mounts (docker-compose.core.yml), so servers with
# their own control planes keep their own keys side by side. Per session, under the checkout so
# the Docker VM can bind it; xdist workers inherit the controller's.
if "PROVISA_FAKE_KEY_DIR" not in os.environ:
    _FAKE_KEY_DIR = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", ".provisa", "fake-key", str(os.getpid()))
    )
    os.makedirs(_FAKE_KEY_DIR, exist_ok=True)
    __import__("atexit").register(__import__("shutil").rmtree, _FAKE_KEY_DIR, True)
    os.environ["PROVISA_FAKE_KEY_DIR"] = _FAKE_KEY_DIR

_REPO_ROOT = os.path.join(os.path.dirname(__file__), "..")


def _ensure_odbcsysini() -> None:
    """Make the installed SQL Server ODBC driver discoverable by pyodbc for requires_sqlserver tests.

    Homebrew's unixODBC ships a broken doubled SYSINI path, so the driver registered in
    ``<brew>/etc/odbcinst.ini`` isn't found unless ODBCSYSINI points at that DIRECTORY. If pyodbc can
    already see a SQL Server driver, leave the environment alone; otherwise probe the standard brew
    prefixes for an odbcinst.ini that registers one and set ODBCSYSINI to its directory. Never edits the
    user's shell — only this process's env.
    """
    _cur = os.environ.get("ODBCSYSINI")
    # ODBCSYSINI must name the DIRECTORY holding odbcinst.ini. A value pointing AT the odbcinst.ini file
    # (Homebrew's broken doubled SYSINI default) makes unixODBC find no drivers — normalize to its dir.
    # Must run before the first pyodbc call, which caches the SYSINI. Unset is fine (host default works).
    if _cur and os.path.isfile(_cur):
        os.environ["ODBCSYSINI"] = os.path.dirname(_cur)


_ensure_odbcsysini()


def _install_subprocess_coverage_pth() -> None:
    """Drop a .pth in site-packages that fires coverage.process_startup() at every
    interpreter start. Combined with COVERAGE_PROCESS_START (set by the server-
    spawning helpers only under a coverage run), it makes spawned server subprocesses
    measure their own line coverage into a parallel .coverage.* that combine merges —
    so out-of-process Bolt/Flight/gRPC/pgwire/governed-pipeline code is counted.
    process_startup() is a no-op unless COVERAGE_PROCESS_START is set, so the .pth is
    inert for ordinary (non-coverage) runs."""
    try:
        import sysconfig

        site_dir = sysconfig.get_paths()["purelib"]
        pth = os.path.join(site_dir, "provisa_subprocess_coverage.pth")
        if not os.path.exists(pth):
            with open(pth, "w", encoding="utf-8") as f:
                f.write("import coverage; coverage.process_startup()\n")
    except OSError:
        pass  # read-only site-packages (e.g. CI wheel cache) — subprocess cov just off


_install_subprocess_coverage_pth()


def _server_coverage_env() -> dict:
    """COVERAGE_PROCESS_START for a spawned server subprocess, but only when the
    parent runs under coverage (else the subprocess would needlessly self-measure)."""
    try:
        import coverage

        if coverage.Coverage.current() is None:
            return {}
    except Exception:
        return {}
    return {"COVERAGE_PROCESS_START": os.path.abspath(os.path.join(_REPO_ROOT, "pyproject.toml"))}


# The integration tier provisions its OWN isolated stack — a dedicated compose
# project on ephemeral host ports, its own network — so it NEVER touches the local
# dev stack (the `provisa` project on default ports 5432/8080/9000/…). Core and
# marker services share this one project's default network, so Trino reaches
# kafka/mongo/etc. by service name without any external (dev) network.
# Session isolation: the compose project owns containers/networks/volumes, and every run tears
# its project down before `up` — so any SHARED name makes concurrent sessions kill each other's
# stacks mid-run (observed: `down` from one session SIGTERMs the other's Trino, failing its
# `--wait` with exit 143). Ports are per-run ephemeral and the project name is per-SESSION; see
# tests/itest_stack.py, which owns the name and reaps projects orphaned by killed sessions.
def _needs_shared_stack(items) -> bool:
    """True when this session has any item that talks to the shared compose stack.

    ``tests/unit`` touches no external service and ``tests/mvmvp`` brings up its own isolated
    Postgres (docker-compose.mvmvp.yml); everything else under tests/ — integration, steps/BDD,
    features, e2e — runs against the isolated core stack. A file outside tests/ (the SDK's and the
    client's tests, bench/) never does: this conftest is not loaded for it on its own, so it has
    no stack to rely on, and it asks for none when it shares a run with tests/unit. This is the
    SAME predicate ``_wait_for_trino`` uses to decide whether to block on Trino. They used to disagree: provisioning keyed on ``"integration"
    in fspath`` while the wait keyed on "outside unit/mvmvp", so a plain
    ``pytest tests/steps/steps_security.py`` never brought a stack up, then sat 360s on the Trino
    probe and errored every item at setup with connection-refused.
    """
    here = os.path.dirname(__file__)
    self_provisioned = tuple(os.path.join(here, sub) + os.sep for sub in ("unit", "mvmvp"))
    # A local_platform test runs on the local platform (tests/local_platform.py), not the stack —
    # unless the session asks for the real services (PROVISA_TEST_PLATFORM=docker: the nightly run
    # of the same tests against real Postgres and Redis, to catch divergence).
    local = os.environ.get("PROVISA_TEST_PLATFORM", "local") != "docker"
    return any(
        str(item.path).startswith(here + os.sep)
        and not str(item.path).startswith(self_provisioned)
        and not (local and item.get_closest_marker("local_platform"))
        for item in items
    )


_ITEST_COMPOSE_ARGS = list(COMPOSE_ARGS)

_MARKER_SERVICES: dict[str, list[str]] = {
    "requires_kafka": ["kafka", "schema-registry"],
    "requires_debezium": ["kafka", "schema-registry", "debezium-connect"],
    "requires_mongodb": ["mongodb"],
    "requires_elasticsearch": ["elasticsearch"],
    "requires_neo4j": ["neo4j"],
    "requires_sparql": ["fuseki"],
    "requires_prometheus": ["prometheus"],
    "requires_mariadb": ["mariadb"],
    "requires_tidb": ["tidb"],
    # The MySQL server the Conformance (functions) mysql leg runs on (docker-compose.test.yml).
    "requires_mysql": ["mysql"],
    "requires_cockroachdb": ["cockroachdb"],
    "requires_greenplum": ["greenplum"],
    "requires_yugabytedb": ["yugabytedb"],
    "requires_opengauss": ["opengauss"],
    "requires_sqlserver": ["sqlserver"],
    "requires_oracle": ["oracle"],
    "requires_cassandra": ["cassandra"],
    "requires_clickhouse": ["clickhouse"],
    # REQ-2194: the ClickHouse DIRECT source reads Arrow, which needs a server of 26 or later.
    "requires_clickhouse_26": ["clickhouse-26"],
    # REQ-2194: a server older than 26, which the DIRECT source refuses at connect.
    "requires_clickhouse_24": ["clickhouse-24"],
    "requires_firebird": ["firebird"],
    "requires_exasol": ["exasol"],
    "requires_splunk": ["splunk"],
    "requires_airport": ["airport-shim"],
    "requires_pinot": ["pinot"],
    "requires_druid": [
        "druid-zookeeper",
        "druid-metadata",
        "druid-coordinator",
        "druid-historical",
        "druid-middlemanager",
        "druid",
    ],
    # Hive metastore (local warehouse shared with Trino) — seeding is done through Trino, so the
    # test process never reaches the metastore directly (no host-published port needed). Also
    # brings up hive-server2 (REQ-1731): the HiveDriver DIRECT driver reaches Hive over HS2/Thrift,
    # a completely different path from Trino's own metastore-backed scan.
    "requires_hive": ["hive-metastore", "hive-server2"],
    # S3-backed Hive: the metastore plus the core MinIO (reused) hold the table data on s3a://.
    "requires_hive_s3": ["hive-s3-metastore"],
    # REQ-1069 metadata-export targets. Marquez brings its own Postgres; OpenMetadata brings its
    # own MySQL and its own Elasticsearch 9 (docker-compose.test.yml says why).
    "requires_marquez": ["marquez-db", "marquez"],
    "requires_openmetadata": ["openmetadata-db", "openmetadata-search", "openmetadata"],
    # Atlas embeds its own HBase and Solr, so the one service is the whole target.
    "requires_atlas": ["atlas"],
    # REQ-2119: GMS starts after its one-shot setup jobs, which compose runs as its dependencies
    # (_COMPANIONS); the stack's Kafka, which carries its change log, is started with them and kept.
    "requires_datahub": ["datahub-gms"],
    # REQ-1265: the directory the LDAP auth provider signs in against.
    "requires_ldap": ["openldap"],
    # REQ-1265: the identity provider the SAML auth provider signs in through.
    "requires_saml_idp": ["saml-idp"],
    # REQ-2219, REQ-122: the identity provider real entitlement claims are issued by.
    "requires_keycloak": ["keycloak"],
    # REQ-1873: an operator's own Postgres, one with a major a bundle is built for and one without.
    "requires_pg_ext_targets": ["pg-ext-target-16", "pg-ext-target-15"],
}
# zaychik is the Arrow Flight terminal the in-process app connects to for Flight/CTAS
# redirects; without it Flight-dependent integration tests fail with connection-refused.
_CORE_SERVICES = ["postgres", "trino", "redis", "pgbouncer", "minio", "zaychik"]

# Heavy relational/analytic engines, each mostly amd64-emulated on arm64. These are NOT
# session-provisioned: bringing every collected marker service up at once (the session
# manager below) put ~15 heavyweight DBs on the Docker VM simultaneously, exceeding its
# memory and OOM-killing containers (cassandra/yugabytedb/splunk exit 137) so the whole
# stack aborted. Instead each heavy-marked test brings up ONLY its own engine for the
# duration of that test and tears it down after (see _heavy_db_service), so at most one
# heavy DB is live at any moment regardless of how many the suite exercises.
_HEAVY_MARKERS = frozenset(
    {
        "requires_oracle",
        "requires_sqlserver",
        "requires_greenplum",
        "requires_yugabytedb",
        "requires_opengauss",
        "requires_cockroachdb",
        "requires_tidb",
        "requires_mariadb",
        "requires_mysql",
        "requires_cassandra",
        "requires_clickhouse",
        "requires_clickhouse_26",
        "requires_clickhouse_24",
        "requires_firebird",
        "requires_exasol",
        "requires_splunk",
        "requires_pinot",
        "requires_druid",
        "requires_hive",
        "requires_airport",
        # A 1G JVM plus MySQL plus its own Elasticsearch. Session-provisioning it would leave
        # that resident for every unrelated integration test in the run.
        "requires_openmetadata",
        # An embedded HBase, an embedded Solr and the Atlas JVM in one container.
        "requires_atlas",
        # GMS's JVM, its MySQL and an Elasticsearch of its own.
        "requires_datahub",
    }
)

# `up --wait` budget per heavy service, in seconds. 180 is enough for an engine that boots
# natively; it is not enough for a JVM stack running under amd64 emulation whose own healthcheck
# start_period is already most of that. Atlas boots an embedded HBase, an embedded Solr and the
# Atlas JVM in one container and answers 503 on /api/atlas/v2 until all three are up — observed
# still initialising 8 minutes in, so a 180s wait failed the service every time and took the whole
# module's five tests down as errors.
# splunk's own healthcheck start_period is 420s (docker-compose.test.yml) precisely because a full
# Splunk init runs ~125s natively and longer under amd64 emulation; a 180s wait would abandon the
# container mid-boot and fail the test on a machine that was going to succeed.
_SERVICE_WAIT_TIMEOUT: dict[str, int] = {"atlas": 900, "splunk": 600, "datahub-gms": 600}

# A heavy service's own dependencies that compose starts with it and that go with it: removed
# beside it, so the next heavy test starts with the VM clear. Shared core services (Kafka) are not
# listed: other tests use them.
_COMPANIONS: dict[str, list[str]] = {
    "datahub-gms": ["datahub-mysql", "datahub-search", "datahub-mysql-setup", "datahub-upgrade"],
}


def _with_companions(services: list[str]) -> list[str]:
    return sorted({*services, *(c for s in services for c in _COMPANIONS.get(s, []))})


_DEFAULT_WAIT_TIMEOUT = 180

# The splunk service bind-mounts the vendored CIM add-on (docker-compose.test.yml). Splunk loads
# apps once, at boot, so the models must be on disk before the container starts; an absent
# directory mounts empty, the container offers only its two sample models, and the CIM test then
# fails far downstream as "no data type could be resolved". The same three models
# scripts/fetch-splunk-cim.sh keys its idempotence on.
_SPLUNK_CIM_MODELS = os.path.join(
    _REPO_ROOT, ".splunk-cim", "Splunk_SA_CIM", "default", "data", "models"
)
_SPLUNK_CIM_REQUIRED = ("Authentication.json", "Web.json", "Network_Traffic.json")
_SPLUNK_CIM_FETCH = os.path.join(_REPO_ROOT, "scripts", "fetch-splunk-cim.sh")
_SPLUNK_CIM_FETCH_TIMEOUT_S = 600


def _missing_splunk_cim_models() -> list[str]:
    return [
        m for m in _SPLUNK_CIM_REQUIRED if not os.path.isfile(os.path.join(_SPLUNK_CIM_MODELS, m))
    ]


def _vendor_splunk_cim() -> None:
    """Vendor the CIM add-on before splunk starts, when it is not already on disk: only a test that
    starts splunk needs it, so one that cannot get it (no ghcr.io login that can read the private
    image, say) fails here, by name, and nothing else in the run is held up. The script pulls the
    image it pins by digest, and reuses a cached tarball without a login."""
    if not _missing_splunk_cim_models():
        return
    fetched = subprocess.run(
        [_SPLUNK_CIM_FETCH],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=_SPLUNK_CIM_FETCH_TIMEOUT_S,
        check=False,
    )
    missing = _missing_splunk_cim_models()
    if fetched.returncode != 0 or missing:
        pytest.fail(
            f"Splunk CIM add-on not vendored ({', '.join(missing) or 'models present'} absent from "
            f"{os.path.normpath(_SPLUNK_CIM_MODELS)}): scripts/fetch-splunk-cim.sh exited "
            f"{fetched.returncode}:\n{fetched.stdout}{fetched.stderr}",
            pytrace=False,
        )


# Host-published services whose ephemeral port the in-process app / test clients
# read from these env vars. compose interpolates the same ${VAR} at `up` time.
_ITEST_PORT_ENV = [
    "PG_PORT",
    "PGBOUNCER_PORT",
    "TRINO_PORT",
    "REDIS_PORT",
    "MINIO_PORT",
    "MINIO_CONSOLE_PORT",
    "ZAYCHIK_PORT",
    "MONGO_PORT",
    "NEO4J_HTTP_PORT",
    "NEO4J_BOLT_PORT",
    "KAFKA_HOST_PORT",
    "ELASTICSEARCH_PORT",
    "FUSEKI_PORT",
    "PROMETHEUS_PORT",
    "SCHEMA_REGISTRY_PORT",
    "DEBEZIUM_PORT",
    "MARIADB_PORT",
    "TIDB_PORT",
    "COCKROACHDB_PORT",
    "GREENPLUM_PORT",
    "YUGABYTEDB_PORT",
    "SQLSERVER_PORT",
    "ORACLE_PORT",
    "CASSANDRA_PORT",
    "CLICKHOUSE_PORT",
    "CLICKHOUSE_26_PORT",
    "CLICKHOUSE_26_NATIVE_PORT",
    "CLICKHOUSE_24_PORT",
    "CLICKHOUSE_24_NATIVE_PORT",
    "FIREBIRD_PORT",
    "EXASOL_PORT",
    # The engines only Conformance (functions) starts (docker-compose.test.yml): leased all the
    # same, so a stack that ever starts one binds no fixed port.
    "MYSQL_PORT",
    "MONETDB_PORT",
    "OPENGAUSS_PORT",
    "DB2_PORT",
    "SPLUNK_MGMT_PORT",
    "SPLUNK_HEC_PORT",
    "AIRPORT_PORT",
    "PINOT_CONTROLLER_PORT",
    "PINOT_BROKER_PORT",
    "DRUID_BROKER_PORT",
    "DRUID_COORD_PORT",
    "MARQUEZ_PORT",
    "OPENMETADATA_PORT",
    "ATLAS_PORT",
    "DATAHUB_GMS_PORT",
    "LDAP_PORT",
    "SAML_IDP_PORT",
    "KEYCLOAK_PORT",
    # Not a container's port: the test's own service-provider server binds it. It is leased
    # here because the identity provider is told this address when its container starts.
    "SAML_SP_PORT",
]


def _allocate_itest_ports() -> None:
    """Assign every isolated-stack host port to a leased port and export the
    URL-shaped env the in-process app reads, so the app never hits the dev stack."""
    # Leased, not probed-and-released: these numbers are bound by `docker compose up` minutes
    # from now (a heavy engine's only when its test runs), and a port found with bind(0) and
    # closed is anyone's in between — a parallel session took one and the stack failed to start
    # with "bind: address already in use". See provisa/core/port_lease.py. One extra for the isolated
    # Provisa server (PROVISA_URL).
    _ports = lease_ports(len(_ITEST_PORT_ENV) + 1)
    for name, port in zip(_ITEST_PORT_ENV, _ports):
        os.environ[name] = str(port)
    _provisa_server_port = _ports[-1]
    # The isolated postgres is provisa/provisa/provisa by construction (see
    # docker-compose.core.yml POSTGRES_*). Export the full credential env — not just
    # the port — so in-process config loads that resolve ${env:PG_PASSWORD} (e.g.
    # sample_config.yaml) succeed without a fixed fallback in the config itself.
    os.environ.setdefault("PG_HOST", "localhost")
    os.environ.setdefault("PG_USER", "provisa")
    os.environ.setdefault("PG_PASSWORD", "provisa")
    os.environ.setdefault("PG_DATABASE", "provisa")
    # ClickHouse is a direct-driver source: the test client reads it over HTTP at
    # localhost:${CLICKHOUSE_PORT}. Export the host + the credential the compose service is
    # configured with (docker-compose.test.yml sets default/provisa so the default user is
    # reachable off-loopback) so the requires_clickhouse e2e runs instead of skipping.
    os.environ.setdefault("CLICKHOUSE_HOST", "localhost")
    os.environ.setdefault("CLICKHOUSE_PASSWORD", "provisa")
    # The in-process app reaches Postgres on the reserved host port above; the Trino coordinator is
    # a container on the compose network and cannot resolve that at all. The Provisa-owned catalogs
    # (provisa_admin/otel/results) are JDBC URLs the coordinator dials, so they take the internal
    # service address instead — the same split the fixture configs already make when they set a
    # source host of `postgres` while the app's own URL says `localhost`.
    os.environ.setdefault("PROVISA_ENGINE_CONTROL_PLANE_HOST", "postgres")
    os.environ.setdefault("PROVISA_ENGINE_CONTROL_PLANE_PORT", "5432")
    os.environ["REDIS_URL"] = store_credentials.redis_url(os.environ["REDIS_PORT"])
    _minio = f"localhost:{os.environ['MINIO_PORT']}"
    os.environ["PROVISA_OTEL_S3_ENDPOINT"] = f"http://{_minio}"
    os.environ["MINIO_ENDPOINT"] = _minio  # host-side minio clients (e.g. infra bdd)
    # otel_object_store()["endpoint"] above is host-visible; the otel/results Iceberg catalogs
    # are JDBC/S3 specs the Trino *coordinator* dials from inside the compose network, where the
    # host-published port means nothing (trino_system_catalogs.engine_visible_s3_endpoint reads
    # this override, mirroring PROVISA_ENGINE_CONTROL_PLANE_HOST/PORT above). Leaving it unset
    # makes every S3 call the otel catalog issues (e.g. DROP VIEW on an Iceberg table) retry
    # against an unreachable localhost:<host-port> forever, starving Trino's query queue for the
    # rest of the session.
    os.environ.setdefault("PROVISA_ENGINE_OTEL_S3_ENDPOINT", "http://minio:9000")
    # Redirect/result-spill S3 path (test_redirect_encryption_minio) reads this; wire it to the
    # isolated stack's minio so the encryption round-trip runs instead of skipping on :9000.
    os.environ["PROVISA_REDIRECT_ENDPOINT"] = f"http://{_minio}"
    # Host-side kafka clients (the tests' own) read this; point them at the isolated broker's port.
    os.environ["KAFKA_BOOTSTRAP"] = f"localhost:{os.environ['KAFKA_HOST_PORT']}"
    # KAFKA_BOOTSTRAP_SERVERS is the PRODUCT's setting: a server that sees it starts a producer
    # for change events. It is named only in a run that starts a broker (_name_the_broker); in
    # any other run a server names none, whatever the shell that launched pytest carried.
    os.environ.pop("KAFKA_BOOTSTRAP_SERVERS", None)
    # The requires_provisa_server fixture reads PROVISA_URL and REUSES any server already
    # listening there. Defaulting to :8000 means a developer's running dev instance (config/
    # provisa-install.yaml on dev PG:5432) gets reused, and its governance/routing return 403s
    # and timeouts for the isolated tests. Tests must NEVER touch dev ports: pin PROVISA_URL to
    # a private ephemeral port so the fixture always starts its OWN clean sample_config server
    # and can never latch onto :8000. `setdefault` lets an explicit orchestrator (CI) override.
    _server_url = f"http://localhost:{_provisa_server_port}"
    os.environ.setdefault("PROVISA_URL", _server_url)
    # Some BDD step modules read PROVISA_BASE_URL instead of PROVISA_URL; point both at the same
    # private test server so no test path falls back to the dev port.
    os.environ.setdefault("PROVISA_BASE_URL", os.environ["PROVISA_URL"])


# Allocate + export the isolated-stack ports at IMPORT time — before any test module
# is collected, so module-level constants like `REDIS_URL = os.environ.get(...)` and
# the in-process apps capture the ephemeral ports rather than the dev defaults. The
# stack itself is only provisioned when the run actually contains integration tests
# (pytest_collection_finish); an external stack keeps whatever it published.
# The itest stack's own host ports, as leased above. Empty when no stack is provisioned.
_ITEST_PORTS: dict[str, str] = {}
if not os.environ.get("PYTEST_NO_DOCKER") and not os.environ.get("PROVISA_E2E_EXTERNAL_STACK"):
    _allocate_itest_ports()
    _ITEST_PORTS = {name: os.environ[name] for name in _ITEST_PORT_ENV}


def _itest_compose_env() -> dict[str, str]:
    """The environment every itest `docker compose` command runs with: the live one, with the
    itest stack's own ports.

    Compose interpolates ``${PG_PORT}`` and friends at `up`, and the itest stack is brought up at
    collection finish — after every conftest has been imported. An e2e session imports
    tests/e2e/conftest.py in between, which leases ports for ITS stack and exports them under the
    same names (the in-process app and the e2e clients read those names). Left to inherit
    ``os.environ``, the itest postgres then published the e2e stack's port and the e2e stack
    could not start ("Bind for 0.0.0.0:<port> failed: port is already allocated"). Both stacks
    are needed in such a session and each keeps the ports it leased."""
    return {**os.environ, **_ITEST_PORTS}


# A native engine caches/lands into a materialization store, which MUST exist (the engine invariant).
# Positive-case tests therefore define one, built from the same PG_* the test PG uses; a negative
# test that asserts the "no store" error overrides it. setdefault so an explicit outer value wins.
# Computed AFTER _allocate_itest_ports(): built earlier, it captured the default PG_PORT 5432 instead
# of the isolated stack's ephemeral port, so every in-process app's store pointed at nothing.
os.environ.setdefault(
    "PROVISA_MATERIALIZE_URL",
    "postgresql://{u}:{pw}@{h}:{p}/{db}".format(
        u=os.environ.get("PG_USER", "provisa"),
        pw=os.environ.get("PG_PASSWORD", "provisa"),
        h=os.environ.get("PG_HOST", "localhost"),
        p=os.environ.get("PG_PORT", "5432"),
        db=os.environ.get("PG_DATABASE", "provisa"),
    ),
)


# The Calcite-derived Trino connector plugins the compose stack bind-mounts: their pin, sha256s
# and fetch live in tests/trino_plugins.py (standard library only, so a workflow step runs it
# before any environment exists). Kept in step with release-prebuilt.yml and
# scripts/ci/lanes/trino-stack-prepare.sh -- CI and the test harness must fetch the same build,
# or a connector behaves differently here than in the shipped image.
#
# Maven Central, not the simpleishard-llc/calcite GitHub release: the engine-v0.32.0 release was
# deleted mid-CI-run and every download started 404ing. Central is immutable once published,
# and unlike GitHub Packages it serves anonymously (Packages returns 401 even for public
# artifacts). Each published jar is a shaded fat jar carrying its own
# META-INF/services/io.trino.spi.Plugin and no io.trino.spi classes, so a single jar dropped
# into trino/plugins/<name>/ is a complete plugin directory.
from tests import trino_plugins as _trino_plugins  # noqa: E402
from tests.trino_plugins import (  # noqa: E402
    _TRINO_PLUGINS,
    TrinoPluginRefused,
)


def _trino_plugin_version(name: str) -> str:
    return _trino_plugins.plugin_version(name)


def _download_trino_plugin(target: str, name: str) -> None:
    """Fetch the pinned plugin jar into ``target`` (an empty directory), checked by its sha256.

    Tests provision the services they need, and Trino is no exception: without these jars it
    aborts with "No service providers of type io.trino.spi.Plugin", which surfaces only as an
    unhealthy container two minutes into the run. Downloading here turns that into a first-run
    cost of a local run instead of an unexplained stack failure.

    A CI run never downloads here: its workflow restores the jars from the cache one job fetched
    them into and verifies them before pytest (.github/actions/trino-plugins). A jar missing on a
    runner means that step was left out, and the run is refused by name rather than sending
    every lane to Maven Central at once (release 510: HTTP 429 mid-collection).
    """
    if os.environ.get("GITHUB_ACTIONS") == "true":
        raise TrinoPluginRefused(
            f"Trino plugin {name}: {os.path.join(target, _trino_plugins.jar_name(name))} is "
            "missing. A CI job restores the pinned jars with .github/actions/trino-plugins "
            "before pytest; it never downloads them at collection."
        )
    _trino_plugins.fetch(target, name)


# What _populate_trino_plugins itself downloaded, per plugin: {name: {"file", "sha256"}}. It sits
# beside the plugin directories, never in one (each is bind-mounted into Trino on its own), and it
# is what separates "a build this harness fetched for an earlier pin" -- replaced by the current
# pin, the designed fetch path -- from "a jar it did not fetch" -- refused by name.
_PLUGIN_DOWNLOADS = ".conftest-downloads.json"


def _downloads(plugins: str) -> dict[str, dict[str, str]]:
    path = os.path.join(plugins, _PLUGIN_DOWNLOADS)
    if not os.path.isfile(path):
        return {}
    with open(path) as f:
        return json.load(f)


def _sha256(path: str) -> str:
    return _trino_plugins.sha256(path)


def _record_download(plugins: str, name: str, jar: str) -> None:
    record = _downloads(plugins)
    record[name] = {"file": os.path.basename(jar), "sha256": _sha256(jar)}
    with open(os.path.join(plugins, _PLUGIN_DOWNLOADS), "w") as f:
        json.dump(record, f, indent=1, sort_keys=True)


def _downloaded_here(plugins: str, name: str, target: str, present: list[str]) -> bool:
    """Whether ``target`` holds exactly the one jar this harness downloaded for ``name``, unchanged
    since: its file name and bytes are the record's."""
    entry = _downloads(plugins).get(name)
    return (
        entry is not None
        and present == [entry["file"]]
        and _sha256(os.path.join(target, entry["file"])) == entry["sha256"]
    )


def _populate_trino_plugins() -> None:
    """Make each plugin directory the stack mounts hold exactly the pinned build.

    A directory holding exactly ``<name>-<version>.jar`` is used; an empty or missing one is
    filled from Maven Central. A directory holding the jar this harness downloaded for an earlier
    pin (its name and bytes as recorded in _PLUGIN_DOWNLOADS) is a fetch to bring up to date: it is
    replaced with the pinned build. Anything else -- a jar the harness did not fetch, one changed
    since, or a locally built plugin (many jars) -- is refused by name: a test that ran against it
    would test a connector other than the one pinned, and say nothing. A symlink is the old
    borrowing of the primary checkout's locally built plugins; it is removed and the pinned build
    downloaded in its place.
    """
    plugins = os.path.join(_REPO_ROOT, "trino", "plugins")
    if not os.path.isdir(plugins):
        return
    for name in _TRINO_PLUGINS:
        target = os.path.join(plugins, name)
        pinned = f"{name}-{_trino_plugin_version(name)}.jar"
        if os.path.islink(target):
            os.unlink(target)
        # Docker bind-mounts create an empty root-owned directory for a missing source, so an
        # empty directory is "never populated", not "populated with nothing".
        present = sorted(os.listdir(target)) if os.path.isdir(target) else []
        if present == [pinned]:
            # The pinned file name with other bytes (a truncated fetch, a rebuilt jar) is not the
            # pinned build: refused by name, never mounted.
            problem = _trino_plugins.jar_problem(os.path.join(target, pinned), name)
            if problem is not None:
                raise TrinoPluginRefused(
                    f"Trino plugin {name}: {problem}. Empty {target} and the pinned build is "
                    "downloaded on the next local run."
                )
            continue
        if present and _downloaded_here(plugins, name, target, present):
            os.unlink(os.path.join(target, present[0]))  # this harness's fetch for an earlier pin
            present = []
        if present:
            raise TrinoPluginRefused(
                f"{target} holds {present[:3]}{' ...' if len(present) > 3 else ''}, not the "
                f"pinned {pinned} (_TRINO_PLUGIN_VERSION). Empty that directory and the pinned "
                "build is downloaded on the next run."
            )
        _download_trino_plugin(target, name)
        _record_download(plugins, name, os.path.join(target, pinned))
    # REQ-1494: Provisa's own function plugin is built from trino-functions/ on first use.
    functions = os.path.join(plugins, "provisa-functions")
    if not (os.path.isdir(functions) and any(f.endswith(".jar") for f in os.listdir(functions))):
        _build_provisa_functions()


def _build_provisa_functions() -> None:
    """Build Provisa's own Trino function plugin into trino/plugins/provisa-functions (REQ-1494)."""
    print("[conftest] building the provisa-functions Trino plugin")
    subprocess.run([os.path.join(_REPO_ROOT, "scripts", "build_trino_functions.sh")], check=True)


def _marker_batches(items) -> list[list[str]]:
    """The bring-up batches for this run: core services first, then one batch per marker.

    Which marker services this run needs (kafka/mongo/neo4j/…). schema-registry and debezium
    ride along with kafka in the SAME isolated project, so they reach it on the project network
    by service name — no external dev network. Heavy engines (_HEAVY_MARKERS) are deliberately
    excluded here and provisioned per-test by _heavy_db_service, so only one is ever live at a
    time.

    Batching, rather than one `up --wait` over the whole set, bounds how many containers are
    STARTING at once. Boot is where the marker services cost the most memory — several JVMs
    (kafka, elasticsearch, neo4j, debezium) sizing their heaps simultaneously peaks far above
    their steady state, and on the 11.7 GiB VM that peak is what OOM-kills them. Each batch
    reaches its healthcheck and settles before the next one starts; the steady-state set is
    unchanged, so nothing a later test needs has gone away.
    """
    batches = [list(_CORE_SERVICES)]
    started = set(_CORE_SERVICES)
    for marker, services in _MARKER_SERVICES.items():
        if marker in _HEAVY_MARKERS:
            continue
        if not any(item.get_closest_marker(marker) for item in items):
            continue
        batch = sorted(set(services) - started)
        if not batch:
            continue
        started.update(batch)
        batches.append(batch)
    return batches


def _name_the_broker(batches: list[list[str]]) -> None:
    """Tell this run's servers where the broker is — only when this run starts one."""
    if any("kafka" in batch for batch in batches):
        os.environ["KAFKA_BOOTSTRAP_SERVERS"] = os.environ["KAFKA_BOOTSTRAP"]


class _DockerServiceManager:
    def pytest_collection_finish(self, session):
        if os.environ.get("PYTEST_NO_DOCKER"):
            return
        if not _needs_shared_stack(session.items):
            return

        batches = _marker_batches(session.items)
        _name_the_broker(batches)

        # Trino's plugin jars (trino/plugins/*) are gitignored: each directory must hold exactly
        # the pinned build, checked by sha256, or Trino fails startup ("No service providers ...
        # in the classpath") or runs a connector other than the pinned one.
        try:
            _populate_trino_plugins()
        except TrinoPluginRefused as exc:
            # A refusal names the jar and ends the session before any test, not as an
            # INTERNALERROR traceback from inside collection.
            pytest.exit(str(exc), returncode=pytest.ExitCode.USAGE_ERROR)

        # Sessions killed before their own teardown leave a PID-named project behind; clear
        # those (and only those) so containers/memory are not leaked forever. A live sibling
        # session's project is never touched — that is the whole point of the per-session name.
        reap_orphaned_projects()

        # The same for server processes: a session killed before teardown leaves its multi-worker
        # launches running, and their workers keep dialing the dead session's Postgres port, which
        # a later session may lease. Only processes reparented to init that carry the harness's
        # own data directory are ended; a live session's launch has a living parent.
        reap_orphaned_server_processes()

        # Per-session projects and ports make concurrent sessions independent of each other, but
        # they still share one Docker VM's memory. Where that memory holds only one stack this
        # blocks until the other session finishes, i.e. serializes; where it holds several,
        # sessions stay concurrent. Held until sessionfinish.
        acquire_stack_slot()

        # The project name carries this session's PID, so nothing under it can predate this
        # session — except a PID the OS recycled onto a pytest run. Every run reserves FRESH
        # ephemeral host ports, so such a leftover publishes the wrong ports and is useless:
        # `up` would RECREATE each container in place, and compose's --wait races the recreate
        # (it watches the container it saw at plan time, sees the SIGTERM exit of the old one,
        # and fails the bring-up with "dependency failed to start: ... exited (143)"). Tear our
        # own project down first so `up` always starts from nothing.
        subprocess.run(
            ["docker", "compose", *_ITEST_COMPOSE_ARGS, "down", "--volumes", "--remove-orphans"],
            cwd=_REPO_ROOT,
            env=_itest_compose_env(),
            check=False,
        )

        # Pull only the images this run will start, retrying on truncated downloads
        # (unexpected EOF, short read).  compose up does not re-pull a layer it thinks
        # it already has, so a corrupt layer from a cut-off pull would fail the
        # start-up silently; pulling first catches and recovers from registry hiccups
        # before up runs.  Pulling the whole file would pull druid, cassandra, splunk
        # and other heavy images the lane never starts, wasting bandwidth and runner
        # time (REQ-1742).
        up_services = [svc for batch in batches for svc in batch]
        pull_images_with_retry(
            ["docker", "compose", *_ITEST_COMPOSE_ARGS],
            cwd=_REPO_ROOT,
            env=_itest_compose_env(),
            services=_pullable_services(up_services),
        )

        # Provision an ISOLATED stack: dedicated project + the ephemeral ports already
        # exported at import time, its own network — the dev stack is never touched. One
        # `up --wait` per batch, so each set is healthy before the next one starts booting
        # (see _marker_batches).
        for batch in batches:
            up = subprocess.run(
                ["docker", "compose", *_ITEST_COMPOSE_ARGS, "up", "-d", "--wait", *batch],
                cwd=_REPO_ROOT,
                env=_itest_compose_env(),
                check=False,
            )
            if up.returncode != 0:
                # "dependency failed to start: ... is unhealthy" names the container, never why:
                # its state and its own log say it, and the teardown removes both.
                _dump_service_diagnostics(list(batch))
                up.check_returncode()

        # A SIGTERM (``timeout``, a supervisor) ends the process without pytest_sessionfinish,
        # leaving this session's stack up until a later run reaps it. Tear it down on SIGTERM and
        # atexit too; the clean path below calls the same guarded runner, so teardown runs once.
        self._teardown_once = install_abnormal_exit_teardown(self._teardown_stack)

    def _teardown_stack(self) -> None:
        """Tear the isolated stack down and release the memory slot. Shared by the clean
        ``pytest_sessionfinish`` path and the SIGTERM/atexit path, through the once-only guard
        ``install_abnormal_exit_teardown`` returns, so it runs exactly once."""
        try:
            subprocess.run(
                ["docker", "compose", *_ITEST_COMPOSE_ARGS, "down", "--volumes"],
                cwd=_REPO_ROOT,
                env=_itest_compose_env(),
                check=False,
            )
        finally:
            # Only after the containers are gone is the VM memory actually free for the next
            # session — releasing before teardown would let it start provisioning into memory
            # this session has not given back yet.
            release_stack_slot()

    # Last of the session's ends: a session stopped inside a module (tests/lane_budget.py, Ctrl-C)
    # ends that module's fixtures in pytest's own sessionfinish, and they still use the stack.
    @pytest.hookimpl(trylast=True)
    def pytest_sessionfinish(self, session, exitstatus):  # pyright: ignore
        if not _needs_shared_stack(session.items):
            return  # no stack was provisioned (collection_finish returned early)
        # Tests own the services they provision — including reaping them. Tear the
        # whole isolated stack down by default so a run never leaks containers (which
        # starve later runs of memory) and never leaves anything touching dev.
        # PYTEST_DOCKER_KEEP=1 keeps it up for local iteration.
        # PYTEST_NO_DOCKER=1 means no stack was ever provisioned (collection_finish
        # returned early) and the `docker` CLI may be absent — e.g. the linux-mem lane
        # runs this suite INSIDE a container with only pgserver — so skip teardown too,
        # else sessionfinish raises FileNotFoundError('docker') and masks the results.
        if os.environ.get("PYTEST_DOCKER_KEEP") or os.environ.get("PYTEST_NO_DOCKER"):
            # PYTEST_DOCKER_KEEP leaves the stack up, so its memory is still spoken for and the
            # slot must stay held; PYTEST_NO_DOCKER never took one. Either way, nothing to
            # release here.
            return
        # The same guarded runner the SIGTERM/atexit path uses, so teardown runs exactly once
        # whichever path ends the session.
        runner = getattr(self, "_teardown_once", None)
        (runner or self._teardown_stack)()


def pytest_configure(config):
    # First: a fixture or a collected module may make or send a credential.
    config.pluginmanager.register(workflow_log_plugin)
    # The runner masks the repository's secrets in the log; a failing test's report is its own file.
    for credential in credential_values():
        workflow_log.hold(credential)
    for key in key_file_secrets():
        workflow_log.masked(key)
    if not hasattr(config, "workerinput"):
        # The run's controller, not an xdist worker: whichever worker starts the run's Postgres,
        # this process's exit removes it (tests/unit_postgres.py).
        from tests import unit_postgres

        unit_postgres.remove_when_this_process_exits()
    # REQ-1916/REQ-1922: the session is a launched node before anything is collected — a test
    # module may name a replica at import, and a replica's name carries the node's region.
    from provisa.core import process_region

    process_region.bind_launch({}, requested=None)
    config.pluginmanager.register(_DockerServiceManager())
    from tests.local_platform import LocalPlatformManager

    config.pluginmanager.register(LocalPlatformManager(_ITEST_PORTS))
    config.addinivalue_line(
        "markers",
        "requires_provisa_server: skip when Provisa server is not reachable",
    )
    config.addinivalue_line(
        "markers",
        "requires_debezium: skip when Debezium Connect is not reachable",
    )


def _dump_service_diagnostics(services: list[str]) -> None:
    """Print each service's healthcheck output and log tail to the captured test output.

    A failed ``up --wait`` says only that a container is unhealthy. The reason lives in two places
    the caller never sees: the last healthcheck invocation's own stdout (``.State.Health.Log``) and
    the engine's log. Both are printed here because the caller's cleanup removes the container
    immediately afterwards.
    """
    for service in services:
        ids = subprocess.run(
            ["docker", "compose", *_ITEST_COMPOSE_ARGS, "ps", "-aq", service],
            cwd=_REPO_ROOT,
            env=_itest_compose_env(),
            capture_output=True,
            text=True,
            check=False,
        ).stdout.split()
        for container in ids:
            health = subprocess.run(
                ["docker", "inspect", "--format", "{{json .State}}", container],
                capture_output=True,
                text=True,
                check=False,
            )
            print(f"[conftest] {service} state: {health.stdout.strip()}")
        logs = subprocess.run(
            ["docker", "compose", *_ITEST_COMPOSE_ARGS, "logs", "--tail=200", service],
            cwd=_REPO_ROOT,
            env=_itest_compose_env(),
            capture_output=True,
            text=True,
            check=False,
        )
        print(f"[conftest] {service} logs:\n{logs.stdout}{logs.stderr}")


def _pullable_services(services: list[str]) -> list[str]:
    """Filter ``services`` to those that can be pulled (no ``build:`` in the compose config).

    Services with a ``build:`` key (e.g. zaychik, airport-shim) are locally built and have no
    registry image; including them in ``compose pull`` fails with "pull access denied" (REQ-1742).
    """
    config = subprocess.run(
        ["docker", "compose", *_ITEST_COMPOSE_ARGS, "config", "--format", "json"],
        cwd=_REPO_ROOT,
        env=_itest_compose_env(),
        capture_output=True,
        text=True,
        check=True,
    )
    model = json.loads(config.stdout)
    built = {name for name, svc in model["services"].items() if "build" in svc}
    return [s for s in services if s not in built]


def _named_volumes(services: list[str]) -> list[str]:
    """The named volumes ``services`` mount, by their project-qualified names.

    ``rm -v`` drops a container's anonymous volumes only; a named one (mariadb's data directory)
    outlives it, so a retry that is meant to be a cold boot would start on whatever the failed boot
    left behind -- a data directory whose initialisation was cut off, which the next boot takes as
    initialised (observed: mariadb's healthcheck user never created, every retry refused).
    """
    config = subprocess.run(
        ["docker", "compose", *_ITEST_COMPOSE_ARGS, "config", "--format", "json"],
        cwd=_REPO_ROOT,
        env=_itest_compose_env(),
        capture_output=True,
        text=True,
        check=True,
    )
    model = json.loads(config.stdout)
    declared = model.get("volumes") or {}

    def _sources(service_model: dict) -> set[str]:
        return {
            mount["source"]
            for mount in service_model.get("volumes") or []
            if mount.get("type") == "volume" and mount.get("source")
        }

    own = {src for service in services for src in _sources(model["services"].get(service) or {})}
    # A volume another service also mounts is shared state, not this service's own: the session's
    # Trino mounts hive_warehouse beside hive-metastore and hive-server2, so removing it after a
    # hive test fails with "volume is in use" while Trino keeps running.
    shared = {
        src
        for name, service_model in model["services"].items()
        if name not in services
        for src in _sources(service_model)
    }
    return sorted((declared.get(src) or {}).get("name", src) for src in own - shared)


@pytest.fixture
def _heavy_db_service(request):  # pyright: ignore
    """Bring up ONLY this test's heavy engine, then tear it down when the test ends.

    Heavy DBs (_HEAVY_MARKERS) are excluded from the session-wide bring-up so they never
    run concurrently — the Docker VM cannot hold ~15 emulated engines at once and OOM-kills
    them. Provisioning per-test caps the live heavy set at one, at the cost of a cold start
    per heavy test. Skipped tests (skipif on license/arch) never reach setup, so an engine
    that cannot start on this host is never asked for.
    """
    if os.environ.get("PYTEST_NO_DOCKER"):
        yield
        return
    services: list[str] = []
    for marker in _HEAVY_MARKERS:
        if request.node.get_closest_marker(marker):
            services.extend(_MARKER_SERVICES[marker])
    if not services:
        yield
        return
    if "splunk" in services:
        _vendor_splunk_cim()
    try:
        # `--wait-timeout` bounds each attempt so a still-booting engine fails fast and
        # deterministically instead of hanging until an external harness timeout kills the
        # whole pytest process — which skips this fixture's own `finally` teardown below and
        # leaves the container running (observed: an orphaned Atlas container still
        # "health: starting" 6 minutes after the harness had already killed the test run).
        wait_timeout = max(
            _SERVICE_WAIT_TIMEOUT.get(svc, _DEFAULT_WAIT_TIMEOUT) for svc in services
        )
        cmd = [
            "docker",
            "compose",
            *_ITEST_COMPOSE_ARGS,
            "up",
            "-d",
            "--wait",
            "--wait-timeout",
            str(wait_timeout),
            *sorted(services),
        ]
        last_error: subprocess.CalledProcessError | None = None
        # Atlas (and other JVM engines) can crash on first boot on a Spring context init
        # race, exit, and get relaunched by `restart: unless-stopped` — a later boot is the
        # one that passes its healthcheck. Contention with the always-on dev Atlas container
        # (same amd64-under-QEMU image, competing for CPU/memory) has been observed to push
        # this past a single retry, so try up to three times before treating it as a real
        # failure.
        for _attempt in range(3):
            try:
                subprocess.run(cmd, cwd=_REPO_ROOT, env=_itest_compose_env(), check=True)
                last_error = None
                break
            except subprocess.CalledProcessError as exc:
                last_error = exc
                # `up --wait` reports only "container ... is unhealthy", and the `rm -fsv`
                # below then destroys the evidence — on CI that left an exasol boot failure
                # with no engine log and no healthcheck output at all. Dump both for EVERY failed
                # attempt before its container goes away: a later attempt's failure can be the
                # first one's consequence, and only the first one's own log says why it failed.
                print(f"[conftest] attempt {_attempt + 1} of 3 failed: {exc}")
                _dump_service_diagnostics(_with_companions(services))
                # A retry only helps if the next attempt boots a NEW container. `up -d` leaves an
                # existing-but-unhealthy container in place and re-waits on it, and its healthcheck
                # retries are already spent — so all three attempts would wait on the same corpse
                # (observed: atlas unhealthy with FailingStreak 40, embedded ZooKeeper never up).
                # Destroy the containers, their anonymous volumes and the named volumes they mount
                # so the retry is a cold boot.
                if _attempt < 2:
                    subprocess.run(
                        [
                            "docker",
                            "compose",
                            *_ITEST_COMPOSE_ARGS,
                            "rm",
                            "-fsv",
                            *_with_companions(services),
                        ],
                        cwd=_REPO_ROOT,
                        env=_itest_compose_env(),
                        check=False,
                    )
                    volumes = _named_volumes(_with_companions(services))
                    if volumes:
                        subprocess.run(
                            ["docker", "volume", "rm", "-f", *volumes],
                            cwd=_REPO_ROOT,
                            env=_itest_compose_env(),
                            check=True,
                        )
        if last_error is not None:
            raise last_error
        yield
    finally:
        # Reclaim memory immediately (-s stop, -f force, -v drop anon volumes) so the next
        # heavy-DB test starts with the VM clear. Runs even when setup failed (e.g. OOM
        # exit 137) to stop crash-looping containers that would otherwise starve core services.
        subprocess.run(
            ["docker", "compose", *_ITEST_COMPOSE_ARGS, "rm", "-fsv", *_with_companions(services)],
            cwd=_REPO_ROOT,
            env=_itest_compose_env(),
            check=False,
        )
        # `rm -v` leaves the named volumes, so the next test that brings this service up would
        # boot on the last one's data directory and skip the image's first-boot setup. Observed:
        # firebird keeps test.fdb on its named volume but its security database on the container
        # filesystem, so a second firebird test in a session got a fresh security database, an
        # existing test.fdb, and no FIREBIRD_USER login ("Your user name and password are not
        # defined"). Each test provisions its own service, so it gets its own cold volumes.
        volumes = _named_volumes(_with_companions(services))
        if volumes:
            subprocess.run(
                ["docker", "volume", "rm", "-f", *volumes],
                cwd=_REPO_ROOT,
                env=_itest_compose_env(),
                check=True,
            )
        # After removing heavy services, ensure core services recover from any OOM pressure
        # (e.g. Druid/Cassandra OOM-killing Trino/Postgres). restart: unless-stopped restarts
        # them automatically; --wait blocks until healthy so the next test never races a
        # not-yet-ready core service.
        subprocess.run(
            ["docker", "compose", *_ITEST_COMPOSE_ARGS, "up", "-d", "--wait", *_CORE_SERVICES],
            cwd=_REPO_ROOT,
            env=_itest_compose_env(),
            check=False,
        )


# A skipped warehouse test is a failure naming what was missing (tests/skip_is_failure.py). Imported
# into this conftest so every lane gets it, including those that clear addopts.
from tests.skip_is_failure import pytest_runtest_makereport  # noqa: E402, F401


def pytest_collection_modifyitems(config, items):  # pyright: ignore
    for item in items:
        if item.get_closest_marker("requires_provisa_server"):
            item.fixturenames.insert(0, "provisa_server")
        if item.get_closest_marker("requires_debezium"):
            item.fixturenames.insert(0, "debezium_server")
        if any(item.get_closest_marker(m) for m in _HEAVY_MARKERS):
            item.fixturenames.insert(0, "_heavy_db_service")


@pytest.fixture(scope="session", autouse=True)
def _the_session_is_a_launched_node():
    """A process is launched in a mode and a region before it serves (REQ-1916, REQ-1922): the
    launch binds them (``process_region.bind_from_environment``, the top of boot). An app built
    in-process by a fixture runs no launch, so the session stands in for it: a node of a platform
    that declares no regions, in the one implicit region. A test of regions binds its own and
    restores this one. (``pytest_configure`` binds it first, for what is named at collection.)"""
    from provisa.core import process_region

    process_region.bind_launch({}, requested=None)
    yield


@pytest.fixture(scope="session", autouse=True)
def _audit_clock_is_read_of_a_database():
    """The writer that lives with the session reads the clock of the application's control plane on
    its own thread, whenever it looks. A test that has a stand-in for the application's state then
    has it ask a mock, whose answer is no time and would be kept for the tests that follow
    (``ControlClock``). A stand-in tells no time: only a control plane's Database is read."""
    from provisa.audit.control_clock import ControlClock
    from provisa.core.database import Database

    read = ControlClock.read

    async def read_of_a_database(self, control_plane):
        # Its type: a mock made with ``spec=Database`` passes isinstance.
        if issubclass(type(control_plane), Database):
            await read(self, control_plane)

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(ControlClock, "read", read_of_a_database)
        yield


@pytest.fixture(scope="session", autouse=True)
def _audit_writer_lives_with_the_session(_audit_clock_is_read_of_a_database):
    """The audit writer's lifetime is its application's (the lifespan starts and stops it). An app
    built in-process by a fixture runs no lifespan, so the session stands in for it: the writer
    is running before any test and is flushed and stopped at session end — which is before the
    session's Docker stack is torn down (pytest_sessionfinish). A record still unwritten then is
    a failure, not a thread left retrying a database that is about to go away."""
    from provisa.audit.writer import shutdown_audit_writer, start_audit_writer

    start_audit_writer()
    yield
    unwritten = shutdown_audit_writer(2.0)
    assert unwritten == 0, f"{unwritten} audit record(s) were never written by session end"


@pytest.fixture(scope="module", autouse=True)
def _otlp_log_handlers_end_with_their_module():
    """An application built in this process adds an OTLP log handler to the ROOT logger when it
    sets up telemetry (provisa/api/otel_setup.py) and never removes it — in production the process
    ends with its application. Here one process builds application after application, so the
    handlers accumulated: every later log record was handed to one exporter per application ever
    built. A module's handlers are removed when the module is done."""
    yield
    from opentelemetry.sdk._logs import LoggingHandler

    root = logging.getLogger()
    for handler in [h for h in root.handlers if isinstance(h, LoggingHandler)]:
        root.removeHandler(handler)


def _redacting_filters_on_handlers() -> list[tuple[logging.Handler, logging.Filter]]:
    """Every (handler, RedactingFilter) pair alive now, ``logging.lastResort`` and pytest's own
    capture handlers included: pytest keeps one caplog handler for the whole session."""
    from provisa.observability.redaction_otel import RedactingFilter

    loggers = [logging.getLogger(), *logging.Logger.manager.loggerDict.values()]
    handlers = [h for lg in loggers for h in getattr(lg, "handlers", ()) or ()]
    if logging.lastResort is not None:
        handlers.append(logging.lastResort)
    return [(h, f) for h in handlers for f in h.filters if isinstance(f, RedactingFilter)]


def _remove_redacting_filters(keep: list[tuple[logging.Handler, logging.Filter]]) -> None:
    for handler, installed in _redacting_filters_on_handlers():
        if not any(handler is h and installed is f for h, f in keep):
            handler.removeFilter(installed)


@pytest.fixture(scope="module", autouse=True)
def _redacting_filter_ends_with_its_module():
    """REQ-2087: a booted application (or a test) calls ``install_on_every_handler``, which puts
    the redacting filter on every handler alive at the time -- the ``provisa`` logger's
    server-log handler and ``logging.lastResort`` live as long as the process. The filter rewrites
    a record's message in place, so every later test's ``caplog`` saw redacted text or not by test
    order. What a module installed is removed when the module is done."""
    before = _redacting_filters_on_handlers()
    yield
    _remove_redacting_filters(before)


@pytest.fixture(autouse=True)
def _redacting_filter_ends_with_its_test():
    """The per-test half of the fixture above: a filter a test installed is removed in its
    teardown; one a module-scoped fixture installed before the test stays for the module."""
    before = _redacting_filters_on_handlers()
    yield
    _remove_redacting_filters(before)


@pytest.fixture(scope="module", autouse=True)
def _client_instrumentation_ends_with_its_module():
    """An application built in this process instruments the PROCESS's gRPC and httpx clients when it
    sets up telemetry (provisa/api/otel_setup.py) and never undoes it. OTel's gRPC interceptor hands
    a server-streaming call back as a bare generator, so a later test's own client lost the call
    object -- ``trailing_metadata()`` raised AttributeError. Its httpx wrapper sends a
    ``traceparent`` with every request, and a request that is part of a trace is one the compiled
    adapter leaves to Python (REQ-2404), so a later test's own client never saw a read kept. A
    module's instrumentation is undone when the module is done."""
    yield
    from opentelemetry.instrumentation.grpc import GrpcInstrumentorClient
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

    for client in (GrpcInstrumentorClient(), HTTPXClientInstrumentor()):
        if client.is_instrumented_by_opentelemetry:
            client.uninstrument()


def _process_span_processors() -> list[tuple[Any, tuple[Any, ...]]]:
    """Each trace provider that outlives a test (the installed one, and the one Provisa's setup
    built when another was installed first), with the span processors it holds now."""
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider

    from provisa.api import otel_setup

    lasting = {id(p): p for p in (trace.get_tracer_provider(), otel_setup._tracer_provider)}
    return [
        (p, p._active_span_processor._span_processors)
        for p in lasting.values()
        if isinstance(p, TracerProvider)
    ]


@pytest.fixture(autouse=True)
def _span_processors_end_with_their_test():
    """OTel accepts one trace provider per process and has no call that takes a span processor off
    it, so one a test added was handed every later test's spans, and a later test that counts what
    is done with a span counted those too. What a test added is taken off in its teardown; the two
    a provider is built with by the first application (``otel_setup._process_tracer_provider``)
    stay, whichever test built it."""
    before = {id(processor) for _p, held in _process_span_processors() for processor in held}
    yield
    from provisa.api import otel_setup

    for provider, held in _process_span_processors():
        kept = tuple(
            processor
            for processor in held
            if id(processor) in before
            or processor is otel_setup._span_switch_processor
            or isinstance(processor, otel_setup.OrgSpanProcessor)
        )
        if kept != held:
            provider._active_span_processor._span_processors = kept


@pytest.fixture(autouse=True)
def _audit_writer_settled_between_tests():
    """Every test starts with a running writer and leaves nothing queued behind it. A record a
    test pointed at a stand-in database it never made insertable cannot land; the writer holding
    it is stopped (which reports it at error) and replaced, so it does not retry through the
    tests that follow. What a stopped writer kept of such a record (REQ-2410: a file in the data
    folder, for a later process to enter) goes with it: the writer after it would report that file
    in every later test's health report. A writer that looked at the folder while a test had made
    it unusable is replaced too."""
    from provisa.audit import gap_files
    from provisa.audit.writer import (
        flush_audit,
        kept_error,
        shutdown_audit_writer,
        start_audit_writer,
    )

    start_audit_writer()
    folder = gap_files.folder()
    yield
    written = flush_audit(1.0)
    if not written or kept_error() is not None or gap_files.left_in(folder) != ({}, 0):
        shutdown_audit_writer(0.0)
        by_schema, _damaged = gap_files.left_in(folder)
        for path in (path for paths in by_schema.values() for path in paths):
            with gap_files.taken(path) as left:  # None: a server still running owns it
                if left is not None:
                    left.done = True
        for damaged in folder.glob("*.damaged"):
            damaged.unlink()
        start_audit_writer()


@pytest.fixture(autouse=True)
def _reset_naming_convention():  # pyright: ignore
    """Reset global naming convention to defaults after each test.

    Tests that call _naming.configure() mutate module-level state. Without
    this reset, convention leaks across test boundaries causing failures in
    tests that rely on the default apollo_graphql (camelCase) convention.
    """
    yield
    _naming.configure(gql="apollo_graphql", sql="snake")


@pytest.fixture(autouse=True)
def _reset_login_throttle():  # pyright: ignore
    """REQ-1393: the login throttle is process-wide, so its counts must not cross tests.

    Suites that deliberately present bad credentials (the auth conformance matrix) would otherwise
    lock out the account they share and the next test would see a 429 instead of the 401 it asserts.
    """
    from provisa.auth.throttle import reset_login_throttle

    reset_login_throttle()
    yield
    reset_login_throttle()


@pytest.fixture(autouse=True)
def _operator_settings_do_not_cross_tests():  # pyright: ignore
    """REQ-1913: the settings registry's bound config and the restart settings a boot froze are
    process-wide. A test that loads a config or boots the app in-process leaves both behind, and
    the next test's readers would answer from them. Put back what was there before the test — not
    cleared, so an app a module- or session-scoped fixture booted keeps its settings.
    """
    from provisa.core import settings_registry

    config, frozen = settings_registry._config, settings_registry._frozen
    yield
    settings_registry._config, settings_registry._frozen = config, frozen


@pytest.fixture(scope="module", autouse=True)
def _operator_settings_do_not_cross_modules():  # pyright: ignore
    """REQ-1913: the same, for a module. An app a module-scoped fixture boots freezes the restart
    settings before the per-test snapshot above is taken, so that snapshot keeps them, and every
    later module's readers answered from the values that app booted on instead of their own
    environment. A module-scoped autouse fixture is set up before the module's other
    module-scoped fixtures and torn down after them, so this puts back what was there before the
    module's app booted.
    """
    from provisa.core import settings_registry

    config, frozen = settings_registry._config, settings_registry._frozen
    yield
    settings_registry._config, settings_registry._frozen = config, frozen


def _server_reachable(url: str) -> bool:
    """True if the server answers liveness within a short retry budget.

    Probes the dependency-free /live endpoint (not /health, which acquires a PG
    connection and can block for several seconds when the pool is saturated by
    concurrent fixture/UI traffic). Retries so a transiently-busy but healthy
    server is not misclassified as dead.
    """
    import urllib.request

    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        try:
            urllib.request.urlopen(f"{url}/live", timeout=5)
            return True
        except Exception:
            time.sleep(1)
    return False


def _tcp_reachable(host: str, port: int) -> bool:
    import socket

    try:
        with socket.create_connection((host, port), timeout=3):
            return True
    except OSError:
        return False


def _pgbouncer_auth_ok(host: str, port: int) -> bool:  # pyright: ignore
    import asyncio

    async def _try():
        try:
            conn = await asyncpg.connect(
                host=host,
                port=port,
                user=os.environ.get("PG_USER", "provisa"),
                password=os.environ.get("PG_PASSWORD", "provisa"),
                database=os.environ.get("PG_DATABASE", "provisa"),
                timeout=5,
            )
            await conn.close()
            return True
        except Exception:
            return False

    return asyncio.run(_try())


def _trino_catalog_exists(catalog: str) -> bool:  # pyright: ignore
    import trino

    try:
        conn = trino.dbapi.connect(
            host=os.environ.get("TRINO_HOST", "localhost"),
            port=int(os.environ.get("TRINO_PORT", "8080")),
            user="test",
        )
        cur = conn.cursor()
        cur.execute(f"SHOW SCHEMAS FROM {catalog}")
        cur.fetchone()
        return True
    except Exception:
        return False


def _free_port() -> int:
    return lease_port()


@pytest.fixture(scope="session", autouse=True)
def _wait_for_trino(request):  # pyright: ignore
    """Block until Trino core catalogs are ready or 6 minutes elapse.

    Set PROVISA_SKIP_TRINO_WAIT=1 when the test session provisions its own
    Trino (e.g. helm/minikube tests) and external Trino is not available.

    Engaged exactly when ``_needs_shared_stack`` says this session uses the shared compose stack —
    the same predicate that decides whether the stack is brought up at all, so the wait can never
    outlive the provisioning again.
    """
    if os.environ.get("PROVISA_SKIP_TRINO_WAIT"):
        return
    # No Docker provisioned means no Trino to wait for — self-contained tests (e.g.
    # test_client_auth_login.py, which spins up its own uvicorn server) run in
    # PYTEST_NO_DOCKER=1 sessions and must not block 360s on an absent coordinator.
    if os.environ.get("PYTEST_NO_DOCKER"):
        return
    if not _needs_shared_stack(request.session.items):
        return
    host = os.environ.get("TRINO_HOST", "localhost")
    port = int(os.environ.get("TRINO_PORT", "8080"))
    deadline = time.monotonic() + 360
    last_exc: Exception | None = None
    while time.monotonic() < deadline:
        try:
            conn = trino.dbapi.connect(host=host, port=port, user="test")
            cur = conn.cursor()
            cur.execute("SELECT 1")
            cur.fetchone()
            # `system` is the one catalog Trino serves without any properties file. The probe
            # used to name sales_pg, which only resolved because a committed
            # trino/catalog/sales_pg.properties was bind-mounted; those files are Trino's own
            # FileCatalogStore output and no longer ship (REQ-1339), and the app that registers
            # the real catalogs starts *after* this gate — so a data catalog can never be the
            # readiness signal. What this must prove is that the coordinator answers metadata.
            cur.execute("SHOW SCHEMAS FROM system")
            cur.fetchall()
            conn.close()
            return
        except Exception as exc:
            last_exc = exc
            time.sleep(3)
    raise RuntimeError(f"Trino not ready at {host}:{port} after 360s — last error: {last_exc}")


@pytest.fixture(scope="session", autouse=True)
def _reserve_flight_port():  # pyright: ignore
    """Allocate a free port for the Arrow Flight server before any test starts.

    Multiple integration tests spin up an in-process FastAPI app via
    ASGITransport. Each app instance tries to bind the Arrow Flight gRPC
    server on FLIGHT_PORT (default 8815). If port 8815 is already in use
    (e.g. by a previous test run's zombie process or the live server) the
    lifespan fails and every request returns 400. Setting a random free port
    here ensures every in-process app gets a usable socket.
    """
    port = _free_port()
    os.environ.setdefault("FLIGHT_PORT", str(port))
    os.environ.setdefault("POSTGRES_HOST", "localhost")
    # Limit pool size per in-process app so concurrent module fixtures
    # don't exhaust PostgreSQL max_connections.
    os.environ.setdefault("PG_POOL_MIN", "1")
    os.environ.setdefault("PG_POOL_MAX", "3")
    # Platform control plane URL (global org/user/invite registry + billing).
    # Tests point it at the same Postgres server as the tenant plane but leave it
    # unscoped (default schema) — a separate engine/pool, per the control-plane
    # split. The subprocess server inherits this via {**os.environ}.
    _cp_url = (
        f"postgresql+psycopg://{os.environ.get('PG_USER', 'provisa')}"
        f":{os.environ.get('PG_PASSWORD', 'provisa')}"
        f"@{os.environ.get('PG_HOST', 'localhost')}"
        f":{os.environ.get('PG_PORT', '5432')}"
        f"/{os.environ.get('PG_DATABASE', 'provisa')}"
    )
    os.environ.setdefault("PLATFORM_DATABASE_URL", _cp_url)
    # Tenant control-plane URL (schema-scoped to org_<id> by the fixtures). Same
    # canonical SQLAlchemy async URL as the platform plane — one place names the
    # driver, so no fixture hand-builds it.
    os.environ.setdefault("TENANT_DATABASE_URL", _cp_url)
    # REQ-594, REQ-1075: the Stripe webhook authenticates by HMAC over the timestamped raw body
    # keyed by this secret, and verify_webhook_signature raises without it. A fixed test value lets
    # the skip-path tests reach the signature check (and get a clean 400) instead of a 500.
    os.environ.setdefault("STRIPE_WEBHOOK_SECRET", "whsec_test-signing-secret")


@pytest.fixture(scope="session")
def pg_dsn() -> str:
    return (
        f"postgresql://{os.environ.get('PG_USER', 'provisa')}"
        f":{os.environ.get('PG_PASSWORD', 'provisa')}"
        f"@{os.environ.get('PG_HOST', 'localhost')}"
        f":{os.environ.get('PG_PORT', '5432')}"
        f"/{os.environ.get('PG_DATABASE', 'provisa')}"
    )


@pytest.fixture(scope="session")
def control_plane_template():
    """The process's control-plane template database on the session's PostgreSQL
    (tests/pg_control_plane.py), built once; tests/unit/conftest.py builds its own on the unit
    session's embedded PostgreSQL."""
    from tests.pg_control_plane import SessionPostgres, TEMPLATE, _admin, build_template

    server = SessionPostgres.from_env()
    yield build_template(server)
    _admin(server, f'DROP DATABASE IF EXISTS "{TEMPLATE}" WITH (FORCE)')


@pytest.fixture
def control_plane(control_plane_template):
    """A control plane of this test's own (REQ-2014: PostgreSQL only), cloned from the template
    on the session's PostgreSQL and dropped afterwards (tests/pg_control_plane.py)."""
    from tests.pg_control_plane import SessionPostgres, clone

    plane = clone(SessionPostgres.from_env(), control_plane_template)
    yield plane
    plane.close()


@pytest_asyncio.fixture(scope="session")
async def tenant_db(_reserve_flight_port):
    # The tenant control plane is the SQLAlchemy-backed Database shim (execute_core,
    # advisory_xact_lock, …), replacing the former bare asyncpg pool. search_path is
    # left unset (role default: public) to match that pool exactly — tests that need
    # the org_default schema set it per-acquire (e.g. test_schema_gen). init_schema
    # scopes its own schema internally, so it does not depend on this. URL (driver
    # included) comes from TENANT_DATABASE_URL, set once in the env.
    from provisa.core.database import Database, create_engine_from_url

    engine = create_engine_from_url(os.environ["TENANT_DATABASE_URL"], pool_size=5, max_overflow=5)
    db = Database(engine, name="org", search_path=None)
    # pgvector before any module runs schema.sql on this database, as the production path does
    # (REQ-2185): a module that runs first in its shard otherwise fails on type public.vector.
    from provisa.core import pgvector

    async with db.acquire() as conn:
        await pgvector.require(conn)
    yield db
    await db.close()


@pytest.fixture(scope="session")
def trino_conn():
    conn = trino.dbapi.connect(
        host=os.environ.get("TRINO_HOST", "localhost"),
        port=int(os.environ.get("TRINO_PORT", "8080")),
        user="test",
        catalog="sales_pg",
        schema="public",
    )
    yield conn
    conn.close()


@pytest.fixture(scope="session")
def docker_postgres():
    """Ensure the postgres container is running; start it if not.

    Uses `docker compose -f docker-compose.core.yml up postgres -d` which is
    safe on this machine (single named service — never `compose up` with no
    service name, which crashes Docker Engine).

    The compose project is this run's own (tests/unit_postgres.py): named for the run, shared
    by its xdist workers, and taken down with its volume when the run's controller exits, however
    it exits. Under the default project every session shared ONE `provisa-postgres-1` container
    and re-published it on its own ephemeral PG_PORT, so a peer's `up` recreated it out from under
    a running test.
    """
    from tests import unit_postgres

    pg_host = os.environ.get("PG_HOST", "localhost")
    pg_port = int(os.environ.get("PG_PORT", "5432"))

    if unit_postgres.start(lambda: _tcp_reachable(pg_host, pg_port)):
        # Wait up to 30 s for postgres to be ready
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if _tcp_reachable(pg_host, pg_port):
                break
            time.sleep(1)
        else:
            raise RuntimeError(
                f"Postgres did not become reachable at {pg_host}:{pg_port} within 30 s"
            )

    yield {"host": pg_host, "port": pg_port}


@contextlib.contextmanager
def as_deployment_org():
    """Set up the app state the way its boot does: with the deployment's own org bound (REQ-1266).
    Bound around each write only -- an async fixture's setup and teardown may run in different
    contexts -- so a request the client then sends is bound by the app's own middleware."""
    import provisa.api.app as app_mod
    from provisa.core.request_context import reset_current_org, set_current_org

    token = set_current_org(app_mod.state.org_id)
    try:
        yield
    finally:
        reset_current_org(token)


@contextlib.contextmanager
def deployment_org_on_this_node():
    """:func:`as_deployment_org`, with the org's folder ready on this node as its runtime's build
    makes it (REQ-1992). For a module-scoped fixture that starts what writes into the folder (a
    source's pgwire endpoint): it runs before the per-test fixture that does both, and after it
    has pointed ``PROVISA_DATA_DIR`` where the folder is to be."""
    import provisa.api.app as app_mod
    from provisa.core import org_files

    org_files.folder(app_mod.state.org_id).mkdir(parents=True, exist_ok=True)
    with as_deployment_org():
        yield


@pytest.fixture()
def bind_org(monkeypatch):
    """``bind_org(org_id)`` binds the org a test's work is for -- a fake state's own org, or a
    tenant's. Unbound at teardown, after monkeypatch has put back what it replaced. Call it from a
    sync fixture or test: an async test body runs in a task context of its own."""
    from provisa.core.request_context import reset_current_org, set_current_org

    tokens: list = []

    def _bind(org_id: str) -> None:
        tokens.append(set_current_org(org_id))

    yield _bind
    monkeypatch.undo()
    for token in reversed(tokens):
        reset_current_org(token)


@pytest.fixture()
def serve_deployment_org(monkeypatch, bind_org):
    """``serve_deployment_org(org_id)`` re-points the app state's own org (its runtime moves with
    it, AppState.org_id) and binds it, as the boot does once it has read the org id."""

    def _serve(org_id: str) -> None:
        from provisa.api import app

        monkeypatch.setattr(app.state, "org_id", org_id, raising=False)
        bind_org(org_id)

    return _serve


@pytest_asyncio.fixture(scope="session")
async def graphql_client(docker_postgres):
    """ASGI test client backed by a real Postgres pool.

    Starts an in-process Provisa app via create_app() with a real asyncpg pool
    so GraphQL queries exercise the full compiler + executor path without
    requiring a separate server process.
    """

    import provisa.api.app as app_mod
    from provisa.api.app import create_app
    from httpx import ASGITransport, AsyncClient

    the_app = create_app()

    from provisa.core.database import (
        Database as _Database,
        create_engine_from_url as _create_engine_from_url,
    )

    org_id = os.environ.get("ORG_ID", "default")
    _tenant_engine = _create_engine_from_url(os.environ["TENANT_DATABASE_URL"], pool_size=3)
    pool = _Database(_tenant_engine, name="org", search_path=f"org_{org_id}")
    from unittest.mock import AsyncMock, MagicMock

    from tests.bound_statements import mock_pool

    _sp = mock_pool()
    _sp.has.return_value = False
    _sp.get.side_effect = KeyError
    _sp.dialect_for.return_value = None
    _sp.source_ids = []
    _sp.execute = AsyncMock(return_value=MagicMock(rows=[]))
    _sp.execute_ddl = AsyncMock()
    _sp.add = AsyncMock()
    _sp.remove = AsyncMock()
    _sp.close_all = AsyncMock()
    _sp.close = AsyncMock()
    with as_deployment_org():
        app_mod.state.tenant_db = pool
        app_mod.state.source_pools = _sp

    # Platform control plane (global org/user/invite registry). This fixture
    # bypasses the app lifespan, so build + seed it here the way startup does.
    from provisa.core.database import Database, create_engine_from_url
    from provisa.core.schema_admin import init_registry_schema

    admin_engine = create_engine_from_url(os.environ["PLATFORM_DATABASE_URL"], pool_size=3)
    admin_db = Database(admin_engine, name="platform")
    await init_registry_schema(admin_db, "root")
    app_mod.state.admin_db = admin_db

    transport = ASGITransport(app=the_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client

    await pool.close()
    await admin_db.close()
    with as_deployment_org():
        app_mod.state.tenant_db = None
    app_mod.state.admin_db = None


@pytest.fixture(scope="session")
def test_client(docker_postgres):  # pyright: ignore[reportUnusedParameter]
    """Synchronous ASGI test client for in-process Provisa app."""
    from unittest.mock import AsyncMock, MagicMock

    import provisa.api.app as app_mod
    from provisa.api.app import create_app
    from tests.bound_statements import mock_pool
    from starlette.testclient import TestClient

    _sp = mock_pool()
    _sp.has.return_value = False
    _sp.get.side_effect = KeyError
    _sp.dialect_for.return_value = None
    _sp.source_ids = []
    _sp.execute = AsyncMock(return_value=MagicMock(rows=[]))
    _sp.execute_ddl = AsyncMock()
    _sp.add = AsyncMock()
    _sp.remove = AsyncMock()
    _sp.close_all = AsyncMock()
    _sp.close = AsyncMock()
    the_app = create_app()
    with as_deployment_org():
        app_mod.state.source_pools = _sp
    with TestClient(the_app, raise_server_exceptions=False) as client:
        yield client
    with as_deployment_org():
        app_mod.state.tenant_db = None


@pytest.fixture(scope="session")
def debezium_server():
    """Wait for Debezium Connect to be reachable — started by _DockerServiceManager."""
    host = os.environ.get("DEBEZIUM_HOST", "localhost")
    port = int(os.environ.get("DEBEZIUM_PORT", "8083"))
    deadline = time.monotonic() + 480
    while time.monotonic() < deadline:
        if _tcp_reachable(host, port):
            yield f"http://{host}:{port}"
            return
        time.sleep(3)
    raise RuntimeError(f"Debezium Connect did not become reachable at {host}:{port} within 480s")


@pytest_asyncio.fixture(scope="session")
async def live_client(provisa_server):
    """AsyncClient that hits the running Provisa server (PROVISA_URL or localhost:8000)."""
    import httpx

    async with httpx.AsyncClient(base_url=provisa_server, timeout=120.0) as client:
        yield client


#: The live server's own org: no in-process boot of the session serves it (provisa_server).
_LIVE_SERVER_ORG = "liveserver"


@pytest.fixture(scope="session")
def provisa_server(_reserve_flight_port):
    """Start the Provisa server subprocess if not already running.

    Used by requires_provisa_server tests — injected automatically via
    pytest_collection_modifyitems, not requested directly.

    Depends on ``_reserve_flight_port`` explicitly: that fixture is what exports
    PLATFORM_DATABASE_URL/TENANT_DATABASE_URL for the isolated stack, and being autouse does not
    order it ahead of this one. Without the dependency the subprocess inherited no
    PLATFORM_DATABASE_URL at all, fell back to the dev control plane on :5432, and died in
    ``bring_up_platform`` with connection-refused — every requires_provisa_server test erroring at
    setup with a bare "exited early (code 3)".
    """
    server_url = os.environ.get("PROVISA_URL", "http://localhost:8000")
    if _server_reachable(server_url):
        # Reusing an externally-managed server: its Flight port is whatever it was started with.
        os.environ["PROVISA_SERVER_FLIGHT_PORT"] = os.environ.get("FLIGHT_PORT", "8815")
        yield server_url
        return

    from urllib.parse import urlparse as _urlparse

    _parsed = _urlparse(server_url)
    _port = _parsed.port or 8000
    _host = _parsed.hostname or "localhost"
    if _tcp_reachable(_host, _port):
        raise RuntimeError(
            f"Port {_port} is already bound by another process but {server_url}/health "
            "is not responding — stop the existing process before running tests that "
            "require a Provisa server."
        )

    # Give the subprocess its OWN free Arrow Flight port. The session-wide FLIGHT_PORT
    # (_reserve_flight_port) is shared by every in-process ASGI app; if the subprocess inherited it,
    # its Flight bind would clash with an already-bound in-process server and silently fail (HTTP
    # comes up, Flight never binds). A dedicated free port makes the live-server Flight isolation-safe.
    _flight_port = _free_port()
    # Provision the fallback server against the isolated test config, NOT the shipped demo config
    # (config/provisa.yaml). The demo config declares sources like `pet-store-pg` that aren't
    # provisioned in the isolated stack, so its default-source lookup KeyErrors and every /data/sql
    # returns 400. sample_config.yaml's only source (`sales-pg`) resolves to the isolated PG via
    # ${env:PG_PORT}/${env:PG_PASSWORD}, and it declares the admin/analyst roles these tests use — so
    # the requires_provisa_server tests exercise a real, executable governance pipeline.
    _live_cfg = os.path.join(os.path.dirname(__file__), "fixtures", "sample_config.yaml")
    # The server is another worker of this session's deployment, so it holds the session's master
    # key. The session's keyring is process-local memory (tests/_memory_keyring.py): a key minted
    # by an in-process write is not visible to a subprocess, which then refused the deployment's
    # recorded key at boot ("holds no encryption master key"). Minted here if no write has yet,
    # and handed over as the deployment key (PROVISA_ENCRYPTION_KEY wins over the keyring).
    from provisa.encryption.providers import _master_key_b64, mint_master_key

    mint_master_key()
    # REQ-1919: the live server's boot is its deployment's first start, as every in-process boot's
    # is (tests.boot_seeds_its_own_deployment): it seeds its org's store from its own file.
    # The org is its own. It used to be the configuration's (`default`), the org every in-process
    # boot of the session also serves, and each module's in-process boot empties and reseeds its
    # org from its own file. The live server, booted once per session, then served whatever the
    # last module seeded and not sample_config.yaml: after test_schema_query_api seeded
    # config/provisa.yaml, a live-server MATCH (n) spanned graphql-demo's tables, a source no
    # integration lane runs, and answered 503 data.source_unavailable.
    import asyncio

    from tests.boot_seeds_its_own_deployment import prepare_first_start

    asyncio.run(prepare_first_start(_live_cfg, "live-server", org_id=_LIVE_SERVER_ORG))
    server_env = {
        **os.environ,
        "ORG_ID": _LIVE_SERVER_ORG,
        "PG_PASSWORD": os.environ.get("PG_PASSWORD") or "provisa",
        "FLIGHT_PORT": str(_flight_port),
        "PROVISA_CONFIG": _live_cfg,
        "PROVISA_ENCRYPTION_KEY": _master_key_b64(None),
        # Its own trace folder: it compacts the folder every minute, as every server does.
        "PROVISA_TELEMETRY_DIR": __import__("tempfile").mkdtemp(prefix="live-server-telemetry-"),
        **_server_coverage_env(),
    }
    # Keep the subprocess's own output. It used to go to DEVNULL, which turned every startup
    # failure into a bare "exited early (code 3)" and forced a hand-reconstruction of this env to
    # find out why. The log survives the run for a follow-up read.
    _server_log_path = os.path.abspath(
        os.path.join(_REPO_ROOT, ".pytest_cache", "provisa_server.log")
    )
    os.makedirs(os.path.dirname(_server_log_path), exist_ok=True)
    _server_log = open(_server_log_path, "w")

    def _server_log_tail(lines: int = 30) -> str:
        _server_log.flush()
        with open(_server_log_path) as fh:
            tail = fh.read().splitlines()[-lines:]
        return "\n".join(tail) or "(no output)"

    proc = launch_server(
        [sys.executable, "-m", "uvicorn", "main:app", "--host", "0.0.0.0", f"--port={_port}"],
        cwd=_REPO_ROOT,
        stdout=_server_log,
        stderr=subprocess.STDOUT,
        env=server_env,
    )
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        if _server_reachable(server_url):
            break
        if proc.poll() is not None:
            raise RuntimeError(
                f"Provisa server exited early (code {proc.returncode}); "
                f"log {_server_log_path}:\n{_server_log_tail()}"
            )
        time.sleep(2)
    else:
        proc.terminate()
        raise RuntimeError(
            f"Provisa server did not become reachable at {server_url} within 90s; "
            f"log {_server_log_path}:\n{_server_log_tail()}"
        )

    # HTTP /health can precede the Flight gRPC bind; wait for the Flight port before yielding so
    # requires_provisa_server tests never race the bind. Publish the port for Flight/ADBC clients.
    _flight_deadline = time.monotonic() + 60
    while time.monotonic() < _flight_deadline:
        if _tcp_reachable(_host, _flight_port):
            break
        if proc.poll() is not None:
            raise RuntimeError(
                f"Provisa server exited before Flight bind (code {proc.returncode}); "
                f"log {_server_log_path}:\n{_server_log_tail()}"
            )
        time.sleep(1)
    else:
        proc.terminate()
        raise RuntimeError(
            f"Provisa Arrow Flight server did not bind {_host}:{_flight_port} within 60s"
        )
    os.environ["PROVISA_SERVER_FLIGHT_PORT"] = str(_flight_port)

    try:
        yield server_url
    finally:
        os.environ.pop("PROVISA_SERVER_FLIGHT_PORT", None)
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


@pytest.fixture
def sdk_request_spans():
    """REQ-2442: request spans are the OpenTelemetry SDK's for the test, put back after it. A
    process that set up OTel (setup_otel, from any earlier test in the worker) records its request
    spans with the span recorder, which no SDK processor is given; a test that reads request spans
    from an SDK provider's exporter reads the SDK's."""
    from provisa import otel_compat

    recorded = otel_compat._recorded_sample
    otel_compat.use_span_recorder(None)
    try:
        yield
    finally:
        otel_compat._recorded_sample = recorded


@pytest.fixture
def recorder_left_on():
    """The recorder in use, as setup_otel leaves it for every later test in the process: over the
    SDK's tracer provider (installed here when nothing has installed one yet)."""
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider

    from provisa import otel_compat

    if not isinstance(trace.get_tracer_provider(), TracerProvider):
        trace.set_tracer_provider(TracerProvider())
    sample = otel_compat._recorded_sample
    otel_compat.use_span_recorder(1.0)
    yield
    otel_compat._recorded_sample = sample


@pytest.fixture
def otel_spans(sdk_request_spans):
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry import trace

    # set_tracer_provider() is one-shot per process: if any earlier import or
    # fixture already installed a real SDK provider, a second set is silently
    # ignored and our exporter would never receive spans. So attach the exporter
    # to whichever real provider is active; only install a fresh one if the
    # current provider is still the API default (ProxyTracerProvider).
    exporter = InMemorySpanExporter()
    processor = SimpleSpanProcessor(exporter)
    current = trace.get_tracer_provider()
    if isinstance(current, TracerProvider):
        current.add_span_processor(processor)
        yield exporter
        processor.shutdown()  # drains + disables; provider keeps running for other tests
    else:
        provider = TracerProvider()
        provider.add_span_processor(processor)
        trace.set_tracer_provider(provider)
        yield exporter
        exporter.shutdown()


@pytest.fixture
def sample_config():
    import yaml
    from pathlib import Path

    config_path = Path(__file__).parent / "fixtures" / "sample_config.yaml"
    with open(config_path) as f:
        return yaml.safe_load(f)


@pytest.fixture
def rebuild_recorder():
    """Every call for a schema build that ends in this process during the test, as the build
    recorded it (provisa/api/rebuild_trace.py): ``.builds`` are the ones that ran, each with its
    cause, phases, stamps and counts. A test counts them; it never times them (REQ-1914)."""
    from provisa.api import rebuild_trace

    with rebuild_trace.capture() as recorded:
        yield recorded


@pytest.fixture
def _an_inner_run_drops_only_its_own_modules(monkeypatch: pytest.MonkeyPatch):
    """pytester puts ``sys.modules`` back after a pytest run inside a test, and again when the test
    ends. That dropped every module the run was the first to import, while the module's package
    still named it: a later test in the worker that patched it by its dotted name patched the
    dropped copy, and the code under test imported a second one. What goes is what pytester means
    to drop, the modules of the files the test wrote for the run; any other stays the one copy."""
    from _pytest.pytester import Pytester, SysModulesSnapshot

    def _snapshot(self: Pytester) -> SysModulesSnapshot:
        written = os.path.join(os.path.realpath(self.path), "")

        def _stays(name: str) -> bool:
            file = getattr(sys.modules[name], "__file__", None)
            return not (isinstance(file, str) and os.path.realpath(file).startswith(written))

        return SysModulesSnapshot(preserve=_stays)

    # Both snapshots, the run's and the test's, are taken by this one method.
    taker = "_Pytester__take_sys_modules_snapshot"
    monkeypatch.setattr(Pytester, taker, _snapshot)


@pytest.fixture
def pytester(_an_inner_run_drops_only_its_own_modules, pytester: pytest.Pytester):
    """pytest's own ``pytester``, with that."""
    return pytester
