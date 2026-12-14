# Copyright (c) 2026 Kenneth Stott
# Canary: e5b09c14-83d7-4c2a-9f61-1d7a3e84b026
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 (amended 2026-12-12): what a registered table declares decides how its text's edits
are followed: its change events, the column tagged ``nl_timestamp``, else its watermark column,
else not until a full check. A real control plane (embedded PostgreSQL)."""

# Requirements: REQ-2282

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace

from sqlalchemy import insert, select, update

from provisa.api.admin.schema_mutation import store_tag_assignment
from provisa.core.models import Column, DeltaConfig, Table, TagAssignment
from provisa.core.repositories import table as table_repo
from provisa.core.repositories import tag as tag_repo
from provisa.core.schema_org import domains, registered_tables, sources, table_columns
from provisa.vector import text_embedding as companions
from provisa.vector import text_runtime
from provisa.vector.text_embedding import Companion, changed_keys, declare
from provisa.vector.text_rows import KeyColumn, table_reads
from tests.unit.text_refresh_double import DuckStore


def _table(**kw) -> Table:
    def column(name: str, data_type: str, **more) -> Column:
        return Column(name=name, data_type=data_type, visible_to=[], **more)

    return Table(
        source_id="pg",
        domain_id="d",
        schema_name="public",
        table_name="tickets",
        columns=[
            column("id", "integer", is_primary_key=True),
            column("body", "text"),
            column("updated_at", "timestamp"),
            column("body_changed_at", "timestamptz"),
            column("gone", "boolean"),
        ],
        **kw,
    )


@asynccontextmanager
async def _registered(control_plane, **kw):
    async with control_plane.org().acquire() as conn:
        await conn.execute_core(insert(domains).values(id="d", description=""))
        await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
        await table_repo.upsert(conn, _table(**kw))
        table_id = (await conn.execute_core(select(registered_tables.c.id))).scalar_one()
        yield conn, table_id


async def _tag(conn, table_id: int, tag: str, column: str) -> None:
    row = await tag_repo.get(conn, tag)
    assert row is not None
    assigned = TagAssignment(
        tag_id=tag, object_type="column", table_id=table_id, column_name=column
    )
    assert await store_tag_assignment(conn, assigned, row) is None


async def test_a_table_with_no_change_time_follows_no_edit(control_plane):
    async with _registered(control_plane) as (conn, table_id):
        read = (await table_reads(conn, [table_id]))[table_id]
    assert (read.edits, read.change_time) == (companions.NOT_FOLLOWED, None)
    assert read.keys == (KeyColumn("id", "integer"),) and read.newest is None


async def test_its_watermark_column_is_its_change_time_until_a_column_is_tagged(control_plane):
    async with _registered(control_plane, watermark_column="updated_at") as (conn, table_id):
        read = (await table_reads(conn, [table_id]))[table_id]
        assert (read.edits, read.change_time) == (
            companions.BY_TIME,
            KeyColumn("updated_at", "timestamp"),
        )
        await _tag(conn, table_id, "nl_timestamp", "body_changed_at")
        read = (await table_reads(conn, [table_id]))[table_id]
    assert read.edits == companions.BY_TIME and read.change_time is not None
    assert read.change_time.name == "body_changed_at" and read.newest == "body_changed_at"


async def test_a_tagged_column_given_another_type_follows_no_edit_and_is_named(control_plane):
    async with _registered(control_plane, watermark_column="updated_at") as (conn, table_id):
        await _tag(conn, table_id, "nl_timestamp", "body_changed_at")
        await conn.execute_core(
            update(table_columns)
            .where(table_columns.c.column_name == "body_changed_at")
            .values(data_type="integer")
        )
        read = (await table_reads(conn, [table_id]))[table_id]
    # Not the watermark column in its place: the table says another column tells its edits.
    assert read.edits == companions.NOT_FOLLOWED_RETYPED
    assert read.change_time == KeyColumn("body_changed_at", "integer")


async def test_its_soft_delete_column_is_the_one_its_replicas_delta_reads(control_plane):
    delta = DeltaConfig(deletes="tombstone", tombstone_column="gone")
    async with _registered(control_plane, watermark_column="updated_at", delta=delta) as (
        conn,
        table_id,
    ):
        read = (await table_reads(conn, [table_id]))[table_id]
    assert read.tombstone == KeyColumn("gone", "boolean")


async def test_the_rows_change_events_name_are_noted_for_each_tagged_column(
    control_plane, monkeypatch
):
    store = DuckStore()
    monkeypatch.setattr(text_runtime, "companion_store", lambda _state: store)
    key, rows = ("pg", "public", "tickets"), [{"id": 4, "body": "late"}, {"id": 5}, {"id": 4}]
    async with _registered(control_plane) as (conn, table_id):
        state = SimpleNamespace(model_db=control_plane.org())
        await text_runtime.rows_changed(state, key, rows)
        assert store.db.execute("SELECT COUNT(*) FROM information_schema.tables").fetchone() == (0,)
        await _tag(conn, table_id, "natural_language", "body")
    await text_runtime.rows_changed(state, key, rows)
    body = Companion(table_id, "d", "tickets", "body")
    await declare(store, body)
    [noted] = (await changed_keys(store, body)).values()
    assert sorted(noted) == ["4", "5"]


async def test_a_table_is_followed_by_events_only_where_its_rows_are_landed_by_key(
    control_plane, monkeypatch
):
    from provisa.events import push_wiring

    monkeypatch.setattr(push_wiring, "_lands_by_pipeline", lambda *_: False)
    state = SimpleNamespace(model_db=control_plane.org(), federation_engine=object(), config=None)
    async with _registered(control_plane) as (conn, table_id):
        for signal, landed in (
            ("ttl", set()),
            ("debezium", {table_id}),
            ("kafka", {table_id}),
            ("native", set()),  # the feed says only that the table changed
        ):
            await conn.execute_core(update(registered_tables).values(change_signal=signal))
            found = await push_wiring.tables_landed_by_key(state, conn, {table_id})
            assert found == landed, signal


async def test_a_table_registered_with_tagged_text_starts_its_embedding(control_plane, monkeypatch):
    started: list[int] = []
    monkeypatch.setattr(text_runtime, "start", lambda _state, table: started.append(table))
    async with _registered(control_plane) as (conn, table_id):
        await text_runtime.table_registered(object(), control_plane.org(), table_id)
        assert started == []
        await _tag(conn, table_id, "natural_language", "body")
    await text_runtime.table_registered(object(), control_plane.org(), table_id)
    assert started == [table_id]
