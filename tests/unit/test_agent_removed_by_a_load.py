# Copyright (c) 2026 Kenneth Stott
# Canary: 97705106-831c-4a5b-a245-09c40f38f357
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2471, REQ-1548: what people keep of an agent goes with it when a load removes it.

A merge or a deploy that takes an agent away takes what was approved for it, as deleting it does, so
one made later under its name begins with none. One the load keeps keeps its own.
"""

# Requirements: REQ-2471, REQ-1548

from __future__ import annotations

import pytest

from provisa.agents import approvals
from provisa.core.env_deploy import deploy_tree
from provisa.core.env_merge import merge_model
from provisa.core.environments import org_schema
from provisa.core.repositories import agent as agent_repo
from tests.unit.test_agents_definition import _load_model
from tests.unit.test_library_tags_stay_with_their_environment import DEV, ORG, envs  # noqa: F401

PATH = "agents/sales_desk.yaml"


def _anyone(_agent: str, _domains: frozenset[str]) -> None:
    """The right to define agents, held."""


async def _approve(db) -> None:
    async with db.acquire() as conn:
        await approvals.give(conn, "sales_desk", "alice", "Reorder stock.", ["viewer"])
        await approvals.keep(
            conn, "sales_desk", "alice", approvals.SAID, "Reordered.", read_as=None
        )
        await agent_repo.keep_values(conn, "sales_desk", "alice", {"region": "north"})


async def _kept(db) -> tuple[bool, int, dict]:
    async with db.acquire() as conn:
        return (
            await approvals.given(conn, "sales_desk", "alice") is not None,
            len(await approvals.listed(conn, "sales_desk", "alice")),
            await agent_repo.kept_values(conn, "sales_desk", "alice"),
        )


HELD = (True, 1, {"region": "north"})
NONE = (False, 0, {})


@pytest.fixture
async def loaded(envs, monkeypatch):  # noqa: F811
    """prod and dev, each with sales_desk and what alice keeps of it; prod's tree."""
    prod, dev = envs
    tree = await _load_model(prod, monkeypatch)
    await _load_model(dev, monkeypatch)
    for db in envs:
        await _approve(db)
    return prod, dev, tree


async def _deploy(prod, tree) -> None:
    await deploy_tree(prod, ORG, None, tree, ref="test", agent_right=_anyone)


async def test_a_deploy_that_removes_it_leaves_none_for_the_next_of_its_name(loaded):
    prod, dev, tree = loaded
    await _deploy(prod, {p: b for p, b in tree.items() if p != PATH})
    await _deploy(prod, tree)
    async with prod.acquire() as conn:
        assert await agent_repo.get(conn, "sales_desk") is not None
    assert await _kept(prod) == NONE
    assert await _kept(dev) == HELD  # another environment's are its own


async def test_a_deploy_that_changes_it_keeps_them(loaded):
    prod, _dev, tree = loaded
    await _deploy(prod, {**tree, PATH: {**tree[PATH], "instructions": "Answer in dollars."}})
    assert await _kept(prod) == HELD


@pytest.mark.parametrize("removals", [True, False])
async def test_a_merge_into_another_environment_takes_them_with_it(loaded, removals):
    """Run on prod's connection: what goes is the target's."""
    prod, dev, _tree = loaded
    async with prod.acquire() as conn, conn.transaction():
        await agent_repo.delete(conn, "sales_desk")
    await _approve(prod)
    await merge_model(prod, ORG, None, DEV, removals=removals, agent_right=_anyone)
    async with dev.acquire() as conn:
        assert (await agent_repo.get(conn, "sales_desk") is None) is removals
    assert await _kept(dev) == (NONE if removals else HELD)
    assert await _kept(prod) == HELD
    assert dev.search_path == org_schema(ORG, DEV)
