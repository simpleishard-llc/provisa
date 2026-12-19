# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 67cad063-a93c-4250-b637-c90d200825c7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Review 13 probes (REQ-039, REQ-263, REQ-266, REQ-1366)."""

# Requirements: REQ-039, REQ-263, REQ-266, REQ-1366

from __future__ import annotations

import pytest

import provisa.api.app as app_mod
from provisa.compiler.naming import apply_sql_name
from provisa.compiler.rls import RuleNameUnanswered
from provisa.compiler.sql_rewrite import lowered_to_physical
from provisa.pgwire import _pipeline
from tests.governed_pg import governed_database
from tests.sql_text import apply_governance
from tests.unit import test_governed_relation_source_name as source
from tests.unit import test_rule_names_review_12 as r12
from tests.unit.test_rule_names_review_11 import _orders_gov

#: orders and cells on PostgreSQL, as test_rule_names_review_12 makes them on DuckDB: order 1's
#: cell has fare 10, order 2's has 99.
_PG = {
    "s.orders": [{"id": 1, "custId": 1}, {"id": 2, "custId": 2}],
    "s.cells": [{"id": 1, "fare": 10}, {"id": 2, "fare": 99}],
}


@pytest.fixture(autouse=True)
def _camel(monkeypatch):
    """The model registers orders and cells as test_rule_names_review_12 does, before any state
    is built from it."""
    monkeypatch.setattr(source, "_REGISTERED", r12._CAMEL)


@pytest.fixture(scope="module")
def pg(embedded_postgres):
    return governed_database(embedded_postgres, "test_rule_names_review_13")


async def _governed(monkeypatch, sql: str, state) -> str:
    monkeypatch.setattr(app_mod, "state", state, raising=False)
    governed = await _pipeline.govern_statement(sql, "analyst")
    return lowered_to_physical(governed.tree.copy(), governed.ctx).sql(dialect="postgres")


# -- the DELETE probes of fix 14, and client relations named as the rule's, on PostgreSQL --------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM s.orders WHERE id IN (SELECT c.id FROM s.cells c)",
        "DELETE FROM s.orders USING s.cells AS c WHERE c.id = orders.id",
        'DELETE FROM s.orders USING s.cells AS "C" WHERE "C".id = orders.id',
        # PostgreSQL, unlike DuckDB, tells "ORDERS" from orders: the client's statement is valid.
        'DELETE FROM s.orders USING s.cells AS "ORDERS" WHERE "ORDERS".id = orders.id',
        'DELETE FROM s.orders USING s.cells AS "ORDERS" WHERE "ORDERS".id > 0',
        # The client reads cells under the rule's table name, and the rule's alias.
        "DELETE FROM s.orders AS o USING s.cells AS orders WHERE orders.id > 0",
        'DELETE FROM s.orders AS "ORDERS" USING s.cells AS orders WHERE orders.id > 0',
        "DELETE FROM s.orders AS o USING s.cells AS _r1 WHERE _r1.id > 0",
        "DELETE FROM s.orders WHERE EXISTS (SELECT 1 FROM s.cells AS orders WHERE orders.id = 1)",
        "WITH cells AS (SELECT 1 AS id, 10 AS fare UNION ALL SELECT 2, 10) "
        "DELETE FROM s.orders WHERE id > 0",
        'WITH "cells" AS (SELECT 2 AS id, 10 AS fare) '
        "DELETE FROM s.orders AS o USING cells WHERE cells.id > 0",
    ],
)
async def test_a_delete_reading_a_second_relation_deletes_only_the_rule_rows_on_postgres(
    monkeypatch, pg, sql
):
    """The importer's relationship rule bounds each DELETE on PostgreSQL: order 1 alone goes,
    whatever the client calls the relations beside the target (REQ-039, REQ-1366)."""
    governed = await _governed(monkeypatch, sql, r12._camel_state())
    done = pg.written(governed, _PG)
    assert done.after["s.orders"] == [(2, 2)], governed


@pytest.mark.asyncio
async def test_a_delete_using_the_rule_table_name_is_refused_by_postgres_as_ungoverned(
    monkeypatch, pg
):
    """``USING s.cells AS orders`` beside an unaliased ``orders`` is refused by PostgreSQL itself
    (the name twice); governed, it stays refused, and no row goes."""
    from tests.governed_pg import Refused

    sql = "DELETE FROM s.orders USING s.cells AS orders WHERE orders.id > 0"
    governed = await _governed(monkeypatch, sql, r12._camel_state())
    with pytest.raises(Refused, match="specified more than once"):
        pg.written(governed, _PG)


# -- a refusal's advice, written in, is admitted (REQ-266) --------------------------------------

#: A rule reading cells with its column misspelt, under each way of naming the relation; and the
#: misspelt reference the refusal's advice replaces.
_ADVISED = {
    "bare capital alias": ("public.cells AS C", "C.FARE", "C.id"),
    "quoted lower alias": ('public.cells AS "c"', '"c".FARE', '"c".id'),
    "unaliased, qualified": ("public.cells", "cells.FARE", "cells.id"),
    "unaliased, bare": ("public.cells", "FARE", "cells.id"),
    "schema qualified column": ("public.cells", "public.cells.FARE", "cells.id"),
    "quoted mixed column": ('public.cells AS "C"', '"C"."Fare"', '"C".id'),
    "derived, quoted alias": (
        '(SELECT id, fare FROM public.cells) AS "D"',
        '"D".FARE',
        '"D".id',
    ),
    "keyword alias": ('public.cells AS "user"', '"user".FARE', '"user".id'),
    "alias holding a quote": ('public.cells AS "a""b"', '"a""b".FARE', '"a""b".id'),
}


@pytest.mark.parametrize("case", list(_ADVISED))
@pytest.mark.parametrize("sql", r12._ROUTES, ids=["read", "write"])
def test_the_advice_of_a_refusal_is_admitted_however_the_relation_is_named(sql, case):
    relation, misspelt, key = _ADVISED[case]
    rule = f'EXISTS (SELECT 1 FROM {relation} WHERE {misspelt} = 10 AND {key} = orders."custId")'
    with pytest.raises(RuleNameUnanswered) as refused:
        apply_governance(sql, _orders_gov(rule), session_vars={})
    fixed = rule.replace(f"{misspelt} = 10", f"{r12._advised(str(refused.value))} = 10")
    apply_governance(sql, _orders_gov(fixed), session_vars={})


# -- writes inside a CTE (REQ-039, REQ-263) -----------------------------------------------------


def _returning_state(rule: str):
    """orders and cells (test_rule_names_review_12) with ``rule`` on orders, the role granted
    DELETE and UPDATE on both columns, on a source that returns the rows it writes."""
    state = source._served(rule, None)
    state.roles["analyst"]["capabilities"].append("write")
    orders = next(t for t in state.tables if t["table_name"] == "orders")
    orders |= {
        "write_ops": ["delete", "update"],
        "write_returns_rows": True,
        "write_refused_forms": [],
    }
    orders["columns"][0]["is_primary_key"] = True
    orders["write_grants"] = [
        {"role": "analyst", "operation": op, "columns": ["id", "custId"], "presets": []}
        for op in ("delete", "update")
    ]
    ctx = state.contexts["analyst"]
    ctx.pk_columns = {1: ["id"]}
    for table_id, columns in enumerate(r12._CAMEL.values(), 1):
        for column, _type in columns:
            ctx.physical_to_sql[(table_id, column)] = apply_sql_name(column)
            if apply_sql_name(column) != column:
                ctx.exposed_to_physical[(table_id, apply_sql_name(column))] = column
    return state


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM s.orders WHERE id > 0",
        "WITH d AS (DELETE FROM s.orders WHERE id > 0 RETURNING id) SELECT id FROM d",
    ],
    ids=["plain", "inside a CTE"],
)
async def test_a_rule_naming_the_rows_column_by_its_served_name_bounds_a_delete(
    monkeypatch, pg, sql
):
    """A rule written with the SQL convention's name of the row's column (``cust_id`` for the
    stored ``custId``) is admitted, and a plain DELETE lowers it to the stored name. Inside a
    CTE the same DELETE carries ``"orders"."cust_id"`` to the engine, which has no such column:
    the rule the guard admitted is refused by the engine there (DuckDB too)."""
    governed = await _governed(monkeypatch, sql, _returning_state("cust_id = 1"))
    done = pg.written(governed, _PG)
    assert done.after["s.orders"] == [(2, 2)], governed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sql",
    [
        "WITH d AS (DELETE FROM s.orders AS o USING s.cells AS c WHERE c.id = o.id "
        "RETURNING o.id) SELECT id FROM d",
        "WITH u AS (UPDATE s.orders AS o SET id = o.id + 100 FROM s.cells AS c "
        "WHERE c.id = o.id RETURNING o.id) SELECT id FROM u",
    ],
    ids=["delete", "update"],
)
async def test_a_write_inside_a_cte_reading_a_second_relation_returns_its_rows(
    monkeypatch, pg, sql
):
    """A write inside a CTE that reads a second relation takes the key-CTE route. Its inner
    write's RETURNING projects the row's columns by their served names (``"o"."cust_id"``) off the
    stored table, which has only ``custId``: every engine refuses it, whatever the rule."""
    governed = await _governed(monkeypatch, sql, _returning_state('"custId" = 1'))
    done = pg.written(governed, _PG)
    assert done.returned in ([(1,)], [(101,)]), governed
