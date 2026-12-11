# Copyright (c) 2026 Kenneth Stott
# Canary: 3e8b1f62-7c4d-4a95-b0e2-6d9f1a73c845
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Unit: a where value that names a column's value rather than being it.

A source enum's column is filtered by the enum's GraphQL values, each the name of a label
(``SAD`` for ``sad``): the statement compares the label, whether the value is written in the
query or given as a variable. A money column is declared a Float, its amount: the statement
compares money with money, as PostgreSQL has no money = double precision (REQ-2171)."""

# Requirements: REQ-221, REQ-2171

from __future__ import annotations

import pytest

from provisa.compiler.context import build_context
from provisa.compiler.enum_detect import build_enum_types
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.parser import parse_query
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.compiler.sql_gen import compile_query
from provisa.transpiler.transpile import transpile
from tests.sql_text import rewrite_semantic_to_physical

ROLE = {"id": "clerk", "capabilities": ["query_development"], "domain_access": ["*"]}
_COLUMNS = [
    ("id", "integer", None),
    ("c_money", "numeric(21,4)", "money"),
    ("c_enum", "bench_mood", None),
]


@pytest.fixture(scope="module")
def model():
    table = {
        "id": 1,
        "source_id": "pg",
        "domain_id": "shop",
        "schema_name": "public",
        "table_name": "items",
        "gql_naming_convention": None,
        "columns": [
            {"column_name": name, "visible_to": ["clerk"], "subtype": subtype}
            for name, _, subtype in _COLUMNS
        ],
        "write_ops": [],
        "write_returns_rows": False,
        "write_refused_forms": [],
    }
    si = SchemaInput(
        tables=[table],
        relationships=[],
        column_types={
            1: [
                ColumnMetadata(column_name=n, data_type=t, is_nullable=True, subtype=s)
                for n, t, s in _COLUMNS
            ]
        },
        naming_rules=[],
        role=ROLE,
        domains=[{"id": "shop", "description": "Shop"}],
        source_types={"pg": "postgresql"},
        enum_types=build_enum_types({"bench_mood": ["sad", "a,b"]}),
    )
    return generate_schema(si), build_context(si), si.enum_types["bench_mood"].name


def _compiled(model, text: str, variables: dict | None = None):
    schema, ctx, _ = model
    (compiled,) = compile_query(parse_query(schema, text, variables, ctx=ctx), ctx, variables)
    return compiled


def test_an_enum_value_written_in_the_query_compares_its_label(model):
    compiled = _compiled(model, "{ items(where: {cEnum: {eq: A_B}}) { id } }")
    assert compiled.params == ["a,b"]


def test_an_enum_value_given_as_a_variable_compares_its_label(model):
    enum = model[2]
    text = f"query($v: {enum}, $w: [{enum}!]) {{ items(where: {{cEnum: {{eq: $v, in: $w}}}}) {{ id }} }}"
    compiled = _compiled(model, text, {"v": "SAD", "w": ["SAD", "A_B"]})
    assert compiled.params == ["sad", "sad", "a,b"]


def test_an_enum_value_already_coerced_to_its_label_is_kept(model):
    """The REST surface hands its filter over coerced (_query_helpers.request_variables)."""
    enum = model[2]
    text = f"query($v: {enum}) {{ items(where: {{cEnum: {{eq: $v}}}}) {{ id }} }}"
    assert _compiled(model, text, {"v": "a,b"}).params == ["a,b"]


def test_a_value_naming_no_label_is_refused(model):
    enum = model[2]
    text = f"query($v: {enum}) {{ items(where: {{cEnum: {{eq: $v}}}}) {{ id }} }}"
    with pytest.raises(ValueError, match="no value of the enum"):
        _compiled(model, text, {"v": "HAPPY"})


def test_a_money_amount_compares_as_money(model):
    text = "query($v: Float, $w: [Float!]) { items(where: {cMoney: {eq: $v, in: $w}}) { id } }"
    compiled = _compiled(model, text, {"v": 1234.56, "w": [1.5, 2]})
    assert compiled.params == []
    pg = transpile(
        rewrite_semantic_to_physical(compiled.sql, model[1]), "postgres", generated=False
    )
    assert "= CAST('1234.56' AS MONEY)" in pg
    assert "IN (CAST('1.5' AS MONEY), CAST('2' AS MONEY))" in pg
