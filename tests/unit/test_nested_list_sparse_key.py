# Copyright (c) 2026 Kenneth Stott
# Canary: 3c9e1a74-58d2-4b6f-a0e3-7d41c2b95f18
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A nested list walked in its order is read by its key's index for a parent with no more rows
than the list keeps (REQ-2404).

PostgreSQL plans a parent's list by the average key: walking the primary key in the list's order,
it expects to stop early, and for a parent with few children or none it filters the whole table
instead. The plan it keeps for a prepared statement is the same for every parent. Here one zone
holds most trips and one holds two: after the statement has run often enough for PostgreSQL to keep
one plan, the sparse zone's trips are read by their key's index, and the busy zone's are still
walked, each with the rows the grouped read answers."""

# Requirements: REQ-2404

from __future__ import annotations

import asyncio
import json
import uuid
from types import SimpleNamespace

import psycopg
import pytest
import sqlglot
from psycopg.rows import dict_row

from provisa.core.source_indexes import TableIndexes, read_catalog, read_values
from provisa.executor import json_encoders as je
from provisa.executor.drivers import postgresql as pgd
from provisa.transpiler.nested_reads import mark_indexes, mark_values
from provisa.transpiler.transpile import transpile
from tests import city_rows
from tests.unit.test_nested_read_beside_aggregate import _governed

pytestmark = pytest.mark.unit

#: Trips in all, most of them the busy zone's.
TRIPS = 200_000
BUSY, SPARSE, EMPTY = 1, 25, 30
#: The sparse zone's trips: fewer than every limit below but the first.
SPARSE_TRIPS = 2
#: Runs of one prepared statement before its plan is read: PostgreSQL plans the first five for
#: their values, then may keep one plan for all.
RUNS = 8


@pytest.fixture(scope="module")
def skewed(embedded_postgres):
    """The city's tables: 30 zones, the trips keyed by their id with an index on their zone, and
    what the catalog tells of their indexes and values."""
    name = f"sparse_key_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name}")  # pyright: ignore[reportArgumentType]
        with psycopg.connect(embedded_postgres.dsn(), dbname=name, autocommit=True) as con:
            pgd._configure(con)
            con.execute("CREATE SCHEMA city")
            for table, columns in city_rows.TABLES.items():
                stated = ", ".join(f"{c} integer" for c in columns)
                con.execute(f"CREATE TABLE city.{table} ({stated})")  # pyright: ignore[reportArgumentType]
            con.execute("INSERT INTO city.zones SELECT z, z % 3, z FROM generate_series(1, 30) z")
            # Zone 1 holds 70% of the trips, zones 2 to 20 the rest in turn, zone 25 two, zone 30
            # none; a trip's zone is not in the order of its id.
            con.execute(
                f"""INSERT INTO city.trips
                SELECT g, CASE WHEN (g::bigint * 7919) % 10 < 7 THEN {BUSY}
                       ELSE 2 + (g::bigint * 104729) % 19 END,
                       g % 50, g % 9
                FROM generate_series(1, {TRIPS}) g"""  # pyright: ignore[reportArgumentType]
            )
            con.execute(
                "UPDATE city.trips SET zone_id = %s WHERE id IN (%s, %s)",
                (SPARSE, TRIPS // 3, TRIPS // 2),
            )
            con.execute("ALTER TABLE city.zones ADD PRIMARY KEY (id)")
            con.execute("ALTER TABLE city.trips ADD PRIMARY KEY (id)")
            con.execute("CREATE INDEX trips_zone ON city.trips (zone_id)")
            # Walked for a list ordered by fare, which is no key of the trips.
            con.execute("CREATE INDEX trips_fare ON city.trips (fare)")
            con.execute("VACUUM ANALYZE city.trips")
            con.execute("ANALYZE city.zones")

            async def fetch(sql):
                return con.cursor(row_factory=dict_row).execute(sql).fetchall()

            catalog = SimpleNamespace(fetch=fetch)
            told = asyncio.run(read_catalog(catalog)), asyncio.run(read_values(catalog))
            yield con, told
        admin.execute(f"DROP DATABASE {name}")  # pyright: ignore[reportArgumentType]


def _query(zone: int, limit: int) -> str:
    return (
        f"{{ zones(where: {{id: {{eq: {zone}}}}}) {{ id"
        f" trips(order_by: [{{id: asc}}], limit: {limit}) {{ id fare }} }} }}"
    )


def _sent(tree, told, *, rows: bool, zone_index: bool = True) -> str:
    """The statement a PostgreSQL source is sent, its lists answered as rows (the values told) or
    as JSON; ``zone_index``: the trips' index on their zone is told."""
    indexes, values = told
    if not zone_index:
        indexes = {
            table: TableIndexes(
                tuple(i for i in held.indexes if i[0].name != "zone_id"), held.types
            )
            for table, held in indexes.items()
        }
    marked = mark_indexes(sqlglot.parse_one(tree.sql("postgres"), read="postgres"), indexes)
    if rows:
        mark_values(marked, values)
    return transpile(marked, "postgres", generated=True, json_build_object=True)


def _answer(con, sent: str, root) -> list:
    cur = psycopg.RawCursor(con)
    cur.execute(sent, root.params)
    batches = je._encoders().RowBatches([cur.fetchall()], None)
    return json.loads(je.graphql_field(batches, root.columns, None, "postgres").body)


def _trips_read(plan: dict) -> int:
    """The rows of trips a plan's nodes read: those they keep and those their filters remove."""
    own = 0
    if plan.get("Relation Name") == "trips":
        read = (
            plan.get("Actual Rows", 0)
            + plan.get("Rows Removed by Filter", 0)
            + plan.get("Rows Removed by Index Recheck", 0)
        )
        own = read * plan.get("Actual Loops", 0)
    return own + sum(_trips_read(p) for p in plan.get("Plans", []))


def _kept_plan_reads(con, sent: str, by_zone: dict[int, list]) -> dict[int, int]:
    """The rows of trips each zone's run reads, as the statement ``sent``, prepared, is planned
    after ``RUNS`` runs with the zones in turn. ``by_zone`` holds each zone's values."""
    name = f"q_{uuid.uuid4().hex[:8]}"
    con.execute(f"PREPARE {name} AS {sent}")  # pyright: ignore[reportArgumentType]
    try:
        zones = list(by_zone)
        for run in range(RUNS):
            values = ", ".join(str(v) for v in by_zone[zones[run % len(zones)]])
            con.execute(f"EXECUTE {name}({values})")  # pyright: ignore[reportArgumentType]
        reads = {}
        for zone, held in by_zone.items():
            values = ", ".join(str(v) for v in held)
            (row,) = con.execute(
                f"EXPLAIN (ANALYZE, FORMAT JSON) EXECUTE {name}({values})"  # pyright: ignore[reportArgumentType]
            ).fetchall()
            plan = json.loads(row[0]) if isinstance(row[0], str) else row[0]
            reads[zone] = _trips_read(plan[0]["Plan"])
        return reads
    finally:
        con.execute(f"DEALLOCATE {name}")  # pyright: ignore[reportArgumentType]


# Limits the compiler writes in the statement (up to sql_selection.STATED_LIMIT), and one it binds.
@pytest.mark.parametrize("limit", [1, 50, 1000, 5000])
def test_a_sparse_parent_reads_its_own_rows_and_a_busy_one_still_walks(skewed, limit):
    con, told = skewed
    statements = {zone: _governed(_query(zone, limit), "open") for zone in (BUSY, SPARSE, EMPTY)}
    sent = {zone: _sent(tree, told, rows=True) for zone, (_, tree) in statements.items()}
    # One statement for every zone: only its values differ.
    assert len(set(sent.values())) == 1, sent
    by_zone = {zone: root.params for zone, (root, _) in statements.items()}
    reads = _kept_plan_reads(con, sent[BUSY], by_zone)
    # The zone's own trips and the index entries counting them, never the table.
    # The count reads past the limit and a hundred more (nested_reads._MORE_SORTED).
    counted = limit + 101
    assert reads[SPARSE] <= SPARSE_TRIPS + counted, reads
    assert reads[EMPTY] <= counted, reads
    # The busy zone's first trips are among the first ids: walked, it stops at its limit.
    assert reads[BUSY] <= 4 * limit + 50 + counted, reads


@pytest.mark.parametrize("limit", [1, 50, 1000, 5000])
@pytest.mark.parametrize("zone", [BUSY, SPARSE, EMPTY, 7])
def test_the_rows_are_those_of_the_grouped_read(skewed, zone, limit):
    con, told = skewed
    root, tree = _governed(_query(zone, limit), "open")
    per_parent = _answer(con, _sent(tree, told, rows=False), root)
    grouped = _answer(con, city_rows.unindexed(tree), root)
    assert per_parent == grouped
    (held,) = per_parent
    expected = {BUSY: limit, SPARSE: SPARSE_TRIPS, EMPTY: 0}.get(zone)
    if expected is not None:
        assert len(held["trips"]) == min(expected, limit)


@pytest.mark.parametrize("role", ["open", "sampled"])
@pytest.mark.parametrize("limit", [1, 50, 1000, 5000])
@pytest.mark.parametrize("zone", [BUSY, SPARSE, EMPTY, 7])
def test_the_rows_answered_are_those_walked(skewed, zone, limit, role):
    """As rows, the statement answers the text of each row the walk alone answers; ``sampled``
    holds no limit of a list, so a bound limit is the only one."""
    con, told = skewed
    root, tree = _governed(_query(zone, limit), role)

    def fetched(sent: str) -> list[tuple]:
        return psycopg.RawCursor(con).execute(sent, root.params).fetchall()

    counted = _sent(tree, told, rows=True)
    walked = _sent(tree, told, rows=True, zone_index=False)
    assert "_provisa_counted" in counted and "_provisa_counted" not in walked
    assert fetched(counted) == fetched(walked)


@pytest.mark.parametrize(
    "query",
    [
        # Ordered by no key of the trips: the sort could put two of one fare the other way.
        "{ zones(where: {id: {eq: 25}}) { id trips(order_by: [{fare: asc}], limit: 5) { id } } }",
        # Many parents: the count would be made for each.
        "{ zones(where: {id: {lte: 25}}) { id trips(order_by: [{id: asc}], limit: 5) { id } } }",
        # An offset: a page past the first is walked as it was.
        "{ zones(where: {id: {eq: 25}}) { id"
        " trips(order_by: [{id: asc}], limit: 5, offset: 5) { id } } }",
    ],
    ids=["order of no key", "many parents", "offset"],
)
def test_a_list_not_counted_is_walked_as_it_was(skewed, query):
    _, told = skewed
    _, tree = _governed(query, "open")
    walked = _sent(tree, told, rows=True)
    assert "LATERAL" in walked and "_provisa_counted" not in walked
