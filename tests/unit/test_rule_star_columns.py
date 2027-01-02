# Copyright (c) 2026 Kenneth Stott
# Canary: 83b1f8ae-8b99-424d-9815-0a8de8116d00
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A ``*`` in a row rule gives the registered columns of its table wherever the rule's answer turns
on which columns it gives (REQ-039, REQ-263): each rule is governed, lowered and run on DuckDB and
ClickHouse (chdb) over a table that holds a column nobody registered."""

# Requirements: REQ-039, REQ-263, REQ-2188

from __future__ import annotations

import pytest

from provisa.compiler.rls import RuleNameUnanswered
from provisa.compiler.write_admission import WriteNotAdmitted
from provisa.core.json_refusal import JsonColumnDrift
from tests.unit import test_rule_column_lists as lists

#: Registered: id, fare. Trips 2 and 2 differ in the other column alone.
_ROWS = "(1, 99, 10), (2, 0, 20), (2, 5, 20), (3, 7, 5)"
_DUCKDB = f"""
CREATE SCHEMA s;
CREATE TABLE s.trips(id INT, other INT, fare INT);
INSERT INTO s.trips VALUES {_ROWS};
CREATE TABLE s.zones(id INT, name VARCHAR);
INSERT INTO s.zones VALUES (1, 'a'), (2, 'b'), (3, 'c');
"""
_CLICKHOUSE = [
    "SET join_use_nulls = 1",  # as every session of ours is opened
    "CREATE TABLE s.trips(id Int32, other Int32, fare Int32) ENGINE = Memory",
    f"INSERT INTO s.trips VALUES {_ROWS}",
    "CREATE TABLE s.zones(id Int32, name String) ENGINE = Memory",
    "INSERT INTO s.zones VALUES (1, 'a'), (2, 'b'), (3, 'c')",
]
_EVERY = [1, 2, 2, 3]
#: Each rule and the trips PostgreSQL admits by it over the registered columns.
_RULES = {
    "EXISTS (SELECT DISTINCT * FROM s.trips t WHERE t.fare = 20 OFFSET 1)": [],
    "NOT EXISTS (SELECT DISTINCT * FROM s.trips t WHERE t.fare = 20 OFFSET 1)": _EVERY,
    "EXISTS (SELECT DISTINCT * FROM s.trips WHERE fare = 20 OFFSET 1)": [],
    "EXISTS (SELECT DISTINCT * FROM s.trips t JOIN s.zones z ON z.id = t.id"
    " WHERE t.fare = 20 OFFSET 1)": [],
    "EXISTS (SELECT DISTINCT * FROM s.trips t JOIN s.zones z USING (id)"
    " WHERE t.fare = 20 OFFSET 1)": [],
    "EXISTS (SELECT DISTINCT * FROM (s.trips t JOIN s.zones z ON z.id = t.id)"
    " WHERE t.fare = 20 OFFSET 1)": [],
    "EXISTS (SELECT DISTINCT * FROM (SELECT * FROM s.trips) t WHERE t.fare = 20 OFFSET 1)": [],
    "EXISTS (SELECT DISTINCT * FROM (SELECT * FROM s.trips), s.zones z"
    " WHERE fare = 20 AND z.id = 1 OFFSET 1)": [],
    "EXISTS (WITH w AS (SELECT * FROM s.trips), v AS (SELECT * FROM w)"
    " SELECT DISTINCT * FROM v WHERE v.fare = 20 OFFSET 1)": [],
    "2 = (SELECT count(*) FROM (SELECT DISTINCT * FROM s.trips) t WHERE t.fare = 20)": [],
    "1 = (SELECT count(*) FROM (SELECT * FROM s.trips UNION SELECT * FROM s.trips) t"
    " WHERE t.fare = 20)": _EVERY,
    "id IN (SELECT x.id FROM (SELECT * FROM s.trips UNION ALL SELECT 7, 8) x)": _EVERY,
    "id IN (SELECT x.id FROM (SELECT * FROM s.trips ORDER BY 2 DESC LIMIT 1) x)": [2, 2],
    # A place counted by what stands around the SELECT, or by its GROUP BY.
    "id IN (SELECT x.id FROM ((SELECT * FROM s.trips) ORDER BY 2 DESC, 1 LIMIT 1) x)": [2, 2],
    "NOT EXISTS (SELECT 1 FROM ((SELECT * FROM s.trips) ORDER BY 2 DESC, 1 LIMIT 1) x"
    " WHERE x.id = 2)": [],
    "id IN (WITH w AS (SELECT * FROM s.trips) SELECT x.id FROM"
    " ((SELECT * FROM w) ORDER BY 2 DESC, 1 LIMIT 1) x)": [2, 2],
    "EXISTS (SELECT 1 FROM (SELECT *, 1 AS one FROM s.trips GROUP BY 1, 2, 3) x"
    " WHERE x.id = 2 OFFSET 1)": [],
    "EXISTS (SELECT * FROM s.trips t WHERE t.fare = 20 GROUP BY 1, 2 OFFSET 1)": [],
    "2 = (SELECT max(x.n) FROM (SELECT *, count(*) AS n FROM s.trips t GROUP BY 1, 2) x)": _EVERY,
    "EXISTS (SELECT * FROM s.zones z ORDER BY 1 DESC LIMIT 1)": _EVERY,
    # A join by name matches the registered columns.
    "EXISTS (SELECT 1 FROM s.trips a NATURAL JOIN s.trips b WHERE a.id = 2 OFFSET 2)": _EVERY,
    "NOT EXISTS (SELECT 1 FROM s.trips a NATURAL JOIN s.trips b WHERE a.id = 2 OFFSET 2)": [],
    "id IN (SELECT x.id FROM (SELECT DISTINCT * FROM s.trips t NATURAL JOIN s.zones z) x)": _EVERY,
    "id IN (SELECT x.id FROM (SELECT DISTINCT * FROM s.trips t FULL JOIN s.zones z USING (id)) x)": _EVERY,
    "id IN (SELECT x.id FROM (SELECT DISTINCT * FROM (s.trips t JOIN s.zones z USING (id))) x)": _EVERY,
    "EXISTS (SELECT DISTINCT * FROM (s.trips t JOIN s.zones z ON z.id = t.id) g OFFSET 3)": [],
    "EXISTS (SELECT DISTINCT * FROM (s.trips t JOIN s.zones z USING (id)) g OFFSET 3)": [],
    # A * of a join by name gives the columns it matches first.
    "id IN (SELECT x.id FROM (SELECT * FROM (SELECT t.fare, t.id FROM s.trips t) a"
    " JOIN s.zones z USING (id) ORDER BY 1 DESC LIMIT 1) x)": [3],
    "id IN (SELECT x.id FROM (SELECT * FROM (SELECT t.fare, t.id FROM s.trips t WHERE t.id < 2) a"
    " NATURAL RIGHT JOIN s.zones z ORDER BY 1 DESC LIMIT 1) x)": [3],
    "id IN (SELECT x.id FROM (SELECT * FROM (SELECT t.fare, t.id FROM s.trips t WHERE t.id < 2) a"
    " FULL JOIN s.zones z USING (id) ORDER BY 1 DESC LIMIT 1) x)": [3],
    # Where no answer turns on them, a * is as it was.
    "EXISTS (SELECT * FROM s.trips t WHERE t.fare = 20 AND t.id = trips.id)": [2, 2],
    "id IN (SELECT x.id FROM (SELECT * FROM s.trips t FULL JOIN s.zones z USING (id)) x)": _EVERY,
    "2 = (SELECT count(*) FROM s.trips t WHERE t.fare = 20)": _EVERY,
    "EXISTS (SELECT DISTINCT * FROM (SELECT t.id FROM s.trips t) a NATURAL JOIN"
    " (SELECT z.id FROM s.zones z) b WHERE a.id = 2 OFFSET 1)": [],
}


@pytest.mark.parametrize("rule", _RULES)
def test_the_save_takes_it(monkeypatch, rule):
    assert lists._saved(monkeypatch, rule, lists._TRIPS) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _RULES)
async def test_a_star_is_the_registered_columns(monkeypatch, rule):
    physical = await lists._physical(monkeypatch, rule, lists._TRIPS)
    assert lists._duckdb(physical, _DUCKDB) == _RULES[rule]
    assert lists._clickhouse(physical, _CLICKHOUSE) == _RULES[rule]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rule",
    [
        "(id, fare) IN (SELECT * FROM s.trips t WHERE t.fare > 15)",
        "(id, fare) NOT IN (SELECT * FROM s.trips t WHERE t.fare < 15)",
    ],
)
async def test_a_row_is_compared_by_the_registered_places(monkeypatch, rule):
    # The table holds its columns in another order than the model registers them in.
    rows = "(10, 1), (20, 2)"
    physical = await lists._physical(monkeypatch, rule, lists._TRIPS)
    duckdb = f"CREATE SCHEMA s; CREATE TABLE s.trips(fare INT, id INT); INSERT INTO s.trips VALUES {rows};"
    assert lists._duckdb(physical, duckdb) == [2]
    clickhouse = [
        "CREATE TABLE s.trips(fare Int32, id Int32) ENGINE = Memory",
        f"INSERT INTO s.trips VALUES {rows}",
    ]
    assert lists._clickhouse(physical, clickhouse) == [2]


#: Whole rows are compared.
_REFUSED = [
    "2 = (SELECT count(DISTINCT t.*) FROM s.trips t WHERE t.fare = 20)",
    "EXISTS (SELECT 1 FROM s.trips t WHERE t.fare = 20 GROUP BY t.* OFFSET 1)",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _REFUSED)
async def test_a_star_that_cannot_be_told_is_refused(monkeypatch, rule):
    assert lists._saved(monkeypatch, rule, lists._TRIPS) is not None
    with pytest.raises(RuleNameUnanswered):
        await lists._physical(monkeypatch, rule, lists._TRIPS)


@pytest.mark.asyncio
async def test_a_values_beside_a_table_reads_the_rows_column(monkeypatch):
    # The table beside it, whose trip 2 has another fare, is not shown to the VALUES.
    rule = "fare = ANY (SELECT v.* FROM s.trips AS t, (VALUES (fare)) AS v WHERE t.id = 2)"
    physical = await lists._physical(monkeypatch, rule, lists._TRIPS)
    assert lists._duckdb(physical, _DUCKDB) == _EVERY


#: The trips by each registered column, id, fare and note: two, trip 2 held twice.
_WRITTEN = "SELECT DISTINCT * FROM (SELECT * FROM s.trips), s.zones z WHERE z.id = 1 OFFSET"
_HELD = [(1, 10, "a"), (2, 20, "b"), (2, 20, "b")]


@pytest.fixture
def _held_twice(monkeypatch):
    more = """
INSERT INTO s.trips VALUES (2, 7, 20, 'b');
CREATE TABLE s.zones(id INT, name VARCHAR);
INSERT INTO s.zones VALUES (1, 'a');
"""
    monkeypatch.setattr(lists, "_WRITTEN_DUCKDB", lists._WRITTEN_DUCKDB + more)


#: Rules that count a column by its place, and one that joins by name, with the trips each leaves.
_PLACED = {
    "id IN (SELECT x.id FROM ((SELECT * FROM s.trips) ORDER BY 2 DESC, 1 LIMIT 1) x)": [_HELD[0]],
    "EXISTS (SELECT 1 FROM (SELECT *, 1 AS one FROM s.trips GROUP BY 1, 2, 3, 4) x"
    " WHERE x.id = 2 OFFSET 1)": _HELD,
    "EXISTS (SELECT 1 FROM s.trips a NATURAL JOIN s.trips b WHERE a.id = 2 OFFSET 2)": [],
}


@pytest.mark.asyncio
@pytest.mark.usefixtures("_held_twice")
@pytest.mark.parametrize("rule", _PLACED)
async def test_a_write_reads_a_place_as_a_read_does(monkeypatch, rule):
    left = await lists._written(monkeypatch, rule, "DELETE FROM s.trips WHERE id > 0")
    assert left == _PLACED[rule]
    with pytest.raises(WriteNotAdmitted):
        await lists._written(monkeypatch, rule, "UPDATE s.trips SET fare = 1 WHERE id > 0")


@pytest.mark.asyncio
@pytest.mark.usefixtures("_held_twice")
@pytest.mark.parametrize(("past", "left"), [(1, []), (2, _HELD)])
async def test_a_delete_reaches_the_rows_a_read_gives(monkeypatch, past, left):
    rule = f"EXISTS ({_WRITTEN} {past})"
    assert await lists._written(monkeypatch, rule, "DELETE FROM s.trips WHERE id > 0") == left


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rule",
    [
        f"EXISTS ({_WRITTEN} 1)",
        "(2, 20, 'b') IN (SELECT * FROM s.trips)",
        "(1, 1, 'a') NOT IN (SELECT t.* FROM s.trips t)",
    ],
)
async def test_an_update_of_a_column_a_star_counts_is_refused(monkeypatch, rule):
    with pytest.raises(WriteNotAdmitted):
        await lists._written(monkeypatch, rule, "UPDATE s.trips SET fare = 1 WHERE id > 0")


@pytest.mark.asyncio
async def test_a_table_read_by_name_alone_is_read_as_it_is(monkeypatch):
    rule = "EXISTS (SELECT * FROM s.trips t WHERE t.id = trips.id AND t.fare = 20)"
    physical = await lists._physical(monkeypatch, rule, lists._TRIPS)
    (exists,) = physical.find_all(lists.source.exp.Exists)
    assert exists.find(lists.source.exp.Subquery) is None


@pytest.mark.asyncio
async def test_a_column_no_one_reads_of_a_star_is_left_out(monkeypatch):
    rule = "id IN (SELECT x.id FROM (SELECT * FROM s.trips) x WHERE x.fare = 20)"
    # Its drift refuses nothing, and a write may set it.
    physical = await lists._physical(monkeypatch, rule, lists._DRIFT, lists._DRIFT_FACTS)
    assert lists._duckdb(physical, _DUCKDB) == [2, 2]
    left = await lists._written(monkeypatch, rule, "UPDATE s.trips SET note = 'x' WHERE id > 0")
    assert left == [(1, 10, "a"), (2, 20, "x")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rule",
    [
        "id IN (SELECT x.id FROM (SELECT DISTINCT * FROM s.trips) x)",
        "id IN (SELECT x.id FROM (SELECT * FROM s.trips UNION SELECT * FROM s.trips) x)",
        "id IN (SELECT x.id FROM (SELECT * FROM s.trips ORDER BY 3 LIMIT 1) x)",
    ],
)
async def test_a_column_a_rule_turns_on_is_kept(monkeypatch, rule):
    with pytest.raises(JsonColumnDrift):
        await lists._physical(monkeypatch, rule, lists._DRIFT, lists._DRIFT_FACTS)
    with pytest.raises(WriteNotAdmitted):
        await lists._written(monkeypatch, rule, "UPDATE s.trips SET note = 'x' WHERE id > 0")
