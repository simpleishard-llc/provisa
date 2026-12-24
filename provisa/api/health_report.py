# Copyright (c) 2026 Kenneth Stott
# Canary: 8a4e1c97-3f52-4b6d-9e08-d7c1a2f5b340
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a worker reports about its own health — the report ``GET /health`` answers with, for the
surfaces that are not HTTP (Arrow Flight's ``healthcheck`` action).

The shape is ``/health``'s: ``status``, the ``dependencies`` it reaches (``postgres``), the
launch's ``workers`` roll call (ready / expected, REQ-1900) and the ``config`` stamps this worker
has loaded beside the ones stored (REQ-1914), and the deployment's standing ``warnings`` (REQ-2291:
the single platform administrator; REQ-2410: this worker's audit store not taking records).

The probe answers fast and says why: each control-plane read it makes waits for a free
connection only ``_PROBE_WAIT_S`` (:func:`provisa.core.database.checkout_wait`). A pool with
none free is the dependency's state, ``busy``; any dependency not ``ok`` makes the report
``degraded``, and what needed a connection is reported as not read (None), never as read."""

# Requirements: REQ-1900, REQ-1914, REQ-2291, REQ-2410

from __future__ import annotations

import asyncio
from typing import Any

from sqlalchemy.exc import SQLAlchemyError

from provisa.audit.alerts import audit_warnings
from provisa.core.database import PoolBusy, checkout_wait

#: How long each control-plane read of the probe waits for a free connection.
_PROBE_WAIT_S = 1.0


async def health_report(state: Any) -> dict[str, Any]:
    """The health of the worker answering, in the shape of ``GET /health``."""
    from provisa.core.request_context import reset_current_org, set_current_org

    # The probe asks for no org (it needs no credential): what it reports -- the state store and
    # the config stamps -- are the deployment's own org's, so the whole report is bound to that
    # org by name rather than reached through an unbound read (REQ-1266).
    token = set_current_org(state.org_id)
    try:
        with checkout_wait(_PROBE_WAIT_S):
            return await _deployment_health(state)
    finally:
        reset_current_org(token)


async def _deployment_health(state: Any) -> dict[str, Any]:
    pg_status = "unavailable"
    tenant_db = state.tenant_db
    if tenant_db is not None:
        try:
            async with tenant_db.acquire() as conn:
                await conn.fetchval("SELECT 1")
            pg_status = "ok"
        except PoolBusy:
            pg_status = "busy"
        except (SQLAlchemyError, OSError, asyncio.TimeoutError):
            # The control plane cannot be reached: that IS the report, as on /health.
            pg_status = "unavailable"
    from provisa.core.boot_lock import expected_workers, launch_id, ready_worker_count

    launch = launch_id()
    if launch is None:
        ready: int | None = 1
    else:
        assert state.admin_db is not None
        ready = await _read(lambda: ready_worker_count(state.admin_db, launch))
    from provisa.api.model_reload import health as config_health
    from provisa.core.platform_state import nodes as cluster_nodes

    assert state.platform_state_db is not None  # brought up with the control planes at boot
    config = await _read(config_health) if pg_status == "ok" else None
    # REQ-1916: the nodes now in the cluster, each with its mode (and region, when the platform
    # declares regions), so an operator sees whether any node does coordinator work.
    nodes = await _read(lambda: cluster_nodes.live(state.platform_state_db))
    warnings = await _read(lambda: deployment_warnings(state)) if pg_status == "ok" else None
    # REQ-2410: this worker's own, so said while the control plane, which it reports on, is down.
    audit = audit_warnings()
    busy = (
        ready is None
        or (pg_status == "ok" and (config is None or warnings is None))
        or nodes is None
    )
    if busy and pg_status == "ok":
        pg_status = "busy"
    return {
        "status": "ok" if pg_status == "ok" else "degraded",
        "dependencies": {"postgres": pg_status},
        "workers": {"ready": ready, "expected": expected_workers()},
        "config": config,
        "nodes": None if nodes is None else [_node_view(n) for n in nodes],
        # None: the deployment's could not be read and there is nothing else to say.
        "warnings": [*audit, *(warnings or [])] if audit else warnings,
    }


async def deployment_warnings(state: Any) -> list[dict[str, str]]:
    """The deployment's standing warnings, each a ``code`` and its ``message``: while exactly one
    platform_admin exists, the single-administrator warning (REQ-1299, REQ-2291). The admin
    overview shows what this lists."""
    from provisa.core.platform_admins import single_platform_admin_warning

    assert state.admin_db is not None
    platform_db = state.platform_model_db
    assert platform_db is not None, "the deployment org's model store holds the platform grants"
    warning = await single_platform_admin_warning(state.admin_db, platform_db)
    return [] if warning is None else [warning]


async def _read(read: Any) -> Any:
    """``read()``'s answer, or None when the control plane had no connection free for it."""
    try:
        return await read()
    except PoolBusy:
        return None


def _node_view(node: dict[str, Any]) -> dict[str, Any]:
    """A node as the health report shows it: timestamps as ISO text."""
    return {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in node.items()}
