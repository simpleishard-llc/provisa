# Copyright (c) 2026 Kenneth Stott
# Canary: b6635114-190a-47d4-9acb-f85253b0614a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913: a computed join side (``JoinMeta.source_expr``/``target_expr``) is an expression tree
whose columns name their table by the alias hole, filled per use; never a ``{alias}`` text
formatted and parsed. Each tree is the one the reader built from the text it replaces, so the
emitted SQL is unchanged."""

# Requirements: REQ-913

from __future__ import annotations

import sqlglot
import sqlglot.expressions as exp

from provisa.compiler.context import _domain_table, query_name_case
from provisa.compiler.sql_nodes import empty_json_list, str_value
from provisa.compiler.sql_types import (
    fill_alias,
    hole_column,
    json_key_side,
    reads_alias,
)


def _read(text: str) -> exp.Expr:
    return sqlglot.parse_one(text, read="postgres")


def test_a_filled_side_is_the_tree_its_text_read_as():
    names = {3: "sales.orders", 1: "o'brien"}
    cases = [
        (
            _domain_table(),
            'CONCAT({a}."domain_id", \'.\', {a}."table_name")',
        ),
        (
            exp.Tuple(expressions=[hole_column("domain_id"), query_name_case(names)]),
            "({a}.\"domain_id\", CASE {a}.\"id\" WHEN 1 THEN VARCHAR 'o''brien' "
            "WHEN 3 THEN VARCHAR 'sales.orders' END)",
        ),
        (query_name_case({}), "CAST(NULL AS VARCHAR)"),
        (
            exp.Tuple(expressions=[str_value("sales"), str_value("orders")]),
            "(VARCHAR 'sales', VARCHAR 'orders')",
        ),
        (json_key_side("doc", "code"), "JSON_EXTRACT_SCALAR({a}.\"doc\", '$.code')"),
    ]
    for side, text in cases:
        assert fill_alias(side, "t0") == _read(text.replace("{a}", '"t0"'))
        assert fill_alias(side, "t0", quoted=False) == _read(text.replace("{a}", "t0"))


def test_each_hole_gets_its_own_identifier_and_the_side_is_untouched():
    side = _domain_table()
    filled = fill_alias(side, "r")
    tables = [column.args["table"] for column in filled.find_all(exp.Column)]
    assert len(tables) == 2
    assert tables[0] is not tables[1]
    assert all(t.parent is c for t, c in zip(tables, filled.find_all(exp.Column)))
    # The side a JoinMeta holds keeps its holes for the next use.
    assert reads_alias(side)
    assert fill_alias(side, "s").sql(dialect="postgres") == (
        'CONCAT("s"."domain_id", \'.\', "s"."table_name")'
    )


def test_a_side_reading_no_column_is_a_constant():
    assert not reads_alias(exp.Tuple(expressions=[str_value("d"), str_value("t")]))
    assert reads_alias(hole_column("x"))


def test_a_string_value_is_built_without_the_tokenizer(monkeypatch):
    """REQ-1877: every role's context names every table as a string value, so a type read from its
    name was tokenized once per table, twice per context, while requests were served."""
    from sqlglot.tokens import Tokenizer

    read = (_read("VARCHAR 'sales'"), _read("CAST('[]' AS JSON)"))

    def refused(self, sql):  # type: ignore[no-untyped-def]
        raise AssertionError(f"tokenized {sql!r}")

    monkeypatch.setattr(Tokenizer, "tokenize", refused)
    assert (str_value("sales"), empty_json_list()) == read
    query_name_case({1: "sales.orders", 2: "sales.returns"})
    query_name_case({})
