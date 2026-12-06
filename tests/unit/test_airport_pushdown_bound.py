# Copyright (c) 2026 Kenneth Stott
# Canary: 3e8a51c2-7d04-4b9f-a6e1-0c52f9d8b417
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913 / REQ-1120: an airport pushed-down scan is built as a tree and written once, each
DuckDB constant a ``$N`` parameter whose value is bound beside the statement, never written
into its text."""

from __future__ import annotations

import json
from typing import Any

import sqlglot

from provisa.api.airport import pushdown


def _col(i: int) -> dict:
    return {"expression_class": "BOUND_COLUMN_REF", "binding": {"column_index": i}}


def _const(value: Any) -> dict:  # noqa: ANN401 -- any DuckDB constant
    return {"expression_class": "BOUND_CONSTANT", "value": {"is_null": False, "value": value}}


def _cmp(kind: str, left: dict, right: dict) -> dict:
    return {"expression_class": "BOUND_COMPARISON", "type": kind, "left": left, "right": right}


def _scan(filters: list[dict], columns: list[str] | None = None) -> tuple[str, list]:
    return pushdown.scan_statement(
        "sales", "orders", columns, json.dumps({"filters": filters}), ["id", "region"]
    )


def test_a_constant_is_a_parameter_and_its_value_is_bound() -> None:
    sql, values = _scan([_cmp("COMPARE_EQUAL", _col(1), _const("us-east' OR 1=1 --"))])
    assert sql == 'SELECT * FROM "sales"."orders" WHERE "region" = $1'
    assert values == ["us-east' OR 1=1 --"]
    assert "us-east" not in sql


def test_the_statement_reads_back_as_one_tree_with_its_parameters() -> None:
    sql, values = _scan(
        [
            _cmp("COMPARE_GREATERTHAN", _col(0), _const(3)),
            {
                "expression_class": "BOUND_CONJUNCTION",
                "type": "CONJUNCTION_OR",
                "children": [
                    {
                        "expression_class": "BOUND_OPERATOR",
                        "type": "COMPARE_IN",
                        "children": [_col(1), _const("a"), _const("b")],
                    },
                    {
                        "expression_class": "BOUND_OPERATOR",
                        "type": "OPERATOR_IS_NULL",
                        "children": [_col(1)],
                    },
                ],
            },
            {
                "expression_class": "BOUND_BETWEEN",
                "input": _col(0),
                "lower": _const(1),
                "upper": _const(9),
            },
            {
                "expression_class": "BOUND_FUNCTION",
                "name": "~~",
                "children": [_col(1), _const("u%")],
            },
        ],
        columns=["id", "region"],
    )
    assert values == [3, "a", "b", 1, 9, "u%"]
    tree = sqlglot.parse_one(sql, read="postgres")
    numbers = [int(p.this.this) for p in tree.find_all(sqlglot.exp.Parameter)]
    assert sorted(numbers) == [1, 2, 3, 4, 5, 6]
    # Every literal of the statement is a parameter's number: no value is in its text.
    assert all(
        isinstance(lit.parent, sqlglot.exp.Parameter) for lit in tree.find_all(sqlglot.exp.Literal)
    )
    assert [c.name for c in tree.selects] == ["id", "region"]


def test_a_dropped_branch_leaves_no_value_behind() -> None:
    # The arbitrary function cannot be pushed, so its OR is dropped whole, with its constant.
    sql, values = _scan(
        [
            {
                "expression_class": "BOUND_CONJUNCTION",
                "type": "CONJUNCTION_OR",
                "children": [
                    _cmp("COMPARE_EQUAL", _col(1), _const("x")),
                    {"expression_class": "BOUND_FUNCTION", "name": "lower", "children": [_col(1)]},
                ],
            },
            _cmp("COMPARE_EQUAL", _col(0), _const(7)),
        ]
    )
    assert sql == 'SELECT * FROM "sales"."orders" WHERE "id" = $1'
    assert values == [7]


def test_a_null_constant_is_written_as_null_not_bound() -> None:
    sql, values = _scan(
        [
            _cmp(
                "COMPARE_DISTINCT_FROM",
                _col(1),
                {"expression_class": "BOUND_CONSTANT", "value": {"is_null": True}},
            )
        ]
    )
    assert values == []
    assert "NULL" in sql


def test_no_pushdown_reads_every_column() -> None:
    assert pushdown.scan_statement("sales", "orders", None, None, ["id"]) == (
        'SELECT * FROM "sales"."orders"',
        [],
    )
