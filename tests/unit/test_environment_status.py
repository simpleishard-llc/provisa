# Copyright (c) 2026 Kenneth Stott
# Canary: e247818c-be1c-4061-b5f3-59e136a3be8d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2299: an environment whose model is present and whose sources are all unbound is reported
present and inert, distinct from absent and from ready."""

# Requirements: REQ-2299

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import insert, text, update

from provisa.api.admin import environment_data_router, environments_router
from provisa.core import env_data
from provisa.core.env_data import _table
from provisa.core.environments import org_schema
from provisa.core.schema_admin import environments, orgs

pytestmark = pytest.mark.asyncio

ORG = "acme"
#: The guards are replaced in these tests, so the request is never read.
_REQUEST: Any = SimpleNamespace()


@pytest.fixture
async def org(control_plane, monkeypatch):
    """Org ``acme``: prod with one of its two sources bound, ``dev`` holding the same model with
    none bound, ``empty`` with a schema and only a built-in and a retired source, and ``making``,
    registered before its schema is there."""
    plane = control_plane.platform
    async with plane.acquire() as conn:
        await conn.execute_core(insert(orgs).values(id=ORG, name=ORG))
        for name in ("prod", "dev", "empty", "making"):
            child = {} if name == "prod" else {"parent": "prod", "data_mode": "unbound"}
            await conn.execute_core(insert(environments).values(org_id=ORG, name=name, **child))
        for name, rows in {
            "prod": [("crm", "own", False), ("erp", "unbound", False)],
            "dev": [("crm", "unbound", False), ("erp", "unbound", False)],
            "empty": [("old", "own", True)],
        }.items():
            schema = org_schema(ORG, name)
            await conn.execute_core(text(f'CREATE SCHEMA "{schema}"'))
            await conn.execute_core(
                text(f'CREATE TABLE "{schema}".sources (LIKE org_default.sources INCLUDING ALL)')
            )
            for sid, binding, retired in [("provisa-admin", "own", False), *rows]:
                await conn.execute_core(
                    insert(_table("sources", schema)).values(
                        id=sid, type="postgresql", binding=binding, retired=retired
                    )
                )

    async def _allowed(request, org_id, *rights):
        return "alice"

    async def _not_pinned(request, org_id):
        return None

    monkeypatch.setattr(environments_router, "_admin_pool", lambda: plane)
    monkeypatch.setattr(environments_router, "_pool", lambda: plane)
    monkeypatch.setattr(environments_router, "_member", _allowed)
    monkeypatch.setattr(environments_router, "_pinned_env", _not_pinned)
    return plane


async def _listed() -> dict[str, tuple[str, int, int]]:
    answer = await environments_router.list_environments(_REQUEST, ORG)
    return {
        e["name"]: (e["status"], e["source_count"], e["unbound_source_count"])
        for e in answer["environments"]
    }


async def test_a_model_with_no_bound_source_is_present_and_inert(org):
    listed = await _listed()
    assert listed["dev"] == ("inert", 2, 2)
    assert listed["prod"] == ("ready", 2, 1)


async def test_an_environment_holding_no_source_of_its_own_is_absent(org):
    # A built-in source is the platform's and a retired one is gone: neither is the model's.
    assert (await _listed())["empty"] == ("absent", 0, 0)


async def test_an_environment_registered_before_its_schema_exists_is_absent(org):
    assert (await _listed())["making"] == ("absent", 0, 0)


@pytest.mark.parametrize("binding", ["own", "copied", "synthetic"])
async def test_binding_one_source_makes_it_ready(org, binding):
    sources = _table("sources", org_schema(ORG, "dev"))
    async with org.acquire() as conn:
        await conn.execute_core(
            update(sources).where(sources.c.id == "crm").values(binding=binding)
        )
    assert (await _listed())["dev"] == ("ready", 2, 1)


async def test_the_detail_says_the_same_as_the_listing(org, monkeypatch):
    """Over the bindings the detail lists; the rest of the detail is stood in for."""

    async def _nothing(*args, **kwargs):
        return []

    for name in ("_member", "_confined"):
        monkeypatch.setattr(environment_data_router, name, _nothing)
    monkeypatch.setattr(environment_data_router, "_pool", lambda: org)
    monkeypatch.setattr(environment_data_router, "kept_counts", _nothing)
    for name in ("faked_column_count", "uncovered_sensitive"):
        monkeypatch.setattr(env_data, name, _nothing)
    listed = await _listed()
    for name in ("prod", "dev", "empty"):
        detail = await environment_data_router.environment_detail(_REQUEST, ORG, name)
        assert (
            detail["status"],
            detail["source_count"],
            detail["unbound_source_count"],
        ) == listed[name]
