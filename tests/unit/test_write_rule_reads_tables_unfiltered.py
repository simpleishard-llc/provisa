# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 88be102a-363f-4672-aa43-5f9b197f46cf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A write's row rule reads its tables as its author defined them, not through the writer's rules.

A U or D rule on orders reads the table allowed. The writer's own row rule on allowed hides its
rows, or a mask changes its region: neither applies inside the rule, as neither does on a read
(the rule is governance's own, ``stage2._inside_governed``). Each governed statement is run on
PostgreSQL and on DuckDB. allowed holds 'eu'; orders 0, 1 and 2 are 'eu' and order 3 is 'us'.
"""

# Requirements: REQ-039, REQ-263, REQ-2188

from __future__ import annotations

from typing import Any

import duckdb
import pytest

from provisa.compiler.stage2 import GovernanceContext
from provisa.security.masking import MaskingRule, MaskType
from provisa.transpiler import transpile
from tests.governed_pg import governed_database
from tests.rules import rule_of
from tests.sql_text import apply_governance

_ORDERS, _ALLOWED = 1, 2
_EU, _US = [0, 1, 2], [3]

#: Each rule on orders and the orders it admits, read over allowed as it is.
_NOT_EXISTS = "NOT EXISTS (SELECT 1 FROM allowed WHERE allowed.region = orders.region)"
_EXISTS = "EXISTS (SELECT 1 FROM allowed WHERE allowed.region = orders.region)"
_NOT_IN = "region NOT IN (SELECT region FROM allowed)"
_IN = "region IN (SELECT region FROM allowed)"

#: The writer's own rules on allowed: a row rule hiding every row, or a mask on region.
_HIDDEN = "hidden"
_MASKED = "masked"

_TABLES: dict[str, list[dict[str, Any]]] = {
    "public.orders": [
        {"id": 0, "region": "eu"},
        {"id": 1, "region": "eu"},
        {"id": 2, "region": "eu"},
        {"id": 3, "region": "us"},
    ],
    "public.allowed": [{"region": "eu", "team": "t"}],
}

_DUCKDB = [
    "CREATE SCHEMA public",
    "CREATE TABLE public.orders (id INTEGER, region VARCHAR)",
    "INSERT INTO public.orders VALUES (0, 'eu'), (1, 'eu'), (2, 'eu'), (3, 'us')",
    "CREATE TABLE public.allowed (region VARCHAR, team VARCHAR)",
    "INSERT INTO public.allowed VALUES ('eu', 't')",
]


def _grant(operation: str) -> dict:
    return {
        "role": "sales",
        "operation": operation,
        "columns": ["region"],
        "rows": "TRUE",
        "check": None,
        "presets": [],
    }


def _gov(right: str, rule: str, on_allowed: str) -> GovernanceContext:
    """A role whose ``right`` (R, U or D) rule on orders is ``rule``, and whose own rules on
    allowed are ``on_allowed``: every row hidden (:data:`_HIDDEN`) or region masked
    (:data:`_MASKED`)."""
    gov = GovernanceContext()
    gov.role_id = "sales"
    gov.can_write = True
    gov.table_map = {
        "public.orders": _ORDERS,
        "orders": _ORDERS,
        "public.allowed": _ALLOWED,
        "allowed": _ALLOWED,
    }
    gov.all_columns = {
        _ORDERS: [("id", "integer"), ("region", "varchar")],
        _ALLOWED: [("region", "varchar"), ("team", "varchar")],
    }
    gov.full_names = {_ORDERS: ("public", "orders"), _ALLOWED: ("public", "allowed")}
    gov.pk_columns = {_ORDERS: ["id"]}
    gov.write_grants = {_ORDERS: {"update": _grant("update"), "delete": _grant("delete")}}
    gov.rls_rules = {_ORDERS: rule_of(rule)} if right == "R" else {}
    if on_allowed == _HIDDEN:
        gov.rls_rules[_ALLOWED] = rule_of("team = 'nobody'")
    else:
        gov.masking_rules = {
            (_ALLOWED, "region"): (MaskingRule(mask_type=MaskType.constant, value="zz"), "varchar")
        }
    gov.write_rules = {
        "update": {_ORDERS: rule_of(rule)} if right == "U" else {},
        "delete": {_ORDERS: rule_of(rule)} if right == "D" else {},
    }
    gov.write_ops = {_ORDERS: frozenset({"insert", "update", "delete"})}
    gov.write_returns_rows = {_ORDERS: True}
    gov.write_refused_forms = {_ORDERS: frozenset()}
    return gov


@pytest.fixture(scope="module")
def pg(embedded_postgres):
    return governed_database(embedded_postgres, "test_write_rule_reads_tables_unfiltered")


def _duckdb_text(governed: str) -> str:
    return transpile.written(transpile.duckdb_lowered(governed, generated=False), "duckdb")


_RULES = [
    (_NOT_EXISTS, _HIDDEN, _US),
    (_EXISTS, _HIDDEN, _EU),
    (_NOT_IN, _HIDDEN, _US),
    (_IN, _HIDDEN, _EU),
    (_NOT_EXISTS, _MASKED, _US),
    (_EXISTS, _MASKED, _EU),
]

_READS = [
    (rule, on_allowed, sql, admitted)
    for rule, on_allowed, admitted in _RULES
    for sql in ("SELECT id FROM public.orders", "SELECT o.id FROM public.orders AS o")
]


@pytest.mark.parametrize(("rule", "on_allowed", "sql", "admitted"), _READS)
def test_a_read_rule_reads_its_tables_unfiltered_on_postgres(pg, rule, on_allowed, sql, admitted):
    governed = apply_governance(sql, _gov("R", rule, on_allowed))
    assert sorted(r[0] for r in pg.answer(governed, _TABLES)) == admitted


@pytest.mark.parametrize(("rule", "on_allowed", "sql", "admitted"), _READS)
def test_a_read_rule_reads_its_tables_unfiltered_on_duckdb(rule, on_allowed, sql, admitted):
    governed = apply_governance(sql, _gov("R", rule, on_allowed))
    with duckdb.connect() as con:
        for statement in _DUCKDB:
            con.execute(statement)
        assert sorted(r[0] for r in con.execute(_duckdb_text(governed)).fetchall()) == admitted


_STATEMENTS = [
    ("D", "DELETE FROM public.orders"),
    ("D", "DELETE FROM public.orders AS o"),
    (
        "D",
        "DELETE FROM public.orders WHERE id IN (SELECT 0 UNION SELECT 1 UNION SELECT 2 UNION SELECT 3)",
    ),
    ("U", "UPDATE public.orders SET region = 'x'"),
    ("U", "UPDATE public.orders AS o SET region = 'x'"),
    # The writer's read rule on orders is admission's too: it reads allowed as on a read.
    ("R", "DELETE FROM public.orders"),
]

_WRITES = [
    (right, rule, on_allowed, sql, admitted)
    for rule, on_allowed, admitted in _RULES
    for right, sql in _STATEMENTS
]


def _changed(after: list[tuple]) -> list[int]:
    before = {(r["id"], r["region"]) for r in _TABLES["public.orders"]}
    return sorted({row[0] for row in before - set(after)})


@pytest.mark.parametrize(("right", "rule", "on_allowed", "sql", "admitted"), _WRITES)
def test_a_write_rule_reads_its_tables_unfiltered_on_postgres(
    pg, right, rule, on_allowed, sql, admitted
):
    governed = apply_governance(sql, _gov(right, rule, on_allowed))
    assert _changed(pg.written(governed, _TABLES).after["public.orders"]) == admitted


@pytest.mark.parametrize(("right", "rule", "on_allowed", "sql", "admitted"), _WRITES)
def test_a_write_rule_reads_its_tables_unfiltered_on_duckdb(right, rule, on_allowed, sql, admitted):
    governed = apply_governance(sql, _gov(right, rule, on_allowed))
    with duckdb.connect() as con:
        for statement in _DUCKDB:
            con.execute(statement)
        con.execute(_duckdb_text(governed))
        after = con.execute("SELECT id, region FROM public.orders").fetchall()
    assert _changed(after) == admitted


def test_a_delete_inside_a_cte_reads_its_rule_tables_unfiltered_on_postgres(pg):
    governed = apply_governance(
        "WITH w AS (DELETE FROM public.orders RETURNING id) SELECT id FROM w",
        _gov("D", _NOT_EXISTS, _HIDDEN),
    )
    assert _changed(pg.written(governed, _TABLES).after["public.orders"]) == _US
