# Copyright (c) 2026 Kenneth Stott
# Canary: 34633a85-bab7-4d42-8dc4-03880ce735c3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006: an ordinary org created with the deployment's demo reaches the demo's own source
addresses in every one of its environments, whichever of their runtimes was built last.

What the demo declares is recorded per org when a runtime is built. A non-production environment's
build does not reload the demo's model (REQ-1942), and it dropped the org's record with it: from
then on the demo's sources were refused as private addresses, in production too.

Each test runs the real build down its real lane (build_on_its_lane) and stops it at the step after
the addresses are recorded."""

# Requirements: REQ-2006, REQ-1942

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from provisa.core.models import Source
from provisa.core.request_context import (
    reset_current_env,
    reset_current_org,
    set_current_env,
    set_current_org,
)
from provisa.security import sandbox_egress as egress

_ORG = "acme"


def _source(source_id: str, host: str) -> Source:
    return Source(
        id=source_id,
        type="postgresql",
        host=host,
        port=5432,
        database="demo",
        username="u",
        password="",
    )


_DEMO = _source("demo-pg", "10.1.2.3")


class _AddressesRecorded(Exception):
    """Stops a build once it has recorded what the org may reach."""


@pytest.fixture
def build(monkeypatch):
    """Build acme's runtime for an environment, on a deployment that holds many organizations."""
    from provisa.api import app
    from provisa.core import env_store, org_tier, secrets_providers

    seeded = {"demo": True}

    async def _flags(_org_id):
        return app.OrgLane(seeded["demo"], False, None, None, None, "", None)

    async def _env_row(_admin, _org_id, _env):
        return {"expires_at": None, "data_mode": "real", "mutation_handling": None}

    async def _no_region(_org_id, _env):
        return None

    async def _stop(_org_id):
        raise _AddressesRecorded

    monkeypatch.setattr(secrets_providers, "many_organisations", lambda: True)
    monkeypatch.setattr(app, "_read_org_flags", _flags)
    monkeypatch.setattr(app, "_region_lane_of", _no_region)
    monkeypatch.setattr(env_store, "get_env", _env_row)
    monkeypatch.setattr(org_tier, "read_org_tier", _stop)
    monkeypatch.setattr(app.state, "admin_db", object())
    monkeypatch.setattr(app.state, "seed_config", SimpleNamespace(sources=[_DEMO]))

    def _build(env: str, *, demo: bool = True) -> None:
        seeded["demo"] = demo
        with pytest.raises(_AddressesRecorded):
            asyncio.run(app.build_on_its_lane(_ORG, env))

    egress.forget(_ORG)
    yield _build
    egress.forget(_ORG)


def _connect(env: str, source: Source) -> object:
    """``source`` as a read in acme's ``env`` connects to it."""
    org_token = set_current_org(_ORG)
    env_token = set_current_env(env)
    try:
        return egress.pinned_source(source)
    finally:
        reset_current_env(env_token)
        reset_current_org(org_token)


@pytest.mark.parametrize(
    "built",
    [("prod", "dev"), ("dev", "prod"), ("dev",), ("prod", "dev", "qa")],
    ids="-then-".join,
)
def test_the_demos_sources_are_reached_whichever_environment_was_built_last(build, built):
    for env in built:
        build(env)
    for env in built:
        assert _connect(env, _DEMO) is _DEMO


@pytest.mark.parametrize("env", ["prod", "dev"])
@pytest.mark.parametrize(
    "source",
    [
        _source("mine", "10.1.2.3"),  # the org's own source, at the demo's address
        _source("demo-pg", "10.1.2.4"),  # the demo's source, pointed elsewhere
        _source("mine", "10.1.2.4"),
    ],
    ids=["own-at-demo-address", "demo-source-repointed", "own-elsewhere"],
)
def test_an_environments_build_allows_no_other_private_address(build, env, source):
    build("prod")
    build("dev")
    with pytest.raises(egress.PrivateDestinationRefused):
        _connect(env, source)


@pytest.mark.parametrize("env", ["prod", "dev"])
def test_an_org_created_without_the_demo_is_allowed_none_of_its_addresses(build, env):
    build(env, demo=False)
    with pytest.raises(egress.PrivateDestinationRefused):
        _connect(env, _DEMO)
