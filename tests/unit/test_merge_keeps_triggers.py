# Copyright (c) 2026 Kenneth Stott
# Canary: 8e2b4f71-3c6a-4d95-b0e7-2a9f5c1d6e48
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An environment's triggers travel with its model (REQ-1003, REQ-1548): a merge, a deploy, a pull
and an undo all land through :func:`provisa.core.env_deploy.land`, which clears every table of its
scope and writes back what the tree holds. The tree therefore holds the triggers, and a trigger the
source does not hold leaves the target only when the merge asks for removals.
"""

# Requirements: REQ-1003, REQ-1548, REQ-1490

from __future__ import annotations

import pytest
from sqlalchemy import insert

from provisa.core import env_copy, env_merge
from provisa.core.database import Database
from provisa.core.env_classes import UNBOUND
from provisa.core.env_deploy import deploy_tree
from provisa.core.env_project import project
from provisa.core.environments import org_schema
from provisa.core.models import ScheduledTrigger
from provisa.core.repositories import scheduled_trigger as repo
from provisa.core.repositories.scheduled_trigger import _values
from provisa.core.schema_org import scheduled_triggers
from tests.unit.test_library_tags_stay_with_their_environment import DEV, ORG, envs  # noqa: F401

pytestmark = pytest.mark.asyncio

DEVS = ScheduledTrigger(id="devs", cron="0 6 * * *", url="https://example.com/dev")
PRODS = ScheduledTrigger(id="prods", cron="0 7 * * *", url="https://example.com/prod")


async def _add(db: Database, trigger: ScheduledTrigger) -> None:
    async with db.acquire() as conn:
        await conn.execute_core(insert(scheduled_triggers).values(**_values(trigger)))


async def _held(db: Database) -> dict[str, dict]:
    async with db.acquire() as conn:
        return {t["id"]: t for t in await repo.list_all(conn)}


@pytest.fixture
async def triggered(envs):  # noqa: F811
    prod, dev = envs
    await _add(dev, DEVS)
    await _add(prod, PRODS)
    return prod, dev


async def test_a_trigger_is_in_the_snapshot(triggered):
    prod, _ = triggered
    async with prod.acquire() as conn:
        tree = await project(conn, org_schema(ORG))
    assert tree["triggers/prods.yaml"]["url"] == "https://example.com/prod"
    assert tree["triggers/prods.yaml"]["cron"] == "0 7 * * *"


async def test_a_merge_brings_the_sources_triggers_and_keeps_the_targets(triggered):
    prod, dev = triggered
    await env_merge.merge_model(prod, ORG, DEV, None, removals=False)
    held = await _held(prod)
    assert set(held) == {"devs", "prods"}
    assert held["devs"]["url"] == "https://example.com/dev"
    assert held["prods"]["cron"] == "0 7 * * *"


async def test_a_merge_with_removals_removes_a_trigger_the_source_lacks(triggered):
    prod, dev = triggered
    await env_merge.merge_model(prod, ORG, DEV, None, removals=True)
    assert set(await _held(prod)) == {"devs"}


async def test_a_deploy_lands_the_trees_triggers(triggered):
    prod, dev = triggered
    async with dev.acquire() as conn:
        tree = await project(conn, org_schema(ORG, DEV))
    await deploy_tree(prod, ORG, None, tree, ref="test")
    held = await _held(prod)
    assert set(held) == {"devs"}
    assert held["devs"]["url"] == "https://example.com/dev"


async def test_a_deploy_of_the_environments_own_tree_keeps_its_triggers(triggered):
    prod, _ = triggered
    before = await _held(prod)
    async with prod.acquire() as conn:
        tree = await project(conn, org_schema(ORG))
    await deploy_tree(prod, ORG, None, tree, ref="test")
    after = await _held(prod)
    assert set(after) == {"prods"}
    drop = {"created_at", "updated_at"}
    assert {k: v for k, v in after["prods"].items() if k not in drop} == {
        k: v for k, v in before["prods"].items() if k not in drop
    }


async def test_a_copy_makes_the_targets_triggers_the_sources(triggered):
    prod, dev = triggered
    await env_copy.copy_model(prod, ORG, None, DEV, landing=UNBOUND)
    held = await _held(dev)
    assert set(held) == {"prods"}
    assert held["prods"]["url"] == "https://example.com/prod"
