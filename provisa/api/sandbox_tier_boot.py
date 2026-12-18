# Copyright (c) 2026 Kenneth Stott
# Canary: 9c4e7a21-6b3d-4f58-8e1a-d2b0c7f53e96
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The sandbox tier's deployment boot, once, at its supervisor's start (REQ-2006, amended
2026-12-08): ``python -m provisa.api.sandbox_tier_boot``.

The sandbox machine's supervisor (provisa/sandbox_supervisor.py) runs this process to its end
before it serves or starts a child: the deployment's once-per-launch work (app.boot_sandbox_tier:
the default org's schema laid out, the built-in sources seeded, the org registry view rebuilt, the
configuration applied) done once for the tier, so none of its children -- a demo template's
process, a visitor sandbox's -- does it at its own start. It exits 0 once the work is done and
everything it opened is closed; a failure exits non-zero, and the supervisor does not start."""

# Requirements: REQ-2006

from __future__ import annotations

import asyncio
import functools
import logging
import uuid


async def boot() -> None:
    """The tier's deployment boot, bound to the deployment's org, then this process's stores
    closed."""
    from provisa.api import app as app_mod
    from provisa.api import build_after_answer
    from provisa.audit.writer import shutdown_audit_writer, start_audit_writer
    from provisa.core.config_loader import load_control_plane
    from provisa.core.config_location import config_path_str
    from provisa.core.connection_loop import shutdown_background
    from provisa.core.request_context import reset_current_org, set_current_org
    from provisa.federation.k8s_provisioner import provisioning_available

    if provisioning_available():
        # The boot would start an engine wake for its deployment org and leave it to a server
        # that is not there; the sandbox tier's engines are its children's in-process DuckDB.
        raise RuntimeError("The sandbox tier provisions no engine; this deployment does")
    log = logging.getLogger("uvicorn.error")
    # The app as a child's is made (main.py): its engine's configuration written, its telemetry
    # set up. It serves nothing here.
    app_mod.create_app()
    state = app_mod.state
    state.schema_boot_id = uuid.uuid4().hex
    plane = load_control_plane(config_path_str())
    state.org_id = plane.resolved_org_id()
    token = set_current_org(state.org_id)
    start_audit_writer()
    try:
        await app_mod.boot_sandbox_tier(log, plane.resolved_platform_url())
        # The boot build's after-answer pass (its derived writes) runs on a background worker:
        # finished before this process closes what it uses.
        pending = build_after_answer.draining(state.org_id)
        if pending is not None:
            await asyncio.wrap_future(pending)
        log.warning("startup phase %-20s applied for the sandbox tier", "once-per-launch")
    finally:
        await asyncio.to_thread(shutdown_audit_writer)
        await asyncio.to_thread(functools.partial(shutdown_background, reopen=False))
        app_mod._shutdown_otel()
        await _close(app_mod)
        reset_current_org(token)


async def _close(app_mod) -> None:
    """Close what the boot opened: its source pools, its control-plane handles and engines, its
    org folders (as the API's own shutdown closes them, app.lifespan)."""
    from provisa.core import model_change, org_files
    from provisa.federation.store_writer import dispose_shared_stores

    state = app_mod.state
    await state.source_pools.close_all()
    if state.tenant_db is not None:
        await state.tenant_db.close()
    state.federation_engine.close()
    dispose_shared_stores()
    if state.tenant_engine is not None:
        state.tenant_engine.dispose()
        state.tenant_engine = None
    if state.admin_db is not None:
        model_change.detach()
        await state.admin_db.close()
    await org_files.release_all()


def main() -> None:
    from provisa.observability.redaction_otel import install_on_every_handler

    logging.basicConfig(level=logging.WARNING)
    install_on_every_handler()  # REQ-2087: from the first line, before boot installs it again
    asyncio.run(boot())


if __name__ == "__main__":
    main()
