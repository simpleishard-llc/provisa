# Copyright (c) 2026 Kenneth Stott
# Canary: 63cdcb32-3267-4459-a58c-c029b724d68a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every name a statement reads a table by -- bare, schema-qualified, catalog-qualified, quoted or
in other letters -- is lowered, on the DIRECT route and the catalog route, to the relation of the
table governance read it as, and that relation carries that table's own row rule (REQ-1366).

Each fixture makes one table's physical ``sales.orders`` another table's name:
- ``field``: table 2's domain-qualified field name (``sales.orders``), which the DIRECT route's
  rename keys (sql_rewrite._semantic_to_physical);
- ``semantic``: table 2's semantic name (domain ``sales``, served as ``orders``), which both
  renames key;
- ``catalogs``: table 3 is ``pg2.sales.orders``, in another catalog, and is also served as
  ``sales.orders``; in both orders of the role's tables.

Every table carries the rule ``id < -<its id>``, so a relation read with another table's rule, or
none, is seen."""

# Requirements: REQ-1366, REQ-641

from __future__ import annotations

import pytest
import sqlglot
import sqlglot.expressions as exp

import provisa.api.app as app_mod
from provisa.compiler.rls import RLSContext, as_rule
from provisa.compiler.sql_gen import TableMeta
from provisa.compiler.sql_rewrite import lowered_to_catalog_physical, lowered_to_physical
from provisa.pgwire import _pipeline
from tests.unit.test_governed_sql_engine_internals import _state


def _meta(table_id: int, field: str, catalog: str, schema: str, table: str, domain: str, **kw):
    return TableMeta(
        table_id=table_id,
        field_name=field,
        type_name=f"T{table_id}",
        source_id=catalog,
        catalog_name=catalog,
        schema_name=schema,
        table_name=table,
        domain_id=domain,
        **kw,
    )


_A = _meta(1, "fin__a_orders", "pg", "sales", "orders", "fin")
_FIELD = _meta(2, "sales__orders", "pg", "public", "order_hist", "sales", display_name="history")
_SEMANTIC = _meta(2, "sales__hist", "pg", "public", "order_hist", "sales", display_name="orders")
_CATALOG = _meta(3, "sales__b_orders", "pg2", "sales", "orders", "sales", display_name="orders")

_FIXTURES = {
    "field": [_A, _FIELD],
    "semantic": [_A, _SEMANTIC],
    "catalogs": [_A, _CATALOG],
    "catalogs, other order": [_CATALOG, _A],
}

_STATEMENTS = [
    "SELECT id FROM a_orders",
    "SELECT id FROM A_ORDERS",
    'SELECT id FROM "a_orders"',
    "SELECT id FROM fin__a_orders",
    "SELECT id FROM fin.a_orders",
    "SELECT id FROM orders",
    "SELECT id FROM sales.orders",
    'SELECT id FROM "sales.orders"',
    'SELECT id FROM "Sales"."Orders"',
    "SELECT id FROM SALES.ORDERS",
    "SELECT id FROM pg.sales.orders",
    'SELECT id FROM "pg.sales.orders"',
    "SELECT id FROM pg2.sales.orders",
    "SELECT id FROM public.order_hist",
    "SELECT id FROM history",
    "SELECT id FROM b_orders",
    "SELECT a.id FROM a_orders AS a JOIN orders AS o ON a.id = o.id",
    "SELECT id FROM a_orders WHERE id IN (SELECT id FROM sales.orders)",
]

_LOWERINGS = {"direct": lowered_to_physical, "catalog": lowered_to_catalog_physical}


def _served(metas: list[TableMeta]):
    state = _state(["*"])
    state.contexts["analyst"].tables = {str(m.table_id): m for m in metas}
    state.tables = [
        {
            "id": m.table_id,
            "source_id": m.source_id,
            "schema_name": m.schema_name,
            "table_name": m.table_name,
            "domain_id": m.domain_id,
            "alias": m.display_name,
            "columns": [{"column_name": "id", "data_type": "integer", "visible_to": ["analyst"]}],
        }
        for m in metas
    ]
    state.roles["analyst"]["capabilities"] = ["full_results", "ignore_relationships"]
    state.rls_contexts["analyst"] = RLSContext(
        rules={m.table_id: as_rule(f"id < -{m.table_id}") for m in metas}
    )
    return state


def _reads(sql: str) -> list[tuple[str, str]]:
    """Each relation the lowered statement reads, as written, with the WHERE of its read."""
    reads = []
    for table in sqlglot.parse_one(sql, read="postgres").find_all(exp.Table):
        select = table.find_ancestor(exp.Select)
        where = select.args.get("where") if select is not None else None
        relation = ".".join(part.name for part in table.parts)
        reads.append((relation, where.sql(dialect="postgres") if where is not None else ""))
    return reads


@pytest.mark.asyncio
@pytest.mark.parametrize("route", list(_LOWERINGS))
@pytest.mark.parametrize("fixture", list(_FIXTURES))
async def test_every_name_reads_its_own_table_under_its_own_rule(fixture, route, monkeypatch):
    """Each relation the engine reads is a served table's, held by that table's rule alone: on
    the DIRECT route its ``schema.table``, on the catalog route its ``catalog.schema.table``."""
    metas = _FIXTURES[fixture]
    monkeypatch.setattr(app_mod, "state", _served(metas), raising=False)
    relations = {
        m.table_id: (
            f"{m.schema_name}.{m.table_name}"
            if route == "direct"
            else f"{m.catalog_name}.{m.schema_name}.{m.table_name}"
        )
        for m in metas
    }
    for statement in _STATEMENTS:
        try:
            governed = await _pipeline.govern_statement(statement, "analyst")
        except PermissionError:
            continue  # a name the role's tables do not hold is refused: the other right answer
        sql = _LOWERINGS[route](governed.tree.copy(), governed.ctx).sql(dialect="postgres")
        for relation, where in _reads(sql):
            held = [tid for tid in relations if f"< -{tid}" in where]
            assert len(held) == 1, (statement, sql)
            assert relation == relations[held[0]], (statement, sql)
