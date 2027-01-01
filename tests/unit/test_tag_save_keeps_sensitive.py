# Copyright (c) 2026 Kenneth Stott
# Canary: a3f0c7a5-3cf8-4ece-84af-b568e152ee2f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1943: a tag's Sensitive data option is changed only by a save that states it. One that leaves
it out keeps it, and so the columns carrying the tag stay sensitive."""

# Requirements: REQ-1943

from __future__ import annotations

import pytest

import provisa.api.app as appmod
from provisa.api.admin import schema_mutation
from provisa.api.admin.schema_mutation import Mutation
from provisa.api.admin.types import TagInput
from provisa.core.models import Tag
from provisa.core.repositories import tag as tag_repo
from provisa.security.sensitive import sensitive_tag_ids
from tests.unit.gate_identity import grant

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def save(control_plane, monkeypatch):
    db = control_plane.org()
    async with db.acquire() as conn:
        await tag_repo.upsert(conn, Tag(id="secret", applies_to=["column"], sensitive=True))

    async def nothing() -> None:
        return None

    monkeypatch.setattr(appmod.state, "model_db", db, raising=False)
    monkeypatch.setattr("provisa.core.domain_policy.single_domain", lambda: False)
    monkeypatch.setattr(schema_mutation, "_refresh_config_tags", nothing)
    info, request = grant(monkeypatch, "table_registration", "sensitive_data")
    for reach in ("domain_access", "own_domain_access"):
        appmod.state.roles["test_role"][reach] = ["*"]
    request.state.active_org_id = "default"

    async def saved(**stated) -> bool:
        """Save the tag with ``stated``; whether its columns are sensitive after it."""
        result = await Mutation().update_tag(
            info, TagInput(id="secret", applies_to=["column"], **stated)
        )
        assert result.success, result.message
        async with db.acquire() as conn:
            return "secret" in await sensitive_tag_ids(conn)

    return saved


async def test_a_save_that_leaves_the_option_out_keeps_it(save):
    assert await save(description="Reworded")


async def test_a_save_that_states_it_sets_it(save):
    assert not await save(sensitive=False)
    assert not await save(description="Reworded")
    assert await save(sensitive=True)
