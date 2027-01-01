# Copyright (c) 2026 Kenneth Stott
# Canary: 9f553257-66a3-4c01-8201-ded100e31980
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An environment made as a copy serves the webhooks that tell its tables' freshness, when the one
it is copied from serves them (REQ-858), and no other webhook.

A webhook is served once its latest request is approved, and requests are each environment's own
(REQ-209)."""

# Requirements: REQ-209, REQ-858, REQ-1539

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import insert, select

from provisa.api.app_loaders import read_tracked_commands
from provisa.core import env_copy
from provisa.core.env_classes import UNBOUND
from provisa.core.repositories import creation_request
from provisa.core.schema_org import creation_requests, domains, tracked_functions, tracked_webhooks
from tests.unit.test_library_tags_stay_with_their_environment import (  # noqa: F401 -- fixture
    DEV,
    ORG,
    envs,
)

pytestmark = pytest.mark.asyncio

CONTRACT = {"min_interval": 60.0, "time_limit": 5.0, "role": "analyst"}


async def _served(db: Any) -> set[str]:
    async with db.acquire() as conn:
        commands = await read_tracked_commands(conn, [])
    return {c["name"] for c in (*commands.webhooks, *commands.functions)}


@pytest.fixture
async def prod_and_dev(envs):  # noqa: F811
    """prod holds a command, a webhook that is approved, one edited since (its latest request
    waits), and one never approved, all telling freshness; and two approved ones that do not."""
    prod, dev = envs
    async with prod.acquire() as conn:
        await conn.upsert(domains, {"id": "ops"}, index_elements=["id"], update_columns=[])
        declared = {"domain_id": "ops", "kind": "query", "freshness_contract": CONTRACT}
        await conn.execute_core(
            insert(tracked_functions).values(name="version_fn", impl_kind="statement", **declared)
        )
        for name in ("approved", "edited", "asked"):
            await conn.execute_core(
                insert(tracked_webhooks).values(name=name, url="https://x.example.com", **declared)
            )
        for name, kind in (("lookup", "query"), ("pay", "mutation")):
            await conn.execute_core(
                insert(tracked_webhooks).values(
                    name=name, url="https://x.example.com", domain_id="ops", kind=kind
                )
            )
        for name in ("approved", "edited", "lookup", "pay"):
            await creation_request.ensure_executed(conn, "webhook", name, "ada")
        for name in ("edited", "asked"):
            await conn.execute_core(
                insert(creation_requests).values(
                    request_type="webhook",
                    capability="webhook_registration",
                    payload={"name": name},
                )
            )
    return prod, dev


async def test_a_new_environment_serves_what_is_approved_where_it_is_copied_from(prod_and_dev):
    prod, dev = prod_and_dev
    assert {"approved", "version_fn", "lookup", "pay"} <= await _served(prod)

    await env_copy.copy_model(prod, ORG, None, DEV, seed=True, landing=UNBOUND)

    served = await _served(dev)
    assert {"approved", "version_fn"} <= served
    assert not {"edited", "asked"} & served
    # What another webhook does at its address is done whichever environment calls it.
    assert not {"lookup", "pay"} & served
    async with dev.acquire() as conn:
        rows = (
            await conn.execute_core(
                select(creation_requests.c.payload, creation_requests.c.resolved_by)
            )
        ).fetchall()
    assert [(r.payload, r.resolved_by) for r in rows] == [({"name": "approved"}, "ada")]


async def test_a_later_copy_approves_nothing(prod_and_dev):
    prod, dev = prod_and_dev
    await env_copy.copy_model(prod, ORG, None, DEV, landing=UNBOUND)
    assert "approved" not in await _served(dev)
