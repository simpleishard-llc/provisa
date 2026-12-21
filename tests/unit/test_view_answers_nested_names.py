# Copyright (c) 2026 Kenneth Stott
# Canary: a9260d6a-cc39-4f7d-8a91-cb5392a65485
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A statement a join view answers, whose nested queries read relations by the names the statement
reads its own by, answers as its tables do: a name is the nearest statement's that reads a
relation by it (REQ-039, REQ-849, REQ-882). Each is run on DuckDB and on ClickHouse (chdb), over
the tables and over the view."""

# Requirements: REQ-039, REQ-849, REQ-882

from __future__ import annotations

import pytest
import sqlglot
import sqlglot.expressions as exp
from chdb.session import Session

from provisa.security.masking import MaskType
from provisa.transpiler import transpile
from tests.sql_text import reinject
from tests.unit.test_mv_governed_answers import (
    _CUSTOMERS,
    _CUSTOMERS_ID,
    _ORDERS,
    _ORDERS_ID,
    _ctx,
    _governed,
    _join_view,
    _mask,
    _rows,
    con,  # noqa: F401 -- the fixture
)


def _join(orders: str = "o", customers: str = "c") -> str:
    return (
        f'FROM {_ORDERS} AS "{orders}" LEFT JOIN {_CUSTOMERS} AS "{customers}" '
        f'ON "{orders}"."customer_id" = "{customers}"."id"'
    )


_MASKED_REGION = {(_CUSTOMERS_ID, "region"): _mask(MaskType.constant, "varchar", value="X")}
_NAMES = {1: "ann", 2: "ann", 3: "bo", 4: "cy", 5: "cy", 6: None, 7: "bo"}

# name -> (statement, row rules, masks, the rows its tables give)
_CASES = {
    "a scalar subquery reuses the root's name": (
        f'SELECT "o"."id", (SELECT MAX("o"."id") FROM {_CUSTOMERS} AS "o") AS m {_join()}',
        {},
        {},
        [(i, 12) for i in range(1, 8)],
    ),
    "an IN subquery reuses the joined table's name": (
        f'SELECT "o"."id" {_join()} WHERE "c"."id" IN '
        f'(SELECT "c"."id" FROM {_CUSTOMERS} AS "c" WHERE "c"."region" = \'us\')',
        {},
        {},
        [(1,), (2,)],
    ),
    "a correlated subquery reuses the joined table's name": (
        f'SELECT "o"."id", "c"."name" {_join()} WHERE NOT EXISTS (SELECT 1 FROM {_CUSTOMERS} '
        'AS "c" WHERE "c"."credit" > 60 AND "c"."id" = "o"."customer_id")',
        {},
        {},
        [(i, _NAMES[i]) for i in (1, 2, 4, 5, 6)],
    ),
    "an uncorrelated EXISTS reuses the root's name": (
        f'SELECT "o"."id", "c"."name" {_join()} WHERE EXISTS '
        f'(SELECT 1 FROM {_ORDERS} AS "o" WHERE "o"."region" = \'us\')',
        {},
        {},
        sorted(_NAMES.items()),
    ),
    "the nested read is masked": (
        f'SELECT "o"."id", (SELECT MAX("o"."region") FROM {_CUSTOMERS} AS "o") AS m {_join()}',
        {},
        _MASKED_REGION,
        [(i, "X") for i in range(1, 8)],
    ),
    "both reads are held to the row rule": (
        f'SELECT "o"."id", (SELECT COUNT("o"."region") FROM {_ORDERS} AS "o") AS m {_join()}',
        {_ORDERS_ID: "flag = 1"},
        {},
        [(1, 3), (3, 3), (4, 3), (6, 3)],
    ),
    "a CTE is read by the root's name": (
        f'WITH "o2" AS (SELECT "o"."id" FROM {_ORDERS} AS "o") SELECT "o"."id" {_join()} '
        'WHERE "o"."id" IN (SELECT "o"."id" FROM "o2" AS "o" WHERE "o"."id" > 3)',
        {},
        {},
        [(4,), (5,), (6,), (7,)],
    ),
    "a row rule's subquery reads by the root's name": (
        f'SELECT "o"."id" {_join()}',
        {
            _ORDERS_ID: "NOT EXISTS (SELECT 1 FROM pg.public.customers AS o "
            "WHERE o.credit < orders.amount)"
        },
        {},
        [(1,), (2,), (3,), (4,), (5,), (7,)],
    ),
    "a nested count is held to the row rule": (
        f'SELECT "o"."id", (SELECT COUNT(*) FROM {_ORDERS} AS "x") AS m {_join()}',
        {_ORDERS_ID: "region = 'us'"},
        {},
        [(1, 2), (2, 2)],
    ),
    # The pipeline refuses these two's alias (test_reserved_names.py); the view is no less right.
    "a nested count beside a root read by governance's name": (
        f'SELECT "_provisa_source"."id", (SELECT COUNT(*) FROM {_ORDERS} AS "x") AS m '
        f"{_join('_provisa_source')}",
        {_ORDERS_ID: "region = 'us'"},
        {},
        [(1, 2), (2, 2)],
    ),
    "a nested read of the joined table beside a root read by governance's name": (
        f'SELECT "_provisa_source"."id" {_join("_provisa_source")} '
        f'WHERE EXISTS (SELECT 1 FROM {_CUSTOMERS} AS "x" WHERE "x"."id" = 11)',
        {_ORDERS_ID: "flag = 1"},
        {},
        [(1,), (3,), (4,), (6,)],
    ),
}


@pytest.mark.parametrize("case", _CASES)
def test_a_view_answers_a_nested_query_as_its_tables(con, case):  # noqa: F811
    sql, rules, masks, rows = _CASES[case]
    governed = _governed(sql, rules, masks)
    hit = reinject(governed, [_join_view()], _ctx())
    assert hit is not None, "the view answers this statement"
    assert _rows(con, governed) == rows
    assert _rows(con, hit.sql) == rows


_CLICKHOUSE = [
    "CREATE DATABASE public ENGINE = Memory",
    "CREATE DATABASE mv ENGINE = Memory",
    "CREATE TABLE public.orders(id Int32, customer_id Nullable(Int32), region Nullable(String),"
    " amount Nullable(Int32), flag Nullable(Int32)) ENGINE = Memory",
    "INSERT INTO public.orders VALUES (1,10,'us',5,1),(2,10,'us',7,0),(3,11,'EU',9,1),"
    "(4,12,NULL,3,1),(5,12,NULL,4,0),(6,99,'apac',50,1),(7,11,'EU',2,0)",
    "CREATE TABLE public.customers(id Nullable(Int32), name Nullable(String),"
    " region Nullable(String), credit Nullable(Int32)) ENGINE = Memory",
    "INSERT INTO public.customers VALUES (10,'ann','us',10),(11,'bo','EU',100),(12,'cy',NULL,60)",
    "CREATE TABLE mv.orders_customers ENGINE = Memory AS SELECT o.id AS id,"
    " o.customer_id AS customer_id, o.region AS region, o.amount AS amount, o.flag AS flag,"
    " c.id AS customers__id, c.name AS customers__name, c.region AS customers__region,"
    " c.credit AS customers__credit"
    " FROM public.orders AS o LEFT JOIN public.customers AS c ON o.customer_id = c.id",
]


def _clickhouse_rows(engine: Session, sql: str) -> list[str]:
    tree = sqlglot.parse_one(sql, read="postgres")
    for table in tree.find_all(exp.Table):
        table.set("catalog", None)  # ClickHouse names a table by its database
    text = transpile.transpile(tree, "clickhouse", generated=False)
    return sorted(engine.query(text, "TabSeparated").bytes().decode().splitlines())


def test_a_view_answers_a_nested_query_as_its_tables_on_clickhouse():
    """One session for every case: chdb's engine is one per process."""
    tables, views = {}, {}
    with Session() as engine:
        for statement in _CLICKHOUSE:
            engine.query(statement)
        try:
            for case, (sql, rules, masks, _rows_of) in _CASES.items():
                governed = _governed(sql, rules, masks)
                hit = reinject(governed, [_join_view()], _ctx())
                assert hit is not None
                tables[case] = _clickhouse_rows(engine, governed)
                views[case] = _clickhouse_rows(engine, hit.sql)
        finally:
            engine.query("DROP DATABASE IF EXISTS public")
            engine.query("DROP DATABASE IF EXISTS mv")
    expected = {
        case: ["\t".join("\\N" if v is None else str(v) for v in row) for row in rows]
        for case, (_sql, _rules, _masks, rows) in _CASES.items()
    }
    assert tables == expected
    assert views == expected


def test_a_name_read_quoted_is_not_the_same_name_unquoted(con):  # noqa: F811
    sql = (
        f'SELECT "o"."id", (SELECT MAX(O."id") FROM {_CUSTOMERS} AS O) AS m, '
        f'(SELECT COUNT(*) FROM {_CUSTOMERS} AS "C" WHERE "C"."id" = "c"."id") AS n {_join()} '
        'WHERE "o"."id" IN (1, 6)'
    )
    governed = _governed(sql)
    hit = reinject(governed, [_join_view()], _ctx())
    assert hit is not None
    assert hit.sql.count("customers__id") == 1


def test_a_view_is_left_where_a_nested_query_reads_its_own_relation_by_the_views_name(con):  # noqa: F811
    """The view stands under the root's name: where a nested query reads a relation of its own by
    it, a column of the joined table has no name there."""
    sql = (
        f'SELECT "o"."id" {_join()} WHERE EXISTS '
        f'(SELECT 1 FROM {_ORDERS} AS "o" WHERE "o"."customer_id" = "c"."id" AND "o"."flag" = 0)'
    )
    assert reinject(sql, [_join_view()], _ctx()) is None
    assert _rows(con, sql) == [(1,), (2,), (3,), (4,), (5,), (7,)]
    governed = _governed(sql)
    hit = reinject(governed, [_join_view()], _ctx())
    assert hit is not None
    assert _rows(con, hit.sql) == _rows(con, governed) == _rows(con, sql)


def test_a_join_written_on_a_joined_table_is_refused_and_never_answered_by_the_view(con):  # noqa: F811
    """``a JOIN b JOIN c ON .. ON ..`` joins ``c`` to ``b``: governance refuses it by name, since
    ``c`` would stand behind ``b``'s governed relation unseen (REQ-039); and the view, which holds
    ``a`` and ``b`` alone, does not answer it."""
    sql = (
        f'SELECT "o"."id" FROM {_ORDERS} AS "o" LEFT JOIN {_CUSTOMERS} AS "c" '
        f'JOIN {_ORDERS} AS "x" ON "x"."customer_id" = "c"."id" '
        'ON "o"."customer_id" = "c"."id"'
    )
    rows = _rows(con, sql)
    assert len(rows) > 7  # each order beside every order of its customer
    with pytest.raises(PermissionError, match=r"\[V006\] .*written on it, which is not supported"):
        _governed(sql)
    hit = reinject(sql, [_join_view()], _ctx())
    assert hit is None or _rows(con, hit.sql) == rows
