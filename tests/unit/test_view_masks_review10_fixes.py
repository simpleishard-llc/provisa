# Copyright (c) 2026 Kenneth Stott
# Canary: 5d2e8a71-3c94-4f06-b1e7-90a4c6d2f817
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2131: every argument of each node type the lineage trace reads is read, by name, or
refused; one sqlglot adds later is refused."""

# Requirements: REQ-2131

from __future__ import annotations

import pytest
from sqlglot import exp

from provisa.mv.transform_view_rules import _READ, untraced_form

pytestmark = pytest.mark.unit

_ARGUMENTS = [(cls, name) for cls in _READ for name in sorted(cls.arg_types)]


@pytest.mark.parametrize(
    "cls, name", _ARGUMENTS, ids=[f"{cls.__name__}.{name}" for cls, name in _ARGUMENTS]
)
def test_an_argument_is_read_or_refused(cls, name):
    refused = untraced_form(cls(**{name: exp.Literal.number(1)})) is not None
    assert refused == (name not in _READ[cls]) or (cls, name) in _BY_VALUE


#: Arguments read by some of their values alone: a Literal is none of them.
_BY_VALUE = {(exp.Join, "method"), (exp.Join, "side"), (exp.Join, "kind")}


@pytest.mark.parametrize("cls", list(_READ), ids=lambda cls: cls.__name__)
def test_an_argument_sqlglot_adds_later_is_refused(cls):
    assert untraced_form(cls(added_later=exp.Literal.number(1))) is not None


@pytest.mark.parametrize("cls", list(_READ), ids=lambda cls: cls.__name__)
def test_what_is_read_is_an_argument_of_the_node(cls):
    assert _READ[cls] <= set(cls.arg_types)


@pytest.mark.parametrize("value", ["SEMI", "ANTI", "STRAIGHT"])
def test_a_join_of_another_kind_is_refused(value):
    assert untraced_form(exp.Join(this=exp.to_table("t"), kind=value)) is not None


@pytest.mark.parametrize("arg, value", [("side", "LEFT"), ("kind", "CROSS"), ("method", "NATURAL")])
def test_a_join_of_a_known_kind_is_read(arg, value):
    assert untraced_form(exp.Join(this=exp.to_table("t"), **{arg: value})) is None


class _LaterQuery(exp.Expression, exp.Query):
    """A query sqlglot does not have."""

    arg_types = {"this": True}


def test_a_query_of_a_kind_the_trace_does_not_read_is_refused():
    assert untraced_form(_LaterQuery(this=exp.to_table("t"))) is not None


_RELATIONS = [
    cls
    for cls in vars(exp).values()
    if isinstance(cls, type) and issubclass(cls, exp.UDTF) and cls not in {exp.UDTF, *_READ}
]


@pytest.mark.parametrize("cls", _RELATIONS, ids=lambda cls: cls.__name__)
def test_a_relation_of_a_kind_the_trace_does_not_read_is_refused(cls):
    """Of sqlglot's relations, those outside ``_READ`` are refused where one is read."""
    from provisa.mv.transform_view_rules import _Lineage
    from tests.unit.test_view_masks_review3_probes import _gov

    relation = cls(this=exp.column("ssn", "e"), alias=exp.TableAlias(this=exp.to_identifier("s")))
    tree = exp.select("x").from_(exp.to_table("fx.emp").as_("e")).join(relation)
    with pytest.raises(PermissionError, match="V003"):
        _Lineage("fx.v", _gov([]), {}, {}, {}).of_query(tree, {}, None)


#: One statement holding each clause of a SELECT the trace reads.
_EVERY_CLAUSE = (
    "WITH c(a) AS (SELECT 1) SELECT DISTINCT ON (e.id) e.id, sum(e.salary) OVER (PARTITION BY "
    "e.id ORDER BY e.id), t.* FROM fx.emp AS e LEFT JOIN fx.dept AS d ON d.id = e.id CROSS JOIN "
    "LATERAL (SELECT e.id) AS t CROSS JOIN (VALUES (1)) AS v(a) CROSS JOIN unnest(ARRAY[1]) AS u "
    "WHERE e.id > 1 GROUP BY e.id HAVING count(*) > 1 ORDER BY e.id LIMIT 1 OFFSET 1"
)


def test_each_clause_of_a_select_is_a_node_whose_arguments_are_listed():
    import sqlglot

    tree = sqlglot.parse_one(_EVERY_CLAUSE, read="postgres")
    assert untraced_form(tree) is None
    clauses = {type(node) for node in tree.walk() if not isinstance(node, exp.Condition)}
    assert clauses - {exp.Identifier, exp.Tuple} <= set(_READ)
