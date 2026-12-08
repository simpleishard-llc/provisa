# Copyright (c) 2026 Kenneth Stott
# Canary: 4e9b2c71-0d3a-4f86-a5b1-7c2e8d6f1a93
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Column visibility over a union of one arm per label reads the statement once (REQ-039,
REQ-349, REQ-748).

A Cypher ``MATCH (n)`` is an outer SELECT over a derived table holding one UNION ALL arm per
label, each arm a SELECT over its table's governed relation. A name an arm's own relations do not
provide is resolved in the enclosing SELECT, the outer one. That lookup read the whole statement
under the outer SELECT (its relations, its FROM's tables) for each such name, so the judging was
quadratic in the labels: the release 517 live server's ``MATCH (n) WHERE n.id = 'test' RETURN n``
over its ~290 tables spent the 30 s client timeout validating (integration run 48073249299,
tests/integration/test_security_integration_extra.py::TestReq748TenantIdInjection).
"""

# Requirements: REQ-039, REQ-349, REQ-748

from __future__ import annotations

import sqlglot
import sqlglot.expressions as exp

from provisa.compiler.sql_validator import _check_column_visibility
from provisa.compiler.stage2 import GovernanceContext


def _gov(arms: int) -> GovernanceContext:
    table_map: dict[str, int] = {}
    all_columns: dict[int, list[tuple[str, str]]] = {}
    visible: dict[int, frozenset[str] | None] = {}
    for i in range(arms):
        table_map[f"s.t{i}"] = i
        all_columns[i] = [("id", "integer"), ("c", "text")]
        visible[i] = frozenset({"id", "c"})
    return GovernanceContext(visible_columns=visible, table_map=table_map, all_columns=all_columns)


def _match_any(arms: int) -> str:
    """The shape of MATCH (n) WHERE n.id = ... RETURN n: each arm reads its table through a
    derived relation and names ``__id``, which only the union's own output gives."""
    union = " UNION ALL ".join(
        f"SELECT 'L{i}' AS __label, w.c AS __id, __id AS id "
        f"FROM (SELECT t.id AS id, t.c AS c FROM s.t{i} AS t) AS w"
        for i in range(arms)
    )
    return f"SELECT n.__label FROM ({union}) AS n WHERE n.id = 'test'"


def _nodes_read(arms: int, monkeypatch) -> int:
    tree = sqlglot.parse_one(_match_any(arms), read="postgres")
    read = [0]
    original = exp.Expression.iter_expressions

    def counted(self, reverse=False):
        read[0] += 1
        return original(self, reverse)

    monkeypatch.setattr(exp.Expression, "iter_expressions", counted)
    try:
        violations = _check_column_visibility(tree, _gov(arms))
    finally:
        monkeypatch.setattr(exp.Expression, "iter_expressions", original)
    assert [v.message for v in violations if v.code == "V003"] == []
    return read[0]


def test_judging_a_union_of_arms_is_linear_in_the_arms(monkeypatch):
    """Four times the arms reads about four times the nodes (a quadratic read, sixteen): each
    name an arm resolves in the outer SELECT reads that SELECT's own relations, not every arm
    below it again."""
    small = _nodes_read(20, monkeypatch)
    large = _nodes_read(80, monkeypatch)
    assert large <= 6 * small, (small, large)


def test_an_outer_name_is_still_resolved_and_a_hidden_one_still_refused():
    """The walk that stops at each nested SELECT resolves what the whole-statement read did: the
    union's output name is provided to its arms, and an arm's hidden column is still refused."""
    gov = _gov(3)
    gov.visible_columns[1] = frozenset({"id"})
    tree = sqlglot.parse_one(_match_any(3), read="postgres")
    refused = [v.message for v in _check_column_visibility(tree, gov) if v.code == "V003"]
    assert refused == ["Column t.c is not visible to this role"], refused
