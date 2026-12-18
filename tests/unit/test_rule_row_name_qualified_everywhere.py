# Copyright (c) 2026 SimpleIsHard LLC
# Canary: faa178d5-cd0f-45e8-80ab-6d3c87bb54bf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A bare name inside a row rule's subquery that the rule's guard judged the row's is read of the
row's relation on every route: ``rls.qualified_filter`` qualifies it with the alias the rule is
applied under -- the row's read, a change log's version, a member flag over either, a faked
projection, a write (REQ-039, REQ-263, REQ-1942). Left bare, the engine reads it of the nearest
relation holding the name, the client's own where the row's relation lacks it. Where a relation of
the rule goes by that alias itself, the row cannot be named there, and the rule is refused."""

# Requirements: REQ-039, REQ-263, REQ-1942

from __future__ import annotations

import pytest
from sqlglot import exp

from provisa.compiler.governed_relation import SOURCE_NAME
from provisa.compiler.rls import RuleNameUnanswered, qualified_filter, read_rule, row_names
from provisa.core.env_changes import LOG_ROW

_ROW = ["id", "FareAmt"]
_STORED = {"cells": {"id", "fare"}}
_RULE = 'id IN (SELECT d.id FROM s.cells d WHERE d.fare = "FareAmt")'


def _columns_of(table: exp.Table) -> set[str] | None:
    return _STORED.get(table.name)


def _applied(rule: str, alias: str) -> exp.Expr:
    return qualified_filter(
        read_rule(rule), alias, None, frozenset(), _columns_of, row_names(_ROW, {})
    )


@pytest.mark.parametrize("alias", [SOURCE_NAME, LOG_ROW, "t"])
def test_a_row_name_inside_the_rules_subquery_is_qualified_by_the_rows_alias(alias):
    applied = _applied(_RULE, alias)
    inner = [c for c in applied.find_all(exp.Column) if c.name == "FareAmt"]
    assert [c.table for c in inner] == [alias], applied.sql(dialect="postgres")


def test_a_rule_relation_going_by_the_rows_alias_is_refused():
    with pytest.raises(RuleNameUnanswered, match="the name the row is read under"):
        _applied('id IN (SELECT id FROM s.cells d WHERE fare = "FareAmt")', "d")
