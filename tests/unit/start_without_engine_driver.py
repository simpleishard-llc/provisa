# Copyright (c) 2026 Kenneth Stott
# Canary: 6b1f0c83-9d27-4e5a-a4c8-71e2f5d90b36
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The process test_start_without_engine.py starts: a hosted deployment whose provisioned engine
never comes. It launches twice on one control plane, as a deployment does (the first launch lays
the plane out; by the second the sandbox org is ready and a platform administrator is owed a seat
in it), and prints what the second one did as one JSON line on its last line of output."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from typing import Any


async def _never(shard: str, *_args: Any, **_kwargs: Any) -> None:
    """The cluster takes the order for ``shard`` and no machine ever comes."""
    await asyncio.Event().wait()


async def _stopped(shard: str) -> dict:
    return {"shard": shard, "state": "starting", "ready_replicas": 0, "replicas": 1}


async def _ready_sandbox(state: Any) -> None:
    """What an earlier launch with an engine left: the sandbox org built, an administrator."""
    from provisa.api.sandbox_org import SANDBOX_ORG_ID, SANDBOX_ORG_NAME
    from provisa.core.schema_admin import orgs
    from provisa.core.schema_org import user_role_assignments
    from provisa.security.rights import PLATFORM_ADMIN_ROLE

    async with state.admin_db.acquire() as conn:
        await conn.execute_core(
            orgs.insert().values(
                id=SANDBOX_ORG_ID,
                name=SANDBOX_ORG_NAME,
                created_by=None,
                provisioning_state="ready",
                seeded_demo=False,
            )
        )
    async with state.platform_model_db.acquire() as conn:
        await conn.execute_core(
            user_role_assignments.insert().values(
                user_id="operator", role_id=PLATFORM_ADMIN_ROLE, domain_id="*"
            )
        )


# The launch left running at the end. Held here: a lifespan nothing holds is shut down when it is
# collected, and that stops what the whole process shares, its audit writer among it.
_running: list[Any] = []


async def _launch(then: Any, limit: float, *, stop: bool) -> dict:
    """One launch: how long its start took, or that it did not end within ``limit``. With ``stop``
    it is shut down again before this returns, as a launch is before the next one starts."""
    from provisa.api.app import create_app, state

    app = create_app()
    context = app.router.lifespan_context(app)
    _running.append(context)
    began = time.monotonic()
    try:
        await asyncio.wait_for(context.__aenter__(), limit)
    except TimeoutError:
        return {"started": False, "after_seconds": round(time.monotonic() - began)}
    outcome = {"started": True, **(await then(app, state) or {})}
    if stop:
        await context.__aexit__(None, None, None)
        _running.remove(context)
    return outcome


def _writes_audit_log(runtime: Any) -> bool:
    """Whether the thread that writes the audit log of ``runtime``'s org runs (REQ-1882)."""
    from provisa.audit.writer import audit_writer

    store = audit_writer()._stores.get(id(runtime.record_db))
    return store is not None and store.running()


async def _visit(app: Any, state: Any) -> dict:
    """The pages a visitor opens while the engine is away, and a query."""
    import httpx
    from sqlalchemy import select

    from provisa.api.sandbox_org import SANDBOX_ORG_ID
    from provisa.core.schema_admin import user_org_memberships
    from provisa.federation import engine_wake

    # Before any request: a request starts no thread of its own.
    writes_at_start = _writes_audit_log(state._default_runtime())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        health = (await client.get("/health")).status_code
        ready = 0
        for _ in range(120):
            ready = (await client.get("/ready")).status_code
            if ready == 200:  # noqa: PLR2004 - HTTP OK
                break
            await asyncio.sleep(0.5)
        pages = await client.post(
            "/admin/graphql", json={"query": "{ tables { id } sources { id } }"}
        )
        query = await client.post("/data/sql", json={"sql": "SELECT 1", "role": "org_admin"})
    async with state.admin_db.acquire() as conn:
        seats = await conn.execute_core(
            select(user_org_memberships.c.org_id).where(
                user_org_memberships.c.user_id == "operator"
            )
        )
    sandbox = state.org_registry.get(SANDBOX_ORG_ID)
    return {
        "health": health,
        "ready": ready,
        "pages": pages.status_code,
        "pages_errors": pages.json().get("errors"),
        "query": [query.status_code, query.json()],
        "writes_audit_log": writes_at_start,
        "sandbox_built": sandbox is not None,
        "sandbox_writes_audit_log": sandbox is not None and _writes_audit_log(sandbox),
        "sandbox_generation": None if sandbox is None else sandbox.engine_generation,
        "generation": engine_wake.generation(engine_wake.boot_shard()),
        "seats": [row[0] for row in seats.fetchall()],
        "waiting": sorted(name for name, _, _ in engine_wake._deferred_steps),
    }


async def _main() -> dict:
    from provisa.core import commerce
    from provisa.federation import k8s_provisioner as k8s

    k8s.ensure_shared_shard = _never
    k8s.shard_status = _stopped

    async def _first(_app: Any, state: Any) -> None:
        await _ready_sandbox(state)

    first = await _launch(_first, 120, stop=True)
    if not first["started"]:
        return {"first launch": first}
    commerce.enabled = lambda: True
    return await _launch(_visit, 120, stop=False)


if __name__ == "__main__":
    import os

    outcome = asyncio.run(_main())
    print("OUTCOME " + json.dumps(outcome), flush=True)
    sys.stdout.flush()
    # The launch is left running: what never comes is still being waited for in the background.
    os._exit(0)
