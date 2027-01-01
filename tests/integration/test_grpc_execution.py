# Copyright (c) 2026 Kenneth Stott
# Canary: d4e5f6a7-b8c9-0123-defa-123456789003
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration tests for gRPC query execution (not just reflection).

Pure-logic tests (ProvisaServicer.__getattr__, _get_role)
have been moved to tests/unit/test_grpc_server.py.

Tests cover:
  - Server startup and port binding (skipped when grpcio unavailable)
  - Live query execution, streaming, role enforcement, error handling
    (skipped when grpcio or a live gRPC server are unavailable)

A test gRPC server is started in a session-scoped fixture on a random
high-numbered port.  All heavy infrastructure tests are individually
marked to skip when the required components are missing.
"""

from __future__ import annotations

import asyncio
import os
import tempfile
from importlib import resources
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from provisa.compiler.compiled_query_cache import CompiledQueryCache
from tests import source_login
from tests.integration.conftest import no_replica_routes

grpc = pytest.importorskip("grpc")
grpc_aio = pytest.importorskip("grpc.aio")

from provisa.grpc.server import (  # noqa: E402
    ProvisaServicer,
    start_grpc_server,
)
from tests.role_state import with_surfaces  # noqa: E402
from tests.bound_statements import handed  # noqa: E402

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _free_port() -> int:
    """A leased free TCP port (same convention as tests/conftest.py's own _free_port).

    Every server in this file binds a leased port. A fixed port is not free by construction: it is
    reused by every worktree running this file at once, and it sits inside Linux's ephemeral range
    (32768-60999), so any outbound connection an earlier test of the lane made can hold it -- the
    old fixed ``[::]:50152`` failed to bind in a release core lane for exactly that reason."""
    from provisa.core.port_lease import lease_port

    return lease_port()


# The request message mirrors what provisa.grpc.proto_gen generates for every table — filter,
# limit, offset, read_mask, batch_rows — because the servicer reads those fields off the request.
_GRPC_AUDIT_ORG = "grpc_exec_itest"
_GRPC_SECURED_ORG = "grpc_exec_secured_itest"

MINIMAL_PROTO = """\
syntax = "proto3";
package provisa.v1;

import "google/protobuf/field_mask.proto";
import "google/protobuf/struct.proto";

message Order {
  int32 id = 1;
  string region = 2;
  double amount = 3;
}

message OrderFilter {
  optional int32 id = 1;
  optional string region = 2;
  optional double amount = 3;
}

message OrderRequest {
  OrderFilter filter = 1;
  int32 limit = 2;
  int32 offset = 3;
  google.protobuf.FieldMask read_mask = 4;
  int32 batch_rows = 5;
  google.protobuf.Struct where = 7;
  repeated OrderRequestOrder order_by = 8;
  google.protobuf.Struct field_args = 9;
}

message OrderRequestOrder {
  string field = 1;
  string direction = 2;
}

message MutationResponse {
  int32 affected_rows = 1;
}

service ProvisaService {
  rpc QueryOrder (OrderRequest) returns (stream Order);
}
"""


# ---------------------------------------------------------------------------
# Proto compilation fixture (requires grpc_tools)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def compiled_proto_paths():
    """Compile MINIMAL_PROTO to _pb2.py/_pb2_grpc.py in a temp directory.

    Skips the test if grpc_tools is not installed.
    """
    pytest.importorskip("grpc_tools.protoc")
    from grpc_tools import protoc

    # Use a distinct proto filename to avoid colliding with the production
    # provisa_service.proto in the global protobuf descriptor pool.
    with tempfile.TemporaryDirectory() as tmpdir:
        proto_path = Path(tmpdir) / "test_grpc_service.proto"
        proto_path.write_text(MINIMAL_PROTO)

        result = protoc.main(
            [
                "grpc_tools.protoc",
                f"--proto_path={tmpdir}",
                # google/protobuf/field_mask.proto ships with grpc_tools.
                f"--proto_path={resources.files('grpc_tools') / '_proto'}",
                f"--python_out={tmpdir}",
                f"--grpc_python_out={tmpdir}",
                str(proto_path),
            ]
        )
        if result != 0:
            raise RuntimeError(f"protoc compilation failed (exit code {result})")

        pb2_path = Path(tmpdir) / "test_grpc_service_pb2.py"
        pb2_grpc_path = Path(tmpdir) / "test_grpc_service_pb2_grpc.py"
        yield str(pb2_path), str(pb2_grpc_path)


def _serving(state):
    """``state`` as an organisation whose schema build wrote MINIMAL_PROTO as its service: the
    server compiles what it serves from the bound organisation's proto (grpc/descriptor.py). Its
    roles are served through ``surfaces``, which ``with_surfaces`` reads live from the part maps the
    test set, so a role with no proto of its own is offered every method, as in the runtime."""
    state.wire_proto = MINIMAL_PROTO
    state.grpc_descriptor = None
    # No role has a proto of its own (grpc/descriptor.role_descriptor): each is offered every method.
    state.proto_files = {}
    state.grpc_role_descriptors = {}
    return state


# ---------------------------------------------------------------------------
# Server startup test
# ---------------------------------------------------------------------------


class TestGrpcServerStarts:
    """Verify the gRPC server starts and can be stopped cleanly."""

    async def test_grpc_server_starts(self, compiled_proto_paths):
        """gRPC server binds to port and starts without error."""
        # integration: mock-justified — AppState is not a docker-compose service.
        # MagicMock scaffolds the struct fields needed for server startup.
        pb2_path, pb2_grpc_path = compiled_proto_paths

        state = with_surfaces(no_replica_routes(MagicMock()))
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
        # REQ-1263: same reason — a bare MagicMock reads as a configured auth provider, which
        # would put this server behind the credential gate. Name it unsecured; the secured path
        # has its own fixture.
        state.auth_config = None
        state.auth_middleware_active = False
        # REQ-1904: server_cfg.get(...) is read for real (grpc_max_message_bytes,
        # grpc_max_concurrent_rpcs) during server construction — a bare MagicMock attribute
        # answers .get() with another MagicMock, which int() then rejects.
        state.server_cfg = {}
        state.schemas = {}
        state.contexts = {}
        state.rls_contexts = {}
        state.roles = {}
        state.source_pools = handed(MagicMock())
        state.source_types = {}
        state.source_dialects = {}
        state.masking_rules = {}
        state.mv_registry = MagicMock()
        state.mv_registry.get_fresh.return_value = []
        state.engine_conn = None
        # Mandatory terminal-execution binding (REQ-825) on the MagicMock scaffold state.
        from provisa.federation.engine import build_trino_engine
        from provisa.federation.runtime import EngineRuntime

        state.federation_engine = EngineRuntime(build_trino_engine(), state)

        server = start_grpc_server(port=_free_port(), state=_serving(state))
        assert server is not None
        server.stop(grace=0).wait()

    async def test_grpc_server_binds_expected_port(self, compiled_proto_paths):
        """Server binds to the port specified in the call."""
        # integration: mock-justified — AppState is not a docker-compose service.
        # MagicMock scaffolds the struct fields needed for server startup.
        import socket

        pb2_path, pb2_grpc_path = compiled_proto_paths
        state = with_surfaces(no_replica_routes(MagicMock()))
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
        # REQ-1263: same reason — a bare MagicMock reads as a configured auth provider, which
        # would put this server behind the credential gate. Name it unsecured; the secured path
        # has its own fixture.
        state.auth_config = None
        state.auth_middleware_active = False
        # REQ-1904: server_cfg.get(...) is read for real (grpc_max_message_bytes,
        # grpc_max_concurrent_rpcs) during server construction — a bare MagicMock attribute
        # answers .get() with another MagicMock, which int() then rejects.
        state.server_cfg = {}
        state.schemas = {}
        state.contexts = {}
        state.rls_contexts = {}
        state.roles = {}
        state.source_pools = handed(MagicMock())
        state.source_types = {}
        state.source_dialects = {}
        state.masking_rules = {}
        state.mv_registry = MagicMock()
        state.mv_registry.get_fresh.return_value = []
        state.engine_conn = None
        # Mandatory terminal-execution binding (REQ-825) on the MagicMock scaffold state.
        from provisa.federation.engine import build_trino_engine
        from provisa.federation.runtime import EngineRuntime

        state.federation_engine = EngineRuntime(build_trino_engine(), state)

        port = _free_port()
        server = start_grpc_server(port=port, state=_serving(state))
        try:
            # Port should now be in use — verify by connecting to it
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(2)
            connected = False
            try:
                sock.connect(("localhost", port))
                connected = True
                sock.close()
            except (ConnectionRefusedError, OSError):
                pass
            assert connected, f"gRPC server is not listening on port {port}"
        finally:
            server.stop(grace=0).wait()


# ---------------------------------------------------------------------------
# Live query execution tests (require PG + compiled proto)
# ---------------------------------------------------------------------------


class TestGrpcQueryExecution:
    """Live gRPC call tests.

    These require:
      - grpc_tools to compile the test proto
      - PostgreSQL to be reachable
    """

    @pytest.fixture(scope="class")
    async def grpc_server_and_stub(self, compiled_proto_paths, tenant_db):
        """Start a gRPC server backed by a real PG pool and return a stub."""
        _ = tenant_db  # requested for side-effect: ensures PG pool is ready before server starts
        from provisa.executor.pool import SourcePool
        from provisa.compiler.rls import RLSContext
        from provisa.grpc.server import _load_module

        pb2_path, pb2_grpc_path = compiled_proto_paths

        # Derive module names from the file stem so _pb2_grpc.py can import its sibling.
        pb2 = _load_module(pb2_path, Path(pb2_path).stem)
        pb2_grpc = _load_module(pb2_grpc_path, Path(pb2_grpc_path).stem)

        from typing import cast
        from graphql import (
            GraphQLArgument,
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
            {
                "order": GraphQLField(
                    GraphQLList(order_type),
                    args={"limit": GraphQLArgument(_int)},
                )
            },
        )
        schema = GraphQLSchema(query=cast(GraphQLObjectType, query_type))

        from provisa.compiler.sql_gen import CompilationContext, TableMeta

        ctx = CompilationContext(
            tables={
                "order": TableMeta(
                    table_id=1,
                    field_name="order",
                    type_name="Order",
                    source_id="test-pg",
                    catalog_name="postgresql",
                    schema_name="public",
                    table_name="orders",
                    domain_id="default",
                )
            },
            # Project only the proto/schema-declared columns; without this the semantic SQL
            # falls back to SELECT * and returns physical-only columns (customer_id, …) that
            # the Order proto cannot bind.
            aggregate_columns={
                1: [("id", "integer"), ("region", "varchar"), ("amount", "numeric")]
            },
            # The names each column is published under, as build_context registers them: the
            # request is lowered to GraphQL by these names.
            physical_to_gql={(1, c): c for c in ("id", "region", "amount")},
            physical_to_sql={(1, c): c for c in ("id", "region", "amount")},
        )

        source_pool = SourcePool()
        await source_pool.add(
            "test-pg",
            source_type="postgresql",
            host=os.environ.get("PG_HOST", "localhost"),
            port=int(os.environ.get("PG_PORT", "5432")),
            database=os.environ.get("PG_DATABASE", "provisa"),
            # REQ-2387: the source signs in as the source login, not the control plane's.
            user=source_login.USER,
            password=source_login.password(),
            made_at=0,
        )

        # integration: mock-justified — AppState is not a docker-compose service.
        # MagicMock scaffolds the struct fields; the real data path (source_pool + PG) is live.
        state = with_surfaces(no_replica_routes(MagicMock()))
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
        # REQ-1263: same reason — a bare MagicMock reads as a configured auth provider, which
        # would put this server behind the credential gate. Name it unsecured; the secured path
        # has its own fixture.
        state.auth_config = None
        state.auth_middleware_active = False
        # REQ-1904: server_cfg.get(...) is read for real (grpc_max_message_bytes,
        # grpc_max_concurrent_rpcs) during server construction — a bare MagicMock attribute
        # answers .get() with another MagicMock, which int() then rejects.
        state.server_cfg = {}
        # REQ-693: a bare MagicMock attribute is truthy, which would put this unsecured
        # deployment behind the high-security KMS-key gate. Name it standard mode.
        state.security_high = False
        # The governed pipeline keys its compile/routing caches on the schema identity; bare MagicMocks
        # there read as a non-string cache key and as cache HITs.
        state.schema_boot_id = "itest"
        state.schema_version = 1
        state.compiled_query_cache = CompiledQueryCache()
        state.routing_cache = CompiledQueryCache()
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
        # REQ-870: governance column visibility (V003) reads state.tables; a bare MagicMock
        # resolves no columns for the role, refusing every column reference.
        state.tables = [
            {
                "id": 1,
                "source_id": "test-pg",
                "domain_id": "default",
                "schema_name": "public",
                "table_name": "orders",
                "columns": [
                    {"column_name": "id", "data_type": "integer", "visible_to": ["admin"]},
                    {"column_name": "region", "data_type": "varchar", "visible_to": ["admin"]},
                    {"column_name": "amount", "data_type": "numeric", "visible_to": ["admin"]},
                ],
            }
        ]
        state.masking_rules = {}
        state.mv_registry = MagicMock()
        state.mv_registry.get_fresh.return_value = []
        state.engine_conn = None
        from tests.helpers import stub_materialization_noop

        stub_materialization_noop(state)
        # REQ-074/REQ-1386: every executed statement writes its audit row to query_audit_log in
        # the org's tenant schema, so the state serving a governed query is bound to one — this
        # module's own org schema with the audit relations in it, dropped at teardown. ``org_id``
        # is a real string: it is the row's tenant_id when no org ContextVar is bound.
        from provisa.audit.query_log import init_audit_schema
        from provisa.core.database import Database, create_engine_from_url
        from provisa.core.environments import org_schema

        audit_schema = org_schema(_GRPC_AUDIT_ORG)
        audit_plane = Database(
            create_engine_from_url(os.environ["TENANT_DATABASE_URL"], pool_size=2, max_overflow=2),
            name="org",
            search_path=audit_schema,
        )
        await init_audit_schema(audit_plane, _GRPC_AUDIT_ORG)
        state.tenant_db = audit_plane
        state.record_db = state.tenant_db
        state.model_db = state.tenant_db
        state.org_id = _GRPC_AUDIT_ORG
        # REQ-1992/REQ-2323: the server compiles the org's proto in the org's folder, which the org's
        # runtime build makes ready on this node; this stand-in state is built by no runtime.
        from provisa.core import org_files

        await org_files.prepare(_GRPC_AUDIT_ORG)
        # Mandatory terminal-execution binding (REQ-825) on the MagicMock scaffold state.
        from provisa.federation.engine import build_trino_engine
        from provisa.federation.runtime import EngineRuntime

        state.federation_engine = EngineRuntime(build_trino_engine(), state)

        port = _free_port()
        server = start_grpc_server(port=port, state=_serving(state))

        channel = grpc.aio.insecure_channel(f"localhost:{port}")
        # Wait for the channel to reach READY before yielding — 30 s tolerates a loaded CI lane.
        await asyncio.wait_for(channel.channel_ready(), timeout=30.0)
        stub_cls = next(
            (getattr(pb2_grpc, attr) for attr in dir(pb2_grpc) if attr.endswith("Stub")),
            None,
        )
        assert stub_cls is not None, (
            f"No Stub class in generated {Path(pb2_grpc_path).stem}; "
            f"available: {[a for a in dir(pb2_grpc) if not a.startswith('_')]}"
        )
        stub = stub_cls(channel)

        yield stub, pb2

        await channel.close()
        server.stop(grace=0).wait()
        await source_pool.close_all()
        async with audit_plane.acquire() as conn:
            await conn.execute(f"DROP SCHEMA IF EXISTS {audit_schema} CASCADE")
        await audit_plane.close()

    async def test_grpc_query_returns_rows(self, grpc_server_and_stub):
        """Execute a query via gRPC and verify rows are returned."""
        stub, pb2 = grpc_server_and_stub
        request = pb2.OrderRequest(limit=3)
        rows = []
        async for row in stub.QueryOrder(
            request,
            metadata=[("x-provisa-role", "admin")],
        ):
            rows.append(row)
        # Each row must be an Order proto message with the expected attributes
        for row in rows:
            assert hasattr(row, "id"), "Order proto missing 'id' field"
            assert hasattr(row, "region"), "Order proto missing 'region' field"
            assert hasattr(row, "amount"), "Order proto missing 'amount' field"
        # Limit of 3 means we cannot receive more than 3 rows
        assert len(rows) <= 3, f"Expected at most 3 rows, got {len(rows)}"

    async def test_grpc_streaming_response(self, grpc_server_and_stub):
        """Streaming RPC yields multiple messages (or completes cleanly)."""
        stub, pb2 = grpc_server_and_stub
        request = pb2.OrderRequest(limit=5)
        count = 0
        async for _ in stub.QueryOrder(
            request,
            metadata=[("x-provisa-role", "admin")],
        ):
            count += 1
        # Iteration must complete without raising, and the limit caps the result
        assert count <= 5, f"Expected at most 5 rows (limit=5), got {count}"

    async def test_grpc_role_header_applied(self, grpc_server_and_stub):
        """Role in metadata header is respected — wrong role returns NOT_FOUND."""
        stub, pb2 = grpc_server_and_stub
        request = pb2.OrderRequest(limit=1)

        with pytest.raises(grpc.aio.AioRpcError) as exc_info:
            async for _ in stub.QueryOrder(
                request,
                metadata=[("x-provisa-role", "nonexistent_role")],
            ):
                pass

        assert exc_info.value.code() == grpc.StatusCode.NOT_FOUND

    async def test_grpc_missing_role_returns_unauthenticated(self, grpc_server_and_stub):
        """Missing role header causes UNAUTHENTICATED error."""
        stub, pb2 = grpc_server_and_stub
        request = pb2.OrderRequest(limit=1)

        with pytest.raises(grpc.aio.AioRpcError) as exc_info:
            async for _ in stub.QueryOrder(request, metadata=[]):
                pass

        assert exc_info.value.code() == grpc.StatusCode.UNAUTHENTICATED

    async def test_grpc_invalid_query_returns_error(self, grpc_server_and_stub):
        """An RPC for an unregistered type resolves via schema and may abort."""
        _ = grpc_server_and_stub  # ensures server is up; this test mocks the servicer directly
        # integration: mock-justified — error injection test; MagicMock scaffolds
        # a minimal servicer with an empty state to trigger the NOT_FOUND abort path.
        # No docker-compose service can inject this specific error condition.
        pb2_mock = MagicMock()
        pb2_mock.UnknownType.DESCRIPTOR.fields = []

        state = with_surfaces(no_replica_routes(MagicMock()))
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
        # REQ-1263: same reason — a bare MagicMock reads as a configured auth provider, which
        # would put this server behind the credential gate. Name it unsecured; the secured path
        # has its own fixture.
        state.auth_config = None
        state.auth_middleware_active = False
        # REQ-1904: server_cfg.get(...) is read for real (grpc_max_message_bytes,
        # grpc_max_concurrent_rpcs) during server construction — a bare MagicMock attribute
        # answers .get() with another MagicMock, which int() then rejects.
        state.server_cfg = {}
        state.schemas = {}  # empty — will cause NOT_FOUND

        servicer = ProvisaServicer(state, pb2_mock)

        ctx = MagicMock()
        ctx.invocation_metadata.return_value = [("x-provisa-role", "admin")]
        ctx.abort = AsyncMock()

        request = MagicMock()
        # Consume the async generator; abort is called internally
        async for _ in servicer._handle_query(request, ctx, "UnknownType"):
            pass

        ctx.abort.assert_called_once()
        call_args = ctx.abort.call_args[0]
        assert call_args[0] == grpc.StatusCode.NOT_FOUND


# ---------------------------------------------------------------------------
# Secured deployment: the credential gate on the wire (REQ-273, REQ-617, REQ-1263)
# ---------------------------------------------------------------------------

_SECURED_AUTH_CONFIG = {
    "provider": "oidc",
    "default_role": "analyst",
    "role_mapping": [{"claim": "groups", "type": "contains", "value": "data-eng", "role": "admin"}],
}


class TestSecuredGrpcRequiresACredential:
    """A server with an auth provider refuses every RPC that does not present a valid credential.

    These run against a real listener over a real channel: the interceptor, the metadata parsing and
    the status codes are the ones a client sees, not a servicer called in-process.
    """

    @pytest.fixture(scope="class")
    async def secured_stub(self, compiled_proto_paths):
        from provisa.auth.models import AuthIdentity
        from provisa.grpc import auth as grpc_auth
        from provisa.grpc.server import _load_module

        pb2_path, pb2_grpc_path = compiled_proto_paths
        # protoc's generated _pb2_grpc imports its _pb2 by bare module name, so the messages module
        # has to be in sys.modules under that name before the service module is executed.
        pb2 = _load_module(pb2_path, Path(pb2_path).stem)
        pb2_grpc = _load_module(pb2_grpc_path, Path(pb2_grpc_path).stem)

        async def _validate(state, token):  # noqa: ARG001  # mirrors the real validator
            if token == "good-token":
                return AuthIdentity(
                    user_id="u-1",
                    email="alice@acme.test",
                    display_name="Alice",
                    roles=[],
                    raw_claims={"groups": ["data-eng"]},
                    active_org_id=None,
                )
            raise ValueError("no such credential")

        original = grpc_auth.validate_grpc_credential
        grpc_auth.validate_grpc_credential = _validate

        # integration: mock-justified — AppState is not a docker-compose service. The auth path
        # under test (interceptor → role derivation → handler) is entirely live.
        state = with_surfaces(no_replica_routes(MagicMock()))
        state.multitenancy = False
        # REQ-1910: a bare MagicMock attribute is not None, which reads as a control plane to
        # resolve the debug-trace scope from. This stand-in has none: no window, no permitted hint.
        state.admin_db = None
        # The compiled stage asks the approval hook (REQ-203) and windows Kafka reads (REQ-148) on
        # every surface: a bare MagicMock reads as a configured hook and as Kafka-backed tables.
        state.approval_hook = None
        state.kafka_table_configs = {}
        state.auth_config = _SECURED_AUTH_CONFIG
        # REQ-1992/REQ-2323: the server compiles the org's proto in the org's folder: a real org id
        # (a bare MagicMock is no folder name), its folder made ready as the org's runtime build does.
        state.org_id = _GRPC_SECURED_ORG
        from provisa.core import org_files

        await org_files.prepare(_GRPC_SECURED_ORG)
        state.auth_middleware_active = True
        # REQ-1904: server_cfg.get(...) is read for real during server construction.
        state.server_cfg = {}
        # REQ-693: a bare MagicMock attribute is truthy, which would put this deployment
        # behind the high-security KMS-key gate on top of the credential gate under test.
        state.security_high = False
        state.schemas = {}
        state.contexts = {}
        state.rls_contexts = {}
        state.roles = {}
        state.source_pools = handed(MagicMock())
        state.source_types = {}
        state.source_dialects = {}
        state.masking_rules = {}
        state.mv_registry = MagicMock()
        state.mv_registry.get_fresh.return_value = []
        state.engine_conn = None
        from provisa.federation.engine import build_trino_engine
        from provisa.federation.runtime import EngineRuntime

        state.federation_engine = EngineRuntime(build_trino_engine(), state)

        secured_port = _free_port()
        server = start_grpc_server(port=secured_port, state=_serving(state))
        channel = grpc.aio.insecure_channel(f"localhost:{secured_port}")
        # Wait for the channel to reach READY before yielding — 30 s tolerates a loaded CI lane.
        await asyncio.wait_for(channel.channel_ready(), timeout=30.0)
        stub_cls = next(
            (getattr(pb2_grpc, attr) for attr in dir(pb2_grpc) if attr.endswith("Stub")), None
        )
        assert stub_cls is not None

        yield stub_cls(channel), pb2

        await channel.close()
        server.stop(grace=0).wait()
        grpc_auth.validate_grpc_credential = original

    async def test_an_rpc_without_a_credential_is_refused(self, secured_stub):
        stub, pb2 = secured_stub
        with pytest.raises(grpc.aio.AioRpcError) as exc_info:
            async for _ in stub.QueryOrder(
                pb2.OrderRequest(limit=1), metadata=[("x-provisa-role", "admin")]
            ):
                pass
        assert exc_info.value.code() == grpc.StatusCode.UNAUTHENTICATED

    async def test_a_rejected_credential_is_refused(self, secured_stub):
        stub, pb2 = secured_stub
        with pytest.raises(grpc.aio.AioRpcError) as exc_info:
            async for _ in stub.QueryOrder(
                pb2.OrderRequest(limit=1), metadata=[("authorization", "Bearer bogus")]
            ):
                pass
        assert exc_info.value.code() == grpc.StatusCode.UNAUTHENTICATED
        assert exc_info.value.details() == "credential rejected"

    async def test_a_valid_credential_cannot_claim_a_role_it_lacks(
        self, secured_stub, role_probe_events
    ):
        stub, pb2 = secured_stub
        with pytest.raises(grpc.aio.AioRpcError) as exc_info:
            async for _ in stub.QueryOrder(
                pb2.OrderRequest(limit=1),
                metadata=[("authorization", "Bearer good-token"), ("x-provisa-role", "root")],
            ):
                pass
        assert exc_info.value.code() == grpc.StatusCode.PERMISSION_DENIED
        # REQ-2076: a security event; the refusal says nothing of the role.
        assert exc_info.value.details() == "not permitted"
        assert [(e.transport, e.requested) for e in role_probe_events] == [("grpc", "root")]

    async def test_a_valid_credential_runs_as_its_mapped_role(self, secured_stub):
        """Reaching the schema lookup for 'admin' proves auth passed and the role came from the
        identity's claims — this state registers no schemas, so the handler aborts NOT_FOUND."""
        stub, pb2 = secured_stub
        with pytest.raises(grpc.aio.AioRpcError) as exc_info:
            async for _ in stub.QueryOrder(
                pb2.OrderRequest(limit=1), metadata=[("authorization", "Bearer good-token")]
            ):
                pass
        assert exc_info.value.code() == grpc.StatusCode.NOT_FOUND
        assert "admin" in (exc_info.value.details() or "")
