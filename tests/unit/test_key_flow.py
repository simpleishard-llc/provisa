# Copyright (c) 2027 Kenneth Stott
# Canary: 4b8f2e71-c60d-4d39-9a17-e5f3b0827dc4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A column marked as a node's key is told apart by and never answered (REQ-394, REQ-603): judged
by its place in the statement, in whatever relation and under whatever name it is carried."""

# Requirements: REQ-394, REQ-603

from __future__ import annotations

import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.compiler.key_flow import misread

#: Two queries that carry the key out: as it is, and inside a JSON object beside a name.
_CARRIED = "WITH w AS (SELECT p.k AS held, p.name AS name FROM people AS p) "
_OBJECT = (
    "WITH w AS (SELECT JSON_OBJECT('id', 'P|' || p.k, 'label', 'P', 'properties', "
    "JSON_OBJECT('name', p.name)) AS n FROM people AS p) "
)
_WALK = (
    "WITH RECURSIVE w AS (SELECT p.k AS at, ARRAY[p.k] AS trail, 0 AS hops FROM people AS p "
    "UNION ALL SELECT q.k AS at, w.trail || q.k AS trail, w.hops + 1 AS hops FROM w "
    "JOIN people AS q ON q.boss = w.at WHERE NOT q.k = ANY(w.trail)) "
)


def _read(sql: str) -> list[exp.Expr]:
    """The misreadings of ``sql``, each column named ``k`` a key."""
    tree = sqlglot.parse_one(sql, read="postgres")
    return misread(tree, [c for c in tree.find_all(exp.Column) if c.name == "k"])


@pytest.mark.parametrize(
    "sql",
    [
        # where it is read of its table
        "SELECT count(p.k), count(DISTINCT p.k) FROM people AS p",
        "SELECT p.name FROM people AS p GROUP BY p.k, p.name",
        "SELECT p.k IS NULL AS absent FROM people AS p",
        "SELECT p.name FROM people AS p JOIN teams AS t ON t.lead = p.k",
        "SELECT p.name FROM people AS p JOIN people AS q ON p.k = q.k WHERE p.k <> q.k",
        "SELECT CASE WHEN p.k IS NULL THEN NULL ELSE p.name END AS n FROM people AS p",
        "SELECT EXISTS(SELECT 1 FROM people AS q WHERE q.k = p.k) AS e FROM people AS p",
        "SELECT row_number() OVER (PARTITION BY p.k ORDER BY p.name) AS n FROM people AS p",
        # where a query inside carries it on
        _CARRIED + "SELECT count(*) FROM w",
        _CARRIED + "SELECT STRUCT(w.name AS name) AS x FROM w",
        _CARRIED + "SELECT w.name, count(DISTINCT w.held) FROM w GROUP BY w.name",
        _CARRIED + "SELECT DISTINCT name FROM w ORDER BY name",
        _CARRIED + "SELECT a.name FROM w AS a JOIN w AS b ON a.held = b.held",
        "SELECT d.name FROM (SELECT DISTINCT p.k, p.name FROM people AS p) AS d",
        "SELECT count(w) FROM (SELECT p.k FROM people AS p) AS w",
        # of an object, what is beside it
        _OBJECT + "SELECT JSON_EXTRACT_SCALAR(w.n, '$.properties.\"name\"') FROM w",
        _OBJECT + "SELECT JSON_EXTRACT(n, '$.properties') AS p FROM w ORDER BY p",
        _OBJECT + "SELECT count(DISTINCT JSON_EXTRACT_SCALAR(w.n, '$.id')) FROM w",
        # a walk's trail
        _WALK + "SELECT w.hops FROM w",
        "SELECT p.name FROM people AS p JOIN people AS q "
        "ON POSITION('|' || p.k IN '|' || q.k || '|') = 0",
        _WALK + "SELECT p.name FROM w JOIN people AS p ON p.k = w.at ORDER BY w.hops",
    ],
)
def test_a_key_told_apart_by_is_no_misreading(sql):
    assert _read(sql) == []


@pytest.mark.parametrize(
    "sql",
    [
        # answered
        "SELECT p.k FROM people AS p",
        "SELECT DISTINCT p.k FROM people AS p",
        "SELECT p.k FROM people AS p GROUP BY p.k",
        "SELECT p.name FROM people AS p UNION ALL SELECT q.k FROM people AS q",
        "SELECT 'P|' || p.k AS x FROM people AS p",
        "SELECT CAST(p.k AS TEXT) AS x FROM people AS p",
        "SELECT coalesce(p.k, '') AS x FROM people AS p",
        "SELECT CASE WHEN p.name = 'a' THEN p.k END AS x FROM people AS p",
        "SELECT ARRAY[p.k] AS x FROM people AS p",
        "SELECT JSON_OBJECT('a', p.k) AS x FROM people AS p",
        "SELECT (SELECT q.k FROM people AS q LIMIT 1) AS x",
        "SELECT ARRAY(SELECT q.k FROM people AS q) AS x",
        "SELECT max(p.k), min(p.k) FROM people AS p",
        "SELECT array_agg(p.k) FROM people AS p",
        "SELECT upper(p.k) FROM people AS p",
        "SELECT length(p.k) FROM people AS p",
        "SELECT max(p.k) OVER (PARTITION BY p.name) AS x FROM people AS p",
        "SELECT list_transform(ARRAY[p.k], x -> x) AS l FROM people AS p",
        # answered of what carries it: by name, by a star, as a row read whole, renamed
        _CARRIED + "SELECT held FROM w",
        _CARRIED + "SELECT HELD FROM w",
        _CARRIED + "SELECT * FROM w",
        _CARRIED + "SELECT w.* FROM w",
        _CARRIED + "SELECT TO_JSON(w.*) AS x FROM w",
        _CARRIED + "SELECT ARRAY(SELECT TO_JSON(w.*) AS n FROM teams AS t) AS x FROM w",
        _CARRIED + "SELECT ARRAY(SELECT w.* FROM teams AS t) AS x FROM w",
        _CARRIED + "SELECT w FROM w",
        _CARRIED + "SELECT coalesce(w, NULL) AS x FROM w",
        _CARRIED + "SELECT a.y FROM w AS a(y, z)",
        _CARRIED + "SELECT l.x FROM w CROSS JOIN LATERAL (SELECT w.held AS x) AS l",
        _CARRIED + "SELECT u.x FROM w, unnest(ARRAY[w.held]) AS u(x)",
        _CARRIED + ", v AS (SELECT held AS name FROM w) SELECT name FROM v",
        "SELECT d.x FROM (SELECT p.name AS x FROM people AS p UNION ALL SELECT q.k FROM people AS q)"
        " AS d",
        "WITH w(a, b) AS (SELECT p.name, p.k FROM people AS p) SELECT b FROM w",
        "SELECT x.k2 FROM ((SELECT p.k AS k2 FROM people AS p) AS x JOIN teams AS t ON true)",
        _OBJECT + "SELECT n FROM w",
        _OBJECT + "SELECT JSON_EXTRACT_SCALAR(w.n, '$.id') FROM w",
        _WALK + "SELECT w.trail FROM w",
        # ordered by
        "SELECT p.name FROM people AS p ORDER BY p.k",
        "SELECT p.name FROM people AS p ORDER BY p.name, p.k DESC LIMIT 1",
        "SELECT array_agg(p.name ORDER BY p.k) FROM people AS p",
        "SELECT row_number() OVER (ORDER BY p.k) AS n FROM people AS p",
        _CARRIED + "SELECT name FROM w ORDER BY held",
        _CARRIED + "SELECT name FROM w ORDER BY w",
        _CARRIED + "SELECT name FROM (SELECT * FROM w ORDER BY 1 LIMIT 1) AS o",
        # compared for order, or with what the asker may have written
        "SELECT p.name FROM people AS p JOIN people AS q ON p.k < q.k",
        "SELECT p.name FROM people AS p WHERE p.k BETWEEN 'a' AND 'b'",
        "SELECT p.name FROM people AS p WHERE p.k LIKE 'u%'",
        "SELECT p.name FROM people AS p WHERE p.k = 'guess'",
        "SELECT p.name FROM people AS p WHERE p.k IN ('guess', 'another')",
        "SELECT p.name FROM people AS p WHERE p.k = $1",
        "SELECT p.name FROM people AS p WHERE POSITION('guess' IN p.k) = 0",
        "SELECT p.name FROM people AS p WHERE POSITION(p.k IN 'guess') = 0",
        "SELECT p.name FROM people AS p JOIN people AS q ON POSITION(p.k IN q.k) > 3",
        "SELECT p.name FROM people AS p JOIN people AS q ON POSITION(p.k IN q.k) = 3",
        "SELECT POSITION(p.k IN q.k) AS x FROM people AS p JOIN people AS q ON true",
        "SELECT CASE p.k WHEN 'guess' THEN 1 END AS x FROM people AS p",
        "SELECT nullif(p.k, 'guess') IS NULL AS x FROM people AS p",
        "SELECT count(CASE WHEN p.k = 'guess' THEN 1 END) FROM people AS p",
        "WITH g AS (SELECT 'guess' AS g) SELECT p.name FROM people AS p JOIN g ON p.k = g.g",
        "WITH g AS (SELECT t.name AS g FROM teams AS t UNION ALL SELECT 'guess') "
        "SELECT p.name FROM people AS p JOIN g ON p.k = g.g",
        "SELECT p.name FROM people AS p, unnest(ARRAY['guess']) AS g(g) WHERE p.k = g.g",
        "SELECT p.name FROM people AS p WHERE p.k = coalesce(p.name, 'guess')",
    ],
)
def test_a_key_read_for_its_value_is_a_misreading(sql):
    assert _read(sql)


def test_a_statement_that_marks_no_key_has_none():
    assert _read("SELECT p.name, p.id FROM people AS p ORDER BY p.id") == []
