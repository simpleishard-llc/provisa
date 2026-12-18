# Copyright (c) 2026 Kenneth Stott
# Canary: 0c5e7d41-8a2b-4f19-b3d6-5e1a9c7f2b84
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A registered table named in SQL by its field name -- the domain-prefixed ``sa__orders`` a
domain_prefix schema exposes, which the validator admits as naming the table -- is that table:
governance resolves it to the table, and the physical rewrite lowers it to the table's relation.
Before, the name was admitted but neither resolved nor lowered: the statement was read
ungoverned under ``sa__orders`` wherever its route found a relation of that name, and refused by
an engine that had none ("Schema 'org_…' does not exist")."""

# Requirements: REQ-641

from __future__ import annotations

from provisa.compiler.rls import RLSContext
from provisa.compiler.sql_gen import CompilationContext, TableMeta
from tests.sql_text import normalize_table_refs
from provisa.compiler.stage2 import build_governance_context

_ORDERS, _CUSTOMERS = 1, 2


def _meta(table_id: int, field_name: str, table_name: str) -> TableMeta:
    return TableMeta(
        table_id=table_id,
        field_name=field_name,
        type_name=table_name.title(),
        source_id="sales-pg",
        catalog_name="sales_pg",
        schema_name="public",
        table_name=table_name,
        domain_id="sales-analytics",
    )


def _context() -> CompilationContext:
    ctx = CompilationContext()
    ctx.tables = {
        "sa__orders": _meta(_ORDERS, "sa__orders", "orders"),
        "sa__customers": _meta(_CUSTOMERS, "sa__customers", "customers"),
    }
    return ctx


def _tables() -> list[dict]:
    return [
        {
            "id": table_id,
            "source_id": "sales-pg",
            "domain_id": "sales-analytics",
            "schema_name": "public",
            "table_name": name,
            "columns": [{"column_name": "id", "data_type": "integer", "visible_to": ["analyst"]}],
        }
        for table_id, name in ((_ORDERS, "orders"), (_CUSTOMERS, "customers"))
    ]


def test_governance_resolves_a_field_name_to_its_table() -> None:
    role = {"id": "analyst", "domain_access": ["*"], "capabilities": ["query_development"]}
    gov = build_governance_context("analyst", RLSContext.empty(), {}, _context(), _tables(), role)
    assert gov.table_map["sa__orders"] == _ORDERS
    assert gov.table_map["sa__customers"] == _CUSTOMERS


def test_the_physical_rewrite_lowers_a_field_name_to_its_table() -> None:
    lowered = normalize_table_refs(
        "SELECT o.id FROM sa__orders o JOIN sa__customers c ON o.id = c.id", _context()
    )
    assert '"public"."orders" AS "o"' in lowered
    assert '"public"."customers" AS "c"' in lowered


def test_a_name_reads_the_table_governance_reads_it_as() -> None:
    # REQ-1366: a table whose physical name is another's field name does not take that name.
    # Governance reads the bare field name as the field's table, so the lowering reads that same
    # table; the other is reached by its qualified physical name, never as governance's table.
    ctx = _context()
    ctx.tables["sa__orders_t"] = _meta(3, "sa__orders_t", "sa__orders")
    tables = [*_tables(), {**_tables()[0], "id": 3, "table_name": "sa__orders"}]
    role = {"id": "analyst", "domain_access": ["*"], "capabilities": ["query_development"]}
    gov = build_governance_context("analyst", RLSContext.empty(), {}, ctx, tables, role)
    assert gov.table_map["sa__orders"] == _ORDERS
    bare = normalize_table_refs("SELECT id FROM sa__orders", ctx)
    assert '"public"."orders" AS "sa__orders"' in bare
    assert bare.count('"sa__orders"') == 1
    assert gov.table_map["public.sa__orders"] == 3
    qualified = normalize_table_refs("SELECT id FROM public.sa__orders", ctx)
    assert '"public"."sa__orders"' in qualified
