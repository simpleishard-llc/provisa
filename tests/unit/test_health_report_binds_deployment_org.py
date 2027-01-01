# Copyright (c) 2026 Kenneth Stott
# Canary: a323f145-683c-4a94-809d-7ed730906e9d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``GET /health`` asks for no org, so every per-org read it makes -- the state store probe and the
config stamps -- is bound to the deployment's own org by name (REQ-1266)."""

from __future__ import annotations

import asyncio

import pytest

from provisa.api import health_report as health_report_mod
from provisa.core import config_stamp
from provisa.core.database import bounded_connection
from provisa.core.request_context import current_org
from tests.deployment_state import DeploymentState


@pytest.fixture
def state(control_plane, monkeypatch):
    """A deployment outside a launch, each plane behind a pool of one connection."""
    monkeypatch.delenv("PROVISA_LAUNCH_ID", raising=False)
    monkeypatch.delenv("PROVISA_WORKERS", raising=False)
    engines = [control_plane.engine(pool_size=1, max_overflow=0) for _ in range(2)]
    return DeploymentState(*engines)


@pytest.mark.unbound
def test_a_healthy_report_reads_config_stamps_bound_to_the_deployment_org(state, monkeypatch):
    seen: list[str | None] = []
    bound = state._active_runtime

    def _runtime():
        seen.append(current_org.get(None))
        return bound()

    monkeypatch.setattr(state, "_active_runtime", _runtime)

    report = asyncio.run(health_report_mod.health_report(state))

    assert report["dependencies"]["postgres"] == "ok"
    assert report["warnings"] == []
    # The stamps are the deployment org's own, from its schema (the platform's are its own too).
    stored = asyncio.run(config_stamp.read(state.model_db))
    assert report["config"]["model"]["stored"] == stored[config_stamp.MODEL]
    assert seen == [state.org_id]
    assert current_org.get(None) is None


@pytest.mark.unbound
def test_a_busy_control_plane_is_reported_busy_at_once_never_healthy(state, monkeypatch):
    """REQ-1900: the probe answers fast and says why. A pool with no free connection is the
    dependency's state, ``busy``; the report is ``degraded``, and nothing that needs a connection
    is reported as read."""
    monkeypatch.setattr(health_report_mod, "_PROBE_WAIT_S", 0.05)

    with bounded_connection(state.tenant_engine), bounded_connection(state.platform_engine):
        report = asyncio.run(health_report_mod.health_report(state))

    assert report["status"] == "degraded"
    assert report["dependencies"]["postgres"] == "busy"
    assert report["config"] is None and report["nodes"] is None


def test_the_probe_bounds_every_checkout_it_makes():
    """Each checkout the report makes waits for a free connection only as long as the probe
    allows (database.checkout_wait), not the 30 s an ordinary request may wait."""
    from provisa.core import database

    with database.checkout_wait(0.2):
        assert database._checkout_wait() == 0.2
    assert database._checkout_wait() is None
