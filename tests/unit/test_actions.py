# Copyright (c) 2026 Kenneth Stott
# Canary: 7c3a2f1e-8b4d-4e9a-b6c5-3d0f7e2a1b8c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Unit tests for the Actions feature — tracked DB functions and webhooks
exposed as GraphQL mutations (REQ-205 through REQ-211).

Covers pure logic with no real DB or HTTP connections:
- Function SQL generation
- Webhook mutation field generation
- Webhook HTTP dispatch (mocked httpx)
- Role visibility gating on functions and webhooks
- Inline and table-backed return types
- Webhook response mapping
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from graphql import GraphQLObjectType, GraphQLString, GraphQLField

from provisa.compiler.function_gen import (
    build_function_mutations,
    build_function_sql,
)
from provisa.core.models import Function, FunctionArgument, InlineType, Webhook
from provisa.webhooks.executor import execute_webhook, map_response_to_return_type


# ---------------------------------------------------------------------------
# DB Function: SQL generation
# ---------------------------------------------------------------------------


class TestFunctionSQLGeneration:
    def test_build_function_sql_no_args(self):
        """Function with no args produces SELECT * FROM schema.func()."""
        func = Function(
            name="doAction",
            source_id="pg",
            schema="public",
            function_name="do_action",
            returns="pg.public.orders",
        )
        sql, params = build_function_sql(func, [])
        assert 'public"."do_action"()' in sql or "do_action()" in sql
        assert params == []

    def test_build_function_sql_with_args(self):
        """Function with args produces parameterised placeholders."""
        func = Function(
            name="doAction",
            source_id="pg",
            schema="public",
            function_name="do_action",
            returns="pg.public.orders",
            arguments=[
                FunctionArgument(name="p_region", type="String"),
                FunctionArgument(name="p_limit", type="Int"),
            ],
        )
        sql, params = build_function_sql(func, ["us-east", 5])
        assert "us-east" in params or "$1" in sql
        assert 5 in params or "$2" in sql
        assert len(params) == 2

    def test_build_function_sql_special_schema(self):
        """Non-public schema is correctly quoted in generated SQL."""
        func = Function(
            name="myFunc",
            source_id="pg",
            schema="analytics",
            function_name="compute_segment",
            returns="pg.analytics.customer_segments",
        )
        sql, _ = build_function_sql(func, [])
        assert "analytics" in sql
        assert "compute_segment" in sql


# ---------------------------------------------------------------------------
# GraphQL mutation field generation
# ---------------------------------------------------------------------------


class TestFunctionMutationGeneration:
    def _make_return_type(self) -> GraphQLObjectType:
        return GraphQLObjectType(
            "Order",
            lambda: {"id": GraphQLField(GraphQLString), "region": GraphQLField(GraphQLString)},
        )

    def test_function_produces_mutation_field(self):
        """build_function_mutations includes a field for each tracked function."""
        func = Function(
            name="doAction",
            source_id="pg",
            schema="public",
            function_name="do_action",
            returns="pg.public.orders",
            arguments=[FunctionArgument(name="p_id", type="Int")],
        )
        table_types = {"pg.public.orders": self._make_return_type()}
        fields = build_function_mutations([func], [], table_types)
        assert "doAction" in fields
        assert fields["doAction"].description == "Call DB function do_action"

    def test_function_return_type_is_list(self):
        """Function mutation return type is a list of the table type."""
        func = Function(
            name="doAction",
            source_id="pg",
            schema="public",
            function_name="do_action",
            returns="pg.public.orders",
        )
        table_types = {"pg.public.orders": self._make_return_type()}
        fields = build_function_mutations([func], [], table_types)
        assert hasattr(fields["doAction"].type, "of_type"), "Should be a list type"

    def test_function_args_included_in_field(self):
        """Function arguments appear in the generated mutation field args."""
        func = Function(
            name="doAction",
            source_id="pg",
            schema="public",
            function_name="do_action",
            returns="pg.public.orders",
            arguments=[
                FunctionArgument(name="p_region", type="String"),
                FunctionArgument(name="p_limit", type="Int"),
            ],
        )
        table_types = {"pg.public.orders": self._make_return_type()}
        fields = build_function_mutations([func], [], table_types)
        args = fields["doAction"].args
        assert "p_region" in args
        assert "p_limit" in args

    def test_function_hidden_from_non_visible_role(self):
        """Function with visible_to set is excluded for roles not in the list."""
        func = Function(
            name="adminAction",
            source_id="pg",
            schema="public",
            function_name="admin_action",
            returns="pg.public.orders",
            visible_to=["admin"],
        )
        table_types = {"pg.public.orders": self._make_return_type()}
        fields = build_function_mutations([func], [], table_types, role_id="analyst")
        assert "adminAction" not in fields

    def test_function_visible_to_correct_role(self):
        """Function with visible_to is included for matching role."""
        func = Function(
            name="adminAction",
            source_id="pg",
            schema="public",
            function_name="admin_action",
            returns="pg.public.orders",
            visible_to=["admin"],
        )
        table_types = {"pg.public.orders": self._make_return_type()}
        fields = build_function_mutations([func], [], table_types, role_id="admin")
        assert "adminAction" in fields

    def test_function_skipped_when_return_type_missing(self):
        """Function is skipped if its return table type is not registered."""
        func = Function(
            name="orphanAction",
            source_id="pg",
            schema="public",
            function_name="orphan",
            returns="pg.public.nonexistent",
        )
        fields = build_function_mutations([func], [], {})
        assert "orphanAction" not in fields

    def test_unknown_arg_type_raises(self):
        """FunctionArgument with unknown type raises ValueError."""
        func = Function(
            name="badAction",
            source_id="pg",
            schema="public",
            function_name="bad",
            returns="pg.public.orders",
            arguments=[FunctionArgument(name="x", type="UUID")],
        )
        table_types = {"pg.public.orders": self._make_return_type()}
        with pytest.raises(ValueError, match="Unknown argument type"):
            build_function_mutations([func], [], table_types)


# ---------------------------------------------------------------------------
# Webhooks: mutation field generation
# ---------------------------------------------------------------------------


class TestWebhookMutationGeneration:
    def _make_return_type(self) -> GraphQLObjectType:
        return GraphQLObjectType(
            "Order",
            lambda: {"id": GraphQLField(GraphQLString)},
        )

    def test_webhook_produces_mutation_field(self):
        """build_function_mutations includes a field for each webhook."""
        wh = Webhook(
            name="notifyShipping",
            url="https://example.com/notify",
            method="POST",
            inline_return_type=[InlineType(name="status", type="String")],
        )
        fields = build_function_mutations([], [wh], {})
        assert "notifyShipping" in fields
        assert "notify" in fields["notifyShipping"].description.lower()

    def test_webhook_inline_return_type(self):
        """Webhook with inline_return_type uses an auto-generated object type."""
        wh = Webhook(
            name="syncAction",
            url="https://example.com/sync",
            inline_return_type=[
                InlineType(name="ok", type="Boolean"),
                InlineType(name="message", type="String"),
            ],
        )
        fields = build_function_mutations([], [wh], {})
        assert "syncAction" in fields
        rt = fields["syncAction"].type
        assert isinstance(rt, GraphQLObjectType) or hasattr(rt, "of_type")

    def test_webhook_table_backed_return_type(self):
        """Webhook with returns= referencing a registered table uses that type."""
        wh = Webhook(
            name="refreshCache",
            url="https://example.com/cache",
            returns="pg.public.orders",
        )
        table_types = {"pg.public.orders": self._make_return_type()}
        fields = build_function_mutations([], [wh], table_types)
        assert "refreshCache" in fields

    def test_webhook_hidden_from_non_visible_role(self):
        """Webhook with visible_to excludes non-matching roles."""
        wh = Webhook(
            name="secretHook",
            url="https://example.com/secret",
            visible_to=["admin"],
        )
        fields = build_function_mutations([], [wh], {}, role_id="analyst")
        assert "secretHook" not in fields

    def test_webhook_falls_back_to_json_scalar(self):
        """Webhook with no return type or inline_return_type uses JSON scalar."""
        from provisa.compiler.type_map import JSONScalar

        wh = Webhook(name="fireAndForget", url="https://example.com/fire")
        fields = build_function_mutations([], [wh], {})
        assert "fireAndForget" in fields
        assert fields["fireAndForget"].type is JSONScalar


# ---------------------------------------------------------------------------
# Webhooks: HTTP execution (mocked)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio(loop_scope="session")
class TestWebhookExecution:
    async def test_webhook_executes_post_request(self):
        """execute_webhook sends an HTTP POST with arguments as JSON body."""
        wh = Webhook(
            name="testHook",
            url="https://example.com/hook",
            method="POST",
            timeout_ms=5000,
        )
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"ok": True}
        mock_response.headers = {"content-type": "application/json"}
        mock_response.raise_for_status = MagicMock()

        with patch("provisa.webhooks.executor.httpx.AsyncClient") as mock_client_cls:
            mock_client = AsyncMock()
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client.request = AsyncMock(return_value=mock_response)
            mock_client_cls.return_value = mock_client

            result = await execute_webhook(wh, {"order_id": 42})

        assert result.status_code == 200
        assert result.data == {"ok": True}
        call_kwargs = mock_client.request.call_args
        assert call_kwargs.kwargs["json"] == {"order_id": 42}
        assert call_kwargs.kwargs["method"] == "POST"

    async def test_webhook_timeout_configured(self):
        """execute_webhook applies timeout from webhook config."""
        wh = Webhook(
            name="slowHook",
            url="https://example.com/slow",
            timeout_ms=2000,
        )
        captured_timeout = {}

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {}
        mock_response.headers = {}
        mock_response.raise_for_status = MagicMock()

        with patch("provisa.webhooks.executor.httpx.AsyncClient") as mock_client_cls:

            def capture_timeout(timeout=None, **_client_options):
                captured_timeout["value"] = timeout
                mock_client = AsyncMock()
                mock_client.__aenter__ = AsyncMock(return_value=mock_client)
                mock_client.__aexit__ = AsyncMock(return_value=False)
                mock_client.request = AsyncMock(return_value=mock_response)
                return mock_client

            mock_client_cls.side_effect = capture_timeout

            await execute_webhook(wh, {})

        import httpx as _httpx

        assert isinstance(captured_timeout.get("value"), _httpx.Timeout)

    async def test_webhook_http_error_propagates(self):
        """execute_webhook raises httpx.HTTPStatusError on 4xx/5xx."""
        import httpx as _httpx

        wh = Webhook(name="errHook", url="https://example.com/err")

        mock_response = MagicMock()
        mock_response.status_code = 500
        mock_response.raise_for_status.side_effect = _httpx.HTTPStatusError(
            "500", request=MagicMock(), response=mock_response
        )

        with patch("provisa.webhooks.executor.httpx.AsyncClient") as mock_client_cls:
            mock_client = AsyncMock()
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client.request = AsyncMock(return_value=mock_response)
            mock_client_cls.return_value = mock_client

            with pytest.raises(_httpx.HTTPStatusError):
                await execute_webhook(wh, {})

    async def test_webhook_get_method(self):
        """execute_webhook supports GET method."""
        wh = Webhook(name="getHook", url="https://example.com/get", method="GET")
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = []
        mock_response.headers = {}
        mock_response.raise_for_status = MagicMock()

        with patch("provisa.webhooks.executor.httpx.AsyncClient") as mock_client_cls:
            mock_client = AsyncMock()
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client.request = AsyncMock(return_value=mock_response)
            mock_client_cls.return_value = mock_client

            result = await execute_webhook(wh, {"q": "test"})

        call_kwargs = mock_client.request.call_args
        assert call_kwargs.kwargs["method"] == "GET"
        assert result.status_code == 200


# ---------------------------------------------------------------------------
# Webhook response mapping
# ---------------------------------------------------------------------------


class TestWebhookResponseMapping:
    def test_map_dict_filters_to_inline_fields(self):
        """Dict response is filtered to only include declared inline fields."""
        data = {"id": 1, "region": "us", "internal": "secret"}
        inline = [{"name": "id", "type": "Int"}, {"name": "region", "type": "String"}]
        result = map_response_to_return_type(data, inline)
        assert result == {"id": 1, "region": "us"}
        assert "internal" not in result

    def test_map_list_filters_each_element(self):
        """List response maps each dict element through the inline field filter."""
        data = [
            {"id": 1, "region": "us", "extra": "x"},
            {"id": 2, "region": "eu", "extra": "y"},
        ]
        inline = [{"name": "id", "type": "Int"}, {"name": "region", "type": "String"}]
        result = map_response_to_return_type(data, inline)
        assert len(result) == 2
        assert all("extra" not in item for item in result)
        assert result[0] == {"id": 1, "region": "us"}

    def test_map_no_inline_fields_returns_raw(self):
        """Without inline_fields, raw response is returned unchanged."""
        data = {"any": "thing"}
        result = map_response_to_return_type(data, None)
        assert result == {"any": "thing"}

    def test_map_scalar_response_returned_as_is(self):
        """Non-dict, non-list response is returned unchanged."""
        result = map_response_to_return_type("ok", [{"name": "status", "type": "String"}])
        assert result == "ok"

    def test_map_non_dict_list_items_skipped(self):
        """List items that are not dicts are skipped in mapping."""
        data = [{"id": 1}, "not-a-dict", 42]
        inline = [{"name": "id", "type": "Int"}]
        result = map_response_to_return_type(data, inline)
        assert result == [{"id": 1}]


# ---------------------------------------------------------------------------
# REQ-209: webhook steward-approval gate via the creation_requests queue
# ---------------------------------------------------------------------------


class _FakeConn:
    """A store with no webhook in it yet: every read finds nothing, every upsert is recorded."""

    def __init__(self):
        self.upserts: list[tuple] = []

    async def execute_core(self, _statement):
        return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])

    @asynccontextmanager
    async def transaction(self):
        yield

    async def upsert(
        self, table, values, *, index_elements=None, update_columns=None, set_extra=None
    ):
        self.upserts.append((table, values))
        return None


class _FakePool:
    def __init__(self, conn):
        self._conn = conn

    def acquire(self):
        conn = self._conn

        class _Ctx:
            async def __aenter__(self):
                return conn

            async def __aexit__(self, *a):
                return False

        return _Ctx()


class TestTrackedLoadParsing:
    """REQ-209/042: JSON list-columns loaded via raw fetch must be json.loads-ed, not list()-ed —
    otherwise a role-restricted command's visible_to becomes a char list and it vanishes from the
    schema for every role."""

    def test_json_list_parses_json_string_not_chars(self):
        from provisa.api.app_loaders import _json_list

        # the bug: list('["admin"]') == ['[','"','a',...]; must decode to ['admin']
        assert _json_list('["admin"]') == ["admin"]

    def test_json_list_passes_through_list(self):
        from provisa.api.app_loaders import _json_list

        assert _json_list(["admin", "steward"]) == ["admin", "steward"]

    def test_json_list_none_is_empty(self):
        from provisa.api.app_loaders import _json_list

        assert _json_list(None) == []

    def test_json_list_restricted_webhook_stays_visible(self):
        """A webhook whose visible_to arrives as a JSON string is still matched by its role."""
        from provisa.api.app_loaders import _json_list

        role_id = "admin"
        visible_to = _json_list('["admin"]')
        # the exposure filter in actions_schema: `role_id not in visible_to` must be False
        assert role_id in visible_to


class TestWebhookApprovalGate:
    @pytest.mark.asyncio(loop_scope="session")
    async def test_create_webhook_enqueues_approval_request(self, monkeypatch):
        from provisa.api.admin.actions_router import WebhookInput, create_webhook
        from tests.unit.gate_identity import grant

        conn = _FakeConn()
        fake_state = MagicMock()
        fake_state.tenant_db = _FakePool(conn)
        fake_state.model_db = fake_state.tenant_db
        _, request = grant(monkeypatch, "table_registration", state=fake_state)

        with (
            patch("provisa.api.app.state", fake_state),
            patch("provisa.api.app._rebuild_schemas", new=AsyncMock()) as rebuild,
            patch(
                "provisa.api.admin.request_queue.raise_request",
                new=AsyncMock(return_value=42),
            ) as cr_create,
        ):
            result = await create_webhook(
                # REQ-2006: a held org's webhook names a public address (an IP literal: no DNS).
                request,
                WebhookInput(name="notify", url="http://93.184.216.34/notify", domainId="ops"),
            )

        # webhook registered unapproved (exposure gated until the request is executed)
        assert result["approved"] is False
        assert result["creationRequestId"] == 42
        # a webhook request was enqueued for this webhook; the server sets the right that
        # decides it by its type (REQ-1327(5)), so none is passed
        cr_create.assert_awaited_once()
        cr_args = cr_create.await_args.args
        assert cr_args[1] == "webhook"
        assert cr_args[2] == {"name": "notify"}
        rebuild.assert_awaited_once()

    @pytest.mark.asyncio(loop_scope="session")
    async def test_list_actions_reports_webhook_approval(self, monkeypatch):
        """list_actions surfaces the REQ-209 exposure gate as an `approved` flag per webhook."""
        from provisa.api.admin import actions_router

        wh_row = {
            "name": "add_pet",
            "url": "http://x/pet",
            "method": "POST",
            "timeout_ms": 5000,
            "returns": None,
            "inline_return_type": [],
            "arguments": [],
            "visible_to": ["admin"],
            "domain_id": "pet-store",
            "description": None,
            "kind": "mutation",
            "requires_approval": False,  # REQ-209: the stored row carries the column
        }

        class _Conn:
            def __init__(self):
                self._calls = 0

            async def execute_core(self, _stmt):
                self._calls += 1
                result = MagicMock()
                # One webhook; no function, no data product, and no command called yet.
                read = {t.name for t in _stmt.get_final_froms()}
                rows = [MagicMock(_mapping=wh_row)] if "tracked_webhooks" in read else []
                result.fetchall.return_value = rows
                return result

        conn = _Conn()
        fake_state = MagicMock()
        fake_state.tenant_db = _FakePool(conn)
        fake_state.model_db = fake_state.tenant_db
        from tests.unit.gate_identity import grant

        _, request = grant(monkeypatch, "table_registration", state=fake_state)

        with (
            patch("provisa.api.app.state", fake_state),
            patch(
                "provisa.core.repositories.creation_request.latest_status",
                new=AsyncMock(return_value="pending"),
            ),
        ):
            result = await actions_router.list_actions(request)

        assert result["webhooks"][0]["name"] == "add_pet"
        assert result["webhooks"][0]["approved"] is False
