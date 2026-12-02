# Copyright (c) 2026 Kenneth Stott
# Canary: 4d7f2b9e-1c63-4a58-9e0d-b6a3f8c215e7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006, REQ-1913: the sandbox machine's supervisor starts whenever the tier starts, the
first of the tier on a control plane no process has laid out included, and reads the operator's
stored settings from that plane once it is up."""

# Requirements: REQ-2006, REQ-1913

from __future__ import annotations

import itertools
import os

import pytest
from sqlalchemy import inspect

from provisa import sandbox_supervisor
from provisa.core import deployment_settings
from provisa.core.database import create_engine_from_url
from provisa.core.sandbox_pg_budget import CHILD_POOL_FLOOR, child_connections
from tests.pg_control_plane import _admin

_serial = itertools.count()


@pytest.fixture
def empty_plane(embedded_postgres):
    """A platform control plane no process has laid out: an empty database."""
    name = f"sup_boot_{os.getpid()}_{next(_serial)}"
    _admin(embedded_postgres, f'CREATE DATABASE "{name}"')
    yield embedded_postgres.url(name)
    _admin(embedded_postgres, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture
def tier_env(empty_plane, tmp_path, monkeypatch):
    """The supervisor's environment, as the sandbox compose gives it, on ``empty_plane``; no demo
    published, so the templates' order starts no process."""
    from provisa.api import demo_templates

    monkeypatch.setattr(deployment_settings, "_db", None)
    monkeypatch.setattr(deployment_settings, "_held", None)
    monkeypatch.setattr(demo_templates, "published_demos", lambda: {})
    monkeypatch.setenv("PROVISA_CONFIG", str(tmp_path / "absent.yaml"))
    monkeypatch.setenv("PLATFORM_DATABASE_URL", empty_plane)
    monkeypatch.setenv("ORG_ID", "default")
    monkeypatch.setenv("PROVISA_SANDBOX_PORTS", "42100-42101")
    monkeypatch.setenv("PROVISA_SANDBOX_PGWIRE_PORTS", "42200-42231")  # a block per child port
    monkeypatch.setenv("PROVISA_SANDBOX_MAX_PROCESSES", "2")
    monkeypatch.setenv("PROVISA_SANDBOX_STARTS_AT_ONCE", "cpus")
    monkeypatch.setenv(
        "PROVISA_SANDBOX_PG_CONNECTIONS", str(2 * child_connections(CHILD_POOL_FLOOR))
    )
    monkeypatch.setenv("PROVISA_TELEMETRY_DIR", str(tmp_path / "telemetry"))
    monkeypatch.delenv("PROVISA_SANDBOX_TEMPLATE_BUILDS_AT_ONCE", raising=False)
    at_once: list[int] = []
    made = sandbox_supervisor.template_order

    def _recorded(supervisor, n):
        at_once.append(n)
        return made(supervisor, n)

    monkeypatch.setattr(sandbox_supervisor, "template_order", _recorded)
    return empty_plane, at_once


async def test_the_supervisor_starts_on_a_control_plane_no_process_has_laid_out(tier_env):
    """The run that failed: the supervisor, first of the tier, read its stored settings from a
    platform plane with no ``config_stamp`` table yet, and exited before serving."""
    url, at_once = tier_env
    app = sandbox_supervisor.deployment_app()
    async with app.router.lifespan_context(app):
        # Up: the plane is laid out as every process of the deployment lays it out, and the
        # setting read from it once it is.
        engine = create_engine_from_url(url, pool_size=1, max_overflow=0)
        try:
            assert {"config_stamp", "deployment_settings"} <= set(inspect(engine).get_table_names())
        finally:
            engine.dispose()
        assert at_once == [2]
