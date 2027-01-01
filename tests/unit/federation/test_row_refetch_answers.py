# Copyright (c) 2026 Kenneth Stott
# Canary: 5e1b7c40-92d3-4f6a-8a17-c3d60e9b2f58
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1865, REQ-1907, REQ-1915: a table replicated row by row never says a value or a filter is
held whole while a row it covers is gone. Rows are moved, changed and deleted at the source between
reads, with the clock passed on, on a DuckDB store and on a PostgreSQL one."""

# Requirements: REQ-1865, REQ-1907, REQ-1915

from __future__ import annotations

import asyncio
from datetime import datetime
from decimal import Decimal

import duckdb
import pytest

from provisa.core.models import Column, Table
from provisa.federation import store_writer
from tests.embedded_pg import own_database
from tests.unit.federation.test_row_replication_answers import (
    _ITEMS_REPLICA,
    _REPLICA,
    _DuckStore,
    _Shop,
)

pytestmark = pytest.mark.unit


class _PgStore:
    """A PostgreSQL store, which the engine reads in place."""

    dialect = "postgres"
    runtime = None

    def __init__(self, pg, database: str) -> None:
        self.dsn = pg.url(database)
        self._conninfo = pg.dsn(database)
        self.execute('CREATE SCHEMA "main"')

    def name(self, table: str) -> str:
        return f'"main"."{table}"'

    def execute(self, sql: str) -> tuple[list[str], list[tuple]]:
        import psycopg

        with psycopg.connect(self._conninfo) as con:
            cur = con.execute(sql.encode())
            if cur.description is None:
                return [], []
            return [d.name for d in cur.description], cur.fetchall()


class _MovingShop(_Shop):
    """The shop, with a source whose rows change between reads and a fetch that can be held once
    it has read them."""

    def __init__(self, store, monkeypatch) -> None:
        super().__init__(store, monkeypatch)
        self.after_read = None  # awaited once each keyed fetch has read the source

    def _wire(self, monkeypatch) -> None:
        super()._wire(monkeypatch)
        from provisa.events.source_loader import SourceRowLoader

        shop = self

        async def _load_keys(_loader, _source, table, columns, keys, **_k):
            shop.fetches.append(f"{columns} {sorted(keys)}")
            wanted = " OR ".join(
                " AND ".join(f"{c} = '{v}'" for c, v in zip(columns, key, strict=True))
                for key in keys
            )
            rows = shop.rows_of(f"SELECT * FROM sales.{table.table_name} WHERE {wanted}")
            if shop.after_read is not None:
                await shop.after_read()
            return rows

        monkeypatch.setattr(SourceRowLoader, "load_keys", _load_keys)

    def change(self, sql: str) -> None:
        self.source_db.execute(sql)

    def move(self, order: int, customer: int) -> None:
        self.change(f"UPDATE sales.orders SET customer_id = {customer} WHERE id = {order}")

    def age(self, seconds: int) -> None:
        for replica in (_REPLICA, _ITEMS_REPLICA):
            for name, columns in (
                (replica, ("_row_cached_at", "_row_expires_at")),
                (f"{replica}__filters", ("fetched_at",)),
            ):
                moved = ", ".join(f"{c} = {c} - INTERVAL '{seconds} seconds'" for c in columns)
                try:
                    self.store.execute(f"UPDATE {self.store.name(name)} SET {moved}")
                except Exception as exc:
                    if "does not exist" not in str(exc):  # nothing was fetched into it
                        raise

    async def by_amount(self, where: str) -> list[int]:
        """The orders a join on another column, ``amount``, answers."""
        return await self.answered(
            f"SELECT o.id FROM {self.store.name('customers')} AS c "
            f"JOIN {self.store.name(_REPLICA)} AS o ON o.amount = c.id WHERE {where} ORDER BY o.id"
        )

    async def held_back(self, read, meanwhile) -> None:
        """Begin ``read``, and let it land what it read only after ``meanwhile`` has run."""
        has_read, go_on = asyncio.Event(), asyncio.Event()

        async def _wait() -> None:
            self.after_read = None  # only the first fetch waits
            has_read.set()
            await go_on.wait()

        self.after_read = _wait
        slow = asyncio.create_task(read)
        reading = asyncio.create_task(has_read.wait())
        await asyncio.wait({slow, reading}, return_when=asyncio.FIRST_COMPLETED)
        if slow.done():  # it failed before it read the source: say why, and wait for nothing
            reading.cancel()
            await slow
            raise AssertionError("the read asked the source for nothing")
        try:
            await meanwhile()
        finally:
            go_on.set()
            await slow


@pytest.fixture(params=["duckdb", "postgres"])
def shop(request, tmp_path, monkeypatch):
    store_writer.dispose_shared_stores()
    if request.param == "duckdb":
        yield _MovingShop(_DuckStore(tmp_path), monkeypatch)
    else:
        pg = request.getfixturevalue("embedded_postgres")
        with own_database(pg, "row_refetch") as database:
            yield _MovingShop(_PgStore(pg, database), monkeypatch)
            store_writer.dispose_shared_stores()
    store_writer.dispose_shared_stores()


# -- a row that no longer holds the value fetched again --------------------------------------------


async def test_an_order_moved_to_a_customer_already_read_is_still_answered(shop):
    assert await shop.joined("c.id = 5") == [42, 43, 44]
    shop.age(200)
    assert await shop.joined("c.id = 6") == [50, 51]
    shop.move(42, 6)
    shop.age(150)
    assert await shop.joined("c.id IN (5, 6)") == [42, 43, 44, 50, 51]
    # Customer 5 again, then the one order it no longer has.
    assert shop.fetches[2:] == ["['customer_id'] [(5,)]", "['id'] [(42,)]"]
    assert shop.held("customer_id = 6") == [42, 50, 51]


async def test_a_join_fetched_again_leaves_a_filter_its_rows(shop):
    assert await shop.joined("c.id = 5") == [42, 43, 44]
    shop.age(200)
    assert await shop.by_filter("amount = 10") == [42]
    shop.move(42, 99)
    shop.age(150)
    assert await shop.joined("c.id = 5") == [43, 44]
    assert await shop.by_filter("amount = 10") == [42]
    assert shop.fetches.count("filter") == 1


async def test_a_join_fetched_again_leaves_another_columns_join_its_rows(shop):
    shop.change("INSERT INTO sales.orders VALUES (45, 5, 7)")
    assert await shop.joined("c.id = 5") == [42, 43, 44, 45]
    shop.age(200)
    assert await shop.by_amount("c.id = 7") == [45]
    shop.move(45, 99)
    shop.age(150)
    assert await shop.joined("c.id = 5") == [42, 43, 44]
    assert await shop.by_amount("c.id = 7") == [45]
    assert shop.fetches.count("['amount'] [(7,)]") == 1


async def test_a_filter_fetched_again_leaves_another_filter_and_a_join_their_rows(shop):
    assert await shop.by_filter("customer_id = 5") == [42, 43, 44]
    shop.age(200)
    assert await shop.by_filter("amount < 100") == [42, 50]
    assert await shop.joined("c.id = 6") == [50, 51]
    shop.move(42, 6)
    shop.age(150)
    assert await shop.by_filter("customer_id = 5") == [43, 44]
    assert await shop.by_filter("amount < 100") == [42, 50]
    assert await shop.joined("c.id = 6") == [42, 50, 51]
    assert shop.fetches.count("filter") == 3


async def test_an_order_deleted_at_the_source_goes_from_every_answer(shop):
    assert await shop.joined("c.id = 5") == [42, 43, 44]
    assert await shop.by_filter("amount = 10") == [42]
    shop.change("DELETE FROM sales.orders WHERE id = 42")
    shop.age(301)
    assert await shop.joined("c.id = 5") == [43, 44]
    assert shop.held() == [43, 44]
    shop.change("DELETE FROM sales.orders WHERE id = 43")
    shop.age(301)
    assert await shop.by_filter("customer_id = 5") == [44]
    assert shop.held() == [44]


async def test_the_store_is_not_held_while_the_source_is_asked_for_a_moved_row(shop):
    assert await shop.joined("c.id = 5") == [42, 43, 44]
    shop.move(42, 6)
    shop.age(301)
    seen: list[list[int]] = []

    async def _look() -> None:
        shop.store.execute(f"DELETE FROM {shop.store.name(_REPLICA)} WHERE id = 0")
        seen.append(shop.held())

    shop.after_read = _look
    assert await shop.joined("c.id = 5") == [43, 44]
    # Nothing of the fetch is there to be read until all of it is.
    assert seen == [[42, 43, 44], [42, 43, 44]]


async def test_rows_reaped_leave_a_newer_record_the_rows_it_covers(shop):
    from provisa.events.row_materialize_lifecycle import reap_expired_rows

    assert await shop.joined("c.id = 5") == [42, 43, 44]
    shop.age(200)
    assert await shop.by_filter("amount = 10") == [42]
    shop.age(161)
    reaped = await reap_expired_rows(
        shop.state,
        node="shop",
        schema_name="sales",
        table_name="orders",
        pk_columns=["id"],
        reap_grace_period=60.0,
        batch_size=2,
    )
    assert reaped == 2
    assert await shop.by_filter("amount = 10") == [42]
    assert shop.fetches.count("filter") == 1
    assert await shop.joined("c.id = 5") == [42, 43, 44]


async def test_a_row_whose_key_the_source_gives_in_another_form_is_kept(shop, monkeypatch):
    """A numeric key asked for as a decimal and given back as a float is the row just landed, not
    one the source no longer has."""
    from provisa.events.source_loader import SourceRowLoader

    async def _load_keys(*_a, **_k):
        return [{"id": 0.1, "customer_id": 5, "amount": 10}]

    shop.table.columns[0].data_type = "numeric(10,2)"
    monkeypatch.setattr(SourceRowLoader, "load_keys", _load_keys)
    assert await shop.by_key(Decimal("0.1")) == [Decimal("0.10")]


# -- two fetches at once: the one begun first never lands over the other's rows --------------------


@pytest.mark.parametrize("read", ["join", "key"])
async def test_a_slower_fetch_does_not_land_over_a_newer_row(shop, read):
    async def _changed() -> None:
        shop.change("UPDATE sales.orders SET amount = 10 WHERE id = 43")
        assert await shop.by_filter("amount = 10") == [42, 43]

    slow = shop.joined("c.id = 5") if read == "join" else shop.by_key(43)
    await shop.held_back(slow, _changed)
    assert await shop.by_filter("amount = 10") == [42, 43]
    assert shop.fetches.count("filter") == 1


@pytest.mark.parametrize("read", ["join", "key"])
async def test_a_slower_fetch_that_missed_a_new_row_does_not_take_it_away(shop, read):
    async def _added() -> None:
        shop.change("INSERT INTO sales.orders VALUES (45, 7, 10)")
        assert await shop.by_filter("amount = 10") == [42, 45]

    await shop.held_back(shop.joined("c.id = 7") if read == "join" else shop.by_key(45), _added)
    assert await shop.by_filter("amount = 10") == [42, 45]
    assert shop.fetches.count("filter") == 1


async def test_a_slower_fetch_knows_a_newer_row_by_a_key_in_another_form(shop, monkeypatch):
    """The store gives a numeric key as a Decimal, the source as a float."""
    from provisa.events.source_loader import SourceRowLoader

    shop.table.columns[0].data_type = "numeric(10,2)"
    shop.change("ALTER TABLE sales.orders ALTER id TYPE DECIMAL(10, 2)")
    shop.change("INSERT INTO sales.orders VALUES (0.1, 7, 5)")
    load_keys = SourceRowLoader.load_keys

    async def _in_floats(loader, source, table, columns, keys, **k):
        rows = await load_keys(loader, source, table, columns, keys, **k)
        return [{**row, "id": float(row["id"])} for row in rows] if columns == ["id"] else rows

    monkeypatch.setattr(SourceRowLoader, "load_keys", _in_floats)

    async def _changed() -> None:
        shop.change("UPDATE sales.orders SET amount = 77 WHERE id = 0.1")
        assert await shop.joined("c.id = 7") == [Decimal("0.10")]

    await shop.held_back(shop.by_key(Decimal("0.1")), _changed)
    assert shop.held("amount = 77") == [Decimal("0.10")]


async def test_a_uuid_key_is_the_same_row_at_the_next_fetch(shop):
    names = [f"6f1c0c9e-8a3e-4a9e-9d5b-00000000000{n}" for n in range(3)]
    shop.table.columns[0].data_type = "uuid"
    shop.change("DROP TABLE sales.orders")
    shop.change("CREATE TABLE sales.orders (id UUID, customer_id INTEGER, amount INTEGER)")
    for name in names:
        shop.change(f"INSERT INTO sales.orders VALUES ('{name}', 5, 10)")
    assert [str(i) for i in await shop.joined("c.id = 5")] == names
    shop.change(f"UPDATE sales.orders SET customer_id = 6 WHERE id = '{names[0]}'")
    shop.change(f"DELETE FROM sales.orders WHERE id = '{names[1]}'")
    shop.age(301)
    assert [str(i) for i in await shop.joined("c.id = 5")] == names[2:]
    # The value again, then the two rows it no longer has: not the one it still has.
    assert len(shop.fetches) == 3
    assert names[2] not in shop.fetches[-1]


# -- the keys a statement asks for -----------------------------------------------------------------


@pytest.mark.parametrize("join", ["JOIN {x} USING (amount)", "NATURAL JOIN {x}"])
async def test_a_join_that_names_its_columns_once_does_not_hide_the_keys(shop, join):
    prices = "(SELECT 10 AS amount, 1 AS w UNION ALL SELECT 200, 2) AS x"
    assert await shop.joined("c.id = 5", then=join.format(x=prices)) == [42, 43]


async def test_a_join_inside_a_subquery_is_not_probed_as_the_statements_own(shop):
    assert await shop.by_filter("amount > 100") == [43, 44, 51]
    sql = (
        f"SELECT q.oo FROM (SELECT c.id AS cc, o.id AS oo FROM {shop.store.name('customers')} AS c "
        f"JOIN {shop.store.name(_REPLICA)} AS o ON o.customer_id = c.id WHERE o.amount > 100) AS q "
        "ORDER BY q.oo"
    )
    assert await shop.answered(sql) == [43, 44, 51]
    assert shop.fetches == ["filter"]


def _text_customers(tmp_path, monkeypatch) -> _MovingShop:
    """A shop whose orders name their customer in text."""
    shop = _MovingShop(_DuckStore(tmp_path), monkeypatch)
    shop.change("ALTER TABLE sales.orders ALTER customer_id TYPE VARCHAR")
    shop.table.columns[1].data_type = "varchar"
    return shop


async def test_a_text_condition_is_not_asked_of_the_number_it_is_joined_to(tmp_path, monkeypatch):
    shop = _text_customers(tmp_path, monkeypatch)
    assert await shop.joined("o.customer_id LIKE '5%'") == [42, 43, 44]


async def test_a_text_condition_narrows_the_keys_of_a_text_column(tmp_path, monkeypatch):
    shop = _text_customers(tmp_path, monkeypatch)
    shop.change("UPDATE sales.orders SET customer_id = 'five' WHERE customer_id = '5'")
    customers = Table(
        source_id="shop",
        domain_id="d",
        schema_name="sales",
        table_name="customers",
        columns=[
            Column(name="id", visible_to=["r"], data_type="integer", is_primary_key=True),
            Column(name="name", visible_to=["r"], data_type="varchar"),
        ],
    )

    async def _tables(_state, *_a):
        return [shop.table, shop.items, customers]

    monkeypatch.setattr("provisa.federation.registry_view.registered_tables", _tables)
    sql = (
        f"SELECT o.id FROM {shop.store.name('customers')} AS c "
        f"JOIN {shop.store.name(_REPLICA)} AS o ON o.customer_id = c.name "
        "WHERE o.customer_id LIKE 'f%' ORDER BY o.id"
    )
    assert await shop.answered(sql) == [42, 43, 44]
    assert shop.fetches == ["['customer_id'] [('five',)]"]


# -- the DuckDB store ------------------------------------------------------------------------------


def test_a_store_with_no_file_yet_has_recorded_no_fetch(tmp_path):
    from provisa.federation.materialize_broker import get_broker

    assert get_broker(f"{tmp_path}/new.duckdb").filters_fetched_at("main", "t", ["d"]) == {}


def test_a_row_held_under_a_value_that_is_no_number_is_asked_for_too():
    from provisa.federation.store_connection import replace_joined_rows_duckdb_native

    con = duckdb.connect()
    con.execute(
        "CREATE TABLE r (id INTEGER, x DOUBLE, _row_cached_at TIMESTAMP, _row_expires_at TIMESTAMP)"
    )
    con.execute(
        "INSERT INTO r VALUES (1, 'NaN', '2026-01-01', '2026-01-02'), (2, 1.5, now(), now())"
    )
    left = replace_joined_rows_duckdb_native(
        con,
        catalog="memory",
        schema="main",
        table="r",
        columns=[],
        pk_columns=["id"],
        by="x",
        values=[float("nan")],
        parts=[],
        asked=[],
        recorded=[],
        fetched_at=datetime(2026, 1, 3),
    )
    assert left == [(1,)]
