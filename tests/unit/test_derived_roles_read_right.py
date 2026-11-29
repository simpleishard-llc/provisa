# Copyright (c) 2026 Kenneth Stott
# Canary: 36ada820-c2ef-4dc7-bda8-52b89af07479
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Roles list's derived rows are read with the right that opens the Roles page (REQ-1327:
access_config or user_management), so a demo sandbox's visitor -- access_config, never
user_management -- reads them; declaring or stopping one still asks user_management."""

# Requirements: REQ-1327, REQ-2078

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from provisa.api.errors import ApiError
from provisa.core.models import DerivedRole


class _ModelDb:
    @asynccontextmanager
    async def acquire(self):
        yield object()


@pytest.fixture
def holding(monkeypatch):
    """Sets the rights the caller holds; the org declares one derived role, never yet seen."""
    from provisa.api import app as app_mod
    from provisa.api.admin import capabilities
    from provisa.core.repositories import derived_role as repo

    state = SimpleNamespace(
        settings_overrides={},
        config=SimpleNamespace(
            derived_roles=[DerivedRole(attribute="region", description="The member's region.")]
        ),
        model_db=_ModelDb(),
        roles={},
    )
    monkeypatch.setattr(app_mod, "state", state)

    async def _none(_conn, _attribute):
        return []

    monkeypatch.setattr(repo, "values_seen", _none)
    monkeypatch.setattr(repo, "uses", _none)
    held: set[str] = set()
    monkeypatch.setattr(capabilities, "_resolved_capabilities", lambda _i, _s: set(held))

    def set_rights(*rights: str) -> None:
        held.clear()
        held.update(rights)

    return set_rights


def _request():
    return SimpleNamespace(state=SimpleNamespace(identity=SimpleNamespace(user_id="visitor")))


@pytest.mark.parametrize("right", ["access_config", "user_management"])
def test_the_roles_page_right_reads_the_derived_roles(holding, right):
    from provisa.api.admin.derived_roles_router import list_derived_roles

    holding(right)
    read = asyncio.run(list_derived_roles(_request()))
    assert [r["attribute"] for r in read["roles"]] == ["region"]


def test_without_either_right_the_read_is_refused_naming_access_config(holding):
    from provisa.api.admin.derived_roles_router import list_derived_roles

    holding("query_development")
    with pytest.raises(ApiError) as refused:
        asyncio.run(list_derived_roles(_request()))
    assert refused.value.status_code == 403
    assert "access_config" in str(refused.value)


def test_declaring_one_still_asks_user_management(holding):
    from provisa.api.admin.derived_roles_router import DescriptionBody, put_derived_role

    holding("access_config")
    with pytest.raises(ApiError) as refused:
        asyncio.run(put_derived_role("team", DescriptionBody(description="Team."), _request()))
    assert refused.value.status_code == 403
    assert "user_management" in str(refused.value)
