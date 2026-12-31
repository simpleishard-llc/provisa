# Copyright (c) 2026 Kenneth Stott
# Canary: 0d6f5a0e-3b7c-4c55-9d0e-6a1f0c7f2b91
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1865, REQ-1907, REQ-1915: what a table replicated row by row answers, with real rows in a
real source and a real store (an embedded DuckDB file, and SQLite for the stores written through
SQLAlchemy). A statement is served as the read path serves it: its key and filter bounds, then the
join pushdown, then the statement itself on the store."""

# Requirements: REQ-1865, REQ-1907, REQ-1915, REQ-2031

from __future__ import annotations

import itertools
import sqlite3
from datetime import datetime, timedelta
from types import SimpleNamespace

import duckdb
import pyarrow as pa
import pytest
import sqlglot
import sqlglot.expressions as exp

import provisa.federation.query_residency as qr
from provisa.api.errors import RowLevelFilterRequired
from provisa.compiler.pk_bounds import FilterBound, PkBound
from provisa.compiler.sql_literals import literal_expr
from provisa.core.models import Column, Source, Table
from provisa.federation import store_writer
from provisa.federation.replica_address import ReplicaAddress, replica_table_name
from provisa.pgwire import _pipeline
from provisa.transpiler.bind_style import BoundStatement
from tests.bound_statements import Binds

pytestmark = pytest.mark.unit

_REPLICA = replica_table_name("shop", "sales", "orders")
_ITEMS_REPLICA = replica_table_name("shop", "sales", "items")
_ITEMS = [(1, 42), (2, 43), (3, 43), (4, 44), (5, 50)]
_ORDERS = [(42, 5, 10), (43, 5, 200), (44, 5, 300), (50, 6, 20), (51, 6, 400)]


def _sorted(rows: list[tuple]) -> list[tuple]:
    return sorted((tuple(row) for row in rows), key=repr)


def _with_values(tree: exp.Expr, params: list | None) -> exp.Expr:
    """``tree`` with each parameter written as the value it is given."""

    def value(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Parameter):
            return exp.convert((params or [])[int(node.this.this) - 1])
        return node

    return tree.transform(value)


class _DuckStore:
    """An embedded DuckDB store, written through its broker as the engine's runtime writes it."""

    dialect = "duckdb"

    def __init__(self, tmp_path) -> None:
        from provisa.federation.materialize_broker import get_broker

        self.dsn = f"duckdb:///{tmp_path}/store.duckdb"
        self.broker = get_broker(f"{tmp_path}/store.duckdb")
        self.runtime = SimpleNamespace(
            _store_is_duckdb=lambda: True,
            ensure_materialize_attached=lambda: "mat_store",
            _store_broker=self.broker,
        )

    def name(self, table: str) -> str:
        return f'mat_store."main"."{table}"'

    def execute(self, sql: str) -> tuple[list[str], list[tuple]]:
        if not sql.lstrip().upper().startswith("SELECT"):
            return [], self.broker.execute(sql)
        table = self.broker.read_arrow(sql)
        rows = list(zip(*[c.to_pylist() for c in table.columns], strict=True))
        return table.column_names, rows


class _SqliteStore:
    """A store written through SQLAlchemy; the engine reads the same file."""

    dialect = "sqlite"

    def __init__(self, tmp_path) -> None:
        self.path = f"{tmp_path}/store.db"
        self.dsn = f"sqlite:///{self.path}"
        self.runtime = None

    def name(self, table: str) -> str:
        return f'"main"."{table}"'

    def execute(self, sql: str) -> tuple[list[str], list[tuple]]:
        con = sqlite3.connect(self.path)
        try:
            cur = con.execute(sql)
            rows = cur.fetchall()
            con.commit()
            return [d[0] for d in cur.description or ()], rows
        finally:
            con.close()


class _Shop:
    """The source, the store and the engine over them, with the one registered row-level table."""

    def __init__(self, store, monkeypatch) -> None:
        self.store = store
        self.fetches: list[str] = []
        self.source_db = duckdb.connect()
        self.source_db.execute("CREATE SCHEMA sales")
        self.source_db.execute(
            "CREATE TABLE sales.orders (id INTEGER, customer_id INTEGER, amount INTEGER)"
        )
        self.source_db.executemany("INSERT INTO sales.orders VALUES (?, ?, ?)", _ORDERS)
        self.source_db.execute("CREATE TABLE sales.items (id INTEGER, order_id INTEGER)")
        self.source_db.executemany("INSERT INTO sales.items VALUES (?, ?)", _ITEMS)
        self.source_db.execute("CREATE TABLE sales.customers (id INTEGER, name VARCHAR(9))")
        self.source_db.execute(
            "INSERT INTO sales.customers VALUES (5, 'five'), (6, 'six'), (7, 'seven')"
        )
        store.execute(f"CREATE TABLE {store.name('customers')} (id INTEGER, name VARCHAR(9))")
        store.execute(
            f"INSERT INTO {store.name('customers')} VALUES (5, 'five'), (6, 'six'), (7, 'seven')"
        )
        self.source = Source(id="shop", type="mariadb", change_signal="ttl")
        self.table = Table(
            source_id="shop",
            domain_id="d",
            schema_name="sales",
            table_name="orders",
            row_materialize=True,
            cache_ttl=300,
            columns=[
                Column(name="id", visible_to=["r"], data_type="integer", is_primary_key=True),
                Column(name="customer_id", visible_to=["r"], data_type="integer"),
                Column(name="amount", visible_to=["r"], data_type="integer"),
            ],
        )
        self.items = Table(
            source_id="shop",
            domain_id="d",
            schema_name="sales",
            table_name="items",
            row_materialize=True,
            cache_ttl=300,
            columns=[
                Column(name="id", visible_to=["r"], data_type="integer", is_primary_key=True),
                Column(name="order_id", visible_to=["r"], data_type="integer"),
            ],
        )

        async def _after_swap(_state):
            return None

        backend = SimpleNamespace(
            dialect=store.dialect,
            replica_address=lambda _state, *, table_name, **_k: ReplicaAddress(
                "main", replica_table_name("shop", "sales", table_name)
            ),
            after_replica_swap=_after_swap,
            _runtime_for=lambda _state: store.runtime,
        )
        engine = SimpleNamespace(
            engine=SimpleNamespace(backend=backend, materialize_store=lambda: store.dsn),
            dialect=store.dialect,
            bound=lambda tree, _values: BoundStatement(tree.sql(dialect=store.dialect), (), None),
            execute_engine=self._execute,
        )
        pools = Binds("postgresql")
        pools.has = lambda _sid: True  # type: ignore[attr-defined]
        pools.supports_stream = lambda _sid: True  # type: ignore[attr-defined]
        self.state = SimpleNamespace(
            federation_engine=engine,
            source_pools=pools,
            source_dialects={"shop": "postgres"},
            tenant_db=None,
        )
        self._wire(monkeypatch)

    async def _execute(self, statement, **_k):
        names, rows = self.store.execute(statement.text)
        return SimpleNamespace(column_names=names, rows=rows)

    def _wire(self, monkeypatch) -> None:
        from provisa.events.source_loader import SourceRowLoader

        shop = self

        async def _sources(_state, *_a):
            return [shop.source]

        async def _tables(_state, *_a):
            return [shop.table, shop.items]

        async def _load_keys(_loader, _source, table, columns, keys, **_k):
            shop.fetches.append(f"{columns} {sorted(keys)}")
            wanted = " OR ".join(
                "("
                + " AND ".join(
                    f"{c} = {literal_expr(v).sql(dialect='duckdb')}"
                    for c, v in zip(columns, key, strict=True)
                )
                + ")"
                for key in keys
            )
            return shop.rows_of(f"SELECT * FROM sales.{table.table_name} WHERE {wanted}")

        class _Reader:
            def __init__(self, open_stream, columns):
                self._open, self._columns = open_stream, columns

            async def batches(self, _rows):
                from provisa.core.ir_arrow import arrow_schema

                rows = shop.rows_of(self._open())
                if rows:
                    yield pa.RecordBatch.from_pylist(rows, schema=arrow_schema(self._columns))

        def _stream(_pools, _source_id, statement):
            shop.fetches.append("filter")
            # Written for PostgreSQL; the source here is a DuckDB one.
            (asked,) = sqlglot.transpile(statement.text, read="postgres", write="duckdb")
            return asked

        monkeypatch.setattr(
            _pipeline,
            "_row_materialize_tables_in_memory",
            lambda _state: {"orders": shop.table, "items": shop.items},
        )
        monkeypatch.setattr("provisa.federation.registry_view.registered_sources", _sources)
        monkeypatch.setattr("provisa.federation.registry_view.registered_tables", _tables)
        monkeypatch.setattr("provisa.federation.strategy.engine_attaches_source", lambda *_a: False)
        for build in (
            "build_adapter_loaders",
            "build_keyed_adapter_loaders",
            "build_keyed_arrow_loaders",
        ):
            monkeypatch.setattr(f"provisa.events.app_wiring.{build}", lambda *_a: {})
        monkeypatch.setattr(SourceRowLoader, "load_keys", _load_keys)
        monkeypatch.setattr("provisa.federation.replica_source.DirectTableSource", _Reader)
        monkeypatch.setattr("provisa.executor.direct.open_direct_stream", _stream)

    def keyed_by(self, data_type: str, key: str) -> None:
        """The orders' key is of ``data_type`` and one order, of customer 5, has the key ``key``."""
        self.source_db.execute(f"ALTER TABLE sales.orders ALTER id TYPE {data_type} USING NULL")
        self.source_db.execute(f"INSERT INTO sales.orders VALUES ({key}, 5, 10)")
        self.table.columns[0].data_type = data_type

    def rows_of(self, sql: str) -> list[dict]:
        cur = self.source_db.execute(sql)
        names = [d[0] for d in cur.description]
        return [dict(zip(names, row, strict=True)) for row in cur.fetchall()]

    async def joined(self, where: str, *, then: str = "", tail: str = "ORDER BY o.id") -> list[int]:
        """The orders a join on ``customer_id`` answers, served through the row-level replica.
        ``then``: a join after it."""
        sql = (
            f"SELECT o.id FROM {self.store.name('customers')} AS c "
            f"JOIN {self.store.name(_REPLICA)} AS o ON o.customer_id = c.id "
            f"{then} WHERE {where} {tail}"
        )
        return await self.answered(sql)

    async def answered(self, sql: str) -> list[int]:
        tree = sqlglot.parse_one(sql, read=self.store.dialect)
        await qr.pushdown_row_materialize(self.state, tree, reader_role=None)
        return [r[0] for r in self.store.execute(tree.sql(dialect=self.store.dialect))[1]]

    def cold(self) -> None:
        """Nothing is replicated, and nothing is recorded as fetched."""
        for name in (_REPLICA, _ITEMS_REPLICA):
            for held in (name, f"{name}__filters"):
                self.store.execute(f"DROP TABLE IF EXISTS {self.store.name(held)}")
            store_writer.forget_ensured("main", name)
        self.fetches.clear()

    async def planned(self, sql: str, params: list | None = None) -> list[tuple]:
        """What ``sql``, over the tables' registered names, answers as the read path serves it:
        its bounds are taken by planning, never given."""
        tree = sqlglot.parse_one(sql, read="postgres")
        bounds = _pipeline._pk_bounds(_pipeline._pk_bounds_inputs(tree, self.state), params)
        await qr.ensure_rows_resident(self.state, bounds, reader_role=None)
        stored = {
            "customers": self.store.name("customers"),
            "orders": self.store.name(_REPLICA),
            "items": self.store.name(_ITEMS_REPLICA),
        }

        tree = _with_values(tree, params)
        for node in list(tree.find_all(exp.Table)):
            if node.name in stored:
                held = exp.to_table(stored[node.name], dialect=self.store.dialect)
                held.set("alias", exp.TableAlias(this=exp.to_identifier(node.alias_or_name)))
                held.set("joins", node.args.get("joins"))
                node.replace(held)
        await qr.pushdown_row_materialize(self.state, tree, reader_role=None)
        return _sorted(self.store.execute(tree.sql(dialect=self.store.dialect))[1])

    def of_the_source(self, sql: str, params: list | None = None) -> list[tuple]:
        """What the source itself answers ``sql`` with."""
        tree = _with_values(sqlglot.parse_one(sql, read="postgres"), params)
        for node in tree.find_all(exp.Table):
            if node.name in ("customers", "orders", "items"):
                node.set("db", exp.to_identifier("sales"))
        return _sorted(self.source_db.execute(tree.sql(dialect="duckdb")).fetchall())

    async def by_key(self, *ids: int) -> list[int]:
        bound = PkBound("shop", "sales", "orders", ("id",), tuple((i,) for i in ids))
        await qr.ensure_rows_resident(self.state, [bound], reader_role=None)
        return self.held(f"id IN ({', '.join(map(str, ids))})")

    async def by_filter(self, where: str) -> list[int]:
        tree = sqlglot.parse_one(where, read="postgres")
        bound = FilterBound("shop", "sales", "orders", ("id",), tree)
        await qr.ensure_rows_resident(self.state, [bound], reader_role=None)
        return self.held(where)

    def held(self, where: str = "1 = 1") -> list[int]:
        sql = f"SELECT id FROM {self.store.name(_REPLICA)} WHERE {where} ORDER BY id"
        return [r[0] for r in self.store.execute(sql)[1]]

    def age(self, seconds: int) -> None:
        """Move everything the replica holds, and what it recorded, ``seconds`` into the past."""
        for name, columns in (
            (_REPLICA, ("_row_cached_at", "_row_expires_at")),
            (f"{_REPLICA}__filters", ("fetched_at",)),
        ):
            try:
                rows = self.store.execute(
                    f"SELECT DISTINCT {', '.join(columns)} FROM {self.store.name(name)}"
                )[1]
            except (duckdb.CatalogException, sqlite3.OperationalError):
                continue  # nothing was recorded there
            for row in rows:
                for column, at in zip(columns, row, strict=True):
                    held = at if isinstance(at, datetime) else datetime.fromisoformat(at)
                    if held.year == 9999:
                        continue
                    moved = (held - timedelta(seconds=seconds)).strftime("%Y-%m-%d %H:%M:%S.%f")
                    self.store.execute(
                        f"UPDATE {self.store.name(name)} SET {column} = '{moved}' "
                        f"WHERE {column} = '{held.strftime('%Y-%m-%d %H:%M:%S.%f')}'"
                    )


@pytest.fixture(params=[_DuckStore, _SqliteStore], ids=["duckdb", "sqlite"])
def shop(request, tmp_path, monkeypatch):
    store_writer.dispose_shared_stores()
    yield _Shop(request.param(tmp_path), monkeypatch)
    store_writer.dispose_shared_stores()


# -- one cached row says nothing of the other rows holding its value ------------------------------


async def test_a_row_read_by_key_does_not_stand_for_its_customers_other_orders(shop):
    assert await shop.by_key(42) == [42]
    assert await shop.joined("c.id = 5") == [42, 43, 44]


async def test_a_row_read_through_a_filter_does_not_stand_for_them_either(shop):
    assert await shop.by_filter("amount = 200") == [43]
    assert await shop.joined("c.id = 5") == [42, 43, 44]


async def test_a_customer_read_whole_is_served_from_the_replica_until_its_ttl(shop):
    assert await shop.joined("c.id = 5") == [42, 43, 44]
    shop.source_db.execute("INSERT INTO sales.orders VALUES (45, 5, 1)")
    assert await shop.joined("c.id = 5") == [42, 43, 44]
    assert len(shop.fetches) == 1
    # One more customer: only that one's orders are asked for.
    assert await shop.joined("c.id IN (5, 6)") == [42, 43, 44, 50, 51]
    assert shop.fetches[1:] == ["['customer_id'] [(6,)]"]
    shop.age(301)
    assert await shop.joined("c.id = 5") == [42, 43, 44, 45]


async def test_a_customer_with_no_orders_is_asked_for_once(shop):
    assert await shop.joined("c.id = 7") == []
    assert await shop.joined("c.id = 7") == []
    assert len(shop.fetches) == 1


async def test_orders_gone_from_the_source_leave_with_their_customers_next_fetch(shop):
    assert await shop.joined("c.id = 5") == [42, 43, 44]
    shop.source_db.execute("DELETE FROM sales.orders WHERE id = 43")
    shop.source_db.execute("UPDATE sales.orders SET customer_id = 6 WHERE id = 44")
    shop.age(301)
    assert await shop.joined("c.id = 5") == [42]
    assert await shop.joined("c.id = 6") == [44, 50, 51]


async def test_a_filter_that_is_not_a_key_reads_every_row_it_names(shop):
    assert await shop.by_key(42, 50) == [42, 50]
    assert await shop.by_filter("customer_id = 5") == [42, 43, 44]
    assert await shop.by_filter("customer_id IN (5, 6)") == [42, 43, 44, 50, 51]


async def test_a_replica_dropped_from_the_store_takes_its_record_with_it(shop):
    assert await shop.joined("c.id = 5") == [42, 43, 44]
    shop.store.execute(f"DROP TABLE {shop.store.name(_REPLICA)}")
    store_writer.forget_ensured("main", _REPLICA)
    assert await shop.joined("c.id = 5") == [42, 43, 44]


async def test_a_condition_on_the_row_level_table_does_not_hide_the_keys_to_fetch(shop):
    assert await shop.joined("c.id = 5 AND o.amount > 100") == [43, 44]


async def test_a_limit_does_not_hide_the_keys_to_fetch(shop):
    assert await shop.joined("c.id > 0", tail="ORDER BY o.amount DESC LIMIT 1") == [51]


async def test_a_join_after_the_row_level_table_does_not_hide_the_keys_to_fetch(shop):
    after = f"JOIN {shop.store.name('customers')} AS n ON n.id = o.customer_id"
    assert await shop.joined("c.id = 5", then=after) == [42, 43, 44]


@pytest.mark.parametrize("between", ["", "JOIN {customers} AS n ON n.id = o.customer_id "])
async def test_one_cached_order_does_not_stand_for_the_others_items(shop, between):
    """A row-level table joined to another: while the first is not whole, the rows of it that are
    cached give some of the second's keys, not all of them."""
    assert await shop.by_key(42) == [42]
    sql = (
        f"SELECT i.id FROM {shop.store.name('customers')} AS c "
        f"JOIN {shop.store.name(_REPLICA)} AS o ON o.customer_id = c.id "
        + between.format(customers=shop.store.name("customers"))
        + f"JOIN {shop.store.name(_ITEMS_REPLICA)} AS i ON i.order_id = o.id "
        "WHERE c.id = 5 ORDER BY i.id"
    )
    assert await shop.answered(sql) == [1, 2, 3, 4]


async def test_a_condition_on_the_join_column_narrows_the_keys_asked_for(shop):
    assert await shop.joined("o.customer_id = 5") == [42, 43, 44]
    assert shop.fetches == ["['customer_id'] [(5,)]"]


async def test_a_grouped_join_is_answered(shop):
    assert await shop.joined("c.id = 5", tail="GROUP BY o.id ORDER BY o.id") == [42, 43, 44]


# -- a table whose source's feed names no row is refreshed by its TTL ------------------------------


@pytest.mark.parametrize("source_type", ["mongodb", "cosmosdb", "postgresql"])
async def test_a_row_of_a_feed_that_names_no_row_is_fetched_again_past_its_ttl(shop, source_type):
    shop.source = Source(id="shop", type=source_type, change_signal="native")
    assert await shop.by_key(42) == [42]
    shop.source_db.execute("UPDATE sales.orders SET amount = 11 WHERE id = 42")
    shop.age(301)
    await shop.by_key(42)
    assert shop.held("amount = 11") == [42]


async def test_a_row_its_change_feed_refreshes_is_kept_past_its_ttl(shop):
    shop.source = Source(id="shop", type="mariadb", change_signal="debezium")
    assert await shop.by_key(42) == [42]
    shop.age(301)
    assert await shop.by_key(42) == [42]
    assert len(shop.fetches) == 1


async def test_a_change_feed_does_not_stand_for_a_customers_new_orders(shop):
    """A change to a row that is not cached is dropped (REQ-1865), so a new order of a customer
    already read is found by asking for the customer again."""
    shop.source = Source(id="shop", type="mariadb", change_signal="debezium")
    assert await shop.joined("c.id = 5") == [42, 43, 44]
    shop.source_db.execute("INSERT INTO sales.orders VALUES (45, 5, 1)")
    shop.age(301)
    assert await shop.joined("c.id = 5") == [42, 43, 44, 45]


# -- cache_ttl -1 never expires, through a filter too ----------------------------------------------


async def test_a_filter_on_a_table_that_never_expires_is_fetched_once(shop):
    shop.table.cache_ttl = -1
    assert await shop.by_filter("amount > 100") == [43, 44, 51]
    assert await shop.by_filter("amount > 100") == [43, 44, 51]
    shop.age(10**6)
    assert await shop.by_filter("amount > 100") == [43, 44, 51]
    assert shop.fetches == ["filter"]


async def test_a_join_on_a_table_that_never_expires_is_fetched_once(shop):
    shop.table.cache_ttl = -1
    assert await shop.joined("c.id = 5") == [42, 43, 44]
    shop.age(10**6)
    assert await shop.joined("c.id = 5") == [42, 43, 44]
    assert len(shop.fetches) == 1


# -- the reaper and the change feed on either kind of store ----------------------------------------


async def _reap(shop, grace: float = 60.0) -> int:
    from provisa.events.row_materialize_lifecycle import reap_expired_rows

    return await reap_expired_rows(
        shop.state,
        node="shop",
        schema_name="sales",
        table_name="orders",
        pk_columns=["id"],
        reap_grace_period=grace,
        batch_size=2,
    )


async def test_rows_past_their_horizon_are_reaped_and_newer_ones_kept(shop):
    assert await shop.joined("c.id = 5") == [42, 43, 44]
    shop.age(361)
    await shop.by_key(50)
    assert await _reap(shop) == 3
    assert shop.held() == [50]


async def test_a_row_read_by_key_is_stamped_in_utc_wherever_the_store_is(tmp_path, monkeypatch):
    """DuckDB's TIMESTAMP holds no zone: a stamp given with one is stored as the machine's local
    time, and read back as UTC it made a row just landed hours old in New York."""
    shop = _Shop(_DuckStore(tmp_path), monkeypatch)
    landed: list[dict] = []
    apply_cdc = shop.store.broker.apply_cdc

    def _apply(schema, table, columns, pk_columns, events):
        landed.extend(event.row for event in events)
        return apply_cdc(schema, table, columns, pk_columns, events)

    monkeypatch.setattr(shop.store.broker, "apply_cdc", _apply)
    assert await shop.by_key(42) == [42]
    stamps = [landed[0][name] for name in ("_row_cached_at", "_row_expires_at")]
    assert [at.tzinfo for at in stamps] == [None, None]


async def test_a_reaped_customer_is_not_remembered_as_read(shop):
    """An operator who lengthens the TTL after the rows went must not find the customer empty."""
    assert await shop.joined("c.id = 5") == [42, 43, 44]
    shop.age(361)
    assert await _reap(shop) == 3
    shop.table.cache_ttl = 86400
    assert await shop.joined("c.id = 5") == [42, 43, 44]


async def test_nothing_of_a_table_that_never_expires_is_reaped(shop):
    shop.table.cache_ttl = -1
    assert await shop.by_filter("amount > 100") == [43, 44, 51]
    shop.age(10**6)
    assert await _reap(shop) == 0
    assert shop.held() == [43, 44, 51]


async def test_a_table_never_read_has_nothing_to_reap(shop):
    assert await _reap(shop) == 0


@pytest.mark.parametrize("version", [0, 3])
async def test_a_change_event_refreshes_only_the_rows_already_cached(shop, monkeypatch, version):
    """``version``: of the source's connection, whose rows are kept apart (REQ-1914)."""
    from contextlib import asynccontextmanager

    from provisa.events import queue
    from provisa.events.nodes import source_node
    from provisa.federation.row_materialize_cdc import handle_row_materialize_cdc

    posted: list[dict] = []

    async def _post(_conn, **event):
        posted.append(event)
        return 1

    async def _fan_out(*_a):
        return None

    @asynccontextmanager
    async def _acquire():
        yield None

    monkeypatch.setattr(queue, "post_event", _post)
    monkeypatch.setattr(queue, "fan_out", _fan_out)
    monkeypatch.setattr(qr, "row_cache_version", lambda _state, _source_id: version)
    shop.state.tenant_db = SimpleNamespace(acquire=_acquire)
    node = source_node("shop", "sales", "orders")

    async def _changed(*ids: int) -> dict[str, int]:
        return await handle_row_materialize_cdc(
            shop.state,
            pk_columns=["id"],
            events=[SimpleNamespace(row={"id": i}, operation="update") for i in ids],
            node=node,
        )

    assert await _changed(42) == {"cached": 0, "dropped": 1}  # before anything was read
    bound = PkBound("shop", "sales", "orders", ("id",), ((42,),))
    await qr.ensure_rows_resident(shop.state, [bound], reader_role=None)
    assert await _changed(42, 43) == {"cached": 1, "dropped": 1}
    assert [e["payload"] for e in posted] == [{"keys": [[42]]}]


# -- what planning takes for a bound (REQ-1865, REQ-1915) -------------------------------------------

#: Conditions a read may carry in its ON or its WHERE: key reads, lists of mixed values, filters,
#: and the ones a row the join did not match answers too.
_CONDITIONS = [
    "o.id = 42",
    "o.id IN (42, abs(-43))",
    "o.id IN (42, -43)",
    "o.id IN (42, NULL)",
    "o.id IN (42, $1)",
    "o.id IN ($1, $2)",
    "o.id IN (42, c.id)",
    "o.id = 42 OR o.id = 43",
    "(o.id = 42 OR o.id = abs(-43))",
    "NOT o.id = 42",
    "o.id NOT IN (42, 43)",
    "o.id IS NULL",
    "o.amount IS NULL",
    "o.amount IS NOT NULL",
    "NOT o.amount IS NOT NULL",
    "NOT o.amount IS NULL",
    "o.amount BETWEEN SYMMETRIC 300 AND 100",
    "o.amount > 100",
    "(o.id = 42 OR o.id IS NULL)",
    "(o.amount > 100 AND o.id IS NOT NULL)",
    "c.id = 5",
]
_PARAMS = [44, None]
_SIDES = ["JOIN", "LEFT JOIN", "RIGHT JOIN", "FULL JOIN"]
_ON = "o.customer_id = c.id"


def _generated(items: str) -> list[str]:
    """Statements over ``items`` (``{on}``: the join's condition), each condition in the ON, alone
    and beside the join's own, and in the WHERE, and a few in both."""
    on_and_where = [(_ON, "")]
    on_and_where += [(_ON, f"WHERE {c}") for c in _CONDITIONS]
    on_and_where += [(f"{_ON} AND {c}", "") for c in _CONDITIONS]
    on_and_where += [(c, "") for c in _CONDITIONS]
    on_and_where += [
        (f"{_ON} AND {c}", f"WHERE {w}")
        for c, w in itertools.product(
            ("o.amount > 100", "o.id = 42", "o.amount > c.id"),
            ("o.id IS NULL", "o.amount IS NULL", "o.id = 42", "o.id IN (43, $1)", "o.amount > 10"),
        )
    ]
    return [
        f"SELECT c.id AS cid, o.id AS oid, o.amount FROM {items.format(on=on)} {where}"
        for on, where in on_and_where
    ]


@pytest.fixture
def rows_with_nulls(tmp_path, monkeypatch):
    """The shop on one store (planning is the same for each), its source holding an order of no
    customer, one of a customer that is not there, and one of no amount."""
    store_writer.dispose_shared_stores()
    shop = _Shop(_DuckStore(tmp_path), monkeypatch)
    shop.source_db.execute(
        "INSERT INTO sales.orders VALUES (52, NULL, 70), (53, 5, NULL), (54, 9, 30)"
    )
    yield shop
    store_writer.dispose_shared_stores()


@pytest.mark.parametrize("side", _SIDES)
@pytest.mark.parametrize(
    "items",
    [
        "customers c {side} orders o ON {{on}}",
        "orders o {side} customers c ON {{on}}",
        "customers c {side} orders o ON {{on}} RIGHT JOIN customers n ON n.id = c.id",
        "customers n LEFT JOIN customers c ON c.id = n.id {side} orders o ON {{on}}",
        "customers n LEFT JOIN (orders o {side} customers c ON {{on}}) ON n.id = o.customer_id",
    ],
    ids=["joined", "read-first", "then-a-right-join", "after-a-left-join", "in-a-group"],
)
async def test_every_read_that_is_planned_answers_as_its_source(rows_with_nulls, items, side):
    """Each on a store that holds nothing yet, so a row planning left out is missing. A read it
    finds no bound for is refused, as an unfiltered one is."""
    shop = rows_with_nulls
    wrong = []
    for sql in _generated(items.format(side=side)):
        shop.cold()
        try:
            answer = await shop.planned(sql, _PARAMS)
        except RowLevelFilterRequired:
            continue
        except Exception as failed:
            wrong.append(f"{sql}: {type(failed).__name__}: {str(failed)[:200]}")
            continue
        expected = shop.of_the_source(sql, _PARAMS)
        if answer != expected:
            wrong.append(f"{sql}: {answer}, and the source {expected}")
    assert not wrong, f"{len(wrong)} wrong:\n" + "\n".join(wrong)


@pytest.mark.parametrize(
    ("sql", "fetches"),
    [
        ("SELECT o.id FROM orders o WHERE o.id = 42", ["['id'] [(42,)]"]),
        ("SELECT id FROM orders WHERE id = 42 AND amount > 1", ["['id'] [(42,)]"]),
        ("SELECT o.id FROM orders o WHERE o.id IN (42, $1)", ["['id'] [(42,), (44,)]"]),
        ("SELECT o.id FROM orders o WHERE o.id IN (42, $2)", ["['id'] [(42,)]"]),
        ("SELECT o.id FROM orders o WHERE o.id = 42 OR o.id = 43", ["['id'] [(42,), (43,)]"]),
        (
            "SELECT o.id FROM orders o LEFT JOIN customers c ON c.id = o.customer_id "
            "WHERE o.id = 42",
            ["['id'] [(42,)]"],
        ),
        ("SELECT c.id, o.id FROM customers c LEFT JOIN orders o ON o.id = 42", ["['id'] [(42,)]"]),
        (
            "SELECT c.id, o.id FROM customers c LEFT JOIN orders o "
            "ON o.customer_id = c.id AND o.id = 42",
            ["['id'] [(42,)]"],
        ),
        (
            "SELECT c.id, o.id FROM customers c RIGHT JOIN orders o ON o.customer_id = c.id "
            "WHERE o.id = 42",
            ["['id'] [(42,)]"],
        ),
        (
            "SELECT c.id, o.id FROM orders o RIGHT JOIN customers c "
            "ON o.customer_id = c.id AND o.id = 42",
            ["['id'] [(42,)]"],
        ),
        ("SELECT o.id FROM orders o WHERE o.id IN (42, -43)", ["filter"]),
        ("SELECT o.id FROM orders o WHERE o.amount IS NOT NULL", ["filter"]),
        ("SELECT o.id FROM orders o WHERE CAST(o.id AS TEXT) <> '' AND o.amount > 9", ["filter"]),
        (
            "SELECT o.id FROM customers c JOIN orders o ON o.customer_id = c.id WHERE c.id = 5",
            ["['customer_id'] [(5,)]"],
        ),
        (
            "SELECT c.id, o.id FROM customers c LEFT JOIN orders o ON o.customer_id = c.id "
            "WHERE c.id = 5",
            ["['customer_id'] [(5,)]"],
        ),
    ],
)
async def test_a_bounded_read_fetches_what_it_names_alone(rows_with_nulls, sql, fetches):
    shop = rows_with_nulls
    assert await shop.planned(sql, _PARAMS) == shop.of_the_source(sql, _PARAMS)
    # A key read joined on another column may ask again by it: the key's own fetch comes first.
    assert shop.fetches[: len(fetches)] == fetches
    if " JOIN " not in sql:
        assert shop.fetches == fetches


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT o.id FROM orders o WHERE o.id IN (42, abs(-43))",
        "SELECT o.id FROM orders o LEFT JOIN customers c ON c.id = o.customer_id AND o.id = 42",
        "SELECT o.id FROM orders o LEFT JOIN customers c ON c.id = o.customer_id AND o.amount > 9",
        "SELECT o.id FROM customers c RIGHT JOIN orders o ON o.customer_id = c.id",
        "SELECT o.id FROM customers c FULL JOIN orders o ON o.customer_id = c.id",
        "SELECT o.id FROM customers c FULL JOIN orders o ON o.id = 42",
        # The name another relation is read by is not this one's.
        "SELECT o.id FROM orders o JOIN customers orders ON orders.id = 5",
        "SELECT o.id FROM orders o JOIN items orders ON orders.id = 1",
        # A column that names no relation may be another's.
        "SELECT o.id FROM customers c JOIN orders o ON o.customer_id = amount",
        # A condition round a read, or in a query beside it, is not the read's own.
        "WITH w AS (SELECT o.id FROM orders o) SELECT w.id FROM w WHERE w.id = 42",
        "SELECT o.id FROM orders o WHERE EXISTS (SELECT 1 FROM customers c WHERE o.id = 42)",
        "SELECT o.id FROM orders o WHERE NOT o.id = abs(-42)",
    ],
)
async def test_a_condition_that_is_no_bound_leaves_the_read_unbound(rows_with_nulls, sql):
    with pytest.raises(RowLevelFilterRequired):
        await rows_with_nulls.planned(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "WITH w AS (SELECT o.id FROM customers c JOIN orders o ON o.customer_id = c.id) "
        "SELECT w.id FROM w",
        "SELECT c.id FROM customers c WHERE c.id = 5 AND 5 <= "
        "(SELECT count(*) FROM customers c JOIN orders o ON o.customer_id = c.id)",
        "SELECT q.oid FROM customers c JOIN (SELECT c.id AS cid, o.id AS oid FROM customers c "
        "JOIN orders o ON o.customer_id = c.id) q ON q.cid <> c.id WHERE c.id = 6",
        "SELECT o.id FROM orders o WHERE o.id = '42'",
        "SELECT o.id FROM orders o WHERE o.id IN (42, '43')",
        "SELECT c.id, y.id FROM customers c LEFT JOIN orders o JOIN customers y "
        "ON y.id = o.customer_id ON o.customer_id = c.id WHERE y.id = 5",
        "SELECT a.id, b.id FROM orders a JOIN orders b ON b.id = 43 WHERE a.id = 42",
        "SELECT o.id FROM orders o WHERE o.id = 42 AND "
        "NOT EXISTS (SELECT 1 FROM orders p WHERE p.id IN (43, 44) AND p.id = o.id)",
    ],
)
async def test_a_read_of_another_shape_answers_as_its_source_or_is_refused(rows_with_nulls, sql):
    shop = rows_with_nulls
    try:
        answer = await shop.planned(sql)
    except RowLevelFilterRequired:
        return
    assert answer == shop.of_the_source(sql)


@pytest.mark.parametrize(
    ("data_type", "held", "asked"),
    [
        ("integer", "42", "42"),
        ("bigint", "42", 42),
        ("decimal(10,2)", "0.1", 0.1),
        ("decimal(10,2)", "0.1", "0.1"),
        ("double", "0.1", 0.1),
        ("varchar", "'42'", "42"),
        ("boolean", "true", True),
        ("date", "'2024-01-01'", "2024-01-01"),
    ],
)
async def test_a_key_of_any_type_is_read_by_a_literal_and_by_a_parameter(
    shop, data_type, held, asked
):
    await _read_by_its_key(shop, data_type, held, asked)


@pytest.mark.parametrize(
    ("data_type", "held", "asked"),
    [
        ("uuid", "'6f1c0c9e-8a3e-4a9e-9d5b-000000000001'", "6F1C0C9E-8a3e-4a9e-9d5b-000000000001"),
        ("timestamp", "'2024-01-01 00:00:00'", "2024-01-01"),
        ("timestamp", "'2024-01-01 01:02:03.5'", "2024-01-01 01:02:03.5"),
        ("timestamptz", "'2024-01-01 00:00:00+00'", "2024-01-01 02:00:00+02"),
    ],
)
async def test_a_key_of_a_type_sqlite_has_not_is_read_by_either(
    rows_with_nulls, data_type, held, asked
):
    """On DuckDB: SQLite compares the text it holds such a value as."""
    await _read_by_its_key(rows_with_nulls, data_type, held, asked)


async def _read_by_its_key(shop, data_type: str, held: str, asked) -> None:
    shop.keyed_by(data_type, held)
    literal = exp.convert(asked).sql(dialect="postgres")
    for sql, params in (
        (f"SELECT o.amount FROM orders o WHERE o.id = {literal}", None),
        ("SELECT o.amount FROM orders o WHERE o.id = $1", [asked]),
    ):
        shop.cold()
        for _ in ("fetched", "held"):
            assert await shop.planned(sql, params) == [(10,)]
        assert len(shop.fetches) == 1 and shop.fetches[0].startswith("['id']")
