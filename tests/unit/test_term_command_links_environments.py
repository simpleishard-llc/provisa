# Copyright (c) 2026 Kenneth Stott
# Canary: 68ec437e-6ad2-4fad-958a-db585c18a3d5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2178: a term's links to the commands that carry it out, through an environment's loads. A
load that removes a command takes its links from the terms the environment keeps, as deleting the
command does; a file that comes in naming a command the tree does not hold is refused."""

# Requirements: REQ-2178, REQ-2248, REQ-1490, REQ-1506

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import insert, select

from provisa.core.env_deploy import DeployError, deploy_tree
from provisa.core.env_merge import merge_model
from provisa.core.env_project import project
from provisa.core.repositories import function as function_repo
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.schema_org import (
    domains,
    glossary_term_commands,
    glossary_terms,
    tracked_functions,
    tracked_webhooks,
)
from tests.unit.test_library_tags_stay_with_their_environment import DEV, ORG, envs  # noqa: F401

pytestmark = pytest.mark.asyncio

TERM = "refresh all"
TERM_PATH = "terms/refresh%20all.yaml"
COMMAND = "fn_new"
COMMAND_PATH = f"commands/{COMMAND}.yaml"
SHIPPED = "provisa.search_terms"


async def _domain(*dbs: Any) -> None:
    for db in dbs:
        async with db.acquire() as conn:
            await conn.execute_core(insert(domains).values(id="sales"))


async def _command(db: Any, name: str = COMMAND, *, webhook: bool = False) -> None:
    table = tracked_webhooks if webhook else tracked_functions
    own = {"url": "http://x"} if webhook else {}
    async with db.acquire() as conn:
        await conn.execute_core(insert(table).values(name=name, domain_id="sales", **own))


async def _term(db: Any, *linked: str) -> int:
    async with db.acquire() as conn:
        term_id = await glossary_repo.create_abstract_term(
            conn, TERM, definition="What it means.", domains={"sales"}
        )
        await glossary_repo.approve_term(conn, term_id, by=None)
        for name in linked:
            await glossary_repo.link_command(conn, term_id, name)
    return term_id


async def _tree(db: Any) -> dict[str, dict[str, Any]]:
    async with db.acquire() as conn:
        return await project(conn, db.search_path)


async def _state(db: Any) -> tuple[dict[str, bool], list[str], list[str]]:
    """The terms and whether each is retired, the links' commands, and the commands."""
    links, functions, webhooks = glossary_term_commands, tracked_functions, tracked_webhooks
    async with db.acquire() as conn:
        terms = await conn.execute_core(select(glossary_terms.c.name, glossary_terms.c.retired))
        linked = await conn.execute_core(select(links.c.command_name))
        held = [
            *(await conn.execute_core(select(functions.c.name))).scalars().all(),
            *(await conn.execute_core(select(webhooks.c.name))).scalars().all(),
        ]
        return dict(tuple(r) for r in terms.fetchall()), sorted(linked.scalars().all()), held


@pytest.mark.parametrize("webhook", [False, True])
async def test_a_merge_and_a_deploy_carry_the_link(envs, webhook):  # noqa: F811
    prod, dev = envs
    await _domain(prod, dev)
    await _command(prod, webhook=webhook)
    await _term(prod, COMMAND)
    held = ({TERM: False}, [COMMAND], [COMMAND])
    await merge_model(prod, ORG, None, DEV, removals=False)
    assert await _state(dev) == held
    tree = await _tree(prod)
    for _ in range(2):
        await deploy_tree(prod, ORG, None, tree, ref="t")
        assert await _state(prod) == held


async def test_a_selected_term_brings_its_command(envs):  # noqa: F811
    prod, dev = envs
    await _domain(prod, dev)
    await _command(prod)
    await _term(prod, COMMAND)
    report = await merge_model(prod, ORG, None, DEV, removals=False, selection=[TERM_PATH])
    assert report.pulled_in == [COMMAND_PATH]
    assert await _state(dev) == ({TERM: False}, [COMMAND], [COMMAND])


@pytest.mark.parametrize("webhook", [False, True])
@pytest.mark.parametrize("link", [False, True])
@pytest.mark.parametrize("how", ["deploy", "merge"])
async def test_a_load_that_lacks_the_command_and_its_term_is_taken(
    envs,  # noqa: F811
    how,
    link,
    webhook,
):
    """The tree before both were made, loaded again: the term is kept retired, linked to nothing."""
    prod, dev = envs
    await _domain(prod, dev)
    before = await _tree(prod)
    target = prod if how == "deploy" else dev
    await _command(target, webhook=webhook)
    await _term(target, *([COMMAND] if link else []))
    if how == "deploy":
        await deploy_tree(prod, ORG, None, before, ref="before")
    else:
        await merge_model(prod, ORG, None, DEV, removals=True)
    assert await _state(target) == ({TERM: True}, [], [])


async def test_a_term_deleted_before_the_load_loses_its_link_too(envs):  # noqa: F811
    prod, _ = envs
    await _domain(prod)
    before = await _tree(prod)
    await _command(prod)
    term_id = await _term(prod, COMMAND)
    async with prod.acquire() as conn:
        assert await glossary_repo.delete_term(conn, term_id)
    await deploy_tree(prod, ORG, None, before, ref="before")
    assert await _state(prod) == ({TERM: True}, [], [])


async def test_undo_steps_back_past_the_load_that_brought_both(envs):  # noqa: F811
    """One load brought both, then the link was removed: undo brings it back, and undo again."""
    prod, _ = envs
    await _domain(prod)
    before = await _tree(prod)
    await _command(prod)
    term_id = await _term(prod, COMMAND)
    brought = await _tree(prod)
    async with prod.acquire() as conn:
        assert await glossary_repo.unlink_command(conn, term_id, COMMAND)
    await deploy_tree(prod, ORG, None, brought, ref="undo 1")
    assert await _state(prod) == ({TERM: False}, [COMMAND], [COMMAND])
    await deploy_tree(prod, ORG, None, before, ref="undo 2")
    assert await _state(prod) == ({TERM: True}, [], [])


@pytest.mark.parametrize("in_source", [False, True])
async def test_a_merge_removing_only_the_command_leaves_its_term_live(
    envs,  # noqa: F811
    in_source,
):
    """The term is not in the selection, so it is kept as the target has it, less that link."""
    prod, dev = envs
    await _domain(prod, dev)
    if in_source:
        await _term(prod)
    await _command(dev)
    await _command(dev, "fn_kept")
    await _term(dev, COMMAND, "fn_kept")
    report = await merge_model(prod, ORG, None, DEV, removals=True, selection=[COMMAND_PATH])
    assert await _state(dev) == ({TERM: False}, ["fn_kept"], ["fn_kept"])
    assert (report.delta.removed, report.delta.changed) == ([COMMAND_PATH], [TERM_PATH])


async def test_an_incoming_term_naming_a_command_the_tree_lacks_is_refused(envs):  # noqa: F811
    """The environment holds the command; the tree that removes it still names it in its term."""
    prod, _ = envs
    await _domain(prod)
    await _command(prod)
    await _term(prod, COMMAND)
    tree = await _tree(prod)
    del tree[COMMAND_PATH]
    with pytest.raises(DeployError, match=COMMAND):
        await deploy_tree(prod, ORG, None, tree, ref="broken")
    assert await _state(prod) == ({TERM: False}, [COMMAND], [COMMAND])


async def test_removing_the_grant_of_a_shipped_command_keeps_its_links(envs):  # noqa: F811
    """A shipped command's file is only the org's grant of it: without one the command stays."""
    prod, dev = envs
    await _domain(prod, dev)
    async with dev.acquire() as conn:
        await function_repo.set_system_grant(conn, SHIPPED, ["analyst"])
    await _term(dev, SHIPPED)
    path = f"commands/{SHIPPED}.yaml"
    assert path in await _tree(dev)
    await merge_model(prod, ORG, None, DEV, removals=True, selection=[path])
    assert await _state(dev) == ({TERM: False}, [SHIPPED], [])
