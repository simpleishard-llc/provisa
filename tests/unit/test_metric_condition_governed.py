# Copyright (c) 2026 Kenneth Stott
# Canary: 3c9e51a7-6d02-4b8f-9e1a-7f42c0d8b5e3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2462: row rules and masks apply to a metric read exactly as without its condition in the
WHERE. The expanded metric is governed, lowered to its physical table and run on DuckDB with the
added condition and without it: a mask on the condition's column, a row rule and a hidden column
give the same value, the same refusal."""

# Requirements: REQ-2462, REQ-039, REQ-040

from __future__ import annotations

import duckdb
import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.compiler import sql_rewrite
from provisa.compiler.metric_expand import expand_metric_query
from provisa.compiler.metric_where import METRIC_CONDITION
from provisa.compiler.rls import read_rule
from provisa.compiler.sql_types import CompilationContext, TableMeta
from provisa.compiler.stage2 import GovernanceContext, governed_tree
from provisa.core.models import Metric
from provisa.security.masking import MaskingRule, MaskType
from provisa.transpiler import transpile

_ORDERS = 1
_COLUMNS = [("id", "integer"), ("amount", "double"), ("region", "varchar"), ("status", "varchar")]
_DATA = """
CREATE SCHEMA fx;
CREATE TABLE fx.orders(id INT, amount DOUBLE, region VARCHAR, status VARCHAR);
INSERT INTO fx.orders VALUES (1, 100, 'east', 'paid'), (2, 200, 'east', 'pending'),
  (3, 50, 'west', 'pending'), (4, 75, 'east', NULL), (5, 25, 'north', 'paid');
"""
_METRICS = {
    "paid_total": Metric(
        name="paid_total",
        expression="SUM(CASE WHEN orders.status = 'paid' THEN orders.amount END)",
    )
}
_TABLES = {"orders": {"id": _ORDERS, "columns": [name for name, _ in _COLUMNS]}}


def _ctx() -> CompilationContext:
    ctx = CompilationContext()
    ctx.tables = {
        "orders": TableMeta(
            table_id=_ORDERS,
            field_name="orders",
            type_name="Orders",
            source_id="fx",
            catalog_name="fx",
            schema_name="fx",
            table_name="orders",
            domain_id="fx",
        )
    }
    return ctx


def _gov(kind: str) -> GovernanceContext:
    gov = GovernanceContext(
        table_map={"orders": _ORDERS, "fx.orders": _ORDERS},
        all_columns={_ORDERS: list(_COLUMNS)},
        visible_columns={_ORDERS: None},
    )
    if kind == "mask":
        rule = MaskingRule(mask_type=MaskType.constant, value="***")
        gov.masking_rules = {(_ORDERS, "status"): (rule, "varchar")}
    elif kind == "rule":
        gov.rls_rules = {_ORDERS: read_rule("region = 'east'")}
    elif kind == "hidden":
        gov.visible_columns[_ORDERS] = frozenset({"id", "amount", "region"})
    return gov


def _expanded() -> tuple[exp.Select, exp.Select]:
    """The metric read with its condition in the WHERE, and the same read without it."""
    out = expand_metric_query(
        sqlglot.parse_one("SELECT value FROM metrics.paid_total", read="postgres"),
        _METRICS,
        _TABLES,
        [],
    )
    assert isinstance(out, exp.Select)
    where = out.args["where"]
    assert where.this.meta.get(METRIC_CONDITION)
    without = out.copy()
    without.set("where", None)
    return out, without


def _run(tree: exp.Select, gov: GovernanceContext) -> list[tuple]:
    physical = sql_rewrite.lowered_to_physical(governed_tree(tree.copy(), gov), _ctx())
    text = transpile.written(transpile.duckdb_lowered(physical, generated=False), "duckdb")
    with duckdb.connect() as con:
        con.execute(_DATA)
        return con.execute(text).fetchall()


@pytest.mark.parametrize(("kind", "value"), [("", 125.0), ("mask", None), ("rule", 100.0)])
def test_rules_and_masks_give_the_same_value(kind: str, value: float | None):
    added, without = _expanded()
    assert _run(added, _gov(kind)) == _run(without, _gov(kind)) == [(value,)]


def test_a_hidden_condition_column_is_refused_either_way():
    added, without = _expanded()
    for tree in (added, without):
        with pytest.raises(PermissionError, match="V003"):
            _run(tree, _gov("hidden"))
