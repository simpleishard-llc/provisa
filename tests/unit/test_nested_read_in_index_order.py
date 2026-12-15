# Copyright (c) 2026 Kenneth Stott
# Canary: 86dd0131-234e-4f9c-a832-91cac4c5a8ea
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A list ordered by an indexed column is read per parent (REQ-2404, amended 2026-12-15): where no
index begins with the child's key, but the list is ordered and limited by the columns an index of
the child is ordered by, each parent walks that index and stops at its limit, as Hasura reads it,
instead of sorting every child once."""

# Requirements: REQ-2404

from __future__ import annotations

import asyncio
import json
import uuid
from types import SimpleNamespace

import psycopg
import pytest
import sqlglot
import sqlglot.expressions as exp
from psycopg.rows import dict_row

from provisa.core.source_indexes import ColumnType, IndexedColumn, TableIndexes, read_catalog
from provisa.executor import json_encoders as je
from provisa.executor.drivers import postgresql as pgd
from tests import city_rows
from tests.unit.test_nested_read_beside_aggregate import _governed

pytestmark = pytest.mark.unit

_TRIPS = ("city", "trips")
_INTEGER = ColumnType("23", 0)
_FOUND_BY = frozenset({"20", "21", "23"})
#: A B-tree's column in its own order: ascending, nulls last.
_ASCENDING = (False, False)


def _trips(*indexes: tuple[tuple[str, tuple[bool, bool] | None], ...]) -> dict:
    """What the source tells of trips: ``indexes``, each column with the order it is kept in."""
    return {
        _TRIPS: TableIndexes(
            tuple(
                tuple(IndexedColumn(name, _FOUND_BY, 0, order) for name, order in index)
                for index in indexes
            ),
            dict.fromkeys(city_rows.TABLES["trips"], _INTEGER),
        )
    }


#: The trips' primary key: their id, in a B-tree. No index begins with zone_id.
_BY_ID = _trips((("id", _ASCENDING),))


def _sent(query: str, indexes: dict, role: str = "open") -> exp.Expr:
    _, tree = _governed(query, role)
    return sqlglot.parse_one(city_rows.on_postgres(tree, indexes), read="postgres")


def _laterals(tree: exp.Expr) -> int:
    return len(list(tree.find_all(exp.Lateral)))


@pytest.mark.parametrize("role", ["open", "narrowed"])
@pytest.mark.parametrize(
    "inner",
    [
        "trips(order_by: [{id: asc}], limit: 1)",
        "trips(order_by: [{id: desc}], limit: 3)",
        "trips(order_by: [{id: asc}], limit: 2, offset: 1)",
        "trips(where: {fare: {gte: 0}}, order_by: [{id: asc}], limit: 2)",
    ],
)
def test_a_list_ordered_by_an_indexed_column_is_read_per_parent(inner, role):
    tree = _sent(f"{{ zones {{ id {inner} {{ id }} }} }}", _BY_ID, role)
    assert _laterals(tree) == 1, tree.sql("postgres")
    lateral = next(tree.find_all(exp.Lateral))
    assert lateral.find(exp.Limit) is not None and lateral.find(exp.Order) is not None


@pytest.mark.parametrize(
    "inner, indexes",
    [
        # No limit: each parent would walk the whole index.
        ("trips(order_by: [{id: asc}])", _BY_ID),
        # The order is of no index's column.
        ("trips(order_by: [{fare: asc}], limit: 1)", _BY_ID),
        # The index orders by id alone: fare after it is sorted, not walked.
        ("trips(order_by: [{id: asc}, {fare: asc}], limit: 1)", _BY_ID),
        # Nulls first is no direction a B-tree of nulls last is walked in.
        ("trips(order_by: [{id: asc_nulls_first}], limit: 1)", _BY_ID),
        # A hash index keeps no order.
        ("trips(order_by: [{id: asc}], limit: 1)", _trips((("id", None),))),
        # The column second in its index is not in its order.
        (
            "trips(order_by: [{id: asc}], limit: 1)",
            _trips((("fare", _ASCENDING), ("id", _ASCENDING))),
        ),
        # A list with no order.
        ("trips(limit: 1)", _BY_ID),
    ],
)
def test_a_list_no_index_walks_in_its_order_stays_grouped(inner, indexes):
    tree = _sent(f"{{ zones {{ id {inner} {{ id }} }} }}", indexes)
    assert _laterals(tree) == 0, tree.sql("postgres")


def test_two_columns_walked_in_one_direction():
    both = _trips((("id", _ASCENDING), ("fare", _ASCENDING)))
    walked = "trips(order_by: [{id: desc}, {fare: desc}], limit: 1)"
    assert _laterals(_sent(f"{{ zones {{ id {walked} {{ id }} }} }}", both)) == 1
    crossed = "trips(order_by: [{id: asc}, {fare: desc}], limit: 1)"
    assert _laterals(_sent(f"{{ zones {{ id {crossed} {{ id }} }} }}", both)) == 0


def test_a_descending_index_is_walked_backward():
    descending = _trips((("id", (True, True)),))
    query = "{ zones { id trips(order_by: [{id: asc}], limit: 1) { id } } }"
    assert _laterals(_sent(query, descending)) == 1


def test_a_column_ordered_under_another_collation_is_not_in_its_order():
    other = {
        _TRIPS: TableIndexes(
            ((IndexedColumn("id", _FOUND_BY, 950, _ASCENDING),),), _BY_ID[_TRIPS].types
        )
    }
    query = "{ zones { id trips(order_by: [{id: asc}], limit: 1) { id } } }"
    assert _laterals(_sent(query, other)) == 0


# --- What the catalog tells, and the rows -------------------------------------------------------


@pytest.fixture(scope="module")
def city_db(embedded_postgres):
    """The city's tables, the trips keyed by their id alone, and what their catalog tells."""
    name = f"in_order_{uuid.uuid4().hex[:8]}"
    rows = {
        "zones": [(z, z % 3, z) for z in range(1, 41)],
        "trips": [(t, t % 37 + 1, t % 5, t % 4) for t in range(1, 2001)],
        "signs": [],
        "drivers": [],
        "stops": [],
    }
    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name}")  # pyright: ignore[reportArgumentType]
        with psycopg.connect(embedded_postgres.dsn(), dbname=name, autocommit=True) as con:
            pgd._configure(con)
            con.execute("CREATE SCHEMA city")
            for table, columns in city_rows.TABLES.items():
                stated = ", ".join(f"{c} integer" for c in columns)
                con.execute(f"CREATE TABLE city.{table} ({stated})")  # pyright: ignore[reportArgumentType]
                with con.cursor() as cur:
                    cur.executemany(
                        f"INSERT INTO city.{table} VALUES ({', '.join('%s' for _ in columns)})",  # pyright: ignore[reportArgumentType]
                        rows[table],
                    )
            con.execute("ALTER TABLE city.trips ADD PRIMARY KEY (id)")
            con.execute("CREATE INDEX trips_fare ON city.trips USING hash (fare)")
            con.execute("CREATE INDEX trips_driver ON city.trips (driver_id DESC NULLS LAST, id)")
            con.execute("ANALYZE")

            async def fetch(sql):
                return con.cursor(row_factory=dict_row).execute(sql).fetchall()

            told = asyncio.run(read_catalog(SimpleNamespace(fetch=fetch)))
            yield con, told
        admin.execute(f"DROP DATABASE {name}")  # pyright: ignore[reportArgumentType]


def test_the_catalog_tells_the_order_of_each_index_s_columns(city_db):
    _, told = city_db
    orders = {index[0].name: index[0].order for index in told[_TRIPS].indexes}
    assert orders == {"id": (False, False), "fare": None, "driver_id": (True, False)}


@pytest.mark.parametrize(
    "inner",
    [
        "trips(order_by: [{id: asc}], limit: 1)",
        "trips(order_by: [{id: desc}], limit: 3)",
        "trips(where: {fare: {gte: 2}}, order_by: [{id: asc}], limit: 2, offset: 1)",
        "trips(order_by: [{driver_id: asc_nulls_first}, {id: desc}], limit: 2)",
    ],
)
def test_the_rows_are_those_of_the_grouped_read(city_db, inner):
    con, told = city_db
    root, tree = _governed(
        f"{{ zones(order_by: [{{id: asc}}]) {{ id {inner} {{ id }} }} }}", "open"
    )

    def read(indexes):
        cur = psycopg.RawCursor(con)
        sent = city_rows.on_postgres(tree, indexes)
        cur.execute(sent, root.params)
        batches = je._encoders().RowBatches([cur.fetchall()], None)
        return sent, json.loads(je.graphql_field(batches, root.columns, None, "postgres").body)

    walked, per_parent = read(told)
    grouped, whole = read({})
    assert "LATERAL" in walked and "LATERAL" not in grouped
    assert per_parent == whole


def test_the_plan_walks_the_primary_key(city_db):
    con, told = city_db
    root, tree = _governed("{ zones { id trips(order_by: [{id: asc}], limit: 1) { id } } }", "open")
    sent = city_rows.on_postgres(tree, told)
    cur = psycopg.RawCursor(con)
    cur.execute(f"EXPLAIN {sent}", root.params)
    plan = "\n".join(line for (line,) in cur.fetchall())
    assert "Index Scan using trips_pkey" in plan and "Sort" not in plan, plan
