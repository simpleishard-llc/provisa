# Copyright (c) 2026 Kenneth Stott
# Canary: a3e81f67-0b2d-4c95-9d14-6c7f5e20b8a1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Governing a statement of nested relationship reads takes steps in proportion to its size."""

# Requirements: REQ-039

from __future__ import annotations

import sqlglot
import sqlglot.expressions as exp
from graphql import parse

from provisa.compiler.rls import RLSContext
from provisa.compiler.sql_gen import compile_query
from provisa.compiler.sql_types import CompilationContext, JoinMeta, TableMeta
from provisa.compiler.stage2 import (
    _get_tables_from_select,
    apply_governance,
    build_governance_context,
)
from tests.steps_taken import counting_calls


def _table(table_id: int, name: str, type_name: str) -> TableMeta:
    return TableMeta(
        table_id=table_id,
        field_name=name,
        type_name=type_name,
        source_id="sales-pg",
        catalog_name="sales_pg",
        schema_name="public",
        table_name=name,
    )


def _join(source: str, target: str, table: TableMeta, cardinality: str) -> JoinMeta:
    return JoinMeta(
        source_column=source,
        target_column=target,
        source_column_type="integer",
        target_column_type="integer",
        target=table,
        cardinality=cardinality,
    )


_ORDERS, _CUSTOMERS = _table(7, "orders", "Orders"), _table(9, "customers", "Customers")
_CTX = CompilationContext(
    tables={"orders": _ORDERS, "customers": _CUSTOMERS},
    joins={
        ("Orders", "customer"): _join("customer_id", "id", _CUSTOMERS, "many-to-one"),
        ("Customers", "bought"): _join("id", "customer_id", _ORDERS, "one-to-many"),
    },
)
_COLUMNS = [{"column_name": name, "visible_to": ["analyst"]} for name in ("id", "customer_id")]
_GOV = build_governance_context(
    "analyst",
    RLSContext.empty(),
    {},
    _CTX,
    [
        {
            "id": table.table_id,
            "source_id": "sales-pg",
            "domain_id": "sales",
            "schema_name": "public",
            "table_name": table.table_name,
            "columns": _COLUMNS,
        }
        for table in (_ORDERS, _CUSTOMERS)
    ],
    {"id": "analyst", "capabilities": [], "domain_access": ["*"]},
)


def _nested(levels: int) -> str:
    if not levels:
        return "id"
    below = _nested(levels - 1)
    return f"a: bought {{ customer {{ {below} }} }} b: bought {{ customer {{ {below} }} }}"


def test_governing_nested_relationships_takes_steps_in_proportion_to_the_statement():
    steps = {}
    for levels in (1, 3, 4):  # the first builds what is built once
        document = parse(f"{{ customers {{ {_nested(levels)} }} }}")
        [compiled] = compile_query(document, _CTX, use_catalog=False)
        tree = sqlglot.parse_one(compiled.sql, read="postgres")
        with counting_calls() as calls:
            apply_governance(tree, _GOV)
        steps[levels] = calls[0]
    assert steps[4] < 3 * steps[3], steps  # 2.1 times the statement


def test_the_tables_of_a_select_are_its_own_and_not_its_subqueries():
    tree = sqlglot.parse_one(
        "SELECT 1 FROM public.orders o JOIN (SELECT * FROM public.customers c1) s ON s.id = o.id "
        "JOIN public.customers c ON c.id IN (SELECT id FROM public.orders o2) "
        "JOIN public.orders o3 ON EXISTS (SELECT 1 FROM public.customers c4)",
        read="postgres",
    )
    assert isinstance(tree, exp.Select)
    found = [(table.alias, tid) for table, tid in _get_tables_from_select(tree, _GOV)]
    assert found == [("o", 7), ("c", 9), ("o3", 7), ("c4", 9)]
