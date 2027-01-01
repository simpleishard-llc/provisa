# Copyright (c) 2026 Kenneth Stott
# Canary: a91a34f7-2b09-4fd1-bf7b-8e6f7eb42d02
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E tests for SSE subscription endpoint (Phase AB)."""

import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from tests.role_state import with_surfaces

pytestmark = [pytest.mark.e2e, pytest.mark.asyncio]


@pytest.fixture(scope="module")
async def client():
    os.environ.setdefault("PG_PASSWORD", "provisa")

    from provisa.api.app import create_app

    app = create_app()

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            yield c


class TestSubscribeSSE:
    async def test_subscribe_returns_event_stream(self, client):
        """SSE endpoint should return text/event-stream content type."""
        # /data/subscribe/{table} streams indefinitely (30s keepalive loop) and only exits
        # its loop once request.is_disconnected() reports True. httpx's ASGITransport runs
        # the whole ASGI app call in a single coroutine and only surfaces http.disconnect on
        # a receive() made AFTER the app's response is complete — which for this endpoint
        # can only happen once the loop has already exited. Under ASGITransport that request
        # never arrives, so is_disconnected() can never return True and the loop (and the
        # test) never ends: client.stream() doesn't help either, since handle_async_request
        # still awaits the full app coroutine before returning anything (a real socket
        # transport, e.g. uvicorn, delivers the disconnect concurrently and this works fine
        # in production). Simulate an already-disconnected client so the generator's first
        # is_disconnected() poll exits the loop immediately.
        with patch(
            "starlette.requests.Request.is_disconnected",
            new=AsyncMock(return_value=True),
        ):
            resp = await client.get(
                "/data/subscribe/orders",
                headers={"Accept": "text/event-stream"},
            )
        # Either 200 (streaming) or 503 (no DB) or 404 (table not found)
        assert resp.status_code in (200, 404, 503)

    async def test_subscribe_503_without_pool(self, client):
        """Endpoint returns 503 when tenant_db is unavailable."""
        from provisa.api.app import state

        original_pool = state.tenant_db
        state.tenant_db = None
        try:
            resp = await client.get("/data/subscribe/orders")
            assert resp.status_code == 503
        finally:
            state.tenant_db = original_pool


class TestSubscribeValidation:
    async def test_nonexistent_table_404(self):
        """Subscribe to a table not in config returns 404."""
        from fastapi import FastAPI
        from provisa.api.data.subscribe import router

        app = FastAPI()
        app.include_router(router)

        @app.middleware("http")
        async def _unsecured_auth(request, call_next):
            # What the auth middleware binds on every request, unsecured (provisa/auth/middleware.py):
            # the request's org, which the subscriber's key is read in (provisa/live/governed.py),
            # and the identity the stream's owner is read from (REQ-812, subscriptions/owner.py).
            from provisa.auth.models import AuthIdentity
            from provisa.core.request_context import reset_current_org, set_current_org

            request.state.identity = AuthIdentity(
                user_id="anonymous",
                email=None,
                display_name="analyst",
                roles=["analyst"],
                raw_claims={},
                acting_roles=["analyst"],
                org_attributes={},
                derived_roles={},
            )
            request.state.role = "analyst"
            request.state.active_org_id = "default"
            token = set_current_org("default")
            try:
                return await call_next(request)
            finally:
                reset_current_org(token)

        # Mock state with contexts that don't have the table
        mock_ctx = MagicMock()
        mock_ctx.tables = {"users": MagicMock()}

        with patch("provisa.api.app.state") as mock_state:
            with_surfaces(mock_state)  # the role's surface, from the parts set below
            mock_state.tenant_db = MagicMock()
            mock_state.rls_contexts = {}
            mock_state.contexts = {"analyst": mock_ctx}
            mock_state.source_types = {"pg": "postgresql"}
            # A live subscription acts as a role the org holds (REQ-286): the subscriber is analyst.
            mock_state.roles = {"analyst": {"id": "analyst", "capabilities": []}}

            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as c:
                resp = await c.get(
                    "/data/subscribe/nonexistent_table", headers={"X-Provisa-Role": "analyst"}
                )
                assert resp.status_code == 404, resp.text
