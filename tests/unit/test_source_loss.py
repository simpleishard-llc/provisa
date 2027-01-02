# Copyright (c) 2027 Kenneth Stott
# Canary: 90b6c2f4-51ad-4e37-8c0a-d23f7be1a968
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A table or column missing at its source is kept and raised as a finding (REQ-1387, amended
2026-11-14, A SOURCE LOSS IS A FINDING): the gRPC refresh, the column check, what a read of a
missing column is answered, and Context Health's list."""

# Requirements: REQ-1387

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import func, insert, select, update

from provisa.api import column_drift
from provisa.api.admin import context_views_router, grpc_remote_router
from provisa.api.admin.db_queries import fetch_tables
from provisa.compiler.drifted_columns import drifted
from provisa.core.json_refusal import JsonColumnDrift
from provisa.core.listed_types import Listed
from provisa.core.models import Column, Table
from provisa.core.repositories import source_loss
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import domains, registered_tables, sources
from provisa.graphql_remote.executor import with_registered_columns

WHOLE = source_loss.WHOLE_TABLE


@pytest.fixture
async def plane(control_plane) -> Any:
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="hr", type="grpc_remote"))
        await conn.execute_core(insert(sources).values(id="shop", type="postgresql"))
        await conn.execute_core(insert(domains).values(id="sales"))
    return db


async def _losses(db: Any) -> dict[tuple[str, str], Any]:
    async with db.acquire() as conn:
        return {(r.table_name, r.column_name): r.found_at for r in await source_loss.listed(conn)}


async def _save(db: Any, source: str, name: str, *columns: str, schema: str = "public") -> int:
    async with db.acquire() as conn:
        table_id = await table_repo.upsert(
            conn,
            Table(
                source_id=source,
                domain_id="sales",
                schema_name=schema,
                table_name=name,
                columns=[
                    Column(name=c, data_type="integer", listed_type="integer", visible_to=[])
                    for c in columns
                ],
            ),
        )
    assert table_id is not None
    return table_id


# --- what is stored ------------------------------------------------------------------------------


async def test_settling_records_a_loss_once_and_ends_it_when_the_object_is_back(plane):
    await _save(plane, "shop", "orders", "id", "total")
    await _save(plane, "shop", "carts", "id")
    orders, carts = ("shop", "public", "orders"), ("shop", "public", "carts")
    async with plane.acquire() as conn:
        found = {orders: frozenset({"total"}), carts: frozenset({WHOLE})}
        assert await source_loss.settle(conn, found) is True
    first = await _losses(plane)
    assert set(first) == {("orders", "total"), ("carts", WHOLE)}
    async with plane.acquire() as conn:
        assert await source_loss.settle(conn, found) is False  # the same again writes nothing
        assert await source_loss.settle(conn, {orders: frozenset()}) is True
    # carts was not asked about, so what was found of it stands.
    assert await _losses(plane) == {("carts", WHOLE): first["carts", WHOLE]}


# --- a gRPC source's refresh ---------------------------------------------------------------------


def _query(method: str, *fields: str) -> SimpleNamespace:
    return SimpleNamespace(
        service="Staff",
        method=method,
        full_method_path=f"/hr.Staff/{method}",
        columns=[SimpleNamespace(name=f, type="integer", object_fields=[]) for f in fields],
        input_fields=[],
        by_keys={},
    )


async def _grpc_refresh(db: Any, *queries: SimpleNamespace, first: bool = False) -> None:
    async with db.acquire() as conn:
        registered = None
        if not first:
            registered = await grpc_remote_router.registered_query_tables(conn, "hr")
        await grpc_remote_router._register_schema(
            "hr", list(queries), conn, "ns", "sales", registered
        )


async def test_what_a_proto_no_longer_has_is_kept_and_recorded_missing_until_it_is_back(plane):
    people, teams = _query("People", "id", "fax"), _query("Teams", "id")
    await _grpc_refresh(plane, people, teams, first=True)
    async with plane.acquire() as conn:
        held = await fetch_tables(conn)

    await _grpc_refresh(plane, _query("People", "id"))
    assert set(await _losses(plane)) == {("ns__Staff__People", "fax"), ("ns__Staff__Teams", WHOLE)}
    async with plane.acquire() as conn:
        now = await fetch_tables(conn)
    assert [(t["id"], [c["column_name"] for c in t["columns"]]) for t in now] == [
        (t["id"], [c["column_name"] for c in t["columns"]]) for t in held
    ]
    # Only the missing column is refused; the table's others are read.
    marked = {
        (t["table_name"], c["column_name"])
        for t in now
        for c in t["columns"]
        if drifted(t["table_name"], c)
    }
    assert marked == {("ns__Staff__People", "fax")}

    await _grpc_refresh(plane, people, teams)
    assert await _losses(plane) == {}


async def test_a_grpc_refresh_puts_back_nothing_a_person_took_out(plane):
    people, teams = _query("People", "id", "fax"), _query("Teams", "id")
    await _grpc_refresh(plane, people, teams, first=True)
    async with plane.acquire() as conn:
        ids = {t["table_name"]: t["id"] for t in await fetch_tables(conn)}
        await table_repo.delete(conn, ids["ns__Staff__Teams"])
    for queries in ((people, teams), (people,)):
        await _grpc_refresh(plane, *queries)
        assert await _losses(plane) == {}
        async with plane.acquire() as conn:
            assert [t["table_name"] for t in await fetch_tables(conn)] == ["ns__Staff__People"]


# --- the column check ----------------------------------------------------------------------------


class _Source:
    """What the source ``shop`` answers: its tables' columns, None for one not reached."""

    def __init__(self, **tables: list[str]) -> None:
        self.tables: dict[str, list[str]] | None = tables

    async def listing(self, _source: str, _schema: str, table: str) -> list[Any]:
        if self.tables is None:
            raise ConnectionError("shop is down")
        return [
            SimpleNamespace(name=c, native_type=None, data_type="integer", listed_by=None)
            for c in self.tables.get(table, [])
        ]

    async def offered(self, _source: str, _schema: str) -> list[Any]:
        if self.tables is None:
            return []  # the listing of tables degrades to none
        return [SimpleNamespace(name=t) for t in self.tables]


async def _check(db: Any, source: _Source, kind: str = "postgresql") -> dict:
    async with db.acquire() as conn:
        tables = [t for t in await fetch_tables(conn) if t["source_id"] == "shop"]
    recorded = {
        (t["source_id"], t["schema_name"], t["table_name"], c["column_name"]): Listed("integer")
        for t in tables
        for c in t["columns"]
        if c["listed_type"]
    }
    missing = column_drift.Missing(source.offered)
    await column_drift.found(tables, source.listing, {}, recorded, {"shop": kind}, missing)
    async with db.acquire() as conn:
        await source_loss.settle(conn, missing.found)
    return missing.found


async def test_the_check_finds_a_lost_column_and_table_and_both_back(plane):
    await _save(plane, "shop", "orders", "id", "total")
    await _save(plane, "shop", "carts", "id")
    assert set(await _losses(plane)) == set()
    await _check(plane, _Source(orders=["ID"]))  # a name's case is the lister's own
    assert set(await _losses(plane)) == {("orders", "total"), ("carts", WHOLE)}
    async with plane.acquire() as conn:
        kept = {t["table_name"]: len(t["columns"]) for t in await fetch_tables(conn)}
    assert kept == {"orders": 2, "carts": 1}

    down = _Source()
    down.tables = None
    assert await _check(plane, down) == {}  # a source not reached loses nothing, and ends nothing
    assert set(await _losses(plane)) == {("orders", "total"), ("carts", WHOLE)}

    await _check(plane, _Source(orders=["id", "total"], carts=["id"]))
    assert await _losses(plane) == {}


async def test_a_source_not_reached_has_lost_nothing(plane):
    await _save(plane, "shop", "orders", "id")
    down = _Source()
    down.tables = None
    await _check(plane, down)
    await _check(plane, _Source())  # lists no table at all
    assert await _losses(plane) == {}


async def test_a_column_the_source_never_listed_and_a_sampled_one_are_not_judged(plane):
    table_id = await _save(plane, "shop", "orders", "id", "computed")
    from provisa.core.schema_org import table_columns

    async with plane.acquire() as conn:
        await conn.execute_core(
            update(table_columns)
            .where(table_columns.c.table_id == table_id, table_columns.c.column_name == "computed")
            .values(listed_type=None)
        )
    await _check(plane, _Source(orders=["id"]))
    assert await _losses(plane) == {}
    await _check(plane, _Source(orders=["other"]), kind="mongodb")
    assert await _losses(plane) == {}


# --- reads ---------------------------------------------------------------------------------------


def test_a_remote_graphql_read_leaves_out_a_column_missing_at_its_source():
    listed = [{"name": "id", "type": "integer"}, {"name": "faxNumber", "type": "text"}]
    registered = [("id", "integer", None), ("fax_number", "varchar", None), ("x", "text", None)]
    assert [c["name"] for c in with_registered_columns(listed, registered, ["fax_number"])] == [
        "id",
        "x",
    ]


def test_a_read_of_a_missing_column_is_refused_by_name():
    refusal = JsonColumnDrift("contacts", "fax", None, None)
    assert refusal.code == "model.column_missing_at_source"
    assert refusal.params == {"table": "contacts", "column": "fax"}
    assert str(refusal) == "model.column_missing_at_source: contacts.fax is missing at its source"


# --- Context Health ------------------------------------------------------------------------------


@pytest.fixture
def health(plane, monkeypatch):
    """The endpoint over ``plane`` for a caller who reads all but the tables in ``unread``."""
    unread: set[int] = set()

    async def pool() -> Any:
        return plane

    from provisa.api.admin import read_rights

    monkeypatch.setattr(context_views_router, "_pool", pool)
    monkeypatch.setattr(context_views_router, "_require_glossary_read", lambda _r: None)
    monkeypatch.setattr(context_views_router, "require_active_org_id", lambda _r: "org")
    monkeypatch.setattr(
        read_rights,
        "reader_for_request",
        lambda _r: SimpleNamespace(column=lambda table_id, _column: table_id not in unread),
    )

    async def read(domains_: list[str] | None = None) -> dict:
        return await context_views_router.source_losses(SimpleNamespace(), domains_)  # type: ignore[arg-type]

    return SimpleNamespace(read=read, unread=unread)


async def test_context_health_lists_what_is_missing_and_counts_what_the_caller_cannot_read(
    plane, health
):
    orders = await _save(plane, "shop", "orders", "id", "total")
    carts = await _save(plane, "shop", "carts", "id")
    await _check(plane, _Source(orders=["id"]))
    answer = await health.read()
    assert (answer["count"], answer["hidden"]) == (2, 0)
    assert [(r["tableId"], r["tableRef"], r["column"]) for r in answer["losses"]] == [
        (carts, "shop.public.carts", None),
        (orders, "shop.public.orders", "total"),
    ]
    assert all(r["foundAt"] for r in answer["losses"])
    assert (await health.read(["hr"]))["count"] == 0  # no table of that domain

    health.unread.add(carts)
    answer = await health.read()
    assert (answer["count"], answer["hidden"]) == (2, 1)
    assert [r["tableId"] for r in answer["losses"]] == [orders]

    async with plane.acquire() as conn:
        await table_repo.delete(conn, orders)  # a person takes it out: no longer a finding
        assert (
            await conn.execute_core(
                select(func.count())
                .select_from(registered_tables)
                .where(registered_tables.c.retired.is_(True))
            )
        ).scalar() == 1
    assert (await health.read())["count"] == 1
