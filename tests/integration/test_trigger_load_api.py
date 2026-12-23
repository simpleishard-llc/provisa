# Copyright (c) 2026 Kenneth Stott
# Canary: 8f4a2d6c-3e91-4b57-a0c8-1d7e5b9f2c34
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Two triggers run, and the admin load view reads them back ranked (REQ-2054, amended
2026-12-16, TRIGGER LOAD).

The running app against its live control plane: two webhook triggers in the deployment org's
model, each posting to a local endpoint -- one answering after 600 ms, one at once -- run through
``run_trigger`` as a firing runs them. Each run is kept in the org's state store; ``triggerLoad``
over the admin GraphQL API ranks the slow trigger first by total time, and a third firing of the
fast one, due seconds before it started, is listed as a run that waited.
"""

# Requirements: REQ-2054

from __future__ import annotations

import os
import threading
import time
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]

_SLOW, _FAST = "load-slow", "load-fast"


class _Hook(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802 - http.server's name
        self.rfile.read(int(self.headers["Content-Length"]))
        if self.path == "/slow":
            time.sleep(0.6)
        self.send_response(200)
        self.end_headers()

    def log_message(self, *_args) -> None:
        return


@pytest.fixture(scope="module")
def hooks():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Hook)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def app_state():
    os.environ.setdefault("PG_PASSWORD", "provisa")
    from provisa.api.app import create_app, state

    app = create_app()
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield state, client


async def _in_deployment_org(state, work):
    """``work`` as a request to the deployment org: bound to it, in the model change the request
    opens."""
    from provisa.core import model_change
    from provisa.core.request_context import reset_current_org, set_current_org

    token = set_current_org(state.org_id)
    try:
        async with model_change.scope("test request to the deployment org"):
            return await work()
    finally:
        reset_current_org(token)


async def _clear(state) -> None:
    from sqlalchemy import delete

    from provisa.core.repositories import scheduled_trigger as trigger_repo
    from provisa.core.schema_org import trigger_run_log

    async def _work():
        async with state.model_db.acquire() as conn:
            for trigger_id in (_SLOW, _FAST):
                await trigger_repo.delete_one(conn, trigger_id)
        async with state.tenant_db.acquire() as conn:
            await conn.execute_core(
                delete(trigger_run_log).where(trigger_run_log.c.trigger_id.in_((_SLOW, _FAST)))
            )

    await _in_deployment_org(state, _work)


async def test_two_triggers_run_and_the_load_view_reads_them_back_ranked(app_state, hooks):
    from provisa.core.models import ScheduledTrigger
    from provisa.core.repositories import scheduled_trigger as trigger_repo
    from provisa.scheduler.trigger_runs import run_trigger

    state, client = app_state
    await _clear(state)
    try:
        triggers = {
            _SLOW: ScheduledTrigger(id=_SLOW, cron="0 3 * * *", url=f"{hooks}/slow"),
            _FAST: ScheduledTrigger(id=_FAST, cron="0 4 * * *", url=f"{hooks}/fast"),
        }

        async def _create():
            async with state.model_db.acquire() as conn:
                for trigger in triggers.values():
                    await trigger_repo.create(conn, trigger)
                return {r["id"]: r for r in await trigger_repo.list_all(conn)}

        rows = await _in_deployment_org(state, _create)
        org = state.org_id
        # Each due as it is run: one due when the slow one began would have waited for it.
        assert await run_trigger(
            rows[_SLOW], org, given={}, fired_by=None, due_at=datetime.now(UTC)
        ) == ("succeeded")
        assert await run_trigger(
            rows[_FAST], org, given={}, fired_by=None, due_at=datetime.now(UTC)
        ) == ("succeeded")
        late = datetime.now(UTC) - timedelta(seconds=5)
        assert await run_trigger(rows[_FAST], org, given={}, fired_by=None, due_at=late) == (
            "succeeded"
        )

        resp = await client.post(
            "/admin/graphql",
            json={
                "query": '{ triggerLoad(windowHours: 1, rankBy: "time") { windowHours rankBy '
                "topTriggers { triggerId ownerKind ownerId runs skipped failed totalMs cpuMs } "
                "topOwners { triggerId ownerKind ownerId runs totalMs } "
                "waited { triggerId waitMs outcome } skipped { triggerId } "
                "overlapped { triggerId } } }"
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert "errors" not in body, body["errors"]
        view = body["data"]["triggerLoad"]
        mine = [t for t in view["topTriggers"] if t["triggerId"] in (_SLOW, _FAST)]
        assert [t["triggerId"] for t in mine] == [_SLOW, _FAST]  # ranked by total time
        slow, fast = mine
        assert (slow["runs"], fast["runs"]) == (1, 2)
        assert slow["totalMs"] >= 600.0 > fast["totalMs"]
        assert all((t["ownerKind"], t["ownerId"], t["failed"]) == ("hand", None, 0) for t in mine)
        hand = [o for o in view["topOwners"] if o["ownerKind"] == "hand"]
        assert hand and hand[0]["runs"] >= 3 and hand[0]["totalMs"] >= slow["totalMs"]
        waited = [r for r in view["waited"] if r["triggerId"] in (_SLOW, _FAST)]
        assert [(r["triggerId"], r["outcome"]) for r in waited] == [(_FAST, "succeeded")]
        assert waited[0]["waitMs"] >= 5000.0
        assert not [
            r for r in view["skipped"] + view["overlapped"] if r["triggerId"] in (_SLOW, _FAST)
        ]
    finally:
        await _clear(state)
