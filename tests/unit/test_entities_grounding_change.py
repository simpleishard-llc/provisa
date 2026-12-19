# Copyright (c) 2026 Kenneth Stott
# Canary: 15bc595e-2fc0-4160-9243-08b34454f3c4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-2281 (amended 2026-12-01): a grounding feeding an entity made, moved, confirmed or
withdrawn rebuilds the schema at once -- the grounding is the approval of the generated
relationship, and removing it retires it -- and refreshes the entities it feeds in the background,
so their links follow."""

# Requirements: REQ-2281

from __future__ import annotations

import asyncio

import pytest

from provisa.api import _entity_tables
from provisa.api.admin import schema_helpers


async def test_a_grounding_change_rebuilds_the_schema_and_refreshes_its_entities(monkeypatch):
    calls: list[object] = []

    async def rebuild() -> bool:
        calls.append("rebuild")
        return True

    async def refresh(names=None) -> bool:
        calls.append(("refresh", names))
        return False

    monkeypatch.setattr(schema_helpers, "_rebuild_schemas", rebuild)
    monkeypatch.setattr(_entity_tables, "refresh_entities", refresh)
    assert await _entity_tables.after_grounding_change({"party", "customer"}) is True
    await asyncio.gather(*_entity_tables.running_refreshes())
    assert calls == ["rebuild", ("refresh", {"party", "customer"})]


async def test_a_change_feeding_no_entity_does_nothing(monkeypatch):
    async def fail(*_a, **_k):
        raise AssertionError("no entity is fed")

    monkeypatch.setattr(schema_helpers, "_rebuild_schemas", fail)
    assert await _entity_tables.after_grounding_change(set()) is False


async def test_a_failed_refresh_after_a_grounding_change_is_logged_not_raised(monkeypatch, caplog):
    async def rebuild() -> bool:
        return True

    async def refresh(names=None) -> bool:
        raise RuntimeError("engine down")

    monkeypatch.setattr(schema_helpers, "_rebuild_schemas", rebuild)
    monkeypatch.setattr(_entity_tables, "refresh_entities", refresh)
    await _entity_tables.after_grounding_change({"party"})
    await asyncio.gather(*_entity_tables.running_refreshes())
    assert "engine down" in caplog.text


async def test_a_refresh_lock_is_released_when_its_holder_is_cancelled():
    """The lock is shared across event loops (a request's, a background worker's), so a holder
    cancelled when its request ends must not leave it held for the next refresh."""
    key = ("acme", "dev", "lock-test")
    entered = asyncio.Event()

    async def holder() -> None:
        async with _entity_tables.held(_entity_tables.ENTITY_LOCKS, key):
            entered.set()
            await asyncio.sleep(3600)

    task = asyncio.create_task(holder())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    async with _entity_tables.held(_entity_tables.ENTITY_LOCKS, key):
        pass
