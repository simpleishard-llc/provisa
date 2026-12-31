# Copyright (c) 2026 SimpleIsHard LLC
# Canary: a559f07b-a230-4207-99b3-c53d639e9f12
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A row rule on a write reads each column it qualifies by a table's schema and name as PostgreSQL
does (REQ-039, REQ-1676, REQ-2188): ``public.orders.id`` is the row's beside another relation the
rule reads under the name ``orders``, and is the rule's own relation's where the rule reads
``public.orders`` itself. A write keeps to the rows a read under the same rule returns."""

# Requirements: REQ-039, REQ-1676, REQ-2188

from __future__ import annotations

import duckdb
import pytest

from provisa.compiler.rls import (
    RuleNameUnanswered,
    name_tables_as_registered,
    qualified_filter,
    read_rule,
)
from provisa.compiler.write_admission import WriteNotAdmitted
from provisa.transpiler.transpile import transpile
from tests.governed_pg import governed_database
from tests.sql_text import apply_governance
from tests.unit.test_write_rule_binds_its_target import _ROWS, _gov as _bound_gov

_BEFORE = [(1, 10, None), (2, 20, None)]
_ORDERS = "public.orders"

#: Each keeps order 1 alone.
_RULES = {
    "another relation named orders": (
        "EXISTS (SELECT 1 FROM public.cells orders WHERE orders.id = 1 AND public.orders.id = 1)"
    ),
    "joined": (
        "EXISTS (SELECT 1 FROM public.cells c JOIN public.cells orders ON c.id = orders.id "
        "WHERE public.orders.id = 1)"
    ),
    "in the join's on": (
        "EXISTS (SELECT 1 FROM public.cells c JOIN public.cells orders "
        "ON c.id = orders.id AND public.orders.id = 1)"
    ),
    "a query deeper": (
        "EXISTS (SELECT 1 FROM public.cells orders WHERE orders.id = 2 AND EXISTS "
        "(SELECT 1 FROM public.cells c WHERE c.id = orders.id AND public.orders.id = 1))"
    ),
    "derived table named orders": (
        "EXISTS (SELECT 1 FROM (SELECT 1 AS id) orders WHERE public.orders.id = orders.id)"
    ),
    "quoted": ('EXISTS (SELECT 1 FROM public.cells "orders" WHERE "public"."orders".id = 1)'),
    # the rule's own relation is the table itself: its rows, not the row
    "its own table": "fare = (SELECT min(public.orders.fare) FROM public.orders)",
    "its own table, no schema": "fare = (SELECT min(public.orders.fare) FROM orders)",
}

_TARGETS = {
    "no alias": "public.orders",
    "alias orders": "public.orders AS orders",
    "alias d": "public.orders AS d",
    "alias c": "public.orders AS c",
}


def _gov(rule: str, *, named: bool = False):
    gov = _bound_gov(rule)
    gov.full_names = {1: ("public", "orders"), 2: ("public", "cells")}
    if named:  # as the model's own rules are, before any statement
        tree = read_rule(rule)
        assert not name_tables_as_registered(tree, gov.table_map, gov.domain_names)
        gov.rls_rules = {1: tree}
    return gov


@pytest.fixture(scope="module")
def pg(embedded_postgres):
    return governed_database(embedded_postgres, "test_write_rule_schema_qualified_row")


def _duckdb(governed: str, answer: str | None = None) -> list[tuple]:
    with duckdb.connect() as con:
        con.execute("CREATE SCHEMA IF NOT EXISTS public")
        con.execute("CREATE TABLE public.orders (id BIGINT, fare BIGINT, note VARCHAR)")
        con.execute("INSERT INTO public.orders VALUES (1, 10, NULL), (2, 20, NULL)")
        con.execute("CREATE TABLE public.cells (id BIGINT, fare BIGINT)")
        con.execute("INSERT INTO public.cells VALUES (1, 10), (2, 99)")
        done = con.execute(transpile(governed, "duckdb", generated=False))
        if answer is None:
            return sorted(done.fetchall())
        return sorted(con.execute(answer).fetchall())


def _both(pg, governed: str) -> tuple[list[tuple], list[tuple]]:
    after = pg.written(governed, _ROWS).after[_ORDERS]
    return after, _duckdb(governed, "SELECT * FROM public.orders")


@pytest.mark.parametrize("named", [False, True], ids=["as written", "named"])
@pytest.mark.parametrize("target", list(_TARGETS.values()), ids=list(_TARGETS))
@pytest.mark.parametrize("rule", list(_RULES.values()), ids=list(_RULES))
def test_a_delete_keeps_to_the_rules_rows(pg, rule, target, named):
    governed = apply_governance(f"DELETE FROM {target}", _gov(rule, named=named), session_vars={})
    assert _both(pg, governed) == (_BEFORE[1:], _BEFORE[1:]), governed
    keyed = pg.written(governed, _ROWS, two_steps=True).after[_ORDERS]
    assert keyed == _BEFORE[1:], governed


@pytest.mark.parametrize("named", [False, True], ids=["as written", "named"])
@pytest.mark.parametrize("target", list(_TARGETS.values()), ids=list(_TARGETS))
@pytest.mark.parametrize("rule", list(_RULES.values()), ids=list(_RULES))
def test_an_update_keeps_to_the_rules_rows(pg, rule, target, named):
    governed = apply_governance(
        f"UPDATE {target} SET note = 'x'", _gov(rule, named=named), session_vars={}
    )
    kept = [(1, 10, "x"), (2, 20, None)]
    assert _both(pg, governed) == (kept, kept), governed


@pytest.mark.parametrize("rule", list(_RULES.values()), ids=list(_RULES))
def test_a_read_returns_the_rules_rows(pg, rule):
    governed = apply_governance("SELECT * FROM public.orders", _gov(rule), session_vars={})
    assert pg.answer(governed, _ROWS) == _BEFORE[:1], governed
    assert _duckdb(governed) == _BEFORE[:1], governed


@pytest.mark.parametrize(
    "sql",
    [
        "MERGE INTO public.orders AS t USING (SELECT 1 AS id) AS s ON t.id = s.id "
        "WHEN MATCHED THEN DELETE",
        "MERGE INTO public.orders AS t USING (SELECT 1 AS id) AS s ON t.id = s.id "
        "WHEN MATCHED THEN UPDATE SET note = 'x'",
        "INSERT INTO public.orders (id, fare, note) VALUES (1, 10, 'x') "
        "ON CONFLICT (id) DO UPDATE SET note = 'x'",
        "INSERT INTO public.orders (id, fare, note) VALUES (1, 10, 'x')",
    ],
    ids=["merge delete", "merge update", "on conflict", "insert"],
)
@pytest.mark.parametrize("rule", list(_RULES.values()), ids=list(_RULES))
def test_a_write_that_cannot_apply_the_rule_is_refused(rule, sql):
    with pytest.raises(WriteNotAdmitted):
        apply_governance(sql, _gov(rule), session_vars={})


@pytest.mark.parametrize(
    "rule",
    [
        "EXISTS (SELECT 1 FROM public.cells orders WHERE other.orders.id = 1)",
        "EXISTS (SELECT 1 FROM public.cells c WHERE public.cells.id = 1)",
    ],
    ids=["another schema", "a relation read under an alias"],
)
@pytest.mark.parametrize("sql", ["DELETE FROM public.orders", "SELECT id FROM public.orders"])
def test_a_qualifier_that_names_no_relation_is_refused(rule, sql):
    with pytest.raises(RuleNameUnanswered):
        apply_governance(sql, _gov(rule), session_vars={})


@pytest.mark.parametrize("alias", ["orders", "ORDERS", "c"])
@pytest.mark.parametrize("row", ["public.orders.id", "public.orders.ID"])
def test_the_row_named_inside_a_relation_going_by_its_alias_is_refused(row, alias):
    """Applied under an alias a relation of the rule goes by, in any letter case, the row cannot
    be named there: refused, qualified as bare."""
    said = "c" if alias == "c" else "orders"
    rule = read_rule(f"EXISTS (SELECT 1 FROM public.cells {said} WHERE {row} = 1)")
    with pytest.raises(RuleNameUnanswered, match="the name the row is read under"):
        qualified_filter(rule, alias, names=frozenset({"public.orders", "orders"}))


#: The relations of a join group under an alias are read by their own names inside it.
_IN_AN_ALIASED_GROUP = (
    "EXISTS (SELECT 1 FROM (public.cells c JOIN public.cells orders ON c.id = orders.id "
    "JOIN (SELECT z.id FROM public.cells z WHERE public.orders.id = 1) k ON k.id = c.id) g)"
)
#: ... and an ON of the group names them alone (REQ-263).
_IN_ITS_ON = (
    "EXISTS (SELECT 1 FROM (public.cells c JOIN public.cells orders "
    "ON c.id = orders.id AND public.orders.id = 1) g)"
)


@pytest.mark.parametrize("write", ["DELETE FROM {}", "UPDATE {} SET note = 'x'"])
@pytest.mark.parametrize("target", ["public.orders", "public.orders AS c", "public.orders AS C"])
def test_the_row_named_beside_a_relation_going_by_the_targets_alias_is_refused(write, target):
    with pytest.raises(RuleNameUnanswered, match="the name the row is read under"):
        apply_governance(write.format(target), _gov(_IN_AN_ALIASED_GROUP), session_vars={})
    with pytest.raises(RuleNameUnanswered, match="'public.orders.id', in an ON of a parenthesised"):
        apply_governance(write.format(target), _gov(_IN_ITS_ON), session_vars={})
