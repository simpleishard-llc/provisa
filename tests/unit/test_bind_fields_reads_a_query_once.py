# Copyright (c) 2026 SimpleIsHard LLC
# Canary: efce788c-cb80-4c8d-b31d-032cde4d79f0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Binding a statement's fields reads each query's output columns once (REQ-039).

Every reference ``alias.c`` asks whether the FROM item ``alias`` has a column ``c``. Where the item
is a CTE, that is the CTE's select list. Read anew for each reference, a wide statement -- a term
graph's walk compiled from Cypher, 67 KB of SQL with hundreds of references to wide CTEs -- spent
most of the 60 s a request may take on governance alone (release 523's e2e)."""

# Requirements: REQ-039

from __future__ import annotations

import sqlglot
import sqlglot.expressions as exp

from provisa.compiler import stage2
from provisa.compiler.stage2 import GovernanceContext, bind_fields


def _statement(width: int, references: int) -> exp.Expr:
    columns = ", ".join(f"id AS c{i}" for i in range(width))
    read = ", ".join(f"w.c{i % width}" for i in range(references))
    return sqlglot.parse_one(
        f"WITH wide AS (SELECT {columns} FROM bank.customer) SELECT {read} FROM wide AS w",
        read="postgres",
    )


def test_a_cte_every_reference_asks_about_is_read_once(monkeypatch) -> None:
    tree = _statement(width=40, references=60)
    body = tree.find(exp.CTE).this  # pyright: ignore[reportOptionalMemberAccess]
    asked: list[int] = []
    read = stage2._output_columns

    def counted(query, output, names_of):
        asked.append(id(query))
        return read(query, output, names_of)

    monkeypatch.setattr(stage2, "_output_columns", counted)
    gov = GovernanceContext(
        visible_columns={1: frozenset({"id"})},
        table_map={"bank.customer": 1},
        all_columns={1: [("id", "integer")]},
    )
    before = tree.sql("postgres")
    bind_fields(tree, gov)
    assert tree.sql("postgres") == before  # nothing here is a field
    assert asked.count(id(body)) == 40  # each of its 40 select items, once


def test_the_columns_are_read_anew_outside_binding() -> None:
    """Outside :func:`bind_fields` nothing is kept: a query read later is read as it is then."""
    tree = _statement(width=2, references=2)
    body = tree.find(exp.CTE).this  # pyright: ignore[reportOptionalMemberAccess]
    assert stage2._query_columns(body, lambda _t: None).has_name("c1")
    body.expressions[1].set("alias", exp.to_identifier("renamed"))
    assert stage2._query_columns(body, lambda _t: None).has_name("c1") is False
