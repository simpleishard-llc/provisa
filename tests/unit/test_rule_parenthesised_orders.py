# Copyright (c) 2026 Kenneth Stott
# Canary: 7c55fa0e-5527-4859-8017-7ca255ee0ba3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A row rule's query in parentheses that is ordered or cut outside them is the one query
PostgreSQL reads: ordered, then cut (REQ-039, REQ-263). Each rule is saved, governed, lowered and
run on DuckDB, ClickHouse (chdb) and PostgreSQL; the rows expected are those PostgreSQL gives for
the rule as written, over a table of the registered columns alone."""

# Requirements: REQ-039, REQ-263, REQ-2188

from __future__ import annotations

import psycopg
import pytest

from provisa.compiler.rls import RuleNameUnanswered
from provisa.compiler.write_admission import WriteNotAdmitted
from tests.embedded_pg import own_database
from tests.unit import test_rule_column_list_names as names
from tests.unit import test_rule_column_lists as lists

#: In the order stored, neither ``id`` nor ``fare`` is sorted: cut first, each keeps other rows.
_TRIP_ROWS = [(3, 50, 5), (1, 99, 10), (20, 30, 1), (2, 0, 20), (10, 7, 2)]
_ZONES = "(2, 'b'), (3, 'c'), (1, 'a')"
_PHYSICAL = f"""
CREATE SCHEMA s;
CREATE TABLE s.trips(id INT, secret INT, fare INT);
INSERT INTO s.trips VALUES {", ".join(map(str, _TRIP_ROWS))};
CREATE TABLE s.zones(id INT, name VARCHAR);
INSERT INTO s.zones VALUES {_ZONES};
"""
_REGISTERED_ALONE = f"""
CREATE SCHEMA s;
CREATE TABLE s.trips(id INT, fare INT);
INSERT INTO s.trips VALUES {", ".join(str((i, fare)) for i, _, fare in _TRIP_ROWS)};
CREATE TABLE s.zones(id INT, name VARCHAR);
INSERT INTO s.zones VALUES {_ZONES};
"""
_CLICKHOUSE = [
    "CREATE TABLE s.trips(id Int32, secret Int32, fare Int32) ENGINE = Memory",
    f"INSERT INTO s.trips VALUES {', '.join(map(str, _TRIP_ROWS))}",
    "CREATE TABLE s.zones(id Int32, name String) ENGINE = Memory",
    f"INSERT INTO s.zones VALUES {_ZONES}",
]

_UNION = "SELECT id FROM s.trips UNION SELECT id FROM s.zones"
_ALL = "SELECT id FROM s.trips WHERE fare > 1 UNION ALL SELECT id + 7 FROM s.zones"
#: The queries a rule's list is, each ordered or cut outside its parentheses.
_QUERIES = [
    # A SELECT: what is outside is the order, the cut or both, by a name, a place or a term.
    "(SELECT id FROM s.trips LIMIT 2) ORDER BY id",
    "(SELECT id FROM s.trips LIMIT 2) ORDER BY id DESC",
    "(SELECT id FROM s.trips LIMIT 2) ORDER BY 1 DESC",
    "(SELECT id FROM s.trips OFFSET 3) ORDER BY id",
    "(SELECT id FROM s.trips LIMIT 2 OFFSET 1) ORDER BY id",
    "(SELECT id FROM s.trips LIMIT 2) ORDER BY id OFFSET 1",
    "(SELECT id FROM s.trips OFFSET 1) ORDER BY id LIMIT 2",
    "(SELECT id FROM s.trips ORDER BY id) LIMIT 2",
    "(SELECT id FROM s.trips ORDER BY id DESC) OFFSET 3",
    "(SELECT id FROM s.trips ORDER BY id LIMIT 2) OFFSET 1",
    "(SELECT id FROM s.trips ORDER BY id OFFSET 1) LIMIT 2",
    "(SELECT id FROM s.trips) ORDER BY id LIMIT 2",
    "(SELECT id FROM s.trips FETCH FIRST 2 ROWS ONLY) ORDER BY id",
    "(SELECT id FROM s.trips LIMIT 2) ORDER BY nullif(id, 1) NULLS FIRST",
    "(SELECT id FROM s.trips LIMIT 2) ORDER BY nullif(id, 1) DESC",
    # By a column the SELECT does not give.
    "(SELECT id FROM s.trips LIMIT 2) ORDER BY fare",
    "(SELECT id FROM s.trips) ORDER BY fare LIMIT 2",
    "(SELECT t.id AS fare FROM s.trips t LIMIT 2) ORDER BY fare",
    "(SELECT DISTINCT id FROM s.trips LIMIT 2) ORDER BY id",
    "(SELECT max(id) FROM s.trips GROUP BY fare LIMIT 2) ORDER BY fare",
    # Parentheses in parentheses.
    "((SELECT id FROM s.trips LIMIT 2)) ORDER BY id",
    "((SELECT id FROM s.trips LIMIT 2) ORDER BY id) OFFSET 1",
    "((SELECT id FROM s.trips) LIMIT 2) ORDER BY fare",
    # A UNION.
    f"({_UNION} LIMIT 2) ORDER BY id",
    f"({_UNION} LIMIT 2) ORDER BY id DESC",
    f"({_UNION} OFFSET 2) ORDER BY 1",
    f"({_UNION} LIMIT 2) ORDER BY id OFFSET 1",
    f"({_UNION} ORDER BY id DESC) LIMIT 2",
    f"({_UNION} LIMIT 2) ORDER BY id DESC NULLS LAST",
    f"({_UNION}) ORDER BY id LIMIT 2",
    f"(({_UNION}) LIMIT 2) ORDER BY id",
    f"({_ALL} LIMIT 3) ORDER BY id",
    f"{_UNION} ORDER BY 1 DESC LIMIT 2",
    # By an output that PostgreSQL names after the column it is of, as the row's own is named.
    "(SELECT (t.fare) FROM s.trips t UNION SELECT id FROM s.zones LIMIT 2) ORDER BY fare DESC",
    "(SELECT t.fare::int FROM s.trips t UNION SELECT id FROM s.zones LIMIT 2) ORDER BY fare",
    "(SELECT (t.id) FROM s.trips t UNION SELECT id FROM s.zones LIMIT 2) ORDER BY id DESC",
    "(SELECT t.fare::int FROM s.trips AS t(id, fare) UNION SELECT id FROM s.zones LIMIT 2)"
    " ORDER BY fare",
    "SELECT x.id FROM ((SELECT * FROM s.trips UNION SELECT * FROM s.trips LIMIT 2)"
    " ORDER BY fare DESC) AS x",
    "(SELECT id FROM s.trips INTERSECT SELECT id FROM s.zones LIMIT 1) ORDER BY id DESC",
    "(SELECT id FROM s.trips EXCEPT SELECT id FROM s.zones LIMIT 1) ORDER BY id DESC",
    # One of a UNION's own.
    "((SELECT id FROM s.trips LIMIT 2) ORDER BY id) UNION SELECT 20",
    # A CTE, beside the query or the whole of one.
    "WITH w AS (SELECT id, fare FROM s.trips) (SELECT id FROM w LIMIT 2) ORDER BY id",
    "WITH w AS ((SELECT id FROM s.trips LIMIT 2) ORDER BY id) SELECT id FROM w",
    # A derived table, and a ``*``.
    "SELECT x.id FROM ((SELECT id, fare FROM s.trips LIMIT 2) ORDER BY fare) AS x",
    "SELECT x.id FROM ((SELECT * FROM s.trips LIMIT 2) ORDER BY 2 DESC) AS x",
    "SELECT x.id FROM ((SELECT * FROM s.trips LIMIT 2) ORDER BY fare) AS x",
    # A column alias list.
    "(SELECT t.fare FROM s.trips AS t(fare, id) LIMIT 2) ORDER BY id",
    "(SELECT t.i FROM s.trips AS t(i, f) ORDER BY t.i) LIMIT 2",
    "(SELECT t.i FROM s.trips AS t(i, f) UNION SELECT z.k FROM s.zones AS z(k, n) LIMIT 2)"
    " ORDER BY 1 DESC",
    "SELECT x.a FROM ((SELECT * FROM s.trips LIMIT 2) ORDER BY 2) AS x(a, b)",
]
_RULES = [
    *(f"id IN ({query})" for query in _QUERIES),
    *(f"id NOT IN ({query})" for query in _QUERIES),
    "id = ((SELECT id FROM s.trips LIMIT 1) ORDER BY fare)",
    "id = ANY ((SELECT id FROM s.trips LIMIT 2) ORDER BY fare)",
    "EXISTS ((SELECT id FROM s.trips t WHERE t.id = trips.id LIMIT 1) ORDER BY id)",
    "EXISTS ((SELECT id FROM s.trips) LIMIT 0)",
    "id = ANY (ARRAY((SELECT id FROM s.trips LIMIT 2) ORDER BY fare))",
    "NOT EXISTS ((SELECT id FROM s.trips) LIMIT 0)",
]
#: Rules PostgreSQL reads and the save is stricter than, as a configuration may bring them in.
_BROUGHT_IN = [
    "id IN ((SELECT t.i FROM s.trips AS t(i, f) LIMIT 2) ORDER BY i)",
    "id NOT IN ((SELECT t.i FROM s.trips AS t(i, f) LIMIT 2) ORDER BY i)",
    "id IN ((SELECT i FROM s.trips AS t(i, f) LIMIT 2) ORDER BY f)",
    "id NOT IN ((SELECT i FROM s.trips AS t(i, f) LIMIT 2) ORDER BY f)",
]
#: Ordered by what PostgreSQL does not order a UNION by: a column that is no output, or the row's.
_REFUSED = [
    f"id IN (({_UNION} LIMIT 2) ORDER BY fare)",
    f"id IN (({_UNION} LIMIT 2) ORDER BY trips.fare)",
    f"id NOT IN (({_UNION} LIMIT 2) ORDER BY trips.id DESC)",
]


@pytest.fixture(scope="module")
def reference(embedded_postgres):
    with own_database(embedded_postgres, "rule_orders_reference") as database:
        with psycopg.connect(embedded_postgres.dsn(database), autocommit=True) as con:
            con.execute(_REGISTERED_ALONE)
            yield con


@pytest.fixture(scope="module")
def postgres(embedded_postgres):
    with own_database(embedded_postgres, "rule_orders") as database:
        with psycopg.connect(embedded_postgres.dsn(database), autocommit=True) as con:
            con.execute(_PHYSICAL)
            yield con


@pytest.mark.parametrize("rule", _RULES)
def test_the_save_takes_it(monkeypatch, rule):
    assert lists._saved(monkeypatch, rule, lists._TRIPS) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", [*_RULES, *_BROUGHT_IN])
async def test_it_is_ordered_and_then_cut(monkeypatch, reference, postgres, rule):
    written = f"SELECT id FROM s.trips WHERE {rule} ORDER BY id"
    expected = names._ids(reference.execute(written).fetchall())
    text = await names._written(monkeypatch, rule, "postgres")
    given = {"postgres": names._ids(postgres.execute(text).fetchall())}
    physical = await lists._physical(monkeypatch, rule, lists._TRIPS)
    given["duckdb"] = lists._duckdb(physical, _PHYSICAL)
    physical = await lists._physical(monkeypatch, rule, lists._TRIPS)
    given["clickhouse"] = lists._clickhouse(physical, _CLICKHOUSE)
    assert given == dict.fromkeys(given, expected)


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _REFUSED)
async def test_a_union_ordered_by_no_output_is_refused(monkeypatch, reference, rule):
    with pytest.raises(psycopg.errors.FeatureNotSupported):
        reference.execute(f"SELECT id FROM s.trips WHERE {rule}")
    assert lists._saved(monkeypatch, rule, lists._TRIPS) is not None
    with pytest.raises(RuleNameUnanswered):
        await lists._physical(monkeypatch, rule, lists._TRIPS)


@pytest.mark.asyncio
async def test_a_values_is_ordered_and_then_cut(monkeypatch, postgres):
    """ClickHouse has no ORDER BY of a VALUES, and refuses it."""
    rule = "id IN ((VALUES (20), (3), (1) LIMIT 2) ORDER BY 1)"
    text = await names._written(monkeypatch, rule, "postgres")
    assert names._ids(postgres.execute(text).fetchall()) == [1, 3]
    physical = await lists._physical(monkeypatch, rule, lists._TRIPS)
    assert lists._duckdb(physical, _PHYSICAL) == [1, 3]


@pytest.mark.asyncio
async def test_a_write_reaches_the_rows_the_ordered_list_keeps(monkeypatch):
    # Trip 2 has the highest fare; cut first, the list holds trip 1, the first stored.
    rule = "id IN ((SELECT id FROM s.trips LIMIT 1) ORDER BY fare DESC)"
    left = await lists._written(monkeypatch, rule, "DELETE FROM s.trips WHERE id > 0")
    assert left == [(1, 10, "a")]
    with pytest.raises(WriteNotAdmitted):
        await lists._written(monkeypatch, rule, "UPDATE s.trips SET fare = 1 WHERE id > 0")
