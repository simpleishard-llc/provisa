# Copyright (c) 2026 Kenneth Stott
# Canary: 8b1f4d2e-6a3c-4f59-9e07-c2d5a1b7e346
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A short nested list whose key no index finds is read per parent in the order of an index of
its rows (REQ-2404, amended 2026-12-15: a list ordered by an indexed column is read per parent; a
list walked in index order is short). Without an index on the key or on the order, it stays the
grouped read of the asked parents' keys alone: never a scan of the children per parent. Where the
source tells each index column's order (``pg_index.indoption``) and collation, a list is walked
only in an order a B-tree keeps, forward or backward."""

# Requirements: REQ-2404, REQ-2396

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
from provisa.transpiler.nested_reads import mark_indexes
from provisa.transpiler.transpile import transpile
from tests import city_rows
from tests.nested_forms import city
from tests.unit.test_nested_read_beside_aggregate import _governed

pytestmark = pytest.mark.unit

_TRIPS, _SIGNS, _DRIVERS = ("city", "trips"), ("city", "signs"), ("city", "drivers")

# The bench's forms over the city's tables (demo/named/perf/bench/nested_forms.py): one zone by its
# id with its first trips by id; the same with a second list; the same with each trip's driver.
_ONE = "zones(where: {id: {eq: 1}})"
_TRIPS_BY_ID = "trips(order_by: [{id: asc}], limit: 5)"
FORMS = {
    "zone_trips": f"{{ {_ONE} {{ id {_TRIPS_BY_ID} {{ id fare }} }} }}",
    "two_lists": (
        f"{{ {_ONE} {{ id {_TRIPS_BY_ID} {{ id }}"
        " signs(order_by: [{colour: asc}], limit: 5) { colour } } }"
    ),
    "three_levels": f"{{ {_ONE} {{ id {_TRIPS_BY_ID} {{ id driver {{ grade }} }} }} }}",
}
# The drivers keep the index of their key, as the bench's zones keep their primary key.
INDEXES = {
    "child key": {_TRIPS: (("zone_id",),), _SIGNS: (("zone_id",),), _DRIVERS: (("id",),)},
    "order key only": {_TRIPS: (("id",),), _SIGNS: (("colour",),), _DRIVERS: (("id",),)},
    "no usable index": {_TRIPS: (("fare",),), _SIGNS: (), _DRIVERS: (("id",),)},
}
# Reads per parent row, reads grouped over the asked parents' keys, for each form and index set.
CHOSEN = {
    ("zone_trips", "child key"): (1, 0),
    ("zone_trips", "order key only"): (1, 0),
    ("zone_trips", "no usable index"): (0, 1),
    ("two_lists", "child key"): (2, 0),
    ("two_lists", "order key only"): (2, 0),
    ("two_lists", "no usable index"): (0, 2),
    # The driver is found by its key in every case, beneath the trips however they are read.
    ("three_levels", "child key"): (2, 0),
    ("three_levels", "order key only"): (2, 0),
    ("three_levels", "no usable index"): (1, 1),
}


def _sent(query: str, indexes: dict, role: str = "open") -> exp.Expr:
    _, tree = _governed(query, role)
    return sqlglot.parse_one(city_rows.on_postgres(tree, indexes), read="postgres")


def _laterals(tree: exp.Expr) -> int:
    return len(list(tree.find_all(exp.Lateral)))


def _narrowed(tree: exp.Expr) -> int:
    """The reads grouped over the keys of their asked parents alone."""
    return sum(
        1
        for found in tree.find_all(exp.In)
        if any(t.name.startswith("_provisa_rows_") for t in found.find_all(exp.Table))
    )


def _trips_read(tree: exp.Expr) -> exp.Select:
    """The select the trips of a parent are read by."""
    (read,) = (
        s
        for s in tree.find_all(exp.Select)
        if any(t.name == "trips" for t in s.find_all(exp.Table)) and s.args.get("order")
    )
    return read


@pytest.mark.parametrize("indexes", list(INDEXES))
@pytest.mark.parametrize("form", list(FORMS))
def test_the_form_follows_the_key_index_then_the_order_index(form, indexes):
    tree = _sent(FORMS[form], INDEXES[indexes])
    assert (_laterals(tree), _narrowed(tree)) == CHOSEN[(form, indexes)]


def test_walked_in_order_a_parent_reads_its_first_rows_and_stops():
    """PostgreSQL walks the trips' index on id for the zone's first five, as Hasura reads them."""
    read = _trips_read(_sent(FORMS["zone_trips"], INDEXES["order key only"]))
    written = read.sql("postgres")
    assert '"t1"."zone_id" = "t0"."id"' in written
    assert 'ORDER BY "t1"."id"' in written
    # Held to the role's row cap too, the least of the two.
    assert written.endswith(("LIMIT 5", "LIMIT LEAST(5, 10000)"))
    assert "ROW_NUMBER" not in written


@pytest.mark.parametrize("role", ["open", "narrowed"])
def test_a_bound_limit_is_short(role):
    """A filtered list's limit is a bound parameter (sql_selection._kept_rows)."""
    query = (
        f"{{ {_ONE} {{ id trips(where: {{fare: {{gte: 0}}}}, order_by: [{{id: asc}}],"
        " limit: 5000) { id } } }"
    )
    assert _laterals(_sent(query, INDEXES["order key only"], role)) == 1


def test_a_list_bounded_by_the_role_alone_is_grouped():
    """The role's row cap is no short limit: every parent would walk the whole index."""
    tree = _sent(
        f"{{ {_ONE} {{ id trips(order_by: [{{id: asc}}]) {{ id }} }} }}",
        INDEXES["order key only"],
    )
    assert (_laterals(tree), _narrowed(tree)) == (0, 1)


def test_an_order_no_index_begins_with_is_grouped():
    query = (
        f"{{ {_ONE} {{ id trips(order_by: [{{fare: asc}}, {{id: asc}}], limit: 5) {{ id }} }} }}"
    )
    assert _laterals(_sent(query, {_TRIPS: (("id",), ("id", "fare"))})) == 0
    assert _laterals(_sent(query, {_TRIPS: (("fare", "id", "zone_id"),)})) == 1
    assert _laterals(_sent(query, {_TRIPS: (("fare",),)})) == 0


def test_an_index_is_walked_backward_for_a_list_in_descending_order():
    one_way = (
        f"{{ {_ONE} {{ id trips(order_by: [{{fare: desc}}, {{id: desc}}], limit: 5) {{ id }} }} }}"
    )
    mixed = (
        f"{{ {_ONE} {{ id trips(order_by: [{{fare: desc}}, {{id: asc}}], limit: 5) {{ id }} }} }}"
    )
    indexes = {_TRIPS: (("fare", "id"),)}
    assert _laterals(_sent(one_way, indexes)) == 1
    assert _laterals(_sent(mixed, indexes)) == 0


# --- The bound, and where the nulls sort, as the statement states them ----------------------------

_STATED = """
  SELECT "t0"."id", "r_read"."_value" AS "r" FROM "s"."p" AS "t0" LEFT JOIN (
    SELECT "_key0", JSON_AGG("_rows"."_value" ORDER BY "_rows"."_row") AS "_value" FROM (
      SELECT "t1"."p_id" AS "_key0", JSON_OBJECT('z': "t1"."z") AS "_value",
        ROW_NUMBER() OVER (PARTITION BY "t1"."p_id" ORDER BY "t1"."z" {order}) AS "_row"
      FROM "s"."c" AS "t1") AS "_rows"
    WHERE "_row" <= {limit} GROUP BY "_key0") AS "r_read"
    ON "r_read"."_key0" = "t0"."id" WHERE "t0"."id" = 1"""


def _stated(limit: str, order: str = "ASC") -> str:
    tree = sqlglot.parse_one(_STATED.format(limit=limit, order=order), read="postgres")
    told = mark_indexes(tree, {("s", "c"): (("z",),)})
    return transpile(told, "postgres", generated=True, json_build_object=True)


def test_a_literal_limit_is_short_up_to_the_bound_the_compiler_states():
    assert "LATERAL" in _stated("1000")
    assert "LATERAL" in _stated("$1")
    written = _stated("1001")
    assert "LATERAL" not in written
    assert '"t1"."p_id" IN (SELECT "t0"."id"' in written


def test_nulls_where_the_index_holds_them_or_grouped():
    """A btree index holds its nulls last ascending, and first walked backward."""
    assert "LATERAL" in _stated("5", "ASC NULLS LAST")
    assert "LATERAL" in _stated("5", "DESC NULLS FIRST")
    assert "LATERAL" not in _stated("5", "ASC NULLS FIRST")
    assert "LATERAL" not in _stated("5", "DESC NULLS LAST")


# --- The rows ---------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def held(embedded_postgres):
    name = f"index_order_{uuid.uuid4().hex[:8]}"
    rows = city()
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
            yield con
        admin.execute(f"DROP DATABASE {name}")  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize("role", ["open", "narrowed"])
@pytest.mark.parametrize("indexes", list(INDEXES)[1:])
@pytest.mark.parametrize("form", list(FORMS))
@pytest.mark.parametrize("zone", [1, 3])
def test_the_rows_are_the_same_in_every_form(held, role, indexes, form, zone):
    root, tree = _governed(FORMS[form].replace("eq: 1", f"eq: {zone}"), role)

    def read(told):
        cur = psycopg.RawCursor(held)
        cur.execute(city_rows.on_postgres(tree, told), root.params)
        batches = je._encoders().RowBatches([cur.fetchall()], None)
        return json.loads(je.graphql_field(batches, root.columns, None, "postgres").body)

    assert read(INDEXES[indexes]) == read(INDEXES["child key"])


# --- Orders the source tells: each index column's order and collation ---------------------------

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
        "trips(order_by: [{driverId: asc_nulls_first}, {id: desc}], limit: 2)",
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
