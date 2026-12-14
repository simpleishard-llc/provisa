# Copyright (c) 2026 Kenneth Stott
# Canary: 91d3f7a4-2be6-4c08-a75e-c60b84e12f9d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Two admins editing the same table cannot overwrite each other (REQ-2307): a save carries the
version the table was read at, and one made at a version that is no longer the stored one is
refused, naming what changed, and stores nothing. The database keeps the versions, so a change
made by any writer counts; a write that changes nothing does not."""

# Requirements: REQ-2307, REQ-1914

from __future__ import annotations

import asyncio
import re
import types
from typing import Any

import pytest
from sqlalchemy import delete, insert, select, update

from provisa.api.admin import schema_mutation
from provisa.api.admin.types import ColumnInput
from provisa.core import object_version
from provisa.core.object_version import TABLE, StaleVersion, require_current, version_of
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import (
    domains,
    object_versions,
    registered_tables,
    table_columns,
    table_write_grants,
)
from tests.unit.table_version import as_read
from tests.unit.test_table_save_atomic import (  # noqa: F401  (fixtures)
    _grant,
    _info,
    _input,
    _register,
    _served,
    _stored,
    plane,
)


async def _save(input_: Any) -> Any:
    return await schema_mutation.Mutation().update_table(_info(), input_)  # pyright: ignore[reportCallIssue]


async def _id(db: Any) -> int:
    table, _cols, _grants = await _stored(db)
    assert table is not None
    return table["id"]


async def _version(db: Any) -> int:
    async with db.acquire() as conn:
        row = (
            await conn.execute_core(
                select(version_of(TABLE, registered_tables.c.id)).where(
                    registered_tables.c.table_name == "orders"
                )
            )
        ).fetchone()
    return row[0]


async def _changed_since(db: Any, read_at: int) -> list[str]:
    async with db.acquire() as conn:
        try:
            await require_current(conn, TABLE, await _id(db), read_at)
        except StaleVersion as stale:
            return [str(c) for c in stale.changes]
    return []


async def test_the_second_admin_is_refused_naming_the_first_ones_change(plane):  # noqa: F811
    assert (await _register()).success
    first = await as_read(plane, _input(description="Orders placed online"))
    second = await as_read(plane, _input(alias="web_orders"))
    assert (await _save(first)).success

    refused = await _save(second)
    assert not refused.success
    assert refused.code == "schema.version_stale"
    assert refused.params == {"table": "orders", "changed": "description"}
    table, _cols, _grants = await _stored(plane)
    assert table is not None
    assert (table["description"], table["alias"]) == ("Orders placed online", None)

    # Read again, the second admin's change goes on top of the first's.
    again = await as_read(plane, _input(description="Orders placed online", alias="web_orders"))
    assert (await _save(again)).success


async def test_a_lookup_by_name_reads_the_version_only_for_an_update(plane):  # noqa: F811
    assert (await _register()).success
    async with plane.acquire() as conn:
        found = await table_repo.find_by_table_name(conn, "orders")
        to_update = await table_repo.find_by_table_name(conn, "orders", to_update=True)
    assert found is not None and to_update is not None
    assert "version" not in found
    assert to_update == {**found, "version": await _version(plane)}


async def test_a_save_that_names_no_version_is_refused(plane):  # noqa: F811
    assert (await _register()).success
    refused = await _save(_input(description="x"))
    assert (refused.success, refused.code) == (False, "schema.version_missing")
    table, _cols, _grants = await _stored(plane)
    assert table is not None and table["description"] is None


async def test_a_save_of_a_table_removed_since_is_refused(plane):  # noqa: F811
    assert (await _register()).success
    edited = await as_read(plane, _input(description="x"))
    async with plane.acquire() as conn:
        await conn.execute_core(delete(registered_tables))
    refused = await _save(edited)
    assert (refused.success, refused.code) == (False, "schema.version_removed")
    assert (await _stored(plane))[0] is None


async def test_a_columns_change_is_named_by_column_and_field(plane):  # noqa: F811
    assert (await _register()).success
    read_at = await _version(plane)
    changed = _input(
        columns=[
            ColumnInput(name="id", data_type="integer", visible_to=["support"]),
            ColumnInput(
                name="status", data_type="varchar", visible_to=["support"], is_primary_key=True
            ),
            ColumnInput(name="total", data_type="integer", visible_to=["support"]),
        ]
    )
    assert (await _save(await as_read(plane, changed))).success
    # A save writes every column again; only what differs is a change.
    assert await _changed_since(plane, read_at) == [
        "column status: is_primary_key",
        "column status: not_null",  # a primary key takes no null
        "column total",
    ]
    read_at = await _version(plane)
    # Dropped, a column is retired and not deleted: it changed whole all the same.
    # The key is cleared by sending it: left out, it is kept (REQ-1320).
    dropped = _input(
        columns=[
            ColumnInput(name="id", data_type="integer", visible_to=["support"]),
            ColumnInput(
                name="status", data_type="varchar", visible_to=["support"], is_primary_key=False
            ),
        ]
    )
    assert (await _save(await as_read(plane, dropped))).success
    assert await _changed_since(plane, read_at) == [
        "column status: is_primary_key",
        "column total",
    ]


async def test_a_save_that_changes_nothing_moves_no_version(plane):  # noqa: F811
    settings = {"write_grants": [_grant()], "description": "d"}
    assert (await _register(**settings)).success
    read_at = await _version(plane)
    assert (await _save(await as_read(plane, _input(**settings)))).success
    assert await _version(plane) == read_at


async def test_a_grants_change_is_named_by_role_and_operation(plane):  # noqa: F811
    assert (await _register(write_grants=[_grant()])).success
    read_at = await _version(plane)
    edited = _input(write_grants=[_grant(rows="status = 'open'")])
    assert (await _save(await as_read(plane, edited))).success
    assert await _changed_since(plane, read_at) == ["write_grant support/update"]


async def test_a_grants_change_refuses_only_a_save_that_sends_grants(plane):  # noqa: F811
    """The table form saves its write grants on their own, while the rest of it is being edited;
    a save that sends no grants leaves them as stored, so it cannot overwrite one."""
    assert (await _register(write_grants=[_grant()])).success
    without = await as_read(plane, _input(description="x"))
    sending = await as_read(plane, _input(write_grants=[_grant()]))
    async with plane.acquire() as conn:
        await conn.execute_core(update(table_write_grants).values(columns=["id"]))
    refused = await _save(sending)
    assert (refused.code, refused.params["changed"]) == (
        "schema.version_stale",
        "write_grant support/update",
    )
    assert (await _save(without)).success


async def test_a_save_answers_the_version_the_next_one_carries(plane):  # noqa: F811
    assert (await _register()).success
    edited = await as_read(plane, _input(description="one"))
    saved = await _save(edited)
    edited.version, edited.description = saved.params["version"], "two"
    assert (await _save(edited)).success


async def test_a_version_never_stored_is_refused(plane):  # noqa: F811
    assert (await _register()).success
    edited = await as_read(plane, _input(description="x"))
    edited.version += 1000
    assert (await _save(edited)).success is False


async def test_any_writers_change_counts_and_another_tables_does_not(plane):  # noqa: F811
    assert (await _register()).success
    assert (await _register(table_name="invoices")).success
    read_at = await _version(plane)
    async with plane.acquire() as conn:
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.table_name == "invoices")
            .values(description="other")
        )
        await conn.execute_core(insert(domains).values(id="returns"))
    assert await _version(plane) == read_at
    async with plane.acquire() as conn:
        await conn.execute_core(
            update(table_columns)
            .where(
                table_columns.c.table_id == await _id(plane),
                table_columns.c.column_name == "status",
            )
            .values(description="its state")
        )
    assert await _changed_since(plane, read_at) == ["column status: description"]


async def test_the_version_is_stored_with_the_change_or_not_at_all(plane):  # noqa: F811
    assert (await _register()).success
    read_at = await _version(plane)
    with pytest.raises(RuntimeError, match="after the write"):
        async with plane.acquire() as conn, conn.transaction():
            await conn.execute_core(update(registered_tables).values(description="lost"))
            raise RuntimeError("after the write")
    assert await _version(plane) == read_at


async def test_of_two_saves_at_once_one_is_stored(plane):  # noqa: F811
    """Both read the same version, and neither has committed when the other starts: the second to
    reach the table waits for the first and then finds its change."""
    assert (await _register()).success
    one = await as_read(plane, _input(description="one"))
    two = await as_read(plane, _input(description="two"))
    results = await asyncio.gather(_save(one), _save(two))
    assert sorted(r.success for r in results) == [False, True]
    refused = next(r for r in results if not r.success)
    assert refused.code == "schema.version_stale"
    table, _cols, _grants = await _stored(plane)
    assert table is not None
    assert table["description"] == ("one" if results[0].success else "two")


async def test_a_removed_table_leaves_no_versions(plane):  # noqa: F811
    assert (await _register(write_grants=[_grant()])).success
    async with plane.acquire() as conn:
        of_tables = select(object_versions).where(object_versions.c.kind == TABLE)
        assert (await conn.execute_core(of_tables)).fetchall()
        await conn.execute_core(delete(registered_tables))
        assert (await conn.execute_core(of_tables)).fetchall() == []


async def test_what_the_caller_may_not_read_is_not_named(plane, monkeypatch):  # noqa: F811
    """REQ-2152, REQ-1134: a column the caller is not served, and who may read one, are changes
    it is told of without a name."""
    from provisa.api.admin._read_version import stale_table
    from provisa.api.admin import capabilities, catalog_scope

    scope = types.SimpleNamespace(columns=lambda _table_id: {"id", "status"})
    monkeypatch.setattr(catalog_scope, "catalog_scope", lambda _info: scope)
    monkeypatch.setattr(capabilities, "has_capability", lambda _info, _right: False)

    def _refusal(*changes: object_version.Change) -> Any:
        return stale_table(_info(), _input(), StaleVersion(TABLE, "1", 1, 2, list(changes)))

    hidden = [
        object_version.Change("column", "salary", "alias"),
        object_version.Change("column", "status", "masks"),
        object_version.Change("write_grant", "support/update", ""),
    ]
    refused = _refusal(*hidden)
    assert refused.code == "schema.version_stale_unread"
    assert refused.params == {"table": "orders"}
    refused = _refusal(*hidden, object_version.Change("column", "status", "alias"))
    assert refused.params == {"table": "orders", "changed": "column status: alias"}
    for word in ("salary", "masks", "support"):
        assert word not in refused.message


def test_every_object_row_is_a_table_whose_writes_advance_the_model_stamp():
    from provisa.core import config_stamp, schema_org

    for table, row in object_version.OBJECT_ROWS.items():
        assert config_stamp.TENANT_TABLES[table] == config_stamp.MODEL
        columns = schema_org.metadata.tables[table].c
        assert {row.key, *row.named_by} <= set(columns.keys())


#: Update mutations that do not carry the version they change yet: what is left of REQ-2307.
#: A name leaves this list when its mutation refuses a stale version; none is added.
_NOT_YET = {
    "assignTag",
    "renameSource",
    "setDataProductMembers",
    "setDomainStewards",
    "setServicenowApi",
    "setServicenowImportSet",
    "setSourceRegion",
    "setSourceSetupOutcomes",
    "setTableRegion",
    "setTableWriteGrants",
    "updateCodeResolver",
    "updateDataProduct",
    "updateGqlNamingConvention",
    "updateMetric",
    "updateRelationship",
    "updateRole",
    "updateScheduledTask",
    "updateSource",
    "updateSourceAllowedDomains",
    "updateSourceCache",
    "updateSourceLoadProtection",
    "updateSourceNaming",
    "updateSourceReplicate",
    "updateTableCache",
    "updateTableLoadProtection",
    "updateTableNaming",
    "updateTablePaging",
    "updateTableReplicate",
    "updateTableRoleTtl",
    "updateTag",
    "updateVersionLog",
    "upsertRlsRule",
    "upsertTagParamValue",
}


def test_every_update_mutation_carries_a_version_but_the_listed_ones():
    from provisa.api.admin.schema import admin_schema

    mutation = admin_schema._schema.mutation_type
    assert mutation is not None
    updates = {
        name
        for name in mutation.fields
        if re.match("update|set|upsert|rename|edit|save|assign|change", name)
    }
    assert updates - _NOT_YET == {"updateTable"}
    assert _NOT_YET <= updates
