# Copyright (c) 2026 Kenneth Stott
# Canary: 7c1f0b8e-2d64-4a39-9e57-b3a8d1c6f024
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2131: a call in a view is matched by its signature, and PostgreSQL has no
``round(double precision, integer)``: a shipped view rounds a double to n digits as a numeric."""

# Requirements: REQ-2131

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from sqlglot import exp, parse_one
from sqlglot.optimizer.annotate_types import annotate_types
from sqlglot.optimizer.qualify import qualify

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
_DOUBLES = (exp.DataType.Type.DOUBLE, exp.DataType.Type.FLOAT)


def _views(config: dict) -> dict[str, str]:
    views = {v["id"]: v["sql"] for v in config.get("views") or []}
    views |= {t["table"]: t["view_sql"] for t in config.get("tables") or [] if t.get("view_sql")}
    return {name: sql for name, sql in views.items() if "round(" in sql.lower()}


def _schema(config: dict) -> dict[str, dict[str, dict[str, str]]]:
    """Each table and view (read as ``view_<id>``) by its domain, with its columns' declared types."""
    schema: dict[str, dict[str, dict[str, str]]] = {}
    held = [(t.get("alias") or t["table"], t) for t in config.get("tables") or []]
    held += [(f"view_{v['id']}", v) for v in config.get("views") or []]
    for name, table in held:
        columns = {c["name"]: c.get("data_type") or "unknown" for c in table.get("columns") or []}
        if columns:
            schema.setdefault(table["domain_id"], {})[name] = columns
    return schema


def _is_double(value: exp.Expression) -> bool:
    """Whether PostgreSQL computes ``value`` in double precision: a double column or cast is in it,
    outside a cast to another type. (sqlglot also types a decimal literal and a numeric's average
    as doubles, which PostgreSQL holds as numerics.)"""
    if isinstance(value, (exp.Cast, exp.Column)):
        return value.is_type(*_DOUBLES)
    return any(_is_double(child) for child in value.iter_expressions())


def _doubles_rounded(sql: str, schema: dict) -> list[str]:
    tree = qualify(
        parse_one(sql, read="postgres"),
        schema=schema,
        dialect="postgres",
        validate_qualify_columns=False,
    )
    return [
        call.sql(dialect="postgres")
        for call in annotate_types(tree, schema=schema, dialect="postgres").find_all(exp.Round)
        if call.args.get("decimals") is not None and _is_double(call.this)
    ]


_CONFIGS = {
    path: yaml.safe_load(path.read_text())
    for path in [
        REPO / "config/provisa-install.yaml",
        *sorted((REPO / "demo/named").glob("*/config.yaml")),
    ]
}
_ROUNDING = [(path, name) for path, config in _CONFIGS.items() for name in _views(config)]


@pytest.mark.parametrize(
    "path, name", _ROUNDING, ids=[f"{p.parent.name}-{name}" for p, name in _ROUNDING]
)
def test_a_shipped_view_rounds_no_double_to_digits(path, name):
    config = _CONFIGS[path]
    assert _doubles_rounded(_views(config)[name], _schema(config)) == []


def test_a_double_rounded_to_digits_is_found():
    schema = {"d": {"t": {"x": "double", "n": "decimal"}}}
    assert _doubles_rounded('SELECT ROUND(t.x * t.n, 2) AS r FROM "d"."t" AS t', schema)
    assert not _doubles_rounded(
        "SELECT ROUND(100.0 * AVG(t.n), 2), ROUND(t.x), ROUND(CAST(t.x AS NUMERIC(38, 10)), 2) "
        'FROM "d"."t" AS t',
        schema,
    )
