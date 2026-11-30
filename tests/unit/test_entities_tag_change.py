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
