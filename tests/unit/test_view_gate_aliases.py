# Copyright (c) 2026 Kenneth Stott
# Canary: b36c2f10-6a89-48b7-bcfb-ca435088ee69
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A view reads a table and its columns by any name SQL gives them, and the dependency guard finds
it by each: the registered name, the alias, and the name the naming convention serves. Dropping
the column or deleting the table under it is refused, as it is under a metric (REQ-2438). A name
qualified by another table's domain or schema is that table's, and blocks nothing here."""

# Requirements: REQ-1918, REQ-1969, REQ-2438

from __future__ import annotations

import pytest
from sqlalchemy import insert, select

from provisa.core.database import Database
from provisa.core.models import Column, RLSRule, Table
from provisa.core.repositories import integrity
from provisa.core.repositories import rls as rls_repo
from provisa.core.repositories import table as table_repo
from provisa.core.repositories.integrity import ObjectRef
from provisa.core.schema_org import (
    domains,
    materialized_views,
    registered_tables,
    sources,
    table_columns,
)


def _table(name: str, *columns: str | tuple[str, str], **more) -> Table:
    """A table of the ``sales`` domain; a column given as a pair is (name, alias)."""
    named = [c if isinstance(c, tuple) else (c, None) for c in columns]
    return Table(
        **{
            "source_id": "pg",
            "domain_id": "sales",
            "schema_name": "public",
            "table_name": name,
            "columns": [
                Column(name=c, alias=alias, visible_to=["analyst"], data_type="integer")
                for c, alias in named
            ],
            **more,
        }
    )


def _orders(*columns: str | tuple[str, str]) -> Table:
    return _table("orders_raw", *columns, alias="bookings")


@pytest.fixture
async def plane(control_plane) -> Database:
    """``orders_raw``, served as ``bookings`` with its ``qty`` as ``seats``."""
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
        for domain in ("sales", "raw"):
            await conn.execute_core(insert(domains).values(id=domain))
        await table_repo.upsert(conn, _orders("id", ("qty", "seats"), "customerId"))
    return db


async def _id(conn, name: str) -> int:
    t = registered_tables
    return (await conn.execute_core(select(t.c.id).where(t.c.table_name == name))).scalar_one()


async def _view(conn, name: str, sql: str, *columns: str | tuple[str, str], **more) -> int:
    await table_repo.upsert(conn, _table(name, *(columns or ("id",)), view_sql=sql, **more))
    return await _id(conn, name)


async def _blocks_delete(conn, name: str) -> list[ObjectRef]:
    return [d.ref for d in await integrity.guard(conn, ObjectRef("table", await _id(conn, name)))]


async def _blocks_drop(conn, name: str, column: str) -> list[ObjectRef]:
    found = await integrity.column_dependents(conn, await _id(conn, name), column)
    return [d.ref for d in found]


# --- a column ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("sql", "column"),
    [
        ("SELECT seats FROM bookings", "qty"),
        ("SELECT b.seats FROM bookings b", "qty"),
        ("SELECT b.id FROM sales.bookings b WHERE b.seats > 1", "qty"),
        ("SELECT bookings.qty FROM bookings", "qty"),
        ("SELECT o.seats FROM orders_raw o", "qty"),
        ("SELECT o.qty FROM public.orders_raw o", "qty"),
        ("SELECT b.Seats FROM Bookings b", "qty"),
        ("SELECT b.customer_id FROM bookings b", "customerId"),
        ('SELECT o."customerId" FROM orders_raw o', "customerId"),
    ],
)
async def test_a_view_is_found_by_any_name_it_gives_a_column(plane, sql, column):
    async with plane.acquire() as conn:
        view = await _view(conn, "v", sql)
        assert await _blocks_drop(conn, "orders_raw", column) == [ObjectRef("table", view)]


async def test_dropping_a_column_a_view_reads_by_alias_is_refused_and_nothing_changes(plane):
    async with plane.acquire() as conn:
        await _view(conn, "v", "SELECT b.seats FROM bookings b")
        with pytest.raises(table_repo.ColumnDropRefused) as refused:
            await table_repo.upsert(conn, _orders("id", "customerId"))
        assert list(refused.value.columns) == ["qty"]
        held = await conn.execute_core(
            select(table_columns.c.retired).where(
                table_columns.c.table_id == await _id(conn, "orders_raw"),
                table_columns.c.column_name == "qty",
            )
        )
        assert held.scalar_one() is False


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT b.id FROM bookings b",
        "SELECT r.seats FROM raw.bookings r",
        "WITH bookings AS (SELECT seats FROM raw.trips) SELECT bookings.seats FROM bookings",
        "SELECT bookings.seats FROM (SELECT seats FROM raw.trips) AS bookings",
    ],
    ids=["another column", "another domain", "a CTE", "a derived table"],
)
async def test_a_view_that_does_not_read_the_column_does_not_hold_it(plane, sql):
    async with plane.acquire() as conn:
        await _view(conn, "v", sql)
        assert await _blocks_drop(conn, "orders_raw", "qty") == []


async def test_a_retired_columns_name_does_not_hide_the_column_now_served_by_it(plane):
    async with plane.acquire() as conn:
        orders = await _id(conn, "orders_raw")
        await conn.execute_core(
            insert(table_columns).values(table_id=orders, column_name="seats", retired=True)
        )
        view = await _view(conn, "v", "SELECT seats FROM bookings")
        assert await _blocks_drop(conn, "orders_raw", "qty") == [ObjectRef("table", view)]


async def test_a_row_filter_naming_the_column_by_alias_holds_it(plane):
    async with plane.acquire() as conn:
        rule = RLSRule(
            table_id="bookings", role_id="analyst", filter="seats > 1", description="Test rule."
        )
        await rls_repo.upsert(conn, rule)
        assert [r.kind for r in await _blocks_drop(conn, "orders_raw", "qty")] == ["row_filter"]


# --- a table -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT id FROM bookings",
        "SELECT b.id FROM sales.bookings b",
        "SELECT id FROM Sales.Bookings",
        "SELECT id FROM orders_raw",
        "SELECT * FROM match_1('sales.bookings', 'raw.trips') AS m",
    ],
)
async def test_a_view_is_found_by_any_name_it_gives_a_table(plane, sql):
    async with plane.acquire() as conn:
        view = await _view(conn, "v", sql)
        assert await _blocks_delete(conn, "orders_raw") == [ObjectRef("table", view)]
        with pytest.raises(table_repo.TableDeleteRefused):
            await table_repo.delete(conn, await _id(conn, "orders_raw"))


async def test_a_materialized_views_own_sql_is_read_by_alias_too(plane):
    async with plane.acquire() as conn:
        await conn.execute_core(
            insert(materialized_views).values(
                id="booked",
                source_tables=[],
                target_catalog="mat_store",
                target_schema="public",
                target_table="booked",
                custom_sql="SELECT b.seats FROM sales.bookings b",
            )
        )
        mv = [ObjectRef("materialized_view", "booked")]
        assert await _blocks_delete(conn, "orders_raw") == mv
        assert await _blocks_drop(conn, "orders_raw", "qty") == mv


async def test_a_name_in_another_domain_is_that_domains_table(plane):
    """``clean_orders``, served as ``orders``, reads ``raw.orders``: neither it nor a reader of
    ``raw.orders`` is taken for a reader of it."""
    async with plane.acquire() as conn:
        await table_repo.upsert(
            conn, _table("orders", "id", domain_id="raw", schema_name="landing")
        )
        clean = await _view(conn, "clean_orders", "SELECT id FROM raw.orders", alias="orders")
        other = await _view(conn, "v", "SELECT o.id FROM raw.orders o")
        assert await _blocks_delete(conn, "clean_orders") == []
        assert await _blocks_drop(conn, "clean_orders", "id") == []
        assert await _blocks_delete(conn, "orders") == [
            ObjectRef("table", clean),
            ObjectRef("table", other),
        ]


# --- a view over a view --------------------------------------------------------------------------


async def test_a_view_read_by_alias_is_held_by_the_view_over_it(plane):
    async with plane.acquire() as conn:
        await _view(
            conn, "v_low", "SELECT id, seats AS n FROM bookings", "id", ("n", "places"), alias="low"
        )
        high = await _view(conn, "v_high", "SELECT l.places FROM low l", "places")
        assert await _blocks_delete(conn, "v_low") == [ObjectRef("table", high)]
        assert await _blocks_drop(conn, "v_low", "n") == [ObjectRef("table", high)]
        assert await _blocks_delete(conn, "v_high") == []


async def test_views_that_would_read_each_other_by_alias_are_refused_at_save(plane):
    """Saved, each would hold the other and neither could be deleted."""
    async with plane.acquire() as conn:
        await _view(conn, "v_a", "SELECT 1 AS id", alias="low")
        await _view(conn, "v_b", "SELECT id FROM sales.low", alias="high")
        with pytest.raises(table_repo.ViewLoopRefused) as refused:
            await _view(conn, "v_a", "SELECT id FROM high", alias="low")
        assert refused.value.loop == ["v_a", "v_b", "v_a"]


async def test_a_view_that_reads_the_alias_it_is_saved_under_is_refused(plane):
    async with plane.acquire() as conn:
        with pytest.raises(table_repo.ViewLoopRefused) as refused:
            await _view(conn, "v_a", "SELECT id FROM sales.low", alias="low")
        assert refused.value.loop == ["v_a", "v_a"]


@pytest.mark.parametrize("read", ["raw.orders", "orders"])
async def test_a_view_served_by_the_name_of_the_table_it_reads_is_no_loop(plane, read):
    async with plane.acquire() as conn:
        await table_repo.upsert(
            conn, _table("orders", "id", domain_id="raw", schema_name="landing")
        )
        await _view(conn, "clean_orders", f"SELECT id FROM {read}", alias="orders")
