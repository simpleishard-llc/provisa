# Copyright (c) 2026 Kenneth Stott
# Canary: 5b0f3c4e-7d21-4a96-9e58-c2a1f7d6340b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A source's setting, or a table, saved as it already is builds no model (REQ-1914).

The Sources form saves an OpenAPI, GraphQL, gRPC or dbt source by its register route, which stores
the source and builds the model, and then sends its allowed domains. Those are what the source was
just stored with, so the model in force is the stored one; building it again cost each such save a
second whole build (12 s of the openapi case's 180 s in UI e2e run 51781708663).

A table's Save replaced its column rows with the same rows, which moved the ``build`` stamp and built
the model again: 10 s, and 44 s of work after the answer, in that lane's run 51810984704."""

# Requirements: REQ-1914, REQ-204, REQ-1141, REQ-2248

from __future__ import annotations

from typing import Any, cast
from unittest.mock import patch

import pytest
from sqlalchemy import insert, select

from provisa.api.admin import schema_common, schema_helpers, schema_mutation
from provisa.api.admin.schema_mutation import Mutation
from provisa.core import config_stamp
from provisa.core.models import Column, Table
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import sources, table_columns
from tests.unit.gate_identity import grant
from tests.unit.test_data_steward_domain_scope import plane  # noqa: F401  (fixture)
from tests.unit.test_landing_ttl_admin import _db, _model_store
from tests.unit.test_table_update_left_out import (  # noqa: F401  (fixtures)
    COLUMNS,
    _saved,
    _served,
    editor,
)

pytestmark = pytest.mark.asyncio


class _Runtime:
    """What ``_rebuild_schemas`` decides by: the ``build`` stamp the model in force was built at,
    against the one the store's triggers hold now. Patched under the mutations' own pass-through
    (schema_helpers), which is the real one here."""

    def __init__(self, db: Any, stamp: int) -> None:
        self.db, self.stamp, self.builds = db, stamp, 0

    @classmethod
    async def built_now(cls, db: Any) -> _Runtime:
        return cls(db, (await config_stamp.read(db))[config_stamp.BUILD])

    async def rebuild(self, *, if_stale: bool = False) -> bool:
        stored = (await config_stamp.read(self.db))[config_stamp.BUILD]
        if if_stale and stored == self.stamp:
            return False
        self.stamp = stored
        self.builds += 1
        return False


async def test_the_allowed_domains_a_source_already_has_build_nothing(control_plane, monkeypatch):
    async with _db(control_plane, source_signal="ttl", source_ttl=60) as db:
        info = grant(monkeypatch, "source_registration")[0]
        runtime = await _Runtime.built_now(db)
        with _model_store(db), patch("provisa.api.app._rebuild_schemas", runtime.rebuild):

            async def save(listed: list[str], **flags: bool) -> None:
                saved = await cast(Any, Mutation()).update_source_allowed_domains(
                    info, "s", listed, **flags
                )
                assert saved.success is True, saved.message

            await save(["sales"], approval_hook=False)
            built = runtime.builds
            await save(["sales"], approval_hook=False)
            assert runtime.builds == built  # nothing changed, nothing built
            await save([], approval_hook=False)
            assert runtime.builds == built + 1  # the domains did
            await save([], approval_hook=True)
            assert runtime.builds == built + 2  # the approval flag did


async def test_the_load_protection_a_source_already_has_builds_nothing(control_plane, monkeypatch):
    async with _db(control_plane, source_signal="ttl", source_ttl=60) as db:
        info = grant(monkeypatch, "source_registration")[0]
        runtime = await _Runtime.built_now(db)
        with _model_store(db), patch("provisa.api.app._rebuild_schemas", runtime.rebuild):

            async def save(protected: bool) -> None:
                saved = await cast(Any, Mutation()).update_source_load_protection(
                    info, source_id="s", load_protected=protected
                )
                assert saved.success is True, saved.message

            await save(True)
            built = runtime.builds
            assert built == 1
            await save(True)
            assert runtime.builds == built
            await save(False)
            assert runtime.builds == built + 1


@pytest.fixture
async def runtime(editor, monkeypatch):  # noqa: F811
    """The runtime ``editor``'s store was built into, under the mutations' real pass-through."""
    held = await _Runtime.built_now(editor.db)
    monkeypatch.setattr(
        "provisa.api.admin.schema_mutation._rebuild_schemas", schema_helpers._rebuild_schemas
    )
    monkeypatch.setattr("provisa.api.app._rebuild_schemas", held.rebuild)
    return held


async def _columns(editor) -> list[dict[str, Any]]:  # noqa: F811
    """The table's column rows as stored, ids included, in the order they are read in."""
    async with editor.db.acquire() as conn:
        rows = await conn.execute_core(
            select(table_columns)
            .where(table_columns.c.table_id == editor.ids["orders"])
            .order_by(table_columns.c.id)
        )
        return [dict(row._mapping) for row in rows.fetchall()]


async def test_a_table_saved_as_it_is_builds_nothing(editor, runtime):  # noqa: F811
    registered = await _columns(editor)
    await _saved(editor)
    assert runtime.builds == 0
    assert await _columns(editor) == registered


async def test_a_tables_changed_column_is_stored_and_built(editor, runtime):  # noqa: F811
    renamed = [{**COLUMNS[0], "alias": "order_id"}, *COLUMNS[1:]]
    await _saved(editor, columns=renamed)
    assert runtime.builds == 1
    assert [c["alias"] for c in await _columns(editor)] == ["order_id", None, None]
    await _saved(editor, columns=renamed)
    assert runtime.builds == 1


async def test_a_tables_columns_saved_in_another_order_are_stored_in_it(editor, runtime):  # noqa: F811
    await _saved(editor, columns=COLUMNS[::-1])
    assert runtime.builds == 1
    assert [c["column_name"] for c in await _columns(editor)] == ["amount", "email", "id"]


async def test_a_retired_column_is_kept_by_a_save_and_restored_by_its_name(editor, runtime):  # noqa: F811
    async def retired() -> dict[str, bool]:
        return {c["column_name"]: c["retired"] for c in await _columns(editor)}

    await _saved(editor, columns=COLUMNS[:2])
    assert runtime.builds == 1
    dropped = await _columns(editor)
    assert await retired() == {"id": False, "email": False, "amount": True}
    await _saved(editor, columns=COLUMNS[:2])
    assert runtime.builds == 1
    assert await _columns(editor) == dropped
    await _saved(editor)
    assert runtime.builds == 2
    assert await retired() == {"id": False, "email": False, "amount": False}


async def test_a_tables_own_setting_changed_alone_is_built(editor, runtime):  # noqa: F811
    registered = await _columns(editor)
    await _saved(editor, description="edited")
    assert runtime.builds == 1
    assert await _columns(editor) == registered


async def test_a_materialized_view_saved_as_it_is_is_built_before_it_is_refreshed(
    editor,  # noqa: F811
    runtime,
    monkeypatch,
):
    """Its save registers the view's build again with the SQL as written, which the model's build
    compiles; the refresh that follows runs what was compiled."""
    view = {
        "source_id": "__derived__",
        "domain_id": "sales",
        "schema_name": "sales",
        "table_name": "order_ids",
        "view_sql": "SELECT id FROM sales.orders",
        "materialize": True,
        "mv_refresh_interval": 300,
    }
    async with editor.db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="__derived__", type="postgresql"))
        editor.ids["order_ids"] = await table_repo.upsert(
            conn,
            Table(**view, columns=[Column(name="id", visible_to=[], data_type="varchar")]),
        )
    runtime.stamp = (await config_stamp.read(editor.db))[config_stamp.BUILD]
    built_at: dict[str, int] = {}

    async def _registered(*_a: Any, **_k: Any) -> None:
        built_at["registered"] = runtime.builds

    async def _refreshed(*_a: Any) -> None:
        built_at["refreshed"] = runtime.builds

    monkeypatch.setattr(schema_mutation, "_sync_view_mv", _registered)
    monkeypatch.setattr(schema_common, "activate_view_mv", _refreshed)
    await _saved(
        editor,
        table="order_ids",
        sourceId="__derived__",
        schemaName="sales",
        tableName="order_ids",
        columns=COLUMNS[:1],
        viewSql=view["view_sql"],
        materialize=True,
    )
    assert built_at == {"registered": 0, "refreshed": 1}
