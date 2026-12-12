# Copyright (c) 2026 Kenneth Stott
# Canary: 461d11fc-93dc-4261-86ca-d61c10bdef42
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 (amended 2026-12-12, NL_TIMESTAMP): the optional ``nl_timestamp`` system tag, on the
column that says when its row's text last changed.

It goes on a column only, of a date and time type, at most one per table; anything else is refused
by name, whoever writes it. It never changes how the table's copy is refreshed: the same refresh
runs, by the table's watermark column, with the tag and without it. A real control plane (embedded
PostgreSQL) through the table and tag repositories and the admin API's one assignment writer."""

# Requirements: REQ-2282, REQ-1375, REQ-1415

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from sqlalchemy import insert, select, update

from provisa.api.admin.schema_mutation import store_tag_assignment
from provisa.core.models import SYSTEM_TAGS, Column, Source, SourceType, Table, TagAssignment
from provisa.core.nl_timestamp import NlTimestampRefused
from provisa.core.repositories import table as table_repo
from provisa.core.repositories import tag as tag_repo
from provisa.core.schema_org import domains, registered_tables, sources, table_columns
from tests.helpers import DsnEngine

TAG = "nl_timestamp"


def _table(name: str = "tickets") -> Table:
    def column(column_name: str, data_type: str, **kw) -> Column:
        return Column(name=column_name, data_type=data_type, visible_to=[], **kw)

    return Table(
        source_id="pg",
        domain_id="d",
        schema_name="public",
        table_name=name,
        columns=[
            column("id", "integer", is_primary_key=True),
            column("body", "text"),
            column("updated_at", "timestamp"),
            column("body_changed_at", "timestamptz"),
            column("opened_on", "date"),
            column("opened_time", "time"),
        ],
        watermark_column="updated_at",
        change_signal="ttl_probe",
        probe_type="watermark",
    )


async def _register(conn, name: str = "tickets") -> int:
    await table_repo.upsert(conn, _table(name))
    return (
        await conn.execute_core(
            select(registered_tables.c.id).where(registered_tables.c.table_name == name)
        )
    ).scalar_one()


@asynccontextmanager
async def _registered(control_plane):
    """A connection, and the id of a registered table with a watermark column."""
    async with control_plane.org().acquire() as conn:
        await conn.execute_core(insert(domains).values(id="d", description=""))
        await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
        yield conn, await _register(conn)


def _on(table_id: int, column: str) -> TagAssignment:
    return TagAssignment(tag_id=TAG, object_type="column", table_id=table_id, column_name=column)


async def _store(conn, assignment: TagAssignment):
    row = await tag_repo.get(conn, TAG)
    assert row is not None
    return await store_tag_assignment(conn, assignment, row)


async def _tagged(conn) -> list[tuple[int, str]]:
    rows = await tag_repo.list_assignments(conn)
    return sorted((r["table_id"], r["column_name"]) for r in rows if r["tag_id"] == TAG)


def test_it_is_a_system_tag_on_columns_that_takes_no_value_reason_or_expiry():
    [tag] = [t for t in SYSTEM_TAGS if t.id == TAG]
    assert tag.applies_to == ["column"]
    assert (tag.param_policy, tag.reason_policy, tag.expires_policy) == ("none", "hidden", "hidden")
    assert ";" not in tag.description  # inlined into view DDL


def test_a_catalog_comment_and_a_catalog_export_name_it():
    from provisa.api.metadata_export.builder import build_snapshot
    from provisa.core.modeling_tags import column_comment
    from tests.unit.test_metadata_export_model_tags import _config
    from tests.unit.test_metadata_export_model_tags import _table as exported_table

    assert column_comment("Last edit", None, [TAG]) == "Last edit [nl_timestamp]"
    edited = Column(name="edited_at", data_type="timestamp", visible_to=["admin"])
    config = _config(
        tables=[exported_table("orders", columns=[edited])],
        tag_assignments=[
            TagAssignment(
                tag_id=TAG,
                object_type="column",
                table_ref="wh.public.orders",
                column_name="edited_at",
            )
        ],
    )
    snapshot = build_snapshot(config, org_id="acme", dialect="postgres", contexts={})
    exported = [(t.tag_id, t.is_system, t.asset.fqn()) for t in snapshot.model_tags if t.asset]
    assert exported == [(TAG, True, "wh.public.orders.edited_at")]


async def test_it_is_listed_with_the_system_tags_and_assigned_to_a_date_and_time_column(
    control_plane,
):
    async with _registered(control_plane) as (conn, table_id):
        ids = [t["id"] for t in await tag_repo.list_all(conn)]
        assert ids.index(TAG) == ids.index("natural_language") + 1
        assert await _store(conn, _on(table_id, "body_changed_at")) is None
        # Saving it again on the same column is the same assignment, not a second one.
        assert await _store(conn, _on(table_id, "body_changed_at")) is None
        assert await _tagged(conn) == [(table_id, "body_changed_at")]


@pytest.mark.parametrize(
    ("column", "data_type"),
    [("body", "text"), ("id", "integer"), ("opened_on", "date"), ("opened_time", "time")],
)
async def test_a_column_holding_no_date_and_time_is_refused_by_name(
    control_plane, column, data_type
):
    async with _registered(control_plane) as (conn, table_id):
        refused = await _store(conn, _on(table_id, column))
        assert refused is not None and not refused.success
        assert refused.code == "tag.nl_timestamp_not_date_and_time"
        assert refused.params == {"tag": TAG, "column": column, "type": data_type}
        assert await _tagged(conn) == []


async def test_a_second_column_of_the_table_is_refused_naming_the_first(control_plane):
    async with _registered(control_plane) as (conn, table_id):
        assert await _store(conn, _on(table_id, "body_changed_at")) is None
        refused = await _store(conn, _on(table_id, "updated_at"))
        assert refused is not None and refused.code == "tag.nl_timestamp_taken"
        assert refused.params == {
            "tag": TAG,
            "column": "updated_at",
            "held_by": "body_changed_at",
        }
        assert await _tagged(conn) == [(table_id, "body_changed_at")]
        # One per table: another table takes its own, and this one takes the tag once it is free.
        other = await _register(conn, "notes")
        assert await _store(conn, _on(other, "updated_at")) is None
        await tag_repo.unassign(conn, TAG, _on(table_id, "body_changed_at").object_key(), "column")
        assert await _store(conn, _on(table_id, "updated_at")) is None
        assert await _tagged(conn) == [(table_id, "updated_at"), (other, "updated_at")]


async def test_a_retired_column_gives_the_tag_up_to_the_column_assigned_after_it(control_plane):
    async with _registered(control_plane) as (conn, table_id):
        assert await _store(conn, _on(table_id, "body_changed_at")) is None
        await conn.execute_core(
            update(table_columns)
            .where(
                table_columns.c.table_id == table_id,
                table_columns.c.column_name == "body_changed_at",
            )
            .values(retired=True)
        )
        assert await _store(conn, _on(table_id, "updated_at")) is None
        assert await _tagged(conn) == [(table_id, "updated_at")]


async def test_a_table_is_refused_by_name(control_plane):
    async with _registered(control_plane) as (conn, table_id):
        on_table = TagAssignment(tag_id=TAG, object_type="table", table_id=table_id)
        refused = await _store(conn, on_table)
        assert refused is not None and refused.code == "schema.tag_scope_mismatch"
        # A writer that does not read the tag's scope (a config load, a source) is refused too.
        with pytest.raises(NlTimestampRefused) as raised:
            await tag_repo.assign(conn, on_table)
        assert raised.value.code == "tag.nl_timestamp_column_only"


async def test_a_value_is_refused_by_name(control_plane):
    async with _registered(control_plane) as (conn, table_id):
        valued = _on(table_id, "body_changed_at").model_copy(update={"tag_id": f"{TAG}:body"})
        refused = await _store(conn, valued)
        assert refused is not None and refused.code == "schema.tag_param_not_allowed"


async def test_every_writer_is_held_to_the_rules(control_plane):
    """The config loader and a source's supplied tags write through the repository alone."""
    async with _registered(control_plane) as (conn, table_id):
        with pytest.raises(NlTimestampRefused, match="'body' is text"):
            await tag_repo.assign(conn, _on(table_id, "body"))
        with pytest.raises(NlTimestampRefused, match="'nope'") as raised:
            await tag_repo.assign_supplied_by_source(conn, _on(table_id, "nope"))
        assert raised.value.code == "tag.nl_timestamp_no_column"
        await tag_repo.assign_supplied_by_source(conn, _on(table_id, "body_changed_at"))
        with pytest.raises(NlTimestampRefused, match="'body_changed_at'"):
            await tag_repo.assign(conn, _on(table_id, "updated_at"))


async def test_the_tables_copy_is_refreshed_the_same_with_and_without_it(control_plane, tmp_path):
    """The table as the landing paths read it, what its copy is landed as, and a refresh landed in
    a real store are the same: by ``updated_at``, the watermark column, never by the tagged one."""
    from provisa.events.handlers import make_source_land
    from provisa.federation import store_writer
    from provisa.federation.registry_view import registered_tables as read_tables
    from provisa.federation.residency import resolve_landing_args

    source = Source(id="pg", type=SourceType.postgresql, host="h", port=5432)
    rows = [{"id": 1, "body": "late parcel"}, {"id": 2, "body": "wrong size"}]

    async def refresh(conn, store: str):
        [table] = await read_tables(SimpleNamespace(model_db=object()), conn)
        args = resolve_landing_args(source, table)
        dsn = f"sqlite+pysqlite:///{tmp_path / store}"

        async def fetch(pending):
            return rows

        land = make_source_land(
            DsnEngine(dsn),
            schema="",
            table="tickets",
            columns=args.columns,
            change_signal=args.change_signal,
            watermark_column=args.watermark_column,
            pk_columns=args.pk_columns,
            fetch=fetch,
            probe_type=args.probe_type,
        )
        result = await land([{"id": 1, "event_type": "append"}], prior_hash=None)
        async with store_writer.store_connection(dsn) as held:
            landed = await held.fetch("SELECT * FROM tickets ORDER BY id")
        return table, args, result, [tuple(r) for r in landed]

    async with _registered(control_plane) as (conn, table_id):
        without = await refresh(conn, "without.db")
        assert await _store(conn, _on(table_id, "body_changed_at")) is None
        tagged = await refresh(conn, "with.db")

    assert tagged == without
    _table_read, args, result, landed = tagged
    assert (args.watermark_column, args.probe_type) == ("updated_at", "watermark")
    assert result == ("append", {"rows": 2, "landed": "tickets"}, None)
    assert [r[:2] for r in landed] == [(1, "late parcel"), (2, "wrong size")]
