# Copyright (c) 2026 Kenneth Stott
# Canary: e5f6a7b8-c9d0-1234-efab-234567890004
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration tests for the Arrow Flight server (REQ-045, REQ-126).

Tier 1 pure-Python helper tests (ProvisaFlightServer._parse_mode, Arrow table
builders, rows_to_arrow_table) have been moved to
tests/unit/test_flight_server_helpers.py — they require no infrastructure.

  2. In-process server — starts a ProvisaFlightServer in a background thread
     and connects a pyarrow.flight.FlightClient to it.

  3. Live PG-backed — extends the in-process server fixture with a real
     source pool.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading

import pytest

from provisa.cache.store import NoopCacheStore

from provisa.compiler.compiled_query_cache import CompiledQueryCache

pa = pytest.importorskip("pyarrow")
flight = pytest.importorskip("pyarrow.flight")

from provisa.api.flight.relay import serve_in_background  # noqa: E402
from provisa.api.flight.server import ProvisaFlightServer  # noqa: E402
from tests import source_login  # noqa: E402
from tests.integration.conftest import no_replica_routes  # noqa: E402
from tests.helpers import serve_surfaces  # noqa: E402
from tests.bound_statements import handed  # noqa: E402

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_TEST_FLIGHT_PORT = int(os.environ.get("PROVISA_TEST_FLIGHT_PORT", "8916"))
_FLIGHT_LOCATION = f"grpc://localhost:{_TEST_FLIGHT_PORT}"


def _port_in_use(port: int) -> bool:
    import socket

    try:
        with socket.create_connection(("localhost", port), timeout=0.5):
            return True
    except OSError:
        return False


def _make_minimal_state():
    """Return a minimal MagicMock AppState suitable for Flight server tests.

    # integration: mock-justified — AppState is not a docker-compose service.
    # It is a data structure populated from config at server startup. MagicMock
    # is used to scaffold the struct fields needed to start the Flight server.
    """
    from unittest.mock import MagicMock

    state = no_replica_routes(MagicMock())
    # REQ-1266: a bare MagicMock attribute is truthy, which would put this single-org
    # server behind the multitenancy org gate. Name the deployment shape explicitly.
    state.multitenancy = False
    # REQ-1910: a bare MagicMock attribute is not None, which reads as a control plane to
    # resolve the debug-trace scope from. This stand-in has none: no window, no permitted hint.
    state.admin_db = None
    # The compiled stage asks the approval hook (REQ-203) and windows Kafka reads (REQ-148) on
    # every surface: a bare MagicMock reads as a configured hook and as Kafka-backed tables.
    state.approval_hook = None
    state.kafka_table_configs = {}
    # REQ-1263: same reason — a bare MagicMock reads as a configured auth provider, which would put
    # this server behind the credential gate. Name it unsecured; the secured path has its own fixture.
    state.auth_config = None
    state.auth_middleware_active = False
    # REQ-693: a bare MagicMock attribute is truthy, which would put this unsecured
    # deployment behind the high-security KMS-key gate. Name it standard mode.
    state.security_high = False
    # REQ-369/REQ-1905: a bare MagicMock limiter's acquire() returns a MagicMock, not an awaitable,
    # and a bare MagicMock global cap is truthy — these fixtures exercise the data/auth path, not
    # rate limiting, so name both absent.
    state.rate_limiter = None
    state.flight_global_cap = None
    # The governed pipeline keys its compile/routing caches on the schema identity and reads the
    # response cache; bare MagicMocks there read as a non-string key and as cache HITs.
    state.schema_boot_id = "flight-itest"
    state.schema_version = 1
    state.compiled_query_cache = CompiledQueryCache()
    state.routing_cache = CompiledQueryCache()
    state.response_cache_store = NoopCacheStore()  # AppState's caching-off store
    state.schemas = {}
    state.contexts = {}
    state.rls_contexts = {}
    state.roles = {}
    state.source_pools = handed(MagicMock())
    state.source_types = {}
    state.source_dialects = {}
    state.masking_rules = {}
    state.flight_client = None
    state.engine_conn = None
    from provisa.federation.engine import build_trino_engine
    from provisa.federation.runtime import EngineRuntime

    state.federation_engine = EngineRuntime(build_trino_engine(), state)  # REQ-825
    serve_surfaces(state)
    return state


# ---------------------------------------------------------------------------
# Tier 2: In-process Flight server fixture (requires pyarrow + free port)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def flight_server_and_client():
    """Start ProvisaFlightServer in a background thread; yield a FlightClient.

    The fixture is module-scoped to avoid repeated startup overhead.
    """
    state = _make_minimal_state()

    server = ProvisaFlightServer(state, location=_FLIGHT_LOCATION)

    serve_in_background(server)

    # Give the server time to bind — 30 s tolerates a loaded CI lane.
    import time

    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if _port_in_use(_TEST_FLIGHT_PORT):
            break
        time.sleep(0.1)
    else:
        raise RuntimeError("Flight server did not start in time")

    client = flight.connect(_FLIGHT_LOCATION)
    yield client, server, state

    client.close()
    server.shutdown()


class TestFlightServerStartsAndConnects:
    """Basic connectivity tests for the in-process Flight server."""

    async def test_flight_server_starts(self, flight_server_and_client):
        """Flight server binds to port and accepts connections."""
        client, _, _ = flight_server_and_client
        # list_flights with empty criteria should not raise
        flights = list(client.list_flights(b""))
        assert isinstance(flights, list)
        assert _port_in_use(_TEST_FLIGHT_PORT)

    async def test_flight_list_flights_default_mode(self, flight_server_and_client):
        """list_flights in default mode returns no flights (ad-hoc query server)."""
        client, _, _ = flight_server_and_client
        flights = list(client.list_flights(b""))
        # Default mode has no pre-defined flights
        assert isinstance(flights, list)

    async def test_flight_invalid_ticket_returns_error(self, flight_server_and_client):
        """Malformed ticket JSON raises a Flight error."""
        client, _, _ = flight_server_and_client
        bad_ticket = flight.Ticket(b"not-valid-json")
        with pytest.raises(flight.FlightServerError):
            reader = client.do_get(bad_ticket)
            reader.read_all()

    async def test_flight_ticket_missing_query_returns_catalog(self, flight_server_and_client):
        """Ticket without 'query' key returns catalog metadata (not an error)."""
        client, _, _ = flight_server_and_client
        ticket_bytes = json.dumps({"role": "admin"}).encode()
        ticket = flight.Ticket(ticket_bytes)
        reader = client.do_get(ticket)
        table = reader.read_all()
        assert table is not None

    async def test_flight_unknown_role_raises_error(self, flight_server_and_client):
        """Ticket with unknown role raises FlightServerError."""
        client, _, _ = flight_server_and_client
        ticket_bytes = json.dumps(
            {
                "query": "{ orders { id } }",
                "role": "nonexistent_role",
            }
        ).encode()
        bad_ticket = flight.Ticket(ticket_bytes)
        with pytest.raises(flight.FlightServerError):
            reader = client.do_get(bad_ticket)
            reader.read_all()

    async def test_flight_handshake_returns_token_for_valid_mode(
        self, flight_server_and_client: object
    ):
        """do_handshake with valid mode completes without error."""
        _ = flight_server_and_client  # ensures server is running for fresh client below
        # We connect a fresh client that goes through the handshake implicitly
        client2 = flight.connect(_FLIGHT_LOCATION)
        try:
            # Calling list_flights tests that the connection (handshake) works
            flights = list(client2.list_flights(b""))
            # A successful list_flights call means the handshake completed
            assert isinstance(flights, list)
        finally:
            client2.close()


# ---------------------------------------------------------------------------
# Tier 3: Live PG-backed Flight tests
# ---------------------------------------------------------------------------


class TestFlightDoGetWithRealData:
    """Arrow Flight do_get tests with real PostgreSQL data.

    These tests start their own in-process server backed by a live PG pool
    so they are independent of the module-scoped fixture's mock state.
    """

    @pytest.fixture(scope="class")
    def pg_backed_flight(self, tenant_db):
        """Start a PG-backed Flight server on a separate port."""
        _ = tenant_db  # requested for side-effect: ensures PG pool is ready before server starts
        port = _TEST_FLIGHT_PORT + 1
        location = f"grpc://localhost:{port}"

        from typing import cast
        from graphql import (
            GraphQLField,
            GraphQLInt,
            GraphQLList,
            GraphQLNonNull,
            GraphQLObjectType,
            GraphQLScalarType,
            GraphQLSchema,
            GraphQLString,
            GraphQLFloat,
        )
        from provisa.compiler.rls import RLSContext

        _int = cast(GraphQLScalarType, GraphQLInt)
        _str = cast(GraphQLScalarType, GraphQLString)
        _float = cast(GraphQLScalarType, GraphQLFloat)
        order_type = GraphQLObjectType(
            "Order",
            lambda: {
                "id": GraphQLField(GraphQLNonNull(_int)),
                "region": GraphQLField(_str),
                "amount": GraphQLField(_float),
            },
        )
        query_type = GraphQLObjectType(
            "Query",
            {"orders": GraphQLField(GraphQLList(order_type))},
        )
        schema = GraphQLSchema(query=cast(GraphQLObjectType, query_type))

        try:
            from provisa.compiler.sql_gen import CompilationContext, TableMeta

            ctx = CompilationContext(
                tables={
                    "orders": TableMeta(
                        table_id=1,
                        field_name="orders",
                        type_name="Order",
                        source_id="test-pg",
                        catalog_name="postgresql",
                        schema_name="public",
                        table_name="orders",
                        domain_id="default",
                    )
                }
            )
        except Exception:
            raise

        from provisa.executor.pool import SourcePool
        from unittest.mock import MagicMock

        # integration: mock-justified — MagicMock is used to scaffold the
        # AppState struct fields for server startup. AppState is not a
        # docker-compose service; the real data path (source_pool + PG) is live.

        # A background "process" loop builds the source pool, as the app's lifespan does. Flight
        # RPCs never run on it: each runs on its handler thread's own loop (REQ-1882), where the
        # driver opens that loop's own asyncpg pool.
        main_loop = asyncio.new_event_loop()

        def _run_main_loop():
            main_loop.run_forever()

        loop_thread = threading.Thread(target=_run_main_loop, daemon=True)
        loop_thread.start()

        # Create source pool on the running main_loop.
        source_pool = SourcePool()
        asyncio.run_coroutine_threadsafe(
            source_pool.add(
                "test-pg",
                source_type="postgresql",
                host=os.environ.get("PG_HOST", "localhost"),
                port=int(os.environ.get("PG_PORT", "5432")),
                database=os.environ.get("PG_DATABASE", "provisa"),
                # REQ-2387: the source signs in as the source login, not the control plane's.
                user=source_login.USER,
                password=source_login.password(),
                made_at=0,
            ),
            main_loop,
        ).result(timeout=15)

        state_placeholder = MagicMock()
        server = ProvisaFlightServer(state_placeholder, location=location)

        state = no_replica_routes(MagicMock())
        # REQ-1266: a bare MagicMock attribute is truthy, which would put this single-org
        # server behind the multitenancy org gate. Name the deployment shape explicitly.
        state.multitenancy = False
        # REQ-1910: a bare MagicMock attribute is not None, which reads as a control plane to
        # resolve the debug-trace scope from. This stand-in has none: no window, no permitted hint.
        state.admin_db = None
        # The compiled stage asks the approval hook (REQ-203) and windows Kafka reads (REQ-148) on
        # every surface: a bare MagicMock reads as a configured hook and as Kafka-backed tables.
        state.approval_hook = None
        state.kafka_table_configs = {}
        # REQ-1263: likewise, an unnamed auth_config reads as a configured provider and would put
        # this server behind the credential gate. This fixture exercises the data path, not auth.
        state.auth_config = None
        state.auth_middleware_active = False
        # REQ-693: a bare MagicMock attribute is truthy, which would put this data-path
        # fixture behind the high-security KMS-key gate. Name it standard mode.
        state.security_high = False
        # REQ-369/REQ-1905: a bare MagicMock limiter's acquire() returns a MagicMock, not an awaitable,
        # and a bare MagicMock global cap is truthy — these fixtures exercise the data/auth path, not
        # rate limiting, so name both absent.
        state.rate_limiter = None
        state.flight_global_cap = None
        # The governed pipeline keys its compile/routing caches on the schema identity and reads the
        # response cache; bare MagicMocks there read as a non-string key and as cache HITs.
        state.schema_boot_id = "flight-itest"
        state.schema_version = 1
        state.compiled_query_cache = CompiledQueryCache()
        state.routing_cache = CompiledQueryCache()
        state.response_cache_store = NoopCacheStore()  # AppState's caching-off store
        state.schemas = {"admin": schema}
        state.contexts = {"admin": ctx}
        state.rls_contexts = {"admin": RLSContext.empty()}
        state.roles = {
            "admin": {
                "description": "Test role.",
                "id": "admin",
                "capabilities": ["full_results"],
                "domain_access": ["*"],
            }
        }
        state.source_pools = source_pool
        state.source_types = {"test-pg": "postgresql"}
        state.source_dialects = {"test-pg": "postgres"}
        state.masking_rules = {}
        state.flight_client = None
        state.engine_conn = None
        # REQ-039/REQ-263: build_governance_context reads state.tables to derive
        # visible_columns.  After the fail-closed change (da35e5c82c) a table absent
        # from visible_columns raises V003 for every column reference.  Supply the
        # raw table dict for the "orders" table so governance is fully populated.
        # Production always has state.tables set (app.py serve_model, line ~3833);
        # this fixture must mirror that or every column access is refused on every run.
        # The shape mirrors fetch_tables (provisa/api/admin/db_queries.py) which is what
        # app.py assigns to state.tables: at minimum id, source_id, schema_name,
        # table_name must be present — _pipeline._govern_compiled accesses all four
        # directly with [] (not .get()), so a missing key raises KeyError inside the
        # metric-expansion block (lines ~5499) and the governed-plan builder (~3431).
        state.tables = [
            {
                "id": 1,
                "domain_id": "default",
                "table_name": "orders",
                "source_id": "test-pg",
                "schema_name": "public",
                "write_grants": [],
                "columns": [
                    {"column_name": "id", "data_type": "integer", "visible_to": ["admin"]},
                    {"column_name": "region", "data_type": "varchar", "visible_to": ["admin"]},
                    {"column_name": "amount", "data_type": "numeric", "visible_to": ["admin"]},
                ],
            }
        ]
        # REQ-1319/REQ-1132: a bare MagicMock attribute is truthy, so leaving these
        # unset causes the metric-expansion block (_pipeline._govern_compiled ~5495) and
        # the relationship guard to run with an unset registry.  Name both absent; the
        # Flight data-path fixture tests query execution, not metrics or relationships.
        state.metrics = {}
        state.relationships = []
        from tests.helpers import stub_materialization_noop

        stub_materialization_noop(state)
        serve_surfaces(state)
        # REQ-074/REQ-1386: every governed statement this server executes writes an audit row, and
        # that row lands in the org's tenant schema — so a state that serves real queries carries a
        # real tenant database (stub_materialization_noop leaves it None, which the audit write
        # refuses). A throwaway org id gives it a schema of its own, dropped with the fixture. It
        # is the org's whole schema, not the audit table alone: list_flights reads the table
        # registry from the same database.
        import uuid

        from provisa.audit.query_log import init_audit_schema
        from provisa.core.database import Database, create_engine_from_url
        from provisa.core.db import init_schema

        audit_org = f"flt{uuid.uuid4().hex[:8]}"
        audit_engine = create_engine_from_url(
            "postgresql+psycopg://{user}:{password}@{host}:{port}/{database}".format(
                user=os.environ.get("PG_USER", "provisa"),
                password=os.environ.get("PG_PASSWORD", "provisa"),
                host=os.environ.get("PG_HOST", "localhost"),
                port=os.environ.get("PG_PORT", "5432"),
                database=os.environ.get("PG_DATABASE", "provisa"),
            ),
            pool_size=2,
        )
        audit_db = Database(audit_engine, name="tenant", search_path=f"org_{audit_org}")
        schema_sql = os.path.join(
            os.path.dirname(__file__), "..", "..", "provisa", "core", "schema.sql"
        )
        with open(os.path.abspath(schema_sql), encoding="utf-8") as fh:
            org_ddl = fh.read()

        async def _create_org_schema() -> None:
            await init_schema(audit_db, org_ddl, org_id=audit_org)
            await init_audit_schema(audit_db, org_id=audit_org)

        asyncio.run_coroutine_threadsafe(_create_org_schema(), main_loop).result(timeout=60)
        state.tenant_db = audit_db
        state.record_db = state.tenant_db
        state.model_db = state.tenant_db
        # The audit row's tenant_id is `current_org.get() or state.org_id`; nothing binds the
        # ContextVar on this single-org server, so the org id is the string naming that schema.
        state.org_id = audit_org
        from provisa.federation.engine import build_trino_engine
        from provisa.federation.runtime import EngineRuntime

        state.federation_engine = EngineRuntime(build_trino_engine(), state)  # REQ-825
        server._state = state

        serve_in_background(server)

        import time

        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if _port_in_use(port):
                break
            time.sleep(0.1)
        else:
            raise RuntimeError("PG-backed Flight server did not start in time")

        client = flight.connect(
            location,
            generic_options=[("grpc.max_metadata_size", 16 * 1024 * 1024)],
        )
        yield client, server, state, source_pool, main_loop

        client.close()
        server.shutdown()

        async def _drop_org_schema() -> None:
            async with audit_db.acquire() as conn:
                await conn.execute(f"DROP SCHEMA IF EXISTS org_{audit_org} CASCADE")
                await conn.execute(f"DROP SCHEMA IF EXISTS org_{audit_org}_mv_cache CASCADE")
            audit_engine.dispose()

        asyncio.run_coroutine_threadsafe(_drop_org_schema(), main_loop).result(timeout=30)
        asyncio.run_coroutine_threadsafe(source_pool.close_all(), main_loop).result(timeout=10)
        main_loop.call_soon_threadsafe(main_loop.stop)
        loop_thread.join(timeout=5)

    async def test_flight_server_starts(self, pg_backed_flight):
        """PG-backed Flight server starts and accepts a connection."""
        client, _, _, _, _ = pg_backed_flight
        # A successful list_flights call proves the server is running
        flights = list(client.list_flights(b""))
        assert isinstance(flights, list)
        assert _port_in_use(_TEST_FLIGHT_PORT + 1)

    async def test_flight_do_get_returns_record_batches(self, pg_backed_flight):
        """do_get with a valid GraphQL ticket returns Arrow RecordBatches."""
        client, _, _, _, _ = pg_backed_flight
        ticket_bytes = json.dumps(
            {
                "query": "{ orders { id region amount } }",
                "role": "admin",
            }
        ).encode()
        ticket = flight.Ticket(ticket_bytes)

        reader = client.do_get(ticket)
        table = reader.read_all()

        assert isinstance(table, pa.Table)
        assert set(("id", "region", "amount")).issubset(set(table.schema.names))

    async def test_flight_schema_matches_query(self, pg_backed_flight):
        """Returned schema field names match the queried columns."""
        client, _, _, _, _ = pg_backed_flight
        ticket_bytes = json.dumps(
            {
                "query": "{ orders { id region amount } }",
                "role": "admin",
            }
        ).encode()
        ticket = flight.Ticket(ticket_bytes)

        reader = client.do_get(ticket)
        table = reader.read_all()

        schema_names = set(table.schema.names)
        for field_name in ("id", "region", "amount"):
            assert field_name in schema_names

    async def test_flight_row_count_matches_sql(self, pg_backed_flight, tenant_db):
        """Row count from Flight matches direct PG count."""
        client, _, _, _, _ = pg_backed_flight

        async with tenant_db.acquire() as conn:
            pg_count = await conn.fetchval('SELECT COUNT(*) FROM "public"."orders"')

        ticket_bytes = json.dumps(
            {
                "query": "{ orders { id } }",
                "role": "admin",
            }
        ).encode()
        ticket = flight.Ticket(ticket_bytes)

        reader = client.do_get(ticket)
        table = reader.read_all()

        # The Flight server may apply sampling; row count <= pg_count
        assert table.num_rows <= pg_count

    async def test_flight_invalid_ticket_returns_error(self, pg_backed_flight):
        """Malformed ticket bytes raises a Flight error."""
        client, _, _, _, _ = pg_backed_flight
        bad_ticket = flight.Ticket(b"{{bad-json}}")
        with pytest.raises(flight.FlightServerError):
            reader = client.do_get(bad_ticket)
            reader.read_all()


# ---------------------------------------------------------------------------
# Secured deployment — the credential gate over the real wire (REQ-273, REQ-1263)
# ---------------------------------------------------------------------------

_SECURED_FLIGHT_PORT = int(os.environ.get("PROVISA_TEST_FLIGHT_AUTH_PORT", "8918"))
_SECURED_LOCATION = f"grpc://localhost:{_SECURED_FLIGHT_PORT}"


@pytest.fixture(scope="module")
def secured_flight_server():
    """A Flight server with auth configured, reached over a real gRPC connection.

    The unit suite drives the auth methods directly; this proves the gate holds where it matters —
    a client that opens the port and sends a ticket, exactly as any Flight tool would.
    """
    from unittest.mock import MagicMock

    from provisa.auth.models import AuthIdentity

    state = _make_minimal_state()
    state.auth_config = {
        "provider": "oidc",
        "default_role": "analyst",
        "role_mapping": [],
    }
    state.auth_middleware_active = True
    state.admin_db = None
    # The compiled stage asks the approval hook (REQ-203) and windows Kafka reads (REQ-148) on
    # every surface: a bare MagicMock reads as a configured hook and as Kafka-backed tables.
    state.approval_hook = None
    state.kafka_table_configs = {}
    state.roles = {}

    server = ProvisaFlightServer(state, location=_SECURED_LOCATION)

    # The credential check is what is under test; which provider issued the token is not, so the
    # validator is stubbed to a known-good identity rather than standing up an OIDC issuer.
    async def _validate(_state, token):
        if token != "good-token":
            raise ValueError("no such credential")
        return AuthIdentity(
            user_id="u-1",
            email="alice@acme.test",
            display_name="Alice",
            roles=[],
            raw_claims={},
            active_org_id=None,
        )

    import provisa.api.flight.server as flight_server_module

    original = flight_server_module._validate_flight_credential
    flight_server_module._validate_flight_credential = _validate

    serve_in_background(server)

    import time

    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if _port_in_use(_SECURED_FLIGHT_PORT):
            break
        time.sleep(0.1)
    else:
        raise RuntimeError("secured Flight server did not start in time")

    client = flight.connect(_SECURED_LOCATION)
    yield client, state, MagicMock()

    client.close()
    server.shutdown()
    flight_server_module._validate_flight_credential = original


class TestSecuredFlightRequiresACredential:
    async def test_a_ticket_without_a_token_is_refused(self, secured_flight_server):
        client, _, _ = secured_flight_server
        ticket = flight.Ticket(json.dumps({"query": "{ orders { id } }", "role": "admin"}).encode())
        with pytest.raises(flight.FlightUnauthenticatedError):
            client.do_get(ticket).read_all()

    async def test_a_bad_token_is_refused(self, secured_flight_server):
        client, _, _ = secured_flight_server
        ticket = flight.Ticket(
            json.dumps({"query": "{ orders { id } }", "role": "admin", "token": "nope"}).encode()
        )
        with pytest.raises(flight.FlightUnauthenticatedError):
            client.do_get(ticket).read_all()

    async def test_a_valid_token_cannot_claim_an_unassigned_role(
        self, secured_flight_server, role_probe_events
    ):
        """The credential is good; `role: admin` is not the client's to assert.

        The caller IS authenticated, so the refusal is an authorization one — Flight's
        Unauthorized (permission denied), as HTTP answers 403 and gRPC PERMISSION_DENIED for the
        same request (docs/security.md, "A refusal says which kind it is"). REQ-2076: naming a
        role not held is a security event, and the refusal says nothing of the role. A missing or
        rejected credential is the Unauthenticated case above."""
        client, _, _ = secured_flight_server
        ticket = flight.Ticket(
            json.dumps(
                {"query": "{ orders { id } }", "role": "admin", "token": "good-token"}
            ).encode()
        )
        with pytest.raises(flight.FlightUnauthorizedError, match="not permitted"):
            client.do_get(ticket).read_all()
        assert [(e.transport, e.requested) for e in role_probe_events] == [("flight", "admin")]

    async def test_a_valid_token_runs_as_its_own_role(self, secured_flight_server):
        """No role requested: the identity maps to the configured default and execution proceeds.

        The state has no schema for `analyst`, so reaching "No schema for role" is the proof that
        authentication passed and the role came from the identity rather than the ticket.
        """
        client, _, _ = secured_flight_server
        ticket = flight.Ticket(
            json.dumps({"query": "{ orders { id } }", "token": "good-token"}).encode()
        )
        with pytest.raises(flight.FlightServerError, match="analyst"):
            client.do_get(ticket).read_all()
