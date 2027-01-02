# Copyright (c) 2026 Kenneth Stott
# Canary: 8c0f4b1e-6d52-4a97-b3e8-15f7d2c9a640
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Each name in a row rule with a column alias list reads the column PostgreSQL reads, or the rule
is refused by name (REQ-039, REQ-263, REQ-1676): each rule is saved, governed, lowered and run on
DuckDB, ClickHouse (chdb) and PostgreSQL. The rows expected are those PostgreSQL gives for the
rule as written, over a table of the registered columns alone."""

# Requirements: REQ-039, REQ-263, REQ-1676, REQ-2188

from __future__ import annotations

from dataclasses import replace

import psycopg
import pytest

from provisa.compiler.rls import RuleNameUnanswered
from provisa.compiler.write_admission import WriteNotAdmitted
from provisa.core.json_refusal import JsonColumnDrift
from tests.embedded_pg import own_database
from tests.unit import test_governed_relation_source_name as source
from tests.unit import test_rule_column_lists as lists

#: Registered: id, fare. The physical table holds a column nobody registered between them.
_TRIPS = [("id", "integer"), ("fare", "integer")]
_TRIP_ROWS = "(1, 99, 10), (2, 0, 20), (3, 50, 5), (10, 7, 2), (20, 30, 1)"
_ZONE_ROWS = "(1, 'a'), (2, 'b'), (3, 'c')"
#: ``s.trips`` and ``s.zones`` through a list each, or as derived tables read through one.
_LISTED = "s.trips AS t(i, f) CROSS JOIN s.zones AS z(k, n)"
_LISTED_DERIVED = (
    "(SELECT id, fare FROM s.trips) AS t(i, f) CROSS JOIN (SELECT id, name FROM s.zones) AS z(k, n)"
)
#: A row in a DISTINCT ON is of columns, though an output has the name of one: no row is kept.
_DISTINCT_ON_A_ROW = [
    f"EXISTS (SELECT DISTINCT ON ((k, 1)) f AS k FROM {_LISTED} WHERE k = 1 OFFSET 1)",
    f"EXISTS (SELECT DISTINCT ON ((k, n)) f AS k FROM {_LISTED} WHERE k = 1 OFFSET 1)",
    f"EXISTS (SELECT DISTINCT ON ((k, 1)) f AS k FROM {_LISTED_DERIVED} WHERE k = 1 OFFSET 1)",
    f"NOT EXISTS (SELECT DISTINCT ON ((f, n)) k AS f FROM {_LISTED} WHERE k = 1 OFFSET 1)",
    f"NOT EXISTS (SELECT DISTINCT ON ((f, n)) k AS f FROM {_LISTED_DERIVED} WHERE k = 1 OFFSET 1)",
]
_DDL = f"""
CREATE SCHEMA s;
CREATE TABLE s.trips(id INT, secret INT, fare INT);
INSERT INTO s.trips VALUES {_TRIP_ROWS};
CREATE TABLE s.zones(id INT, name VARCHAR);
INSERT INTO s.zones VALUES {_ZONE_ROWS};
"""
_CLICKHOUSE = [
    "CREATE TABLE s.trips(id Int32, secret Int32, fare Int32) ENGINE = Memory",
    f"INSERT INTO s.trips VALUES {_TRIP_ROWS}",
    "CREATE TABLE s.zones(id Int32, name String) ENGINE = Memory",
    f"INSERT INTO s.zones VALUES {_ZONE_ROWS}",
]

#: A name read inside a derived table beside ``p`` and inside ``o``, by the relation it is read of.
_BESIDE = (
    "id IN (SELECT o.id FROM s.trips o WHERE {test} (SELECT 1 FROM s.trips p,"
    " (SELECT 1 AS one FROM {read} WHERE fare > 15) AS q))"
)
_SWAPPED = "s.trips AS t(fare, id)"
_ROWS: list[tuple[str, list[int]]] = [
    # A * over a short list that names one of two columns its query gives one name.
    (
        "id IN (SELECT o.b FROM (SELECT * FROM (SELECT fare, id, fare::int FROM s.trips)"
        " AS t(a, b)) AS o WHERE o.a = 20)",
        [2],
    ),
    # A * over a RIGHT join by name: the merged column is the right side's.
    (
        "id IN (SELECT x.a FROM (SELECT * FROM s.zones z RIGHT JOIN s.trips t USING (id)) AS"
        " x(a, n, f) WHERE x.f > 5)",
        [1, 2],
    ),
    # A derived table with no name: the rule gives it one of its own.
    (
        "id IN (SELECT id FROM (SELECT id, name FROM s.zones) WHERE EXISTS"
        " (SELECT 1 FROM s.zones AS y(k, n) WHERE y.k = 1 AND name = 'b'))",
        [2],
    ),
    (
        "id IN (SELECT q FROM (SELECT z.id AS q, z.id AS fare FROM s.zones z) WHERE EXISTS"
        " (SELECT 1 FROM s.trips AS t(a, b) WHERE t.a = fare AND t.b > 15))",
        [2],
    ),
    (
        "id IN (SELECT q FROM (SELECT z.id AS q, z.id AS name FROM s.zones z) WHERE EXISTS"
        " (SELECT 1 FROM s.zones AS y(a, b) WHERE y.a = name AND y.b = 'b'))",
        [2],
    ),
    (
        "id IN (SELECT q.a FROM (SELECT * FROM (SELECT id FROM s.trips), s.zones z) AS q(a, b, n)"
        " WHERE q.b = 1)",
        [1, 2, 3, 10, 20],
    ),
    # A name a nearer relation goes by too.
    (
        "id IN (SELECT z.id FROM s.zones z WHERE EXISTS (SELECT 1 FROM s.trips AS t(x, y),"
        " (SELECT 2 AS q) AS z WHERE t.x = z.q AND name = 'b'))",
        [2],
    ),
    # A name a USING join merges, read inside a query over a listed table.
    (
        "id IN (SELECT a.id FROM s.trips a JOIN s.zones z USING (id) WHERE EXISTS"
        " (SELECT 1 FROM s.trips AS t(x, y) WHERE t.x = id AND t.y > 15))",
        [2],
    ),
    (
        "id NOT IN (SELECT a.id FROM s.trips a JOIN s.zones z USING (id) WHERE NOT EXISTS"
        " (SELECT 1 FROM s.trips AS t(x, y) WHERE t.x = id AND t.y > 15))",
        [2, 10, 20],
    ),
    (
        "id NOT IN (SELECT a.id FROM s.trips a JOIN s.zones z USING (id) WHERE EXISTS"
        " (SELECT 1 FROM s.trips AS t(x, y) WHERE t.x = id AND t.y > 15))",
        [1, 3, 10, 20],
    ),
    (
        "id NOT IN (SELECT a.id FROM s.trips a JOIN s.zones z USING (id) WHERE EXISTS"
        " (SELECT 1 FROM s.zones AS y(k, n) WHERE y.k = id AND y.n = 'b'))",
        [1, 3, 10, 20],
    ),
    (
        "id NOT IN (SELECT z.id FROM s.zones z JOIN s.trips AS t(id, f) USING (id) WHERE EXISTS"
        " (SELECT 1 FROM s.zones AS y(k, n) WHERE y.k = id AND y.n = 'b'))",
        [1, 3, 10, 20],
    ),
    (
        "id IN (SELECT z.id FROM s.zones z JOIN s.trips a USING (id)"
        " WHERE (SELECT t.y FROM s.trips AS t(x, y) WHERE t.x = id) > 15)",
        [2],
    ),
    (
        "id IN (SELECT a.id FROM s.trips a LEFT JOIN s.zones z USING (id) WHERE EXISTS"
        " (SELECT 1 FROM s.trips AS t(x, y) WHERE t.x = id AND t.y < 5))",
        [10, 20],
    ),
    (
        "id IN (SELECT a.id FROM s.trips a JOIN s.zones z ON z.id = a.id WHERE EXISTS"
        " (SELECT 1 FROM s.trips AS t(x, y) WHERE t.x = a.id AND t.y > 15))",
        [2],
    ),
    (
        "id IN (SELECT a.id FROM s.trips a JOIN s.zones z USING (id) WHERE EXISTS (SELECT 1 FROM"
        " (SELECT id AS x, fare AS y FROM s.trips) AS t(x, y) WHERE t.x = id AND t.y > 15))",
        [2],
    ),
    ("id IN (SELECT id FROM s.zones z JOIN s.trips AS t(id, f) USING (id) WHERE f > 5)", [1, 2]),
    (
        "id IN (SELECT i FROM (SELECT i, f FROM s.trips AS t(i, f)) AS a"
        " JOIN (SELECT k AS i FROM s.zones AS z(k, n)) AS b USING (i) WHERE f > 5)",
        [1, 2],
    ),
    (
        "id IN (SELECT q.a FROM (SELECT z.id FROM s.zones z) AS q(a) WHERE q.a IN"
        " (SELECT t.id FROM s.trips t JOIN s.zones y USING (id)))",
        [1, 2, 3],
    ),
    # An output named after the column in parentheses, a cast, a collation or a CASE.
    (
        f"id NOT IN (SELECT x.fare FROM (SELECT (t.fare), (t.id) FROM {_SWAPPED}) AS x"
        " WHERE x.id > 15)",
        [1, 3, 10, 20],
    ),
    (
        f"id NOT IN (SELECT x.fare FROM (SELECT (fare), (id) FROM {_SWAPPED}) AS x"
        " WHERE x.id > 15)",
        [1, 3, 10, 20],
    ),
    (
        f"id NOT IN (SELECT x.fare FROM (SELECT DISTINCT (t.fare), (t.id) FROM {_SWAPPED}) AS x"
        " WHERE x.id > 15)",
        [1, 3, 10, 20],
    ),
    (
        f"id NOT IN (SELECT x.fare FROM (SELECT t.fare::int, t.id::int FROM {_SWAPPED}) AS x"
        " WHERE x.id > 15)",
        [1, 3, 10, 20],
    ),
    (
        f"id NOT IN (WITH w AS (SELECT (t.fare), (t.id) FROM {_SWAPPED})"
        " SELECT w.fare FROM w WHERE w.id > 15)",
        [1, 3, 10, 20],
    ),
    (
        "id NOT IN (SELECT x.i FROM (SELECT (t.i), (t.f) FROM s.trips AS t(i, f)) AS x"
        " WHERE x.f > 15)",
        [1, 3, 10, 20],
    ),
    (
        "id NOT IN (SELECT x.name FROM (SELECT (z.name), (z.id) FROM s.zones AS z(name, id)) AS x"
        " WHERE x.id = 'b')",
        [1, 3, 10, 20],
    ),
    (
        "id IN (SELECT x.fare FROM (SELECT CASE WHEN false THEN 0 ELSE t.fare END, t.id"
        f" FROM {_SWAPPED}) AS x WHERE x.id > 5)",
        [1, 2],
    ),
    # A term that names an output of its SELECT, which PostgreSQL reads before a column.
    ("id IN (SELECT t.i AS F FROM s.trips AS t(i, f) ORDER BY f LIMIT 1)", [1]),
    ("id IN (SELECT t.i AS f FROM s.trips AS t(i, f) ORDER BY f LIMIT 1)", [1]),
    ("id IN (SELECT i AS f FROM s.trips AS t(i, f) GROUP BY f, i HAVING f > 5)", [1, 2]),
    ("id IN (SELECT i AS fare FROM s.trips AS t(i, f) ORDER BY fare LIMIT 1)", [1]),
    ("id IN (SELECT i AS fare FROM s.trips AS t(i, f) ORDER BY (fare) LIMIT 1)", [1]),
    ("id IN (SELECT DISTINCT ON (f) i AS f FROM s.trips AS t(i, f) ORDER BY f LIMIT 1)", [1]),
    ("id NOT IN (SELECT t.i AS F FROM s.trips AS t(i, f) ORDER BY f LIMIT 1)", [2, 3, 10, 20]),
    (
        "id NOT IN (SELECT t.i AS Fare FROM s.trips AS t(i, fare) ORDER BY fare LIMIT 1)",
        [2, 3, 10, 20],
    ),
    ("id NOT IN (SELECT z.k AS N FROM s.zones AS z(k, n) ORDER BY n DESC LIMIT 1)", [1, 2, 10, 20]),
    (
        "id IN (SELECT i AS fare FROM s.trips AS t(i, f) WHERE f > 5 GROUP BY i ORDER BY fare)",
        [1, 2],
    ),
    # A DISTINCT ON reads a name by itself as an output, and one in a row or an expression as a
    # column.
    *((rule, []) for rule in _DISTINCT_ON_A_ROW),
    (
        f"EXISTS (SELECT DISTINCT ON ((f, n)) k AS f FROM {_LISTED} WHERE k = 1 OFFSET 1)",
        [1, 2, 3, 10, 20],
    ),
    (
        f"EXISTS (SELECT DISTINCT ON (k) f AS k FROM {_LISTED} WHERE k = 1 OFFSET 1)",
        [1, 2, 3, 10, 20],
    ),
    (
        f"EXISTS (SELECT DISTINCT ON ((k)) f AS k FROM {_LISTED} WHERE k = 1 OFFSET 1)",
        [1, 2, 3, 10, 20],
    ),
    (f"EXISTS (SELECT DISTINCT ON (k + 0) f AS k FROM {_LISTED} WHERE k = 1 OFFSET 1)", []),
    (
        f"id IN (SELECT DISTINCT ON ((k, n)) i AS k FROM {_LISTED} WHERE k = 1"
        " ORDER BY (k, n), f DESC)",
        [2],
    ),
    # A GROUP BY reads each item of a row by itself, and a column before an output.
    (
        f"id IN (SELECT i AS k FROM {_LISTED} WHERE z.k = 1 GROUP BY (k, n), i HAVING max(f) > 15)",
        [2],
    ),
    # Ordered by the expression an output is, not by its name (:data:`_ORDERED_BY_AN_EXPRESSION`).
    (
        "id IN (SELECT q.i FROM (SELECT t.i, abs(t.f - 10) AS f FROM s.trips AS t(i, f)"
        " ORDER BY abs(t.f - 10) DESC LIMIT 2) AS q)",
        [2, 20],
    ),
    (
        f"id IN (SELECT q.i FROM (SELECT DISTINCT ON (z.k) z.k, t.i, abs(t.f - 10) AS f FROM {_LISTED}"
        " WHERE z.k = 1 ORDER BY z.k, abs(t.f - 10) DESC, t.i) AS q)",
        [2],
    ),
    # Ordered by a name two outputs have, of one column.
    (
        "id IN (SELECT x.f FROM (SELECT id, t.id, fare FROM s.trips AS t(fare, id)"
        " ORDER BY id LIMIT 2) AS x(i, k, f))",
        [10, 20],
    ),
    # Names as PostgreSQL folds them.
    ('id IN (SELECT t."F" FROM s.trips AS t("F", f) WHERE t.F > 5)', [1, 2]),
    ('id IN (SELECT t."F" FROM s.trips AS t("F", f) WHERE t.f > 5)', [1, 2]),
    ('id IN (SELECT z."K" FROM s.zones AS z("K", k) WHERE z.K = \'b\')', [2]),
    ('id IN (SELECT t."I" FROM s.trips AS t("I", "i") WHERE t."i" > 5)', [1, 2]),
    ("id IN (SELECT t.I FROM s.trips AS t(I, F) WHERE T.F > 5)", [1, 2]),
    ('id IN (SELECT "T".i FROM s.trips AS "T"(i, f) WHERE "T".f > 5)', [1, 2]),
    # Scopes inside scopes, and one alias twice.
    (
        "id IN (SELECT z.id FROM s.zones z WHERE EXISTS"
        " (SELECT 1 FROM s.zones AS z(k, n) WHERE z.k = 2 AND name = 'b'))",
        [2],
    ),
    (
        "id IN (SELECT t.i FROM s.trips AS t(i, f) WHERE t.f >"
        " (SELECT min(t.f) + 5 FROM s.trips AS t(f, i)))",
        [1, 2],
    ),
    (
        "id IN (SELECT t.i FROM s.trips AS t(i, f) WHERE EXISTS"
        " (SELECT 1 FROM s.zones AS t(i, f) WHERE t.i = 2 AND t.f = 'b') AND f > 5)",
        [1, 2],
    ),
    (
        "id IN (SELECT i FROM s.trips AS t(i, f) WHERE EXISTS"
        " (SELECT 1 FROM s.zones AS z(k, n) WHERE k = i AND f > 5))",
        [1, 2],
    ),
    (
        "id IN (SELECT fare FROM s.trips AS t(fare, id) WHERE EXISTS"
        " (SELECT 1 FROM s.zones z WHERE z.id = fare AND id > 5))",
        [],
    ),
    (
        "id IN (SELECT i FROM s.trips AS t(i, f) WHERE f >"
        " (SELECT avg(f) FROM s.trips AS u(i, f)))",
        [1, 2],
    ),
    (
        "id IN (SELECT v.a FROM (VALUES (1), (2)) AS v(a) WHERE EXISTS"
        " (SELECT 1 FROM s.trips AS t(i, f) WHERE t.i = v.a AND f > 15))",
        [2],
    ),
    ("id IN (SELECT v.a FROM (VALUES (1), (2)) AS v(a) WHERE v.a = 1)", [1]),
    # The row's own columns.
    ("EXISTS (SELECT 1 FROM s.trips AS t(fare, id) WHERE fare = trips.id AND id > 5)", [1, 2]),
    ("EXISTS (SELECT 1 FROM s.trips AS t(x, y) WHERE x = id AND y > 5)", [1, 2]),
    ("EXISTS (SELECT 1 FROM s.trips AS t(x, id) WHERE x = trips.id AND id > 5)", [1, 2]),
    (
        "EXISTS (SELECT 1 FROM s.trips AS t(x, y) WHERE t.x = id AND t.y = fare AND fare > 5)",
        [1, 2],
    ),
    ("EXISTS (SELECT 1 FROM s.zones AS z(fare, id) WHERE z.fare = trips.id AND id = 'b')", [2]),
    ("NOT EXISTS (SELECT 1 FROM s.trips AS t(a) WHERE fare > 15)", []),
    ("EXISTS (SELECT 1 FROM s.trips AS t(a) WHERE fare > 15)", [1, 2, 3, 10, 20]),
    # A column after a short list, where relations further out hold the name too.
    *[
        (_BESIDE.format(test=test, read=read), ids)
        for test, ids in [("EXISTS", [1, 2, 3, 10, 20]), ("NOT EXISTS", [])]
        for read in ["s.trips AS t(a)", "(SELECT * FROM s.trips) AS t(a)"]
    ],
    # An output with no name is known not to be the one read.
    (
        "id IN (SELECT t.i FROM s.trips AS t(i, f) WHERE EXISTS"
        " (SELECT 1 FROM (SELECT z.id + 1 FROM s.zones z) AS c WHERE f > 15))",
        [2],
    ),
    # Set operations, stars, CTEs, groups and windows.
    (
        "id IN (SELECT i FROM s.trips AS t(i, f) WHERE f > 15 UNION"
        " SELECT k FROM s.zones AS z(k, n) WHERE n = 'c')",
        [2, 3],
    ),
    (
        "id IN (SELECT x.a FROM (SELECT i, f FROM s.trips AS t(i, f) UNION ALL"
        " SELECT id, id FROM s.zones) AS x(a, b) WHERE x.b > 5)",
        [1, 2],
    ),
    (
        "id IN (SELECT x.i FROM (SELECT * FROM s.trips AS t(i, f) EXCEPT"
        " SELECT * FROM s.trips AS u WHERE u.fare < 15) AS x)",
        [2],
    ),
    (
        f"id IN (SELECT x.fare FROM (SELECT fare, id FROM {_SWAPPED} UNION ALL"
        " SELECT * FROM s.trips WHERE id = 99) AS x WHERE x.id > 5)",
        [1, 2],
    ),
    ("id IN (WITH w(a, b) AS (SELECT * FROM s.trips) SELECT a FROM w WHERE b > 5)", [1, 2]),
    (
        "id IN (WITH w(a, b) AS (SELECT * FROM s.trips AS t(i, f)), v AS (SELECT * FROM w)"
        " SELECT v.a FROM v WHERE v.b > 5)",
        [1, 2],
    ),
    (
        "id IN (WITH trips AS (SELECT z.id AS k, 100 AS f FROM s.zones z)"
        " SELECT t.i FROM trips AS t(i, f) WHERE t.f > 5)",
        [1, 2, 3],
    ),
    (
        "id IN (WITH RECURSIVE w(a, b) AS (SELECT * FROM s.trips WHERE id = 1 UNION ALL"
        " SELECT a + 1, b FROM w WHERE a < 2) SELECT a FROM w WHERE b > 5)",
        [1, 2],
    ),
    (
        "id IN (SELECT x.a FROM (SELECT * FROM s.zones z JOIN s.trips t ON t.id = z.id)"
        " AS x(a, n, b, f) WHERE x.f > 5)",
        [1, 2],
    ),
    ("(id, fare) IN (SELECT * FROM s.trips AS t(i, f) WHERE f > 5)", [1, 2]),
    ("id IN (SELECT i FROM s.trips AS t(i, f) GROUP BY i HAVING max(f) > 5)", [1, 2]),
    ("id IN (SELECT CASE WHEN f > 5 THEN i END FROM s.trips AS t(i, f))", [1, 2]),
    ("id IN (SELECT first_value(i) OVER (ORDER BY f) FROM s.trips AS t(i, f))", [20]),
    ("fare > (SELECT avg(f) FROM s.trips AS trips(i, f))", [1, 2]),
    ("id IN (SELECT trips.i FROM s.trips AS trips(i, f) WHERE trips.f > 5)", [1, 2]),
    # An output named after its aggregate, or merged by a join, is known by that name.
    (
        "id IN (SELECT t.i FROM s.trips AS t(i, count) WHERE EXISTS"
        " (SELECT 1 FROM (SELECT count(*) FROM s.zones) AS c WHERE count > 15))",
        [],
    ),
    (
        "id IN (SELECT t.i FROM s.trips AS t(i, max) WHERE EXISTS"
        " (SELECT 1 FROM (SELECT max(z.id) FROM s.zones z) AS c WHERE max > 15))",
        [],
    ),
    (
        "id IN (SELECT z.k FROM s.zones AS z(k, max) WHERE EXISTS"
        " (SELECT 1 FROM (SELECT max(y.name) FROM s.zones y) AS c WHERE max = 'c'))",
        [1, 2, 3],
    ),
    ("EXISTS (SELECT 1 FROM (SELECT max(t.f) FROM s.trips AS t(i, f)) AS x WHERE fare > 15)", [2]),
    (
        "id IN (SELECT x.a FROM (SELECT * FROM s.zones z JOIN s.trips t USING (id)) AS x(a, n, f)"
        " WHERE x.f > 5)",
        [1, 2],
    ),
    (
        "id IN (SELECT t.i FROM s.trips AS t(i, n) WHERE EXISTS (SELECT 1 FROM (SELECT * FROM"
        " (SELECT z.id, 0 AS n FROM s.zones z) AS a JOIN (SELECT 1 AS id) AS b USING (id)) AS q(k)"
        " WHERE n > 15))",
        [],
    ),
    (
        "id IN (SELECT q.k FROM (SELECT * FROM (SELECT z.id + 1 AS n, z.id FROM s.zones z) AS a"
        " JOIN (SELECT 1 AS id) AS b USING (id)) AS q(k, v))",
        [1],
    ),
    (
        "id IN (SELECT min(t.f) AS fare FROM s.trips AS t(i, f) GROUP BY t.i ORDER BY fare"
        " LIMIT 1)",
        [1],
    ),
    # A name read of a * over a USING join: the merged column first, once.
    (
        "id IN (WITH w(id) AS (SELECT z.id FROM s.zones z) SELECT x.id FROM (SELECT * FROM"
        " s.trips JOIN w USING (id)) AS x WHERE x.fare > 5)",
        [1, 2],
    ),
    (
        "id IN (SELECT x.id FROM (SELECT * FROM s.trips AS t(id, f) JOIN s.zones z USING"
        " (id)) AS x WHERE x.f > 15)",
        [2],
    ),
    (
        "id IN (SELECT x.a FROM (SELECT * FROM (SELECT fare, id FROM s.trips) AS t JOIN"
        " s.zones AS z(id, n) USING (id)) AS x(a, b) WHERE x.b > 5)",
        [1, 2],
    ),
    (
        "id IN (SELECT x.a FROM (SELECT * FROM s.trips t LEFT JOIN s.zones z USING (id)) AS"
        " x(a, f, n) WHERE x.f < 5)",
        [10, 20],
    ),
    # An alias of an aggregate that is a column of the row too.
    (
        "id IN (SELECT x.k FROM (SELECT t.i AS k, max(t.f) AS fare FROM s.trips AS t(i, f)"
        " GROUP BY t.i ORDER BY fare DESC LIMIT 2) AS x)",
        [1, 2],
    ),
    # A DISTINCT inside EXISTS compares the registered columns.
    ("EXISTS (SELECT DISTINCT * FROM s.trips AS t(i, f) WHERE t.f = 20 OFFSET 1)", []),
    # A short list that gives a later column's name: a * keeps the two apart.
    ("id IN (SELECT q.b FROM (SELECT * FROM s.trips AS x(fare)) AS q(a, b))", [1, 2, 10, 20]),
    ("id IN (SELECT q.b FROM (SELECT * FROM s.trips AS x(fare)) AS q(a, b) WHERE q.a = 1)", [10]),
    # A name a list took from one relation, beside another that gives it.
    (
        "id IN (SELECT t.id FROM (SELECT * FROM s.zones AS z(i, m) CROSS JOIN"
        " (VALUES (2, 20), (3, 5)) AS q(k, id)) AS t WHERE t.k = 2)",
        [20],
    ),
    # Two outputs of one name, beside one that has the column's stored name.
    (
        "id IN (SELECT o.id FROM (SELECT f + 1 AS id, (t.f), t.f FROM s.zones AS t(f, m)) AS o)",
        [2, 3],
    ),
    # A relation that goes by a table's name around one that reads the table by another.
    (
        "id IN (SELECT trips.id FROM (SELECT z.id FROM s.zones z) AS trips WHERE EXISTS"
        " (SELECT 1 FROM s.trips AS t(i, f) WHERE t.i = 2 AND trips.id = 1))",
        [1],
    ),
    (
        "id NOT IN (SELECT trips.id FROM (SELECT z.id FROM s.zones z) AS trips WHERE EXISTS"
        " (SELECT 1 FROM s.trips AS t(i, f) WHERE t.i = 2 AND trips.id = 1))",
        [2, 3, 10, 20],
    ),
    # A comma binds after a JOIN: the columns a USING merges come first of its own items.
    (
        "id IN (SELECT x.b FROM (SELECT * FROM (SELECT 7 AS one) AS o, s.zones z"
        " JOIN (SELECT fare, id FROM s.trips) AS t USING (id)) AS x(a, b, n, f) WHERE x.f > 5)",
        [1, 2],
    ),
    # A CTE's columns past its list.
    (
        "id IN (WITH w AS (SELECT id, fare FROM s.trips), v AS (SELECT * FROM w AS x(i)"
        " CROSS JOIN (SELECT 99 AS big) AS b) SELECT y.a FROM v AS y(a, b) WHERE y.b > 15)",
        [2],
    ),
]
#: As above; the save is stricter than PostgreSQL about a name's letter case, so a configuration
#: or a deploy may bring them in.
_BROUGHT_IN: list[tuple[str, list[int]]] = [
    (
        "id IN (SELECT x.k FROM (SELECT trips.* FROM (SELECT z.id AS k FROM s.zones z) AS trips"
        " CROSS JOIN s.trips AS t(i, f)) AS x WHERE x.k > 1)",
        [2, 3],
    ),
    ("id IN (SELECT i FROM s.trips AS t(i, f) ORDER BY F LIMIT 1)", [20]),
    (
        'id NOT IN (SELECT t.i AS "f" FROM s.trips AS t(i, F) ORDER BY f DESC LIMIT 1)',
        [1, 2, 3, 10],
    ),
    (
        "id IN (SELECT x.i FROM (SELECT t.I, t.F FROM s.trips AS t(I, F)) AS x WHERE X.F > 5)",
        [1, 2],
    ),
    ("id NOT IN (SELECT t.i FROM s.trips AS t(i) WHERE t.fare > 15)", [1, 3, 10, 20]),
    (
        "id IN (WITH w AS (SELECT id, fare FROM s.trips) SELECT x.i FROM w AS x(i) WHERE"
        " x.fare > 15)",
        [2],
    ),
    (
        "id IN (WITH w AS (SELECT id, fare + 1, fare * 2, max(fare) OVER () FROM s.trips)"
        " SELECT x.i FROM w AS x(i) WHERE x.max = 20 AND x.i > 5)",
        [10, 20],
    ),
]
#: LATERAL, which ClickHouse has no syntax for, and the row's column in a VALUES beside another
#: relation, which it does not run.
_LATERAL: list[tuple[str, list[int]]] = [
    # The row's column in a VALUES that gives a column of the same name.
    ("id IN (SELECT max(x.id) FROM (VALUES (trips.id, 20), (3, 5)) AS x(id, f))", [3, 10, 20]),
    ("EXISTS (SELECT 1 FROM s.zones AS z(k, n), (VALUES (fare)) AS v(a) WHERE v.a > 15)", [2]),
    (
        "id IN (SELECT t.i FROM s.trips AS t(i, f), LATERAL (SELECT z.id FROM s.zones z"
        " WHERE z.id = t.i AND t.f > 5) AS l(q) WHERE l.q = t.i)",
        [1, 2],
    ),
    (
        f"id IN (SELECT l.fare FROM s.zones AS z(k, n), LATERAL (SELECT t.fare, t.id FROM {_SWAPPED}"
        " WHERE t.fare = z.k) AS l WHERE l.id > 5)",
        [1, 2],
    ),
]
#: Ordered by the name of an output that is an expression, which a column has too.
_ORDERED_BY_AN_EXPRESSION = [
    f"id IN (SELECT q.i FROM (SELECT DISTINCT ON (z.k) z.k, t.i, abs(t.f - 10) AS f FROM {_LISTED}"
    " WHERE z.k = 1 ORDER BY z.k, f DESC, t.i) AS q)",
    "id IN (SELECT q.i FROM (SELECT t.i, nullif(abs(t.f - 10), 0) AS f FROM s.trips AS t(i, f)"
    " ORDER BY f DESC LIMIT 1) AS q)",
    "id IN (WITH w(id, n) AS (SELECT id, upper(name) AS fare FROM s.zones ORDER BY fare LIMIT 2)"
    " SELECT id FROM w)",
    "id IN (SELECT q.i FROM (SELECT t.i, abs(t.f - 10) AS f FROM s.trips AS t(i, f)"
    " ORDER BY f DESC LIMIT 2) AS q)",
    "id IN (SELECT q.i FROM (SELECT t.i, abs(t.f - 10) AS f FROM s.trips AS t(i, f)"
    " ORDER BY (f) LIMIT 2) AS q)",
    "id IN (SELECT q.i FROM (SELECT *, abs(t.f - 10) AS fare FROM s.trips AS t(i, f)"
    " ORDER BY fare LIMIT 2) AS q)",
    "id IN (SELECT q.i FROM (SELECT *, abs(x.f) AS fare FROM (SELECT id, fare FROM s.trips) AS x(i, f)"
    " ORDER BY fare LIMIT 2) AS q)",
    "id IN (SELECT q.i FROM (SELECT t.i, abs(t.f - 25) AS f FROM s.trips AS t(i, f)"
    " ORDER BY f DESC LIMIT 1) AS q)",
]
#: Each names something not known to be one column.
_REFUSED = [
    *_ORDERED_BY_AN_EXPRESSION,
    # A join in parentheses.
    "id NOT IN (SELECT g.fare FROM (s.trips AS t(fare, id) CROSS JOIN (SELECT 1 AS one) AS o)"
    " AS g WHERE g.id > 15)",
    "id NOT IN (SELECT g.a FROM (s.trips AS t CROSS JOIN (SELECT 1 AS one) AS o) AS g(a, b)"
    " WHERE g.b > 15)",
    "id NOT IN (SELECT g.fare FROM (s.trips AS t(fare, id) JOIN s.zones z ON z.id = t.fare)"
    " AS g WHERE g.name = 'b')",
    "id IN (SELECT t.i FROM s.zones z JOIN (s.trips AS t(i, f) JOIN s.zones y ON y.id = t.i"
    " AND y.name = 'b') ON z.id = t.i)",
    "id NOT IN (SELECT t.i FROM s.zones z JOIN (s.trips AS t(i, f) JOIN s.zones y"
    " ON y.id = t.i) ON z.id = t.i WHERE t.f > 15)",
    "id IN (SELECT x.i FROM (s.trips AS t(i, f) JOIN s.zones AS z(k, n) ON t.i = z.k)"
    " JOIN s.trips AS x(i, g) ON x.i = t.i WHERE x.g > 5)",
    # A join by names the list changes, or whose merged columns no list can be read against.
    "id IN (SELECT u.i FROM s.trips AS t(i, f) JOIN s.trips AS u(i, g) USING (i) WHERE u.g > 5)",
    "id IN (SELECT i FROM s.trips AS t(i, f) JOIN s.zones AS z(i, n) USING (i) WHERE f > 5)",
    "id IN (SELECT z.id FROM s.zones z NATURAL JOIN s.trips AS t(id, f) WHERE f > 5)",
    "id IN (SELECT q.a FROM (SELECT * FROM s.trips t NATURAL JOIN s.zones z) AS q(a)"
    " WHERE q.a > 1)",
    "id IN (SELECT z.id FROM s.zones z RIGHT JOIN s.trips a USING (id) WHERE EXISTS"
    " (SELECT 1 FROM s.trips AS t(x, y) WHERE t.x = id AND t.y < 5))",
    # A NATURAL join, and a USING join of a name not registered on each side.
    "id IN (SELECT z.id FROM s.trips a NATURAL JOIN s.zones z WHERE EXISTS"
    " (SELECT 1 FROM s.zones AS y(k, n) WHERE y.k = id AND name = 'b'))",
    "id IN (SELECT a.id FROM s.trips a NATURAL JOIN (SELECT 1 AS id, 0 AS secret UNION ALL"
    " SELECT 2, 0) AS z WHERE EXISTS (SELECT 1 FROM s.trips AS t(x, y) WHERE t.x = id))",
    "id IN (SELECT t.i FROM s.trips AS t(i, f) JOIN (SELECT 0 AS secret) AS k USING (secret))",
    "id IN (SELECT a.id FROM s.trips AS a JOIN (SELECT 0 AS secret) AS k USING (secret)"
    " WHERE EXISTS (SELECT 1 FROM s.trips AS t(x, y) WHERE t.x = a.id))",
    # A join in parentheses beside a list of a derived table.
    "id IN (SELECT z.id FROM s.zones z WHERE EXISTS (SELECT 1 FROM ((SELECT 1 AS one) AS o"
    " JOIN s.zones y ON true) AS g JOIN (SELECT 1) AS q(a) ON true WHERE name = 'b'))",
    # A list over a * whose columns cannot be counted.
    "id IN (SELECT q.k FROM (SELECT * FROM generate_series(1, 2) AS g, s.zones z) AS q(k, v)"
    " WHERE q.v = 2)",
    # A function whose other spelling is an operator.
    "id IN (SELECT t.i FROM s.trips AS t(i, mod) WHERE EXISTS"
    " (SELECT 1 FROM (SELECT mod(z.id, 2) FROM s.zones z) AS c WHERE mod > 15))",
    # A star of a relation outside its SELECT.
    "id IN (SELECT t.id FROM s.trips AS t WHERE EXISTS (SELECT 1 FROM s.trips AS t(i, f),"
    " LATERAL (SELECT t.*) AS q(a, b) WHERE q.b = 20))",
    # A derived table PostgreSQL shows no other item of its FROM.
    "id IN (SELECT t.i FROM s.trips AS t(i, f), (SELECT z.id AS q FROM s.zones z"
    " WHERE z.id = t.i) AS l WHERE l.q = t.i)",
    # A VALUES is a derived table too: in PostgreSQL the name is the row's.
    "EXISTS (SELECT 1 FROM s.zones AS z(fare, n), (VALUES (fare)) AS v(a) WHERE v.a < 4)",
    "NOT EXISTS (SELECT 1 FROM s.zones AS z(fare, n) CROSS JOIN (VALUES (fare)) AS v(a)"
    " WHERE v.a > 4)",
    "EXISTS (SELECT 1 FROM s.zones AS z(fare, n), ((VALUES (fare))) AS v(a) WHERE v.a < 4)",
    # A relation a comma parts from the JOIN whose condition names it: the name is the row's.
    "id IN (SELECT z.id FROM s.trips AS t(i, fare), s.zones z JOIN s.zones y"
    " ON y.id = z.id AND fare > 15)",
    "id IN (SELECT z.id FROM s.trips AS t(i, fare), s.zones z JOIN s.zones y"
    " ON y.id = z.id AND EXISTS (SELECT 1 FROM s.zones WHERE fare > 15))",
    "id IN (SELECT t.i FROM s.trips AS t(i, f), (SELECT 1 AS one) AS o JOIN s.zones AS z(i, n)"
    " USING (i))",
    # A * over a USING join whose other columns are not all named.
    "id IN (SELECT x.id FROM (SELECT * FROM s.trips AS t(id, f) JOIN (SELECT id, upper(name)"
    " FROM s.zones) AS z USING (id)) AS x)",
    # A name two outputs have, of two columns or one of them a *'s.
    "id IN (SELECT q.a FROM (SELECT t.i, t.f AS i FROM s.trips AS t(i, f) ORDER BY i LIMIT 1)"
    " AS q(a, b))",
    "id IN (SELECT q.a FROM (SELECT t.*, t.i FROM s.trips AS t(i, f) ORDER BY i LIMIT 1)"
    " AS q(a, b, c))",
    # An output that is an expression no DISTINCT ON or GROUP BY writes again.
    "EXISTS (SELECT DISTINCT ON (u) upper(z.n) AS u FROM s.zones AS z(k, n) ORDER BY u)",
    "EXISTS (SELECT upper(z.n) AS u FROM s.zones AS z(k, n) GROUP BY u)",
    # An output whose name is not known, or one that groups by what it groups.
    "id IN (SELECT count(*) AS c FROM s.trips AS t(i, f) GROUP BY c)",
    "id IN (SELECT i FROM s.trips AS t(i, f) WHERE f > 5 UNION"
    " SELECT k FROM s.zones AS z(k, n) ORDER BY id)",
    # Names that differ in letter case alone, or that no column has.
    'id IN (SELECT x.f FROM (SELECT t."F", t.f FROM s.trips AS t("F", f)) AS x WHERE x."F" > 5)',
    'id IN (SELECT t."I" FROM s.trips AS t(i, f))',
    'id IN (SELECT t.a FROM s.trips AS t("F", f), LATERAL (SELECT t."F" AS a) AS q WHERE t.F > 5)',
    "2 < (SELECT count(t.*) FROM s.trips AS t(i, f))",
]


@pytest.fixture(scope="module")
def postgres(embedded_postgres):
    with own_database(embedded_postgres, "rule_lists") as database:
        with psycopg.connect(embedded_postgres.dsn(database), autocommit=True) as con:
            con.execute(_DDL)
            yield con


async def _written(monkeypatch, rule: str, dialect: str) -> str:
    return source._written(await lists._physical(monkeypatch, rule, _TRIPS), dialect)


def _ids(rows: list[tuple]) -> list[int]:
    return [row[0] for row in rows]


@pytest.mark.parametrize("rule", [rule for rule, _ in [*_ROWS, *_LATERAL]])
def test_the_save_takes_it(monkeypatch, rule):
    assert lists._saved(monkeypatch, rule, _TRIPS) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("rule", "ids"), [*_ROWS, *_BROUGHT_IN])
async def test_each_name_reads_the_column_postgresql_reads(monkeypatch, postgres, rule, ids):
    read = await lists._physical(monkeypatch, rule, _TRIPS)
    assert lists._duckdb(read, _DDL) == ids
    read = await lists._physical(monkeypatch, rule, _TRIPS)
    assert lists._clickhouse(read, _CLICKHOUSE) == ids
    text = await _written(monkeypatch, rule, "postgres")
    assert _ids(postgres.execute(text).fetchall()) == ids


@pytest.mark.asyncio
@pytest.mark.parametrize(("rule", "ids"), _LATERAL)
async def test_a_lateral_read(monkeypatch, postgres, rule, ids):
    read = await lists._physical(monkeypatch, rule, _TRIPS)
    assert lists._duckdb(read, _DDL) == ids
    text = await _written(monkeypatch, rule, "postgres")
    assert _ids(postgres.execute(text).fetchall()) == ids


@pytest.mark.asyncio
async def test_a_name_no_column_of_a_whole_list_has_is_read_further_out(monkeypatch, postgres):
    """``t(a, b)`` renames every column of the table, so ``fare`` is ``o``'s. ClickHouse runs no
    correlated read of this shape."""
    rule = _BESIDE.format(test="EXISTS", read="s.trips AS t(a, b)")
    assert lists._saved(monkeypatch, rule, _TRIPS) is None
    read = await lists._physical(monkeypatch, rule, _TRIPS)
    assert lists._duckdb(read, _DDL) == [2]
    text = await _written(monkeypatch, rule, "postgres")
    assert _ids(postgres.execute(text).fetchall()) == [2]


@pytest.mark.parametrize("rule", _REFUSED)
def test_the_save_refuses_a_name_not_known_to_be_one_column(monkeypatch, rule):
    assert lists._saved(monkeypatch, rule, _TRIPS) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _REFUSED)
async def test_every_read_refuses_a_name_not_known_to_be_one_column(monkeypatch, rule):
    with pytest.raises(RuleNameUnanswered):
        await lists._physical(monkeypatch, rule, _TRIPS)


#: ``owner`` is registered between the two and is no column of the relation a statement reads.
_REFERRING = [("id", "integer"), ("owner", "integer"), ("fare", "integer")]
_OUTSIDE = {"columns_outside_relation": {(1, "owner")}}


def _saved_with_a_reference(monkeypatch, rule: str) -> str | None:
    naming = replace(lists.PLAIN_NAMING, **_OUTSIDE)
    return lists._saved(monkeypatch, rule, _REFERRING, naming)


@pytest.mark.asyncio
async def test_the_save_and_the_read_count_the_same_columns(monkeypatch):
    rule = "id NOT IN (SELECT t.a FROM s.trips AS t(a, b) WHERE t.b > 15)"
    assert _saved_with_a_reference(monkeypatch, rule) is None
    read = await lists._physical(monkeypatch, rule, _REFERRING, _OUTSIDE)
    assert lists._duckdb(read, _DDL) == [1, 3, 10, 20]


@pytest.mark.asyncio
async def test_a_list_longer_than_the_relation_is_refused_by_the_save_and_the_read(monkeypatch):
    rule = "id NOT IN (SELECT t.a FROM s.trips AS t(a, b, c) WHERE t.c > 15)"
    said = _saved_with_a_reference(monkeypatch, rule)
    assert said is not None
    with pytest.raises(RuleNameUnanswered) as refused:
        await lists._physical(monkeypatch, rule, _REFERRING, _OUTSIDE)
    assert str(refused.value) == said


#: Rules a write is bounded by: each excludes trip 2 (fare 20) and keeps trip 1.
_WRITE_RULES = [
    f"id NOT IN (SELECT x.fare FROM (SELECT (t.fare), (t.id) FROM {_SWAPPED}) AS x WHERE x.id > 15)",
    'id NOT IN (SELECT t."F" FROM s.trips AS t("F", f) WHERE t.F > 15)',
    "id NOT IN (SELECT a.id FROM s.trips a JOIN (SELECT 1 AS id UNION SELECT 2) AS z USING (id)"
    " WHERE EXISTS (SELECT 1 FROM s.trips AS t(x, y) WHERE t.x = id AND t.y > 15))",
    "id IN (SELECT t.i AS F FROM s.trips AS t(i, f) ORDER BY f LIMIT 1)",
]


#: As above, reading every column of the table, or matching one by USING.
_WRITE_RULES_BY_PLACE = [
    "(id, 20, 'b') NOT IN (SELECT * FROM s.trips AS t(i, f, n))",
    "id NOT IN (WITH w(a, b, c) AS (SELECT * FROM s.trips) SELECT w.a FROM w WHERE w.b > 15)",
    "NOT EXISTS (SELECT 1 FROM s.trips AS t(i, n, f) WHERE t.n > 15 AND t.i = trips.id)",
    "NOT EXISTS (SELECT 1 FROM s.trips AS t(id, fare) JOIN (SELECT 20 AS fare) AS k USING (fare)"
    " WHERE t.id = trips.id)",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _WRITE_RULES_BY_PLACE)
async def test_a_delete_reaches_only_the_rows_a_rule_by_place_keeps(monkeypatch, rule):
    left = await lists._written(monkeypatch, rule, "DELETE FROM s.trips WHERE id > 0")
    assert left == [(2, 20, "b")]


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _WRITE_RULES_BY_PLACE[:3])
async def test_an_update_of_a_column_a_rule_by_place_reads_is_refused(monkeypatch, rule):
    with pytest.raises(WriteNotAdmitted):
        await lists._written(monkeypatch, rule, "UPDATE s.trips SET fare = 20 WHERE id > 0")


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _WRITE_RULES)
async def test_a_write_reaches_only_the_rows_the_rule_keeps(monkeypatch, rule):
    left = await lists._written(monkeypatch, rule, "DELETE FROM s.trips WHERE id > 0")
    assert left == [(2, 20, "b")]
    left = await lists._written(monkeypatch, rule, "UPDATE s.trips SET note = 'x' WHERE id > 0")
    assert left == [(1, 10, "x"), (2, 20, "b")]


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _WRITE_RULES[:3])
async def test_an_update_of_a_column_the_rule_reads_is_refused(monkeypatch, rule):
    with pytest.raises(WriteNotAdmitted):
        await lists._written(monkeypatch, rule, "UPDATE s.trips SET fare = 20 WHERE id > 0")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rule",
    [
        "id NOT IN (SELECT g.i FROM (s.trips AS t(i, f) CROSS JOIN (SELECT 1 AS one) AS o) AS g"
        " WHERE g.f > 15)",
        "id NOT IN (SELECT g.a FROM (s.trips AS t CROSS JOIN (SELECT 1 AS one) AS o)"
        " AS g(a, s, b) WHERE g.b > 15)",
        "NOT EXISTS (SELECT 1 FROM s.trips AS t(i, f) JOIN s.trips AS u(i, f) USING (i, f)"
        " WHERE t.i = trips.id AND f > 15)",
        "NOT EXISTS (SELECT 1 FROM s.trips AS t(id, fare) NATURAL JOIN (SELECT 20 AS fare) AS k"
        " WHERE t.id = trips.id)",
        *_ORDERED_BY_AN_EXPRESSION,
    ],
)
@pytest.mark.parametrize(
    "sql", ["DELETE FROM s.trips WHERE id > 0", "UPDATE s.trips SET fare = 20 WHERE id > 0"]
)
async def test_a_write_is_refused_where_a_name_is_not_known_to_be_one_column(
    monkeypatch, rule, sql
):
    with pytest.raises(RuleNameUnanswered):
        await lists._written(monkeypatch, rule, sql)


#: The table's columns by the names a derived table's list gives them, by its ``*`` or by name.
_DERIVED = [
    "(SELECT * FROM s.trips) AS t({names})",
    "(SELECT {columns} FROM s.trips) AS t({names})",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("derived", _DERIVED)
async def test_an_epoch_column_a_derived_table_renames_is_compared_as_its_instant(
    monkeypatch, derived
):
    of = derived.format(columns="id, ts", names="i, m")
    rule = f"id NOT IN (SELECT t.i FROM {of} WHERE t.m > TIMESTAMP '2026-01-01 00:00:00')"
    read = await lists._physical(monkeypatch, rule, lists._EPOCH, lists._EPOCH_FACTS)
    assert lists._duckdb(read, lists._EPOCH_DUCKDB) == [1]


@pytest.mark.asyncio
@pytest.mark.parametrize("derived", _DERIVED)
async def test_a_drifted_column_a_derived_table_renames_is_refused(monkeypatch, derived):
    of = derived.format(columns="id, fare, held", names="i, f, m")
    rule = f"id NOT IN (SELECT t.i FROM {of} WHERE t.m > 15)"
    with pytest.raises(JsonColumnDrift):
        await lists._physical(monkeypatch, rule, lists._DRIFT, lists._DRIFT_FACTS)


#: A second trip (2, 20), which differs from the first in the unregistered column alone.
_TWICE = "INSERT INTO s.trips VALUES (2, 1, 20)"
_DISTINCT = [
    "EXISTS (SELECT DISTINCT * FROM s.trips AS t(i, f) WHERE t.f = 20 OFFSET 1)",
    "EXISTS (SELECT DISTINCT t.* FROM s.trips AS t(i, f) CROSS JOIN s.zones z WHERE t.f = 20"
    " OFFSET 1)",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _DISTINCT)
async def test_a_distinct_in_exists_counts_the_registered_columns(monkeypatch, postgres, rule):
    read = await lists._physical(monkeypatch, rule, _TRIPS)
    assert lists._duckdb(read, f"{_DDL}{_TWICE};") == []
    read = await lists._physical(monkeypatch, rule, _TRIPS)
    assert lists._clickhouse(read, [*_CLICKHOUSE, _TWICE]) == []
    text = await _written(monkeypatch, rule, "postgres")
    with postgres.transaction(force_rollback=True):
        postgres.execute(_TWICE)
        assert postgres.execute(text).fetchall() == []


@pytest.mark.asyncio
async def test_a_write_by_a_distinct_in_exists_reaches_no_row(monkeypatch):
    ddl = f"{lists._WRITTEN_DUCKDB}INSERT INTO s.trips VALUES (2, 1, 20, 'b');"
    monkeypatch.setattr(lists, "_WRITTEN_DUCKDB", ddl)
    rule = "EXISTS (SELECT DISTINCT * FROM s.trips AS t(i, f, n) WHERE t.f = 20 OFFSET 1)"
    left = await lists._written(monkeypatch, rule, "DELETE FROM s.trips WHERE id > 0")
    assert left == [(1, 10, "a"), (2, 20, "b"), (2, 20, "b")]


async def _left(monkeypatch, postgres, rule: str, sql: str) -> list[list[tuple]]:
    """The rows ``sql``, a write of a role holding ``rule``, leaves on DuckDB and PostgreSQL."""
    ddl = (
        f"{lists._WRITTEN_DUCKDB}CREATE TABLE s.zones(id INT, name VARCHAR);"
        f"INSERT INTO s.zones VALUES {_ZONE_ROWS};"
    )
    on_postgres = []
    written = source._written

    def both(physical, dialect: str) -> str:
        on_postgres.append(written(physical.copy(), "postgres"))
        return written(physical, dialect)

    with monkeypatch.context() as patched:
        patched.setattr(lists, "_WRITTEN_DUCKDB", ddl)
        patched.setattr(source, "_written", both)
        duckdb_left = await lists._written(patched, rule, sql)
    (text,) = on_postgres
    with postgres.transaction(force_rollback=True):
        postgres.execute(f"DROP SCHEMA s CASCADE;{ddl}")
        postgres.execute(text)
        left = postgres.execute("SELECT id, fare, note FROM s.trips ORDER BY id").fetchall()
    return [duckdb_left, left]


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _DISTINCT_ON_A_ROW)
async def test_a_write_by_a_row_in_a_distinct_on_reaches_no_row(monkeypatch, postgres, rule):
    trips = [(1, 10, "a"), (2, 20, "b")]
    for sql in ["DELETE FROM s.trips WHERE id > 0", "UPDATE s.trips SET note = 'x' WHERE id > 0"]:
        assert await _left(monkeypatch, postgres, rule, sql) == [trips, trips]
    with pytest.raises(WriteNotAdmitted):  # the rule reads fare
        await _left(monkeypatch, postgres, rule, "UPDATE s.trips SET fare = 77 WHERE id > 0")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rule",
    [
        "id IN (SELECT q.i FROM (SELECT t.i, abs(t.f - 25) AS f FROM s.trips AS t(i, f)"
        " ORDER BY abs(t.f - 25) DESC LIMIT 1) AS q)",
        "id IN (SELECT x.i FROM (SELECT f, t.f, i FROM s.trips AS t(i, f) ORDER BY f LIMIT 1)"
        " AS x(a, b, i))",
    ],
)
async def test_a_write_by_an_ordered_output_reaches_only_the_rows_the_rule_keeps(
    monkeypatch, postgres, rule
):
    left = await _left(monkeypatch, postgres, rule, "DELETE FROM s.trips WHERE id > 0")
    assert left == [[(2, 20, "b")]] * 2
