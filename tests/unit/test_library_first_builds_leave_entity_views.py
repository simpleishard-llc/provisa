# Copyright (c) 2026 Kenneth Stott
# Canary: e5a5fc9e-fc91-451a-ac4c-aeeca244837d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282, REQ-2281 (amended 2026-12-01): the library's first builds, awaited in a build's
after-answer pass (a boot's included, which /health waits on), build the library's own domain
tables and no entity view. An entity view is an owned read too (its rows are its build's alone),
but its first build is the entity machinery's, on a background worker the pass never waits for.

Run 50922145208 (release/v0.1.0-alpha.520, UI e2e swap lane): the boot pass built the demo's 8
entity views inline through the library's first builds, 11.1 s, and the backend missed its 90 s
/health budget."""

# Requirements: REQ-2282, REQ-2281

from __future__ import annotations

import types
from typing import Any

import pytest

import provisa.mv.coordination as coordination
import provisa.mv.refresh as refresh
from provisa.core.view_builds import view_build_id
from provisa.reference_library import domain_tables

_LIBRARY = f"{domain_tables.VIEW_SCHEMA}.{domain_tables.table_name(domain_tables.SECTIONS, 'a')}"
_ENTITY = "entity_views.entity_hub__pet_bbba5731"


def _build(key: str, entity_view: tuple[str, str] | None) -> Any:
    schema, table = key.split(".", 1)
    return types.SimpleNamespace(
        id=view_build_id(schema, table), view=key, entity_view=entity_view, last_refresh_at=None
    )


def _state() -> Any:
    builds = {mv.id: mv for mv in (_build(_LIBRARY, None), _build(_ENTITY, ("hub", "pet")))}
    return types.SimpleNamespace(
        mv_registry=types.SimpleNamespace(get=builds.get),
        owned_view_reads={_LIBRARY, _ENTITY},
        federation_engine=None,
        model_db=None,
        tenant_db=None,
    )


@pytest.mark.asyncio
async def test_the_library_first_builds_build_no_entity_view(monkeypatch):
    class _NotBuilt:
        def __init__(self, engine: Any, purpose: str) -> None:
            pass

        async def built(self, mv: Any) -> bool:
            return False

    async def _none_recorded(db: Any, ids: list[str]) -> dict:
        return {}

    ran: list[str] = []

    async def _refresh_mv(engine, mv, registry, **kw):
        ran.append(mv.id)

    monkeypatch.setattr(domain_tables, "OwnedStore", _NotBuilt)
    monkeypatch.setattr(coordination, "fresh_builds", _none_recorded)
    monkeypatch.setattr(refresh, "refresh_mv", _refresh_mv)

    library = view_build_id(*_LIBRARY.split(".", 1))
    assert await domain_tables.first_builds(_state()) == ran == [library]
