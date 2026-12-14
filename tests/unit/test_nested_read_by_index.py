# Copyright (c) 2026 Kenneth Stott
# Canary: 226324ef-7351-4eec-b008-25b86c8f1d35
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Which form PostgreSQL reads a nested field in (REQ-2404, amended 2026-12-13): per row of its
parent where an index begins with the key it is joined by, else grouped, over the keys of the
parents alone where those are filtered or limited. The rows are the same in each."""

# Requirements: REQ-2404, REQ-2405, REQ-041

from __future__ import annotations

import json
import uuid

import psycopg
import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.executor import json_encoders as je
from provisa.executor.drivers import postgresql as pgd
from provisa.transpiler.nested_reads import mark_indexes
from provisa.transpiler.transpile import transpile
from tests import city_rows
from tests.nested_forms import city
from tests.unit.test_nested_read_beside_aggregate import _governed

pytestmark = pytest.mark.unit

_TRIPS = ("city", "trips")
_STOPS = ("city", "stops")


def _sent(query: str, indexes: dict, role: str = "open", product: str | None = None) -> exp.Expr:
    _, tree = _governed(query, role)
    return sqlglot.parse_one(city_rows.on_postgres(tree, indexes, product), read="postgres")


def _laterals(tree: exp.Expr) -> int:
    return len(list(tree.find_all(exp.Lateral)))


def _parents(tree: exp.Expr) -> list[str]:
    """The parents read first, for a grouped read to take its keys from."""
    return [cte.alias for cte in tree.find_all(exp.CTE)]


def _narrowed(tree: exp.Expr) -> int:
    """The reads grouped over their parents' keys alone."""
    return len(list(tree.find_all(exp.In)))


_LISTS = "{ zones { id trips { id } } }"
_FILTERED = "{ zones(where: {area: {eq: 1}}) { id trips { id } } }"


@pytest.mark.parametrize(
    "index, per_row",
    [
        (("zone_id",), True),
        (("zone_id", "fare"), True),
        (("fare", "zone_id"), False),
        (("fare",), False),
        ((), False),
    ],
)
@pytest.mark.parametrize("role", ["open", "narrowed"])
def test_a_read_is_per_row_where_an_index_begins_with_its_key(index, per_row, role):
    tree = _sent(_FILTERED, {_TRIPS: (("id",), index)}, role)
    assert _laterals(tree) == int(per_row)
    assert _narrowed(tree) == int(not per_row)


def test_a_table_nothing_is_told_of_has_no_index():
    tree = _sent(_FILTERED, {})
    assert not _laterals(tree) and _parents(tree) == ["_provisa_rows_t0"]


def test_a_masked_key_is_found_by_no_index():
    """The index is of what the table holds, not of what the role is shown."""
    _, tree = _governed(_FILTERED, "open")
    for held in tree.find_all(exp.Alias):
        if held.alias == "zone_id":
            held.set("this", exp.null())
    sent = city_rows.on_postgres(tree, {_TRIPS: (("zone_id",),)})
    assert "LATERAL" not in sent


def test_each_level_is_read_by_its_own_index():
    query = "{ zones(where: {area: {eq: 1}}) { id trips { id stops { place } } } }"
    trips, stops = {_TRIPS: (("zone_id",),)}, {_STOPS: (("trip_id",),)}
    both = _sent(query, {**trips, **stops})
    assert _laterals(both) == 2 and not _parents(both)
    # The trips' index does not serve: their stops would be scanned for each zone.
    outer = _sent(query, trips)
    assert _laterals(outer) == 0
    assert _parents(outer) == ["_provisa_rows_t0", "_provisa_rows_t1"]
    inner = _sent(query, stops)
    assert _laterals(inner) == 1 and _parents(inner) == ["_provisa_rows_t0"]


def test_an_indexed_read_beside_one_with_no_index():
    query = "{ zones(limit: 5) { id trips { id } signs { colour } } }"
    tree = _sent(query, {_TRIPS: (("zone_id",),)})
    assert _laterals(tree) == 1 and _narrowed(tree) == 1
    assert len(list(tree.find_all(exp.Table, bfs=True))) >= 3
    assert sum(t.name == "zones" for t in tree.find_all(exp.Table)) == 1


def test_the_parents_rule_filter_and_limit_are_the_carried_keys():
    _, tree = _governed(
        "{ trips(where: {fare: {gt: 2}}, order_by: [{id: asc}], limit: 7, offset: 1)"
        " { id stops { place } } }",
        "narrowed",
    )
    sent = sqlglot.parse_one(city_rows.unindexed(tree), read="postgres")
    (cte,) = sent.find_all(exp.CTE)
    # Read more than once, PostgreSQL computes it once.
    assert sum(t.name == cte.alias for t in sent.find_all(exp.Table)) == 2
    read = cte.this
    assert all(read.args.get(part) for part in ("where", "order", "limit", "offset"))
    assert "fare >= 1" in read.sql("postgres").replace('"', "").replace("t0.", "")
    # The parents are read once, and the statement ends with the limit the adapter reads.
    assert sum(t.name == "trips" for t in sent.find_all(exp.Table)) == 1
    assert sent.args.get("limit")


@pytest.mark.parametrize("product", ["pg", "yugabytedb"])
def test_on_an_engine_a_table_nothing_is_told_of_is_read_once(product):
    """It may be a foreign table: no index is known, nor what a filter of it costs."""
    plain = _sent(_FILTERED, {}, product=product)
    assert not _laterals(plain) and not _parents(plain)
    told = _sent(_FILTERED, {_TRIPS: ()}, product=product)
    assert not _laterals(told) and _parents(told) == ["_provisa_rows_t0"]
    assert _laterals(_sent(_FILTERED, {_TRIPS: (("zone_id",),)}, product=product)) == 1


def test_a_composite_key_needs_an_index_that_begins_with_all_of_it():
    sql = """
      SELECT "t0"."a", "r_read"."_value" AS "r" FROM "s"."p" AS "t0" LEFT JOIN (
        SELECT "t1"."x" AS "_key0", "t1"."y" AS "_key1", JSON_AGG(JSON_OBJECT('z': "t1"."z"))
          AS "_value" FROM "s"."c" AS "t1" GROUP BY "t1"."x", "t1"."y") AS "r_read"
        ON "r_read"."_key0" = "t0"."a" AND "r_read"."_key1" = "t0"."b" WHERE "t0"."a" = 1"""

    def sent(index):
        told = mark_indexes(sqlglot.parse_one(sql, read="postgres"), {("s", "c"): (index,)})
        return transpile(told, "postgres", generated=True, json_build_object=True)

    for whole in (("x", "y"), ("y", "x"), ("y", "x", "z")):
        assert "LATERAL" in sent(whole)
    for short in (("x",), ("x", "z", "y")):
        written = sent(short)
        assert "LATERAL" not in written
        assert '("t1"."x", "t1"."y") IN (SELECT "t0"."a", "t0"."b"' in written


# --- The rows ---------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def held(embedded_postgres):
    name = f"by_index_{uuid.uuid4().hex[:8]}"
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


_FORMS = {
    "every key": city_rows.INDEXED,
    "none": {},
    "trips alone": {_TRIPS: (("zone_id",), ("id",))},
    "stops alone": {_STOPS: (("trip_id",),)},
}
_INNER = (
    "trips(where: {fare: {gte: 0}}, order_by: [{fare: desc}, {id: asc}], limit: 4)"
    " { id driver { grade } stops(order_by: [{place: asc}]) { place } }"
    " signs(order_by: [{colour: asc}]) { colour }"
)


@pytest.mark.parametrize("role", ["open", "narrowed"])
@pytest.mark.parametrize("form", list(_FORMS)[1:])
@pytest.mark.parametrize("product", [None, "pg"])
@pytest.mark.parametrize(
    "roots",
    [
        "(order_by: [{id: asc}])",
        "(where: {area: {eq: 1}}, order_by: [{id: asc}])",
        "(order_by: [{id: desc}], limit: 6, offset: 3)",
        "(where: {area: {gt: 0}}, order_by: [{id: asc}], limit: 2)",
        "(where: {area: {eq: 99}})",
        "(order_by: [{id: asc}], limit: 0)",
    ],
)
def test_the_rows_are_the_same_in_every_form(held, role, form, product, roots):
    root, tree = _governed(f"{{ zones{roots} {{ id {_INNER} }} }}", role)

    def read(indexes, engine):
        cur = psycopg.RawCursor(held)
        cur.execute(city_rows.on_postgres(tree, indexes, engine), root.params)
        batches = je._encoders().RowBatches([cur.fetchall()], None)
        return json.loads(je.graphql_field(batches, root.columns, None, "postgres").body)

    assert read(_FORMS[form], product) == read(city_rows.INDEXED, None)


def test_rows_that_tie_at_the_limit_are_chosen_once(held):
    """The parents a limit keeps among equals are those whose keys are read: no row of the answer
    is without its list because another was chosen for it."""
    root, tree = _governed(
        "{ zones(where: {area: {gte: 0}}, order_by: [{area: asc}], limit: 5)"
        " { id trips(order_by: [{id: asc}]) { id } } }",
        "open",
    )
    cur = psycopg.RawCursor(held)
    cur.execute(city_rows.unindexed(tree), root.params)
    for zone, trips in cur.fetchall():
        own = held.execute(
            "SELECT id FROM city.trips WHERE zone_id = %s ORDER BY id", [zone]
        ).fetchall()
        assert [t["id"] for t in json.loads(trips)] == [i for (i,) in own]
