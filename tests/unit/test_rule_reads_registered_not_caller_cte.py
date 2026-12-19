# Copyright (c) 2026 SimpleIsHard LLC
# Canary: fafd4bfc-94ad-48ce-bdec-9a7b90a44a98
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A row rule's tables are the registered tables, never a relation the caller's statement defines.

A rule that names a table by its bare name (``FROM allowed``) reads the registered table, not a
CTE of the same name the caller leads the statement with: on a read, an UPDATE and a DELETE,
aliased or not, and a write inside a CTE. Each governed statement is run on PostgreSQL and on
DuckDB; the rule admits the 'eu' orders (0, 1 and 2), and the caller's CTE would admit the 'us'
order (3).
"""

# Requirements: REQ-039, REQ-2188

from __future__ import annotations

from typing import Any

import duckdb
import pytest

from provisa.compiler.stage2 import GovernanceContext
from provisa.transpiler import transpile
from tests.governed_pg import governed_database
from tests.rules import rule_of
from tests.sql_text import apply_governance

_ORDERS, _ALLOWED = 1, 2
_RULE = "EXISTS (SELECT 1 FROM allowed WHERE allowed.region = orders.region)"
_CTE = "WITH allowed AS (SELECT 'us' AS region, 't' AS team) "
_ADMITTED = [0, 1, 2]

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


def _gov(right: str) -> GovernanceContext:
    """A role whose ``right`` (R, U or D) rule on orders is :data:`_RULE`."""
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
    gov.rls_rules = {_ORDERS: rule_of(_RULE)} if right == "R" else {}
    gov.write_rules = {
        "update": {_ORDERS: rule_of(_RULE)} if right == "U" else {},
        "delete": {_ORDERS: rule_of(_RULE)} if right == "D" else {},
    }
    gov.write_ops = {_ORDERS: frozenset({"insert", "update", "delete"})}
    gov.write_returns_rows = {_ORDERS: True}
    gov.write_refused_forms = {_ORDERS: frozenset()}
    return gov


@pytest.fixture(scope="module")
def pg(embedded_postgres):
    return governed_database(embedded_postgres, "test_rule_reads_registered_not_caller_cte")


def _duckdb_text(governed: str) -> str:
    return transpile.written(transpile.duckdb_lowered(governed, generated=False), "duckdb")


_READS = [
    _CTE + "SELECT id FROM public.orders",
    _CTE + "SELECT o.id FROM public.orders AS o",
]


@pytest.mark.parametrize("sql", _READS)
def test_a_read_rule_reads_the_registered_table_on_postgres(pg, sql):
    governed = apply_governance(sql, _gov("R"))
    assert sorted(r[0] for r in pg.answer(governed, _TABLES)) == _ADMITTED


@pytest.mark.parametrize("sql", _READS)
def test_a_read_rule_reads_the_registered_table_on_duckdb(sql):
    governed = apply_governance(sql, _gov("R"))
    with duckdb.connect() as con:
        for statement in _DUCKDB:
            con.execute(statement)
        assert sorted(r[0] for r in con.execute(_duckdb_text(governed)).fetchall()) == _ADMITTED


_WRITES = [
    ("D", _CTE + "DELETE FROM public.orders"),
    ("D", _CTE + "DELETE FROM public.orders AS o"),
    ("D", _CTE + "DELETE FROM orders"),
    ("U", _CTE + "UPDATE public.orders SET region = 'x'"),
    ("U", _CTE + "UPDATE public.orders AS o SET region = 'x'"),
    ("U", _CTE + "UPDATE orders SET region = 'x'"),
]


def _changed(after: list[tuple]) -> list[int]:
    before = {(r["id"], r["region"]) for r in _TABLES["public.orders"]}
    return sorted({row[0] for row in before - set(after)})


@pytest.mark.parametrize(("right", "sql"), _WRITES)
def test_a_write_rule_reads_the_registered_table_on_postgres(pg, right, sql):
    governed = apply_governance(sql, _gov(right))
    assert _changed(pg.written(governed, _TABLES).after["public.orders"]) == _ADMITTED


@pytest.mark.parametrize(("right", "sql"), _WRITES)
def test_a_write_rule_reads_the_registered_table_on_duckdb(right, sql):
    governed = apply_governance(sql, _gov(right))
    with duckdb.connect() as con:
        for statement in _DUCKDB:
            con.execute(statement)
        con.execute(_duckdb_text(governed))
        after = con.execute("SELECT id, region FROM public.orders").fetchall()
    assert _changed(after) == _ADMITTED


def test_a_delete_inside_a_cte_reads_the_registered_table_on_postgres(pg):
    governed = apply_governance(
        "WITH allowed AS (SELECT 'us' AS region, 't' AS team), "
        "w AS (DELETE FROM public.orders RETURNING id) SELECT id FROM w",
        _gov("D"),
    )
    assert _changed(pg.written(governed, _TABLES).after["public.orders"]) == _ADMITTED
