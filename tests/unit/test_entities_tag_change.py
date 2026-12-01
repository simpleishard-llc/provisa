# Copyright (c) 2026 Kenneth Stott
# Canary: 15bc595e-2fc0-4160-9243-08b34454f3c4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-2281 DECLARATION: putting an entity tag on a column, or taking it off, rebuilds the schema
at once -- the tag is the approval of the generated relationship, and removing it retires it --
and refreshes the entity, so its links follow the tag."""

# Requirements: REQ-2281

from __future__ import annotations

import asyncio
import types

import pytest

from provisa.api import _entity_tables
from provisa.api.admin import entity_tag_gate, schema_helpers


def _model(tag_id: str, object_type: str = "column"):
    return types.SimpleNamespace(tag_id=tag_id, object_type=object_type)


async def test_an_entity_tag_change_rebuilds_the_schema_and_refreshes_its_entity(monkeypatch):
    calls: list[object] = []

    async def rebuild() -> bool:
        calls.append("rebuild")
        return True

    async def refresh(names=None) -> bool:
        calls.append(("refresh", names))
        return False

    monkeypatch.setattr(schema_helpers, "_rebuild_schemas", rebuild)
    monkeypatch.setattr(_entity_tables, "refresh_entities", refresh)
    assert await entity_tag_gate.after_change(_model("entity:party")) is True
    await asyncio.gather(*entity_tag_gate.running_refreshes())
    assert calls == ["rebuild", ("refresh", {"party"})]


async def test_any_other_tag_is_not_the_gates(monkeypatch):
    async def fail(*_a, **_k):
        raise AssertionError("not an entity tag")

    monkeypatch.setattr(schema_helpers, "_rebuild_schemas", fail)
    assert await entity_tag_gate.after_change(_model("pii")) is False
    assert await entity_tag_gate.after_change(_model("entity:party", "table")) is False


async def test_a_failed_refresh_after_a_tag_change_is_logged_not_raised_into_the_mutation(
    monkeypatch, caplog
):
    async def rebuild() -> bool:
        return True

    async def refresh(names=None) -> bool:
        raise RuntimeError("engine down")

    monkeypatch.setattr(schema_helpers, "_rebuild_schemas", rebuild)
    monkeypatch.setattr(_entity_tables, "refresh_entities", refresh)
    await entity_tag_gate.after_change(_model("entity:party"))
    await asyncio.gather(*entity_tag_gate.running_refreshes())
    assert "engine down" in caplog.text


async def _gate(monkeypatch, held: set[str]):
    from provisa.api.admin import schema_common

    async def varchar(*_a):
        return None

    async def domain(_conn, _model):
        return "crm"

    queued: list[str] = []

    async def queue(_info, kind, _input):
        queued.append(kind)
        return "queued"

    monkeypatch.setattr(entity_tag_gate, "refuse_non_varchar", varchar)
    monkeypatch.setattr(entity_tag_gate, "_column_domain", domain)
    monkeypatch.setattr(
        entity_tag_gate, "holds_right_in_domains", lambda _i, right, _d: right in held
    )
    monkeypatch.setattr(schema_common, "_queue_creation_request", queue)
    model = types.SimpleNamespace(
        tag_id="entity:party", object_type="column", table_id=7, column_name="email"
    )
    return await entity_tag_gate.assign_gate(None, None, model, None), queued  # type: ignore[arg-type]


async def test_the_declare_right_applies_the_tag_now(monkeypatch):
    answer, queued = await _gate(monkeypatch, {"create_relationship"})
    assert answer is None and queued == []


async def test_the_tag_right_alone_raises_a_request_to_the_columns_stewards(monkeypatch):
    answer, queued = await _gate(monkeypatch, {"table_registration"})
    assert answer == "queued" and queued == ["entity_tag"]


async def test_neither_tag_right_cannot_raise_a_request(monkeypatch):
    # REQ-2281 (amended 2026-11-30): no entity-tag request without a tag right on the column.
    answer, queued = await _gate(monkeypatch, set())
    assert queued == []
    assert answer.success is False
    assert answer.code == "entity.tag_request_needs_tag_right"


async def test_a_refresh_lock_is_released_when_its_holder_is_cancelled():
    """The lock is shared across event loops (a request's, a background worker's), so a holder
    cancelled when its request ends must not leave it held for the next refresh."""
    from provisa.api import _entity_tables

    key = ("acme", "dev", "lock-test")
    entered = asyncio.Event()

    async def holder() -> None:
        async with _entity_tables.held(_entity_tables._LOCKS, key):
            entered.set()
            await asyncio.sleep(3600)

    task = asyncio.create_task(holder())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    async with _entity_tables.held(_entity_tables._LOCKS, key):
        pass
