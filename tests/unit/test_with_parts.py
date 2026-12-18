# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 6c0e1f0b-93d7-4a1c-8d52-2b7f4e90a6c3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-039: a WITH taken apart and put together again keeps what each name in it reads
(``cte_utils``): the rows of the statement made are those of the statement as it was written."""

# Requirements: REQ-039

from __future__ import annotations

import duckdb
import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.compiler.cte_utils import (
    cte_in_scope,
    ctes_read,
    keep_reads,
    lead_with,
    one_with,
    reads_of,
)
from provisa.transpiler.transpile_correlated import rewrite_correlated_subqueries_for_trino

_T = "SELECT 0 AS n"


def _parsed(sql: str) -> exp.Expr:
    return sqlglot.parse_one(sql, read="postgres")


def _rows(tree: exp.Expr | str) -> list[tuple]:
    sql = tree if isinstance(tree, str) else tree.sql(dialect="duckdb")
    con = duckdb.connect()
    con.execute("CREATE TABLE t(n INT)")
    con.execute("INSERT INTO t VALUES (100)")
    return sorted(con.execute(sql).fetchall())


#: A WITH, and a query with a WITH of its own standing under it.
_PARTS = [
    ("WITH t AS (SELECT 1 AS n)", "SELECT n FROM t"),
    ("WITH t AS (SELECT 1 AS n)", "WITH t AS (SELECT n + 1 AS n FROM t) SELECT n FROM t"),
    ("WITH a AS (SELECT n FROM t)", "WITH t AS (SELECT 2 AS n) SELECT a.n, t.n FROM a, t"),
    (
        "WITH a AS (SELECT n FROM t)",
        "WITH RECURSIVE t AS (SELECT 1 AS n UNION ALL SELECT n + 1 FROM t WHERE n < 3) "
        "SELECT a.n, t.n FROM a, t",
    ),
    (
        "WITH RECURSIVE t AS (SELECT 1 AS n UNION ALL SELECT n + 1 FROM t WHERE n < 3)",
        "WITH t AS (SELECT n + 10 AS n FROM t) SELECT n FROM t",
    ),
    (
        "WITH RECURSIVE a AS (SELECT 1 AS n)",
        "WITH b AS (SELECT n FROM t), t AS (SELECT 5 AS n) SELECT a.n, b.n, t.n FROM a, b, t",
    ),
    ("WITH t AS (SELECT n FROM t)", "WITH T AS (SELECT n + 1 AS n FROM T) SELECT t.n FROM t"),
    ("WITH t(n) AS (SELECT 7)", "WITH t(n) AS (SELECT n + 1 FROM t) SELECT t.n FROM t"),
]


@pytest.mark.parametrize(("ahead", "query"), _PARTS)
def test_a_query_led_by_the_with_it_stood_under_reads_the_same(ahead, query):
    led = _parsed(query)
    lead_with(led, _parsed(f"{ahead} SELECT 1").args["with_"])
    assert _rows(led) == _rows(f"{ahead} SELECT * FROM ({query}) AS q")


@pytest.mark.parametrize(("ahead", "query"), _PARTS)
def test_a_wrapped_select_rewritten_for_trino_reads_the_same(ahead, query):
    """Its CTEs go to the statement's WITH with those lifted from its subqueries."""
    inner = _parsed(query)
    inner.select(
        "(SELECT max(u.n) FROM (SELECT 100 AS n, 1 AS k) AS u WHERE u.k = o.k) AS lifted",
        copy=False,
        dialect="postgres",
    )
    inner.append("joins", exp.Join(this=_parsed("SELECT 1 AS k").subquery("o"), kind="CROSS"))
    sql = f"{ahead} SELECT * FROM ({inner.sql('postgres')}) AS q LIMIT 100"
    rewritten = rewrite_correlated_subqueries_for_trino(_parsed(sql))
    assert rewritten.args["with_"] is not None
    assert rewritten.find(exp.Subquery).this.args.get("with_") is None
    assert _rows(rewritten) == _rows(sql)


def test_a_with_is_recursive_where_a_part_of_it_is():
    plain, recursive = (
        _parsed(f"WITH {r} a AS ({_T}) SELECT 1").args["with_"] for r in ("", "RECURSIVE")
    )
    assert not one_with([], plain, None).args["recursive"]
    assert one_with([], plain, recursive).args["recursive"]


def test_a_name_is_defined_once():
    a, b = (_parsed(f"WITH x AS ({_T}) SELECT 1").args["with_"].expressions[0] for _ in "ab")
    with_ = one_with([a, b])
    keep_reads(with_, [])
    assert [c.alias for c in with_.expressions] == ["x", "x_1"]


def test_a_reference_taken_out_of_its_ctes_scope_is_an_error():
    tree = _parsed(f"WITH x AS ({_T}) SELECT n FROM x")
    reads = reads_of(tree)
    tree.set("with_", None)
    with pytest.raises(ValueError, match="outside its scope"):
        keep_reads(exp.With(expressions=[]), reads)


def test_the_ctes_a_part_reads_are_those_it_reaches():
    tree = _parsed(
        "WITH RECURSIVE a AS (SELECT n FROM c), b AS (SELECT n FROM a), c AS (SELECT 1 AS n), "
        "d AS (SELECT n FROM b) SELECT 1"
    )
    with_ = tree.args["with_"]
    read = ctes_read(with_.expressions[1].this, with_)
    assert read is not None
    assert [c.alias for c in read.expressions] == ["a", "c"]
    assert ctes_read(with_.expressions[2].this, with_) is None
    assert ctes_read(with_.expressions[3].this, with_).args["recursive"]


def test_a_part_that_reads_itself_is_no_statement():
    tree = _parsed("WITH RECURSIVE a AS (SELECT n FROM b), b AS (SELECT n FROM a) SELECT 1")
    with_ = tree.args["with_"]
    with pytest.raises(ValueError, match="reads itself"):
        ctes_read(with_.expressions[0].this, with_)


def test_a_renamed_cte_is_read_under_the_name_it_was_read_by():
    led = _parsed("WITH t AS (SELECT t.n FROM t) SELECT t.n FROM t")
    lead_with(led, _parsed("WITH t AS (SELECT 1 AS n) SELECT 1").args["with_"])
    (first, second) = led.args["with_"].expressions
    (inner,) = second.find_all(exp.Table)
    assert cte_in_scope(inner) is first and inner.alias == "t"
