# Copyright (c) 2026 Kenneth Stott
# Canary: da36fc58-3592-427a-9e8b-bed59f27036e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2385: when two ANTONYM_OF terms are the only VALID_VALUE_OF terms of a parent bound to a
column measured to hold exactly two values and no null, and one is bound to one value while the
other is grounded nowhere, a glossary finding suggests the other at the other value; accepting it
writes the ordinary value ref. A value ref whose column ref was dropped or moved is a finding too.
"""

# Requirements: REQ-2385

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import delete, insert, update

from provisa.api.admin import glossary_router
from provisa.core import glossary_findings
from provisa.core.glossary import NOT_GROUNDED
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.schema_org import glossary_term_refs, registered_tables, table_columns
from provisa.profiler.schema import ensure_result_table
from tests.unit.test_glossary_value_refs import _bind, _request, _surface


@pytest.fixture(autouse=True)
def _served(monkeypatch):
    """Every column is served here: which columns a caller may read is REQ-2152's own tests."""
    from tests.unit.gate_identity import serve_every_column

    serve_every_column(monkeypatch)


async def _found(kind: str) -> dict[int, list[dict]]:
    """The findings of ``kind`` the route returns, by term id."""
    out: dict[int, list[dict]] = {}
    for entry in await glossary_router.list_findings(_request()):
        kinds = [f for f in entry["findings"] if f["kind"] == kind]
        if kinds:
            out[entry["term_id"]] = kinds
    return out


async def _profile(
    conn,
    table_id: int,
    values: dict[str | None, int],
    *,
    sampled: bool = False,
) -> None:
    """A measured profile run of accounts: status holding ``values`` (None: null) by row count."""
    await conn.execute_core(
        update(registered_tables)
        .where(registered_tables.c.id == table_id)
        .values(profiler_source_id="profiler")
    )
    runs = await ensure_result_table(conn, "accounts", table_id, "runs")
    columns = await ensure_result_table(conn, "accounts", table_id, "columns")
    top = await ensure_result_table(conn, "accounts", table_id, "top_values")
    run_id = str(uuid.uuid4())
    now = datetime.now(UTC).replace(tzinfo=None)
    rows = sum(values.values())
    await conn.execute_core(
        insert(runs).values(
            run_id=run_id,
            run_time=now,
            status="succeeded",
            sample_method="block" if sampled else "whole",
            sampled=sampled,
            row_count=rows,
        )
    )
    present = {v: n for v, n in values.items() if v is not None}
    await conn.execute_core(
        insert(columns).values(
            run_id=run_id,
            run_time=now,
            column_name="status",
            physical_column="status",
            row_count=rows,
            null_count=values.get(None, 0),
            distinct_count=len(present),
        )
    )
    for rank, (value, count) in enumerate(sorted(values.items(), key=lambda kv: -kv[1]), 1):
        await conn.execute_core(
            insert(top).values(
                run_id=run_id,
                run_time=now,
                column_name="status",
                kind="frequency",
                rank=rank,
                value="" if value is None else value,
                row_count=count,
            )
        )


async def _pair(db, ids) -> None:
    """Active and Inactive: antonyms, the only valid values of Account Status."""
    async with db.acquire() as conn:
        for name in ("Active", "Inactive"):
            await glossary_repo.add_edge(conn, ids[name], ids["Account Status"], "VALID_VALUE_OF")
        await glossary_repo.add_edge(conn, ids["Active"], ids["Inactive"], "ANTONYM_OF")


def test_the_registry_adds_the_two_kinds_last():
    assert list(glossary_findings.FINDERS)[-2:] == ["antonym_value", "orphaned_value_ref"]


@pytest.mark.asyncio
async def test_the_ungrounded_antonym_is_suggested_and_accepting_binds_it(
    control_plane, monkeypatch
):
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        await _pair(db, ids)
        async with db.acquire() as conn:
            await _profile(conn, ids["accounts"], {"active": 7, "inactive": 3})
        await _bind(ids, "Active", "active")
        [finding] = (await _found("antonym_value"))[ids["Inactive"]]
        assert finding["code"] == "glossary.finding.antonym_value"
        assert finding["params"] == {
            "antonym": "active",
            "column": "sales.accounts.status",
            "table_id": str(ids["accounts"]),
            "column_name": "status",
            "value": "inactive",
            "antonym_value": "active",
            "values": "active, inactive",
            "rows": "10",
        }
        assert ids["Active"] not in await _found("antonym_value")
        async with db.acquire() as conn:
            # The suggestion grounds nothing: ANTONYM_OF conducts no grounding.
            assert (await glossary_repo.grounding(conn))[ids["Inactive"]] == NOT_GROUNDED
        params = finding["params"]
        accepted = await glossary_router.bind_term_value(
            _request(
                {
                    "table_id": int(params["table_id"]),
                    "column_name": params["column_name"],
                    "value": params["value"],
                }
            ),
            ids["Inactive"],
        )
        assert accepted["ok"] is True
        async with db.acquire() as conn:
            assert (await glossary_repo.grounding(conn))[ids["Inactive"]] == "grounded"
            assert [
                (v["table_name"], v["column_name"], v["value"])
                for v in await glossary_repo.term_value_refs(conn, ids["Inactive"])
            ] == [("accounts", "status", "inactive")]
        assert await _found("antonym_value") == {}


@pytest.mark.asyncio
async def test_a_finding_shows_the_alias_and_its_fix_names_the_registered_column(
    control_plane, monkeypatch
):
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        await _pair(db, ids)
        async with db.acquire() as conn:
            await _profile(conn, ids["accounts"], {"active": 7, "inactive": 3})
            await conn.execute_core(
                update(registered_tables)
                .where(registered_tables.c.id == ids["accounts"])
                .values(alias="customer_accounts")
            )
            await conn.execute_core(
                update(table_columns)
                .where(table_columns.c.table_id == ids["accounts"])
                .where(table_columns.c.column_name == "status")
                .values(alias="account_status")
            )
        await _bind(ids, "Active", "active")
        [suggested] = (await _found("antonym_value"))[ids["Inactive"]]
        async with db.acquire() as conn:
            await conn.execute_core(
                delete(glossary_term_refs).where(
                    (glossary_term_refs.c.table_id == ids["accounts"])
                    & (glossary_term_refs.c.column_name == "status")
                )
            )
        [orphaned] = (await _found("orphaned_value_ref"))[ids["Active"]]
        for finding in (suggested, orphaned):
            params = finding["params"]
            assert params["column"] == "sales.customer_accounts.account_status"
            assert (params["table_id"], params["column_name"]) == (str(ids["accounts"]), "status")


@pytest.mark.asyncio
async def test_a_third_value_makes_no_suggestion(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        await _pair(db, ids)
        async with db.acquire() as conn:
            await _profile(conn, ids["accounts"], {"active": 7, "inactive": 3, "suspended": 1})
        await _bind(ids, "Active", "active")
        assert await _found("antonym_value") == {}


@pytest.mark.asyncio
async def test_a_null_makes_no_suggestion(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        await _pair(db, ids)
        async with db.acquire() as conn:
            await _profile(conn, ids["accounts"], {"active": 7, "inactive": 3, None: 1})
        await _bind(ids, "Active", "active")
        assert await _found("antonym_value") == {}


@pytest.mark.asyncio
async def test_a_sampled_profile_proves_no_value_absent(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        await _pair(db, ids)
        async with db.acquire() as conn:
            await _profile(conn, ids["accounts"], {"active": 7, "inactive": 3}, sampled=True)
        await _bind(ids, "Active", "active")
        assert await _found("antonym_value") == {}


@pytest.mark.asyncio
async def test_both_sides_grounded_makes_no_suggestion(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        await _pair(db, ids)
        async with db.acquire() as conn:
            await _profile(conn, ids["accounts"], {"active": 7, "inactive": 3})
        await _bind(ids, "Active", "active")
        await _bind(ids, "Inactive", "inactive")
        assert await _found("antonym_value") == {}


@pytest.mark.asyncio
async def test_no_suggestion_without_the_antonym_or_with_a_third_valid_value(
    control_plane, monkeypatch
):
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        async with db.acquire() as conn:
            for name in ("Active", "Inactive"):
                await glossary_repo.add_edge(
                    conn, ids[name], ids["Account Status"], "VALID_VALUE_OF"
                )
            await _profile(conn, ids["accounts"], {"active": 7, "inactive": 3})
        await _bind(ids, "Active", "active")
        assert await _found("antonym_value") == {}  # not antonyms
        async with db.acquire() as conn:
            await glossary_repo.add_edge(conn, ids["Active"], ids["Inactive"], "ANTONYM_OF")
        assert ids["Inactive"] in await _found("antonym_value")
        async with db.acquire() as conn:
            await glossary_repo.add_edge(
                conn, ids["Lifecycle"], ids["Account Status"], "VALID_VALUE_OF"
            )
        assert await _found("antonym_value") == {}  # three valid values


@pytest.mark.asyncio
async def test_no_suggestion_for_a_column_never_profiled(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        await _pair(db, ids)
        await _bind(ids, "Active", "active")
        assert await _found("antonym_value") == {}


@pytest.mark.asyncio
async def test_a_value_ref_whose_column_ref_was_dropped_is_orphaned(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        await _pair(db, ids)
        await _bind(ids, "Active", "active")
        assert await _found("orphaned_value_ref") == {}
        async with db.acquire() as conn:
            await conn.execute_core(
                delete(glossary_term_refs).where(
                    (glossary_term_refs.c.table_id == ids["accounts"])
                    & (glossary_term_refs.c.column_name == "status")
                )
            )
        [finding] = (await _found("orphaned_value_ref"))[ids["Active"]]
        assert finding["code"] == "glossary.finding.orphaned_value_ref_dropped"
        assert finding["params"] == {
            "column": "sales.accounts.status",
            "table_id": str(ids["accounts"]),
            "column_name": "status",
            "value": "active",
        }


@pytest.mark.asyncio
async def test_a_value_ref_whose_column_ref_moved_is_orphaned(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        await _pair(db, ids)
        await _bind(ids, "Active", "active")
        async with db.acquire() as conn:
            await conn.execute_core(
                update(glossary_term_refs)
                .where(
                    (glossary_term_refs.c.table_id == ids["accounts"])
                    & (glossary_term_refs.c.column_name == "status")
                )
                .values(term_id=ids["Lifecycle"])
            )
        [finding] = (await _found("orphaned_value_ref"))[ids["Active"]]
        assert finding["code"] == "glossary.finding.orphaned_value_ref_moved"
        assert finding["params"]["column_term"] == "lifecycle"
        assert finding["params"]["value"] == "active"
        # Moved to a term Active is a valid value of: no longer orphaned.
        async with db.acquire() as conn:
            await glossary_repo.add_edge(conn, ids["Active"], ids["Lifecycle"], "VALID_VALUE_OF")
        assert await _found("orphaned_value_ref") == {}
