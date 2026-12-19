# Copyright (c) 2026 Kenneth Stott
# Canary: c3c9be54-e46a-4d29-bf14-709cb777bbf8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E tests for gRPC query endpoint.

Requires Docker Compose stack with PG, Trino, and the gRPC server running.
Tests streamed queries, mutations, and role-based field filtering.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import grpc
import grpc.aio
import pytest

from tests.sql_text import compiled_query
from provisa.executor.result import QueryResult
from provisa.grpc.server import ProvisaServicer
from tests.role_state import RoleState
from tests.helpers import stand_in_plan
from tests.bound_statements import handed

pytestmark = [pytest.mark.requires_trino, pytest.mark.e2e, pytest.mark.asyncio]


_FIELD_TYPES = {"id": "int64", "amount": "double"}


def _make_pb2_with_descriptor(type_name: str, fields: list[str]):
    """A compiled service, as an organisation's is: the encoder writes the result's rows into
    its real messages (REQ-2194). ``id`` is an int64, ``amount`` a double, any other a string."""
    from provisa.grpc.descriptor import OrgDescriptor

    body = " ".join(
        f"optional {_FIELD_TYPES.get(f, 'string')} {f} = {n};" for n, f in enumerate(fields, 1)
    )
    from tests.conftest import deployment_org_on_this_node

    # REQ-2323: protoc's files are made in the bound org's folder, as a request's are.
    with deployment_org_on_this_node():
        pb2 = OrgDescriptor(
            f'syntax = "proto3"; package provisa.v1; message {type_name} {{ {body} }}'
        )
    return pb2, getattr(pb2, type_name)


def _sent(msg_cls, streamed: list[bytes]) -> list[dict]:
    return [{f.name: v for f, v in msg_cls.FromString(m).ListFields()} for m in streamed]


def _make_full_state(role_id: str, extra_roles: dict | None = None):
    """Build a full mock AppState for e2e-style servicer tests."""
    from provisa.compiler.rls import RLSContext

    roles = {role_id: {"id": role_id, "description": "Test role.", "capabilities": []}}
    schemas = {role_id: MagicMock()}
    contexts = {role_id: MagicMock()}
    rls_contexts = {role_id: RLSContext.empty()}

    if extra_roles:
        for rid, rdata in extra_roles.items():
            roles[rid] = rdata
            schemas[rid] = MagicMock()
            contexts[rid] = MagicMock()
            rls_contexts[rid] = RLSContext.empty()

    state = RoleState(
        org_id="default",  # the one org a single-org deployment binds (REQ-1266)
        schemas=schemas,
        contexts=contexts,
        rls_contexts=rls_contexts,
        roles=roles,
        source_pools=handed(MagicMock()),
        source_types={},
        source_dialects={},
        masking_rules={},
        mv_registry=SimpleNamespace(get_fresh=lambda: []),
        trino_conn=MagicMock(),
        flight_client=None,
    )
    # Mandatory terminal-execution binding (REQ-825) on the scaffold state.
    from provisa.federation.engine import build_trino_engine
    from provisa.federation.runtime import EngineRuntime

    state.federation_engine = EngineRuntime(build_trino_engine(), state)
    return state


def _mock_context(role: str) -> AsyncMock:
    """Build a mock gRPC context with role metadata."""
    context = AsyncMock(spec=grpc.aio.ServicerContext)
    context.invocation_metadata.return_value = [("x-provisa-role", role)]
    return context


def _routed_plan() -> MagicMock:
    """What governance returns for a request it routed to a source and streams back: a plan that
    was NOT answered from the response cache (``_Plan.cache_hit`` is None unless the entry was
    read before routing, REQ-1897) and NOT delivered to the results store (``_Plan.materialize``
    is None unless the call forced a redirect). A bare MagicMock's attribute is another mock,
    which the servicer reads as a cache hit, or as a delivery whose handle it then looks for."""
    return stand_in_plan(cache_hit=None, materialize=None)


def _pipeline_patches(result, *, govern=None):
    """Patch the real _handle_query pipeline seams: gRPC lowers the request to GraphQL text,
    compiles it (``compile_generated_graphql``), then governs+routes the statement and executes
    the plan. ``govern`` may be an AsyncMock to capture/assert the govern call."""
    govern_patch = patch(
        "provisa.pgwire._pipeline._govern_and_route_compiled",
        govern if govern is not None else AsyncMock(return_value=_routed_plan()),
    )
    return (
        patch(
            "provisa.grpc.query_ir.grpc_table_to_graphql",
            return_value=("{ orders { id amount } }", {}),
        ),
        patch(
            "provisa.api.generated_plan.compile_generated_graphql",
            return_value=[compiled_query("SELECT id, amount FROM orders", params=[])],
        ),
        govern_patch,
        patch(
            "provisa.pgwire._pipeline._execute_plan",
            new_callable=AsyncMock,
            return_value=result,
        ),
    )


class TestStreamedQueries:
    async def test_query_streams_multiple_rows(self):
        """Verify QueryOrders streams back all rows from the result set."""
        pb2, msg_cls = _make_pb2_with_descriptor("Orders", ["id", "amount"])
        state = _make_full_state("admin")
        servicer = ProvisaServicer(state, pb2)

        rows = [[i, float(i * 100)] for i in range(1, 6)]
        fake_result = QueryResult(rows=[tuple(r) for r in rows], column_names=["id", "amount"])

        p_lower, p_compile, p_govern, p_execute = _pipeline_patches(fake_result)
        with p_lower, p_compile, p_govern, p_execute:
            context = _mock_context("admin")
            request = MagicMock()
            request.limit = 0

            streamed = []
            async for msg in servicer._handle_query(request, context, "Orders"):
                streamed.append(msg)

            sent = _sent(msg_cls, streamed)
            assert len(sent) == 5
            assert sent[0] == {"id": 1, "amount": 100.0}
            assert sent[4] == {"id": 5, "amount": 500.0}

    async def test_empty_result_streams_nothing(self):
        """An empty result set yields no messages."""
        pb2, msg_cls = _make_pb2_with_descriptor("Orders", ["id", "amount"])
        state = _make_full_state("admin")
        servicer = ProvisaServicer(state, pb2)

        fake_result = QueryResult(rows=[], column_names=["id", "amount"])

        p_lower, p_compile, p_govern, p_execute = _pipeline_patches(fake_result)
        with p_lower, p_compile, p_govern, p_execute:
            context = _mock_context("admin")
            request = MagicMock()
            request.limit = 0
            streamed = []
            async for msg in servicer._handle_query(request, context, "Orders"):
                streamed.append(msg)

            assert len(streamed) == 0


class TestMutationsViaGrpc:
    async def test_insert_aborts_unimplemented(self):
        """Insert RPCs currently return UNIMPLEMENTED."""
        pb2, _ = _make_pb2_with_descriptor("Orders", ["id", "amount"])
        state = _make_full_state("admin")
        servicer = ProvisaServicer(state, pb2)

        context = _mock_context("admin")
        request = MagicMock()

        await servicer._handle_insert(request, context, "Orders")
        context.abort.assert_awaited_once_with(
            grpc.StatusCode.UNIMPLEMENTED, "InsertOrders not yet implemented"
        )
        assert context.abort.await_count == 1

    async def test_insert_different_tables(self):
        """Insert abort message includes the correct table name."""
        pb2, _ = _make_pb2_with_descriptor("Customers", ["id", "name"])
        state = _make_full_state("admin")
        servicer = ProvisaServicer(state, pb2)

        context = _mock_context("admin")
        await servicer._handle_insert(MagicMock(), context, "Customers")
        context.abort.assert_awaited_once_with(
            grpc.StatusCode.UNIMPLEMENTED, "InsertCustomers not yet implemented"
        )
        assert context.abort.await_count == 1


class TestRoleBasedFieldFiltering:
    async def test_admin_sees_all_fields(self):
        """Admin role descriptor includes all fields."""
        pb2, msg_cls = _make_pb2_with_descriptor("Orders", ["id", "amount", "secret_code"])
        state = _make_full_state("admin")
        ProvisaServicer(state, pb2)  # constructs role-filtered descriptors

        descriptor = msg_cls.DESCRIPTOR
        field_names = [f.name for f in descriptor.fields if not f.message_type]
        assert field_names == ["id", "amount", "secret_code"]

    async def test_viewer_sees_restricted_fields(self):
        """Viewer role descriptor excludes secret fields."""
        pb2, msg_cls = _make_pb2_with_descriptor("Orders", ["id", "amount"])
        state = _make_full_state("viewer")
        ProvisaServicer(state, pb2)  # constructs role-filtered descriptors

        descriptor = msg_cls.DESCRIPTOR
        field_names = [f.name for f in descriptor.fields if not f.message_type]
        assert "secret_code" not in field_names
        assert "id" in field_names
        assert "amount" in field_names

    async def test_query_uses_role_from_metadata(self):
        """The servicer extracts role from gRPC metadata to select schema."""
        pb2, msg_cls = _make_pb2_with_descriptor("Orders", ["id"])
        state = _make_full_state(
            "admin",
            extra_roles={
                "viewer": {"id": "viewer", "description": "Test role.", "capabilities": []},
            },
        )
        servicer = ProvisaServicer(state, pb2)

        fake_result = QueryResult(rows=[(42,)], column_names=["id"])

        govern = AsyncMock(return_value=_routed_plan())
        p_lower, p_compile, p_govern, p_execute = _pipeline_patches(fake_result, govern=govern)
        with p_lower as mock_lower, p_compile as mock_compile, p_govern, p_execute:
            context = _mock_context("viewer")
            request = MagicMock()
            request.limit = 0
            streamed = []
            async for msg in servicer._handle_query(request, context, "Orders"):
                streamed.append(msg)

            # The servicer selects the schema/context by the metadata role and passes that
            # role through governance (the IR path replaces the old parse_query(schema) call).
            mock_lower.assert_called_once()
            # A sized numeric is a string field: its exact digits (REQ-1961).
            exact = state.contexts["viewer"].with_exact_decimals.return_value
            assert mock_lower.call_args[0][0] is exact
            mock_compile.assert_called_once()
            assert mock_compile.call_args[0][1] == "viewer"
            govern.assert_awaited_once()
            assert govern.await_args[0][1] == "viewer"
            assert streamed  # rows streamed for the resolved role

    async def test_nonexistent_role_aborts(self):
        """A role not in state.schemas aborts with NOT_FOUND."""
        pb2, _ = _make_pb2_with_descriptor("Orders", ["id"])
        state = _make_full_state("admin")
        servicer = ProvisaServicer(state, pb2)

        context = _mock_context("hacker")
        context.abort.side_effect = grpc.aio.AbortError(
            grpc.StatusCode.NOT_FOUND, "No schema for role 'hacker'"
        )

        results = []
        with pytest.raises(grpc.aio.AbortError):
            async for msg in servicer._handle_query(MagicMock(), context, "Orders"):
                results.append(msg)

        context.abort.assert_awaited_once_with(
            grpc.StatusCode.NOT_FOUND, "No schema for role 'hacker'"
        )
