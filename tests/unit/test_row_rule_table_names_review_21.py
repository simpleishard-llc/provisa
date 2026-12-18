# Copyright (c) 2026 Kenneth Stott
# Canary: 261a2608-8302-4135-acc5-c157a847ff00
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A bare name governance reads as one table is lowered to that table on every route (REQ-1366).

Table 1 (domain ``fin``, served as ``a_orders``) is stored at ``sales.orders``. Table 2 (domain
``sales``, field ``sales__orders``, served as ``order_history``) is stored at
``public.order_hist``, and carries a row rule. ``sales.orders`` is table 1's physical name and
table 2's domain-qualified field name. A statement reading ``a_orders`` reads table 1: lowered to
schema-only ``"sales"."orders"``, the DIRECT route's rename (sql_rewrite._semantic_to_physical)
takes that as table 2's field name and reads ``public.order_hist`` -- table 2's rows, without
table 2's row rule."""

# Requirements: REQ-1366, REQ-641

from __future__ import annotations

import pytest
import sqlglot

import provisa.api.app as app_mod
from provisa.compiler.rls import RLSContext, as_rule
from provisa.compiler.sql_gen import CompilationContext, TableMeta
from provisa.compiler.sql_rewrite import lowered_to_catalog_physical, lowered_to_physical
from provisa.pgwire import _pipeline
from tests.unit.test_governed_sql_engine_internals import _state

_A = TableMeta(
    table_id=1,
    field_name="fin__a_orders",
    type_name="AOrders",
    source_id="pg",
    catalog_name="pg",
    schema_name="sales",
    table_name="orders",
    domain_id="fin",
)
_Z = TableMeta(
    table_id=2,
    field_name="sales__orders",
    type_name="Orders",
    source_id="pg",
    catalog_name="pg",
    schema_name="public",
    table_name="order_hist",
    domain_id="sales",
    display_name="order_history",
)


def _ctx() -> CompilationContext:
    ctx = CompilationContext()
    ctx.tables = {"a": _A, "z": _Z}
    ctx.joins = {}
    return ctx


@pytest.mark.parametrize("lower", [lowered_to_physical, lowered_to_catalog_physical])
def test_a_bare_name_is_lowered_to_its_own_table(lower):
    """``a_orders`` is table 1 on both lowerings: never table 2's ``public.order_hist``."""
    lowered = lower(sqlglot.parse_one("SELECT id FROM a_orders", read="postgres"), _ctx())
    sql = lowered.sql(dialect="postgres")
    assert '"sales"."orders"' in sql, sql
    assert "order_hist" not in sql, sql


def _served():
    state = _state(["*"])
    state.contexts["analyst"].tables = {"a": _A, "z": _Z}

    def row(table_id: int, schema: str, table: str, domain: str) -> dict:
        return {
            "id": table_id,
            "source_id": "pg",
            "schema_name": schema,
            "table_name": table,
            "domain_id": domain,
            "columns": [{"column_name": "id", "data_type": "integer", "visible_to": ["analyst"]}],
        }

    state.tables = [row(1, "sales", "orders", "fin"), row(2, "public", "order_hist", "sales")]
    state.roles["analyst"]["capabilities"] = ["full_results", "ignore_relationships"]
    state.rls_contexts["analyst"] = RLSContext(rules={2: as_rule("id < 0")})
    return state


@pytest.mark.asyncio
async def test_a_governed_bare_name_never_reads_another_tables_rows(monkeypatch):
    """Governed, ``a_orders`` reads table 1 on the DIRECT route: never table 2's relation, whose
    row rule the statement does not carry."""
    monkeypatch.setattr(app_mod, "state", _served(), raising=False)
    governed = await _pipeline.govern_statement("SELECT id FROM a_orders", "analyst")
    sql = lowered_to_physical(governed.tree.copy(), governed.ctx).sql(dialect="postgres")
    assert '"sales"."orders"' in sql, sql
    assert "order_hist" not in sql, sql
