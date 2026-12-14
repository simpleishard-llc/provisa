# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 9c1d7a52-3e64-4b08-a1f7-5d20c8e96b3f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The approval flag of a table and of a source, read and set through the admin API (REQ-204).

Through the GraphQL a client sends for a table; through the mutations for a source. Left out, the
stored flag is kept; null is refused by name. Setting it takes the right editing the object takes,
and is followed by the schema rebuild that puts a configuration's change in force."""

# Requirements: REQ-204, REQ-247

from __future__ import annotations

from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import select, update

from provisa.api import app as appmod
from provisa.auth.approval_hook import ApprovalHookConfig, HookType
from provisa.core.schema_org import sources
from tests.unit.gate_identity import grant
from tests.unit.test_data_steward_domain_scope import (  # the real-database harness
    _info,
    plane,  # noqa: F401  (fixture)
)
from tests.unit.test_landing_ttl_admin import _db, _mutation, _source_input
from tests.unit.test_source_save_one_mutation import _update_patches
from tests.unit.test_table_update_left_out import (  # noqa: F401  (fixtures)
    _row,
    _save,
    _saved,
    _served,
    _store,
    editor,
)

STATUS = "{ approvalHook { configured coversAll } }"


async def _query(text: str, context: Any) -> dict[str, Any]:
    from provisa.api.admin.schema import admin_schema

    answer = await admin_schema.execute(text, context_value=context)
    for error in answer.errors or ():
        raise error.original_error or error
    assert answer.data is not None
    return answer.data


# --- a table's ------------------------------------------------------------------------------------


async def test_a_tables_flag_is_read_and_set(editor):  # noqa: F811
    read = "{ tables { tableName approvalHook } }"
    context = _info("table_editor").context

    async def shown() -> bool:
        tables = (await _query(read, context))["tables"]
        return next(t["approvalHook"] for t in tables if t["tableName"] == "orders")

    assert await shown() is False
    await _saved(editor, approvalHook=True)
    assert (await _row(editor))["approval_hook"] is True
    assert await shown() is True
    await _saved(editor, approvalHook=False)
    assert (await _row(editor))["approval_hook"] is False


async def test_a_table_save_that_leaves_the_flag_out_keeps_it(editor):  # noqa: F811
    await _store(editor, {"approval_hook": True})
    await _saved(editor, description="edited")
    assert (await _row(editor))["approval_hook"] is True


async def test_a_null_flag_of_a_table_is_refused_by_name(editor):  # noqa: F811
    result = await _save(editor, approvalHook=None)
    assert (result["success"], result["code"], result["params"]) == (
        False,
        "schema.table_setting_null",
        {"setting": "approvalHook"},
    )


async def test_the_tables_editor_input_carries_its_flag(editor):  # noqa: F811
    """What a caller without table_registration saves is compared with this input, so a flag it
    changes is named as a change it may not make (REQ-1944)."""
    from provisa.api.admin._hiding_guard import steward_input
    from provisa.api.mcp.table_edit import read_table, table_input

    await _store(editor, {"approval_hook": True})
    held = table_input(await read_table(editor.ids["orders"]))
    assert held.approval_hook is True
    assert (await steward_input(held))[1] == []
    held.approval_hook = False
    assert (await steward_input(held))[1] == ["approval_hook"]


# --- a source's -----------------------------------------------------------------------------------


async def _flag(db) -> bool:
    async with db.acquire() as conn:
        return (
            await conn.execute_core(select(sources.c.approval_hook).where(sources.c.id == "s"))
        ).scalar_one()


async def _set_flag(db, flag: bool) -> None:
    async with db.acquire() as conn:
        await conn.execute_core(
            update(sources).where(sources.c.id == "s").values(approval_hook=flag)
        )


@pytest.mark.parametrize(
    ("stored", "given", "saved"),
    [
        (False, {"approval_hook": True}, True),
        (True, {"approval_hook": False}, False),
        (True, {}, True),
    ],
)
async def test_a_source_save_sets_the_flag_it_carries_and_keeps_one_left_out(
    control_plane, monkeypatch, stored, given, saved
):
    async with _db(control_plane, source_signal="ttl", source_ttl=60) as db:
        await _set_flag(db, stored)
        m, p = _mutation(db)
        rebuild = AsyncMock()
        source = _source_input(change_signal="ttl", cache_ttl=60)
        for name, value in given.items():
            setattr(source, name, value)
        with _update_patches(p, rebuild, monkeypatch):
            result = await cast(Any, m).update_source(MagicMock(), source)
        assert result.success is True, result.message
        assert await _flag(db) is saved
        assert rebuild.await_count == 1


async def test_a_null_flag_of_a_source_is_refused_and_nothing_is_saved(control_plane, monkeypatch):
    async with _db(control_plane, source_signal="ttl", source_ttl=60) as db:
        await _set_flag(db, True)
        m, p = _mutation(db)
        source = _source_input(change_signal="ttl", cache_ttl=60)
        source.approval_hook = None
        unlimited = patch(
            "provisa.api.admin.schema_mutation._refuse_over_source_limit",
            new=AsyncMock(return_value=None),
        )
        with _update_patches(p, AsyncMock(), monkeypatch), unlimited:
            updated = await cast(Any, m).update_source(MagicMock(), source)
            created = await cast(Any, m).create_source(MagicMock(), source)
        for result in (updated, created):
            assert (result.success, result.code, result.params) == (
                False,
                "schema.source_setting_null",
                {"setting": "approvalHook"},
            )
        assert await _flag(db) is True


async def test_the_governance_save_of_a_source_takes_the_flag(control_plane, monkeypatch):
    """The kinds of source saved by a register route of their own (a GraphQL, OpenAPI, gRPC or dbt
    source) have their allowed domains and their flag saved together, in one rebuild."""
    async with _db(control_plane, source_signal="ttl", source_ttl=60) as db:
        m, p = _mutation(db)
        info = grant(monkeypatch, "source_registration")[0]
        rebuild = AsyncMock()
        with p, patch("provisa.api.admin.schema_mutation._rebuild_schemas", rebuild):
            set_ = await cast(Any, m).update_source_allowed_domains(
                info, "s", [], approval_hook=True
            )
            assert set_.success is True, set_.message
            assert await _flag(db) is True
            kept = await cast(Any, m).update_source_allowed_domains(info, "s", [])
            assert kept.success is True, kept.message
        assert await _flag(db) is True
        assert rebuild.await_count == 2


async def test_a_sources_flag_takes_the_right_to_register_sources(control_plane, monkeypatch):
    async with _db(control_plane, source_signal="ttl", source_ttl=60) as db:
        m, p = _mutation(db)
        info = grant(monkeypatch, "table_registration")[0]
        source = _source_input(change_signal="ttl", cache_ttl=60)
        source.approval_hook = True
        with p:
            with pytest.raises(PermissionError):
                await cast(Any, m).update_source(info, source)
            with pytest.raises(PermissionError):
                await cast(Any, m).update_source_allowed_domains(info, "s", [], approval_hook=True)
        assert await _flag(db) is False


def test_a_sources_flag_is_read_by_whoever_is_listed_the_source():
    from provisa.api.admin._row_mappers import _source_from_row

    row: dict[str, Any] = {c.name: None for c in sources.c}
    row.update(id="s", type="postgresql", dialect="", withdrawn=False, setup_outcomes={})
    for flag in (True, False):
        shown = _source_from_row({**row, "approval_hook": flag}, connection=False)
        assert shown.approval_hook is flag


# --- whether a hook is configured -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("config", "status"),
    [
        (None, {"configured": False, "coversAll": False}),
        (
            ApprovalHookConfig(type=HookType.WEBHOOK, url="http://p"),
            {"configured": True, "coversAll": False},
        ),
        (
            ApprovalHookConfig(type=HookType.WEBHOOK, url="http://p", scope="all"),
            {"configured": True, "coversAll": True},
        ),
    ],
)
@pytest.mark.parametrize("right", ["source_registration", "table_registration"])
async def test_the_forms_are_told_whether_a_hook_is_configured_and_covers_all(
    monkeypatch, config, status, right
):
    monkeypatch.setattr(type(appmod.state), "approval_hook_config", config)
    context = grant(monkeypatch, right)[0].context
    assert (await _query(STATUS, context))["approvalHook"] == status


async def test_a_caller_who_edits_neither_is_not_told(monkeypatch):
    context = grant(monkeypatch, "usage")[0].context
    with pytest.raises(PermissionError):
        await _query(STATUS, context)
