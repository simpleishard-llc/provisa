# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 2b45e080-6d23-4577-b512-61ea9a61f102
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A row rule a write applies reads the row of the write's target, whatever names the client's
statement chooses (REQ-039, REQ-1676, REQ-2188).

The rule's references to its target -- bare, or qualified by a name the table goes by -- bind to
the target under a name the client can neither choose nor shadow: a client alias of the target
equal to the alias of the rule's own subquery relation, or a relation of the client's statement
(an UPDATE's FROM, a DELETE's USING, a MERGE's source) named as the target is, never turns the
rule's correlation with the row into anything else. A rule naming the client's own alias names no
row of its table, and is refused by name."""

# Requirements: REQ-039, REQ-1676, REQ-2188

from __future__ import annotations

import pytest

from provisa.compiler.rls import RuleNameUnanswered
from provisa.compiler.stage2 import GovernanceContext
from tests.governed_pg import Refused, governed_database
from tests.sql_text import apply_governance

#: Order 1's fare matches cell 1's; order 2's (20) does not match cell 2's (99): the rule keeps
#: order 1 alone.
_RULE = "id IN (SELECT d.id FROM public.cells d WHERE d.fare = orders.fare)"
#: The same rule naming its table in full.
_RULE_IN_FULL = "id IN (SELECT d.id FROM public.cells d WHERE d.fare = public.orders.fare)"
#: The same rule reading its relation unaliased.
_RULE_UNALIASED = "id IN (SELECT cells.id FROM public.cells WHERE cells.fare = orders.fare)"
_RULES = {"table": _RULE, "in full": _RULE_IN_FULL, "unaliased": _RULE_UNALIASED}
#: A rule that reads no other table, by the target's name: it keeps order 1 alone.
_PLAIN_RULE = "orders.fare = 10"
_ROWS = {
    "public.orders": [
        {"id": 1, "fare": 10, "note": None},
        {"id": 2, "fare": 20, "note": None},
    ],
    "public.cells": [{"id": 1, "fare": 10}, {"id": 2, "fare": 99}],
}
_DELETED = [(2, 20, None)]
_UPDATED = [(1, 10, "x"), (2, 20, None)]
#: A relation of the client's own: each of its rows matches cell 2's fare, so a rule bound to it
#: would keep order 2.
_CLIENT_ROWS = "(SELECT 1 AS id, 99 AS fare UNION ALL SELECT 2, 99)"


def _gov(rule: str | None, delete_rule: str | None = None) -> GovernanceContext:
    gov = GovernanceContext()
    gov.role_id = "customer"
    gov.can_write = True
    gov.table_map = {"public.orders": 1, "orders": 1, "public.cells": 2, "cells": 2}
    gov.all_columns = {
        1: [("id", "integer"), ("fare", "integer"), ("note", "varchar")],
        2: [("id", "integer"), ("fare", "integer")],
    }
    gov.pk_columns = {1: ["id"], 2: ["id"]}
    every = {
        "columns": ["id", "fare", "note"],
        "rows": None,
        "check": None,
        "presets": [],
        "role": "customer",
    }
    gov.write_grants = {
        1: {op: {**every, "operation": op} for op in ("insert", "update", "delete")},
    }
    gov.rls_rules = {1: rule} if rule is not None else {}
    gov.write_rules = {"delete": {1: delete_rule}} if delete_rule is not None else {}
    gov.write_ops = {1: frozenset({"insert", "update", "delete"})}
    gov.write_returns_rows = {1: True}
    gov.write_refused_forms = {1: frozenset()}
    return gov


@pytest.fixture(scope="module")
def pg(embedded_postgres):
    return governed_database(embedded_postgres, "test_write_rule_binds_its_target")


def _after(pg, sql: str, gov: GovernanceContext, *, two_steps: bool = False) -> list[tuple]:
    """The orders after ``sql``, governed by ``gov``."""
    governed = apply_governance(sql, gov, session_vars={})
    try:
        return pg.written(governed, _ROWS, two_steps=two_steps).after["public.orders"]
    except Refused as refused:
        pytest.fail(f"a write governance admits is refused by the engine: {refused}\n{governed}")


_DELETES = {
    "alias o": "DELETE FROM public.orders AS o WHERE o.id > 0",
    "alias d": "DELETE FROM public.orders AS d WHERE d.id > 0",
    "alias D": "DELETE FROM public.orders AS D WHERE D.id > 0",
    'alias "d"': 'DELETE FROM public.orders AS "d" WHERE "d".id > 0',
    "alias cells": "DELETE FROM public.orders AS cells WHERE cells.id > 0",
    "alias orders": "DELETE FROM public.orders AS orders WHERE orders.id > 0",
    "no alias": "DELETE FROM public.orders WHERE id > 0",
}


@pytest.mark.parametrize("rule", list(_RULES.values()), ids=list(_RULES))
@pytest.mark.parametrize("two_steps", [False, True], ids=["one", "keyed"])
@pytest.mark.parametrize("sql", list(_DELETES.values()), ids=list(_DELETES))
def test_a_delete_reaches_only_the_rows_the_rule_keeps_whatever_the_clients_alias(
    pg, sql, rule, two_steps
):
    """Order 1 alone is readable, so a DELETE of every order deletes order 1 alone, whatever
    alias the client gives the target -- ``d`` included, the alias of the rule's own subquery
    relation, and ``cells``, the name of an unaliased one."""
    assert _after(pg, sql, _gov(rule), two_steps=two_steps) == _DELETED, sql


_UPDATES = {
    "alias o": "UPDATE public.orders AS o SET note = 'x' WHERE o.id > 0",
    "alias d": "UPDATE public.orders AS d SET note = 'x' WHERE d.id > 0",
    "alias cells": "UPDATE public.orders AS cells SET note = 'x' WHERE cells.id > 0",
    "alias orders": "UPDATE public.orders AS orders SET note = 'x' WHERE orders.id > 0",
    "no alias": "UPDATE public.orders SET note = 'x' WHERE id > 0",
}


@pytest.mark.parametrize("rule", list(_RULES.values()), ids=list(_RULES))
@pytest.mark.parametrize("two_steps", [False, True], ids=["one", "keyed"])
@pytest.mark.parametrize("sql", list(_UPDATES.values()), ids=list(_UPDATES))
def test_an_update_reaches_only_the_rows_the_rule_keeps_whatever_the_clients_alias(
    pg, sql, rule, two_steps
):
    assert _after(pg, sql, _gov(rule), two_steps=two_steps) == _UPDATED, sql


_JOINED = {
    "update from d": (
        f"UPDATE public.orders AS o SET note = 'x' FROM {_CLIENT_ROWS} AS d WHERE o.id = d.id"
    ),
    "update from orders": (
        f"UPDATE public.orders AS o SET note = 'x' FROM {_CLIENT_ROWS} AS orders "
        "WHERE o.id = orders.id"
    ),
    "update d from orders": (
        f"UPDATE public.orders AS d SET note = 'x' FROM {_CLIENT_ROWS} AS orders "
        "WHERE d.id = orders.id"
    ),
    "delete using d": f"DELETE FROM public.orders AS o USING {_CLIENT_ROWS} AS d WHERE o.id = d.id",
    "delete using orders": (
        f"DELETE FROM public.orders AS o USING {_CLIENT_ROWS} AS orders WHERE o.id = orders.id"
    ),
    "delete d using orders": (
        f"DELETE FROM public.orders AS d USING {_CLIENT_ROWS} AS orders WHERE d.id = orders.id"
    ),
}
_JOINED_AFTER = {"update": _UPDATED, "delete": _DELETED}


@pytest.mark.parametrize("rule", [_RULE, _PLAIN_RULE], ids=["subquery", "plain"])
@pytest.mark.parametrize("sql", list(_JOINED.values()), ids=list(_JOINED))
def test_a_write_joining_a_relation_of_the_clients_reads_the_targets_row(pg, sql, rule):
    """A relation the client's UPDATE ... FROM or DELETE ... USING names as the rule's subquery
    relation, or as the target, is never what the rule reads: order 1 alone is written."""
    assert _after(pg, sql, _gov(rule)) == _JOINED_AFTER[sql.split()[0].lower()], sql


_MERGES = {
    "source orders": (
        f"MERGE INTO public.orders AS o USING {_CLIENT_ROWS} AS orders ON o.id = orders.id "
        "WHEN MATCHED THEN DELETE"
    ),
    "target d source orders": (
        f"MERGE INTO public.orders AS d USING {_CLIENT_ROWS} AS orders ON d.id = orders.id "
        "WHEN MATCHED THEN DELETE"
    ),
    "target orders": (
        f"MERGE INTO public.orders AS orders USING {_CLIENT_ROWS} AS s ON orders.id = s.id "
        "WHEN MATCHED THEN DELETE"
    ),
}


@pytest.mark.parametrize("sql", list(_MERGES.values()), ids=list(_MERGES))
def test_a_merges_delete_reads_the_targets_row(pg, sql):
    """A MERGE's THEN DELETE is narrowed by the role's D rule over the target row, never over a
    source the client names as the target is: order 1 alone is deleted."""
    assert _after(pg, sql, _gov(None, _PLAIN_RULE)) == _DELETED, sql


@pytest.mark.parametrize(
    "rule",
    [
        "o.fare = 10",
        "id IN (SELECT d.id FROM public.cells d WHERE d.fare = o.fare)",
    ],
    ids=["plain", "subquery"],
)
def test_a_rule_naming_the_clients_alias_names_no_row(rule):
    """``o`` is no name the table goes by: under a client alias ``o`` the rule is refused by name,
    as it is under any other, never read of the row the client named so."""
    with pytest.raises(RuleNameUnanswered):
        apply_governance("DELETE FROM public.orders AS o WHERE o.id > 0", _gov(rule))
