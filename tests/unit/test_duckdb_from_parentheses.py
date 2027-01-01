# Copyright (c) 2026 Kenneth Stott
# Canary: 9a241804-cc77-452e-a766-591323fed918
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Forms DuckDB 2.0.1 reads otherwise than 2.0.0, written so that each answers as it did: a relation
alone in parentheses in a FROM, and the least integer (REQ-066, REQ-2167)."""

# Requirements: REQ-066, REQ-2167

from __future__ import annotations

import duckdb
import pytest

from provisa.transpiler.transpile import transpile

pytestmark = pytest.mark.unit

_TABLES = (
    "CREATE TABLE t AS SELECT * FROM (VALUES (1, 10), (2, 20)) AS v(id, n)",
    "CREATE TABLE b AS SELECT * FROM (VALUES (2), (3)) AS v(id)",
)


def _answer(sql: str) -> list[tuple]:
    with duckdb.connect() as con:
        for statement in _TABLES:
            con.execute(statement)
        return sorted(con.execute(transpile(sql, "duckdb", generated=False)).fetchall())


_ROWS = [(1, 10), (2, 20)]


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        ("SELECT t.id, t.n FROM (t)", _ROWS),
        ("SELECT t.id, t.n FROM ((t))", _ROWS),
        ("SELECT x.id, x.n FROM (t) AS x", _ROWS),
        ("SELECT x.a, x.c FROM (t) AS x(a, c)", _ROWS),
        ("SELECT x.id, x.n FROM (t AS a) AS x", _ROWS),
        ("SELECT a.id, a.n FROM (t AS a)", _ROWS),
        ("SELECT t.id, t.n FROM (t) TABLESAMPLE BERNOULLI (100)", _ROWS),
        ("SELECT t.n FROM (t) JOIN (b) USING (id)", [(20,)]),
        ("SELECT z.n FROM ((t) JOIN (b) ON t.id = b.id) AS z", [(20,)]),
        ("SELECT y.a FROM (((SELECT 1 AS a) AS x)) AS y", [(1,)]),
        ("SELECT x.a FROM ((SELECT 1 AS a)) AS x", [(1,)]),
        ("SELECT x.a FROM ((VALUES (1)) AS x(a))", [(1,)]),
        ("SELECT z.n FROM (UNNEST(ARRAY[1, 2]) AS u(n)) AS z", [(1,), (2,)]),
        ("SELECT t.n, g.i FROM t, (LATERAL (SELECT t.id AS i) AS e) AS g", [(10, 1), (20, 2)]),
        ("SELECT ((SELECT max(id) FROM (t)))", [(2,)]),
        ("UPDATE t SET n = 1 FROM (b) WHERE b.id = t.id", [(1,)]),
    ],
)
def test_a_relation_alone_in_parentheses_is_read(sql, rows):
    assert _answer(sql) == rows


def test_a_relation_named_by_its_parentheses_is_not_read_by_its_own_name():
    with pytest.raises(duckdb.BinderException, match='"a" not found'):
        _answer("SELECT a.id FROM (t AS a) AS x")


@pytest.mark.parametrize("least", ["-2147483648", "- 2147483648", "-(2147483648)"])
def test_the_least_integer_is_an_integer(least):
    """PostgreSQL 17: pg_typeof(-2147483648) is integer."""
    assert _answer(f"SELECT pg_typeof({least}), {least}") == [("integer", -2147483648)]


def test_a_number_past_the_integers_stays_a_bigint():
    assert _answer("SELECT pg_typeof(2147483648), pg_typeof(-2147483649)") == [("bigint", "bigint")]
