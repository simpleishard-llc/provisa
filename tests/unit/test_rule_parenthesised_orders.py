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
    # An output called as a column: the name is the output's as a whole term alone.
    "(SELECT id AS fare FROM s.trips) ORDER BY -fare LIMIT 2",
    "(SELECT id AS fare FROM s.trips LIMIT 2) ORDER BY -fare",
    "(SELECT id AS fare FROM s.trips LIMIT 2) ORDER BY fare",
    "(SELECT id AS FARE FROM s.trips LIMIT 2) ORDER BY fare",
    '(SELECT id AS "FARE" FROM s.trips LIMIT 2) ORDER BY fare',
    "(SELECT id AS fare FROM s.trips WHERE fare > 1 LIMIT 2) ORDER BY id",
    "SELECT id AS fare FROM s.trips ORDER BY fare + 0 LIMIT 2",
    "SELECT id AS fare FROM s.trips WHERE fare > 6",
    "SELECT max(id) AS fare FROM s.trips GROUP BY fare HAVING fare > 5",
    "SELECT z.id AS fare FROM s.zones z GROUP BY fare",
    "SELECT x.b FROM (SELECT id AS fare, fare AS b FROM s.trips) AS x",
    "SELECT t.id AS fare FROM s.trips t JOIN s.zones z ON z.id = t.id AND fare > 5",
    "SELECT t.id AS fare FROM s.trips t WHERE EXISTS (SELECT 1 FROM s.zones z WHERE z.id < fare)",
    "(SELECT id AS fare FROM (SELECT id, fare FROM s.trips) q LIMIT 2) ORDER BY -fare",
    "WITH w AS (SELECT id, fare FROM s.trips) (SELECT id AS fare FROM w LIMIT 2) ORDER BY -fare",
    "(SELECT 4 - id AS id FROM s.trips JOIN s.zones z USING (id) LIMIT 1) ORDER BY -id",
    "(SELECT fare::int FROM s.trips WHERE fare > 1 UNION SELECT 99 LIMIT 2) ORDER BY fare DESC",
    # An output called as the row's column, which no relation of the query gives.
    "(SELECT z.id AS fare FROM s.zones z LIMIT 1) ORDER BY fare",
    "SELECT z.id AS fare FROM s.zones z ORDER BY fare DESC LIMIT 1",
    # By a column of its own relation, as the row's table is called too.
    "(SELECT id FROM s.trips LIMIT 2) ORDER BY trips.fare",
    "SELECT id FROM s.trips WHERE id IN ((SELECT id FROM s.trips LIMIT 2) ORDER BY trips.fare)",
    "(SELECT id FROM s.trips LIMIT 2) ORDER BY s.trips.fare",
    # A UNION is ordered by its output, whatever the SELECT around it calls its own.
    "SELECT t.id AS id FROM s.trips t WHERE t.id IN"
    " (SELECT z.id FROM s.zones z UNION SELECT 99 ORDER BY id LIMIT 2)",
]
#: What ALL, SOME, ANY and an ARRAY read, each ordered or cut in and outside its parentheses.
_QUANTIFIED = [
    "(SELECT id FROM s.trips LIMIT 2) ORDER BY id",
    "(SELECT id FROM s.trips LIMIT 2) ORDER BY fare DESC",
    "(SELECT id FROM s.trips ORDER BY fare) LIMIT 2",
    "((SELECT id FROM s.trips) LIMIT 2) ORDER BY id DESC",
    "(SELECT id FROM s.trips ORDER BY fare LIMIT 2)",
    "(SELECT id AS fare FROM s.trips LIMIT 2) ORDER BY -fare",
    f"({_UNION} LIMIT 2) ORDER BY id",
    f"({_UNION} ORDER BY id DESC LIMIT 2)",
    f"{_UNION} ORDER BY id LIMIT 2",
]
_RULES = [
    *(f"id IN ({query})" for query in _QUERIES),
    *(f"id NOT IN ({query})" for query in _QUERIES),
    *(
        f"id {compared} ({query})"
        for compared in ("<> ALL", "> ALL", "= SOME", "< SOME", "= ANY")
        for query in _QUANTIFIED
    ),
    *(f"id = ANY (ARRAY({query}))" for query in _QUANTIFIED),
    # By position, where PostgreSQL alone names the output.
    "EXISTS ((SELECT max(id) FROM s.trips INTERSECT SELECT id FROM s.trips) ORDER BY 1)",
    "EXISTS ((SELECT id + 0 FROM s.trips INTERSECT SELECT id FROM s.trips) ORDER BY 1)",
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
    f"id IN (({_UNION} LIMIT 2) ORDER BY -id)",
]
#: Refused by PostgreSQL too: a clause said twice, or a DISTINCT ordered by what it does not give.
_REFUSED_ALIKE = [
    "id IN ((SELECT id FROM s.trips LIMIT 2) ORDER BY id LIMIT 1)",
    "id IN ((SELECT id FROM s.trips ORDER BY id LIMIT 2) ORDER BY id DESC)",
    "id IN ((SELECT id FROM s.trips OFFSET 1) OFFSET 1)",
    "EXISTS ((SELECT id FROM s.trips LIMIT 0) LIMIT 1)",
    "id IN (WITH w AS (SELECT id FROM s.trips)"
    " (WITH v AS (SELECT id FROM w) SELECT id FROM v LIMIT 2) ORDER BY id)",
    "id IN ((SELECT DISTINCT id FROM s.trips LIMIT 2) ORDER BY fare)",
    "id IN ((SELECT DISTINCT ON (fare) id FROM s.trips LIMIT 2) ORDER BY id)",
    "id IN ((SELECT id FROM s.trips FETCH FIRST 2 ROWS WITH TIES) ORDER BY id)",
]
_TIES = "FETCH FIRST 1 ROWS WITH TIES"
_TIED = f"SELECT id FROM s.trips ORDER BY fare {_TIES}"
#: A WITH TIES in each place a rule may hold a query: some engines have none.
_WITH_TIES = [
    f"id IN ({_TIED})",
    f"id NOT IN ({_TIED})",
    f"id NOT IN (({_TIED}))",
    f"id <> ALL ({_TIED})",
    f"id > ALL (({_TIED}))",
    f"id = ANY ({_TIED})",
    f"id <> ALL (ARRAY({_TIED}))",
    f"id NOT IN ({_UNION} ORDER BY id {_TIES})",
    f"id NOT IN (({_TIED}) UNION SELECT 1)",
    f"id NOT IN (WITH w AS ({_TIED}) SELECT id FROM w)",
    f"id NOT IN (SELECT x.id FROM (SELECT * FROM s.trips ORDER BY 2 {_TIES}) AS x)",
    f"id NOT IN (SELECT t.i FROM s.trips AS t(i, f) ORDER BY t.f {_TIES})",
    f"id NOT IN (SELECT max(id) FROM s.trips GROUP BY fare ORDER BY count(*) DESC {_TIES})",
    "id NOT IN (SELECT id FROM s.trips ORDER BY fare FETCH FIRST ROW WITH TIES)",
    "id NOT IN (SELECT id FROM s.trips ORDER BY fare OFFSET 1 FETCH NEXT 2 ROWS WITH TIES)",
    f"id NOT IN (SELECT id FROM s.trips {_TIES})",
    f"NOT EXISTS (SELECT 1 FROM ({_TIED}) AS x WHERE x.id = trips.id)",
    f"1 = (SELECT count(*) FROM ({_TIED}) AS x)",
]
#: The same rows by their rank, trips 1 and 3 being as near to a fare of 7.5 as each other.
_RANKED = (
    "(SELECT x.id FROM (SELECT t.id, rank() OVER (ORDER BY abs(t.fare * 2 - 15)) AS place"
    " FROM s.trips AS t) AS x WHERE x.place <= 1)"
)
#: A FETCH outside the parentheses of these is parsed without the query it cuts.
_FETCHED = [
    "EXISTS ((SELECT id FROM s.trips) FETCH FIRST 0 ROWS ONLY)",
    "id = ANY (ARRAY((SELECT id FROM s.trips) FETCH FIRST 2 ROWS ONLY))",
    "id <> ALL ((SELECT id FROM s.trips) FETCH FIRST 2 ROWS ONLY)",
    "id = SOME ((SELECT id FROM s.trips) FETCH FIRST 2 ROWS ONLY)",
]
#: Each name an output's alias may take, of a relation that is not certain.
_UNCERTAIN = [
    "id IN (SELECT coalesce(t.id, z.id) AS id FROM s.trips t FULL JOIN s.zones z USING (id)"
    " WHERE id > 1)",
    "id IN (SELECT t.id AS fare FROM s.trips t WHERE t.id IN"
    " (SELECT q.a FROM (SELECT id AS a, abs(id) FROM s.trips) q WHERE fare > 1))",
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
@pytest.mark.parametrize("listed", ["IN", "NOT IN"])
async def test_a_name_with_a_schema_is_the_tables(monkeypatch, reference, postgres, listed):
    """Not that of a relation whose alias is the table's name. ClickHouse takes no IN of a query
    that reads the row, and refuses it."""
    rule = (
        f"id {listed} ((SELECT trips.id FROM s.zones AS trips LIMIT 1)"
        " ORDER BY abs(trips.id - s.trips.id), trips.id)"
    )
    written = f"SELECT id FROM s.trips WHERE {rule} ORDER BY id"
    expected = names._ids(reference.execute(written).fetchall())
    text = await names._written(monkeypatch, rule, "postgres")
    assert names._ids(postgres.execute(text).fetchall()) == expected
    physical = await lists._physical(monkeypatch, rule, lists._TRIPS)
    assert lists._duckdb(physical, _PHYSICAL) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _REFUSED)
async def test_a_union_ordered_by_no_output_is_refused(monkeypatch, reference, rule):
    with pytest.raises(psycopg.errors.FeatureNotSupported):
        reference.execute(f"SELECT id FROM s.trips WHERE {rule}")
    assert lists._saved(monkeypatch, rule, lists._TRIPS) is not None
    with pytest.raises(RuleNameUnanswered):
        await lists._physical(monkeypatch, rule, lists._TRIPS)


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _REFUSED_ALIKE)
async def test_what_postgresql_refuses_is_refused(monkeypatch, reference, rule):
    with pytest.raises((psycopg.errors.SyntaxError, psycopg.errors.InvalidColumnReference)):
        reference.execute(f"SELECT id FROM s.trips WHERE {rule}")
    assert lists._saved(monkeypatch, rule, lists._TRIPS) is not None
    with pytest.raises(RuleNameUnanswered):
        await lists._physical(monkeypatch, rule, lists._TRIPS)


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", [*_UNCERTAIN, *_FETCHED])
async def test_what_is_not_certain_is_refused(monkeypatch, rule):
    assert lists._saved(monkeypatch, rule, lists._TRIPS) is not None
    with pytest.raises(RuleNameUnanswered):
        await lists._physical(monkeypatch, rule, lists._TRIPS)


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _WITH_TIES)
async def test_a_with_ties_is_refused(monkeypatch, rule):
    said = lists._saved(monkeypatch, rule, lists._TRIPS)
    assert said is not None and "WITH TIES" in said
    with pytest.raises(RuleNameUnanswered, match="WITH TIES"):
        await lists._physical(monkeypatch, rule, lists._TRIPS)
    for write in ("DELETE FROM s.trips WHERE id > 0", "UPDATE s.trips SET note = 'x' WHERE id > 0"):
        with pytest.raises(RuleNameUnanswered, match="WITH TIES"):
            await lists._written(monkeypatch, rule, write)


@pytest.mark.asyncio
@pytest.mark.parametrize(("listed", "ids"), [("IN", [1, 3]), ("NOT IN", [2, 10, 20])])
async def test_the_rows_that_tie_are_kept_by_their_rank(
    monkeypatch, reference, postgres, listed, ids
):
    tied = f"(SELECT id FROM s.trips ORDER BY abs(fare * 2 - 15) {_TIES})"
    written = f"SELECT id FROM s.trips WHERE id {listed} {tied} ORDER BY id"
    assert names._ids(reference.execute(written).fetchall()) == ids
    rule = f"id {listed} {_RANKED}"
    assert lists._saved(monkeypatch, rule, lists._TRIPS) is None
    text = await names._written(monkeypatch, rule, "postgres")
    assert names._ids(postgres.execute(text).fetchall()) == ids
    physical = await lists._physical(monkeypatch, rule, lists._TRIPS)
    assert lists._duckdb(physical, _PHYSICAL) == ids
    physical = await lists._physical(monkeypatch, rule, lists._TRIPS)
    assert lists._clickhouse(physical, _CLICKHOUSE) == ids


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
