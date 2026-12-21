# Copyright (c) 2026 Kenneth Stott
# Canary: 1a9b314a-1835-4704-8ea7-d6b6c18b5a72
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A FROM item in parentheses, and a JOIN written on a joined item, are refused by name (REQ-039):
in a row rule wherever it is saved, loaded or applied, in an approval hook's filter, in a
client's statement, and wherever a statement is lowered, so no such JOIN is ever dropped."""

# Requirements: REQ-039, REQ-1366, REQ-1676

from __future__ import annotations

from types import SimpleNamespace

import pytest
import sqlglot

from provisa.compiler.rls import (
    RuleTableUnresolved,
    name_tables_as_registered,
    read_rule,
    refuse_unresolved_tables,
)
from tests.unit.rule_naming_fixture import PLAIN_NAMING

_TABLES = {"sales.orders": 1, "orders": 1}
_NAMES = frozenset(_TABLES)

#: Each form, and the words its refusal names it by.
_FORMS = {
    "a group of a join": (
        "EXISTS (SELECT 1 FROM (sales.orders a JOIN sales.orders b ON a.id = b.id)"
        " WHERE a.amount > 5)",
        "a parenthesised FROM item",
    ),
    "a group with an alias": (
        "EXISTS (SELECT 1 FROM (sales.orders a) g WHERE g.amount > 5)",
        "a parenthesised FROM item",
    ),
    "a group in a group": (
        "EXISTS (SELECT 1 FROM ((sales.orders a JOIN sales.orders b ON true)"
        " JOIN sales.orders c ON true) WHERE a.amount > 5)",
        "a parenthesised FROM item",
    ),
    "a join on a joined table": (
        "EXISTS (SELECT 1 FROM sales.orders a JOIN sales.orders b JOIN sales.orders c"
        " ON b.id = c.id ON a.id = b.id WHERE a.amount > 5)",
        "a join written on a joined item",
    ),
    "a join on a joined LATERAL": (
        "EXISTS (SELECT 1 FROM sales.orders a JOIN LATERAL (SELECT 1 AS k) l"
        " JOIN sales.orders c ON c.id = l.k ON true WHERE a.amount > 5)",
        "a join written on a joined item",
    ),
    "a join on a joined derived table": (
        "EXISTS (SELECT 1 FROM sales.orders a JOIN (SELECT 1 AS k) q"
        " JOIN sales.orders c ON c.id = q.k ON true WHERE a.amount > 5)",
        "a join written on a joined item",
    ),
}
_HOW = "write its relations without parentheses, each join after the one before it"


@pytest.mark.parametrize("form", list(_FORMS))
def test_the_rule_is_refused_by_name_where_it_is_applied(form):
    """A stored rule, one saved before its form was refused, serves nothing."""
    text, said = _FORMS[form]
    rule = read_rule(text)
    problems = name_tables_as_registered(rule, _TABLES, _NAMES)
    assert any(said in problem and _HOW in problem for problem in problems), problems
    with pytest.raises(RuleTableUnresolved, match=said):
        refuse_unresolved_tables(rule)


@pytest.mark.parametrize("form", list(_FORMS))
def test_the_save_refuses_the_rule_by_name(form):
    from provisa.compiler.rls_validate import validate_rls_predicate
    from tests.unit.test_row_rule_table_names_review_3 import _row

    text, said = _FORMS[form]
    orders = _row(1, "orders", None, "sales", "public")
    refused = validate_rls_predicate(text, [orders], [orders], naming=PLAIN_NAMING)
    assert refused is not None and said in refused and _HOW in refused, refused


@pytest.mark.parametrize("form", list(_FORMS))
def test_an_approval_hooks_filter_of_the_form_is_not_applied(form):
    from provisa.compiler.approval_filter import FilterNotApplicable, filter_rules

    text, said = _FORMS[form]
    gov = SimpleNamespace(table_map=_TABLES, domain_names=_NAMES)
    with pytest.raises(FilterNotApplicable, match=said):
        filter_rules(text, gov, covered=[1], read=[1])  # pyright: ignore[reportArgumentType]


def test_a_rule_of_one_flat_from_list_is_not_refused():
    rule = read_rule(
        "EXISTS (SELECT 1 FROM sales.orders a JOIN sales.orders b ON a.id = b.id"
        " JOIN LATERAL (SELECT 1 AS k) l ON true WHERE a.amount > 5)"
    )
    assert name_tables_as_registered(rule, _TABLES, _NAMES) == []
    refuse_unresolved_tables(rule)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1 FROM s.a JOIN s.b JOIN s.c ON b.id = c.id ON a.id = b.id",
        "UPDATE s.a SET x = 1 FROM s.b JOIN s.c ON b.id = c.id WHERE a.id = b.id",
        "SELECT 1 FROM s.a JOIN LATERAL (SELECT 1 AS k) l JOIN s.c ON c.id = l.k ON true",
    ],
)
def test_lowering_refuses_a_join_it_would_drop(sql):
    """The table is rebuilt from its name, alias and sample, and a LATERAL is written out without
    the JOINs on it: such a JOIN is refused, never dropped, for every caller."""
    from provisa.compiler.sql_gen import CompilationContext
    from provisa.compiler.sql_rewrite import normalized_tables

    with pytest.raises(PermissionError, match=r"^\[V006\] .*join"):
        normalized_tables(sqlglot.parse_one(sql, read="postgres"), CompilationContext())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT y.id FROM s.zones z JOIN s.zones w JOIN s.trips y ON true ON true",
        "SELECT y.id FROM s.zones z JOIN s.trips y JOIN s.zones w ON true ON true",
        "SELECT a.id FROM s.trips a JOIN LATERAL (SELECT 1 AS k) l"
        " JOIN s.zones y ON y.id = l.k ON true",
    ],
)
async def test_a_clients_join_on_a_joined_item_is_refused(monkeypatch, sql):
    from tests.unit.test_governed_relation_source_name import _physical

    with pytest.raises(PermissionError, match=r"\[V006\] .*written on it, which is not supported"):
        await _physical(monkeypatch, sql, "id = 2")


@pytest.mark.asyncio
async def test_a_clients_flat_joins_are_governed(monkeypatch):
    from tests.unit.test_governed_relation_source_name import _physical

    physical = await _physical(
        monkeypatch,
        "SELECT y.id FROM s.zones z JOIN s.zones w ON true JOIN s.trips y ON true",
        "id = 2",
    )
    assert "WHERE" in physical.sql(dialect="postgres")


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE s.zones SET name = 'x' FROM s.zones z JOIN s.trips y ON y.id = z.id"
        " WHERE s.zones.id = z.id",
        "DELETE FROM s.zones USING s.zones z JOIN s.trips y ON y.id = z.id WHERE s.zones.id = z.id",
    ],
)
def test_a_join_in_a_writes_from_list_is_refused(sql):
    """The list's first item holds its JOINs: governance would put it behind the role's relation
    with the relations it joins unseen."""
    from tests.write_governance import admitted, write_governance

    gov = write_governance({"s.zones": (1, ["id", "name"]), "s.trips": (2, ["id", "fare"])})
    gov.pk_columns = {1: ["id"], 2: ["id"]}
    with pytest.raises(PermissionError, match=r"\[V006\] .*list the relations a write reads"):
        admitted(sql, gov)
