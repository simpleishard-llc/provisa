# Copyright (c) 2026 Kenneth Stott
# Canary: d2979522-e475-44bf-baac-316c4ea81b92
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A metric names the semantic table its expression reads, never the ontology's Class table that
takes the same name.

A table grounded in a Class term (``class_term: echo``) gives the ontology a Class table named
after the term (``echo``): the same name as the table it is bound to. The metrics block was keyed
by table name alone, so a metric over ``echo.line_id`` was laid on the Class table too, whose
columns are its Class's properties: the build raised "metric 'echo_count': column 'line_id' is not
a column of table 'echo'" and the server did not start. That stopped the sonnets and insider demo
bundles (demo-bundles run 50487711736), and every packaging run since refused their stale bundles
(Build Provisa Packages run 49401396258)."""

# Requirements: REQ-1319, REQ-2163

from __future__ import annotations

import pytest

from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.ontology_classes import class_tables
from provisa.compiler.schema_gen import SchemaInput, generate_schema

pytestmark = pytest.mark.unit

_ECHO = 1
_ECHO_TERM = 70
_ROLE = {
    "id": "admin",
    "capabilities": ["query_development", "glossary_read"],
    "domain_access": ["*", "ontology"],
}
_METRIC = {
    "name": "echo_count",
    "expression": "COUNT(echo.line_id)",
    "datatype": "bigint",
    "visible_to": ["admin"],
}


def _col(name: str, data_type: str = "integer") -> dict:
    return {"column_name": name, "data_type": data_type, "visible_to": ["admin"]}


def _input() -> SchemaInput:
    echo = {
        "id": _ECHO,
        "source_id": "pg",
        "domain_id": "sonnets",
        "schema_name": "sonnets",
        "table_name": "echo",
        "columns": [_col("line_id"), _col("echo_line_id"), _col("score", "double")],
        "enable_aggregates": True,
        "write_ops": [],
        "write_returns_rows": False,
        "write_refused_forms": [],
    }
    rows, refused = class_tables([echo], {_ECHO: _ECHO_TERM}, {_ECHO_TERM: "echo"}, [])
    assert not refused and [r["table_name"] for r in rows] == ["echo"]
    klass = {**rows[0], "write_ops": [], "write_returns_rows": False, "write_refused_forms": []}
    tables = [echo, klass]
    return SchemaInput(
        tables=tables,
        relationships=[],
        column_types={
            t["id"]: [
                ColumnMetadata(
                    column_name=c["column_name"], data_type=c["data_type"], is_nullable=True
                )
                for c in t["columns"]
            ]
            for t in tables
        },
        naming_rules=[],
        role=_ROLE,
        domains=[{"id": "sonnets"}, {"id": "ontology"}],
        source_types={"pg": "postgresql"},
        metrics=[_METRIC],
    )


def test_a_metric_is_compiled_for_its_table_not_the_class_table_of_the_same_name():
    ctx = build_context(_input())
    assert (_ECHO, "echo_count") in ctx.metric_exprs
    assert [key for key in ctx.metric_exprs if key[1] == "echo_count"] == [(_ECHO, "echo_count")]


def test_the_schema_builds_with_the_metric_on_its_table():
    schema = generate_schema(_input())
    assert schema.query_type is not None
