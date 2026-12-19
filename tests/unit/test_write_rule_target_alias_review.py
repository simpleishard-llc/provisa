# Copyright (c) 2026 SimpleIsHard LLC
# Canary: cd8c3a35-ea08-48d4-adb9-dfcd96f917e8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Independent review of a write's row rule bound to its target (REQ-039, REQ-1676, REQ-2188):
no client alias, CTE, joined source or correlated subquery moves a rule off the row it governs,
and the rule shapes an administrator writes -- a self-join, a nested correlation, a UNION, a
derived table, a join, a VALUES list, a relation named as the target is -- are admitted and run.

A statement naming one of Provisa's own relations (``_provisa_target``, ``_provisa_rule_N``) in
any spelling is refused before governance (V008, REQ-266)."""

# Requirements: REQ-039, REQ-1676, REQ-2188, REQ-266

from __future__ import annotations

import pytest
import sqlglot

from provisa.compiler.rls import RuleNameUnanswered
from provisa.compiler.sql_validator import reserved_name_violations
from tests.governed_pg import Refused, governed_database
from tests.sql_text import apply_governance
from provisa.compiler.stage2 import GovernanceContext
from tests.unit.test_write_rule_binds_its_target import _CLIENT_ROWS, _ROWS
from tests.unit.test_write_rule_binds_its_target import _gov as _bound_gov


def _gov(rule: str | None, delete_rule: str | None = None) -> GovernanceContext:
    """The branch's context, with the tables' names in full, which a target or rule table
    written by its bare name is named by."""
    gov = _bound_gov(rule, delete_rule)
    gov.full_names = {1: ("public", "orders"), 2: ("public", "cells")}
    return gov


#: Order 1 alone is kept by each rule: deleting every order leaves order 2, updating every
#: order notes order 1 alone.
_DELETED = [(2, 20, None)]
_UPDATED = [(1, 10, "x"), (2, 20, None)]

_RULES = {
    # a relation of the rule's own named as the target is: the inner one is read (SQL scoping)
    "inner relation named orders": (
        "id IN (SELECT orders.id FROM public.cells orders WHERE orders.fare = 10)"
    ),
    "self join": "id IN (SELECT x.id FROM public.orders x WHERE x.fare = 10)",
    "nested correlation": (
        "EXISTS (SELECT 1 FROM public.cells d WHERE d.id = orders.id AND EXISTS "
        "(SELECT 1 FROM public.cells e WHERE e.id = d.id AND e.fare = orders.fare))"
    ),
    "union": (
        "id IN (SELECT d.id FROM public.cells d WHERE d.fare = orders.fare UNION "
        "SELECT d.id FROM public.cells d WHERE d.fare = orders.fare + 1000)"
    ),
    "derived table": (
        "id IN (SELECT q.id FROM (SELECT d.id, d.fare FROM public.cells d) q "
        "WHERE q.fare = orders.fare)"
    ),
    "join with correlated on": (
        "EXISTS (SELECT 1 FROM public.cells d JOIN public.cells e ON e.id = d.id "
        "AND e.fare = orders.fare WHERE d.id = orders.id)"
    ),
    "values": "fare IN (SELECT v.f FROM (VALUES (10)) AS v(f))",
    "column alias list": (
        "id IN (SELECT c.i FROM public.cells AS c(i, f) WHERE c.f = orders.fare)"
    ),
    "mixed case alias": 'id IN (SELECT "D".id FROM public.cells "D" WHERE "D".fare = orders.fare)',
    "unqualified cells": "id IN (SELECT cells.id FROM cells WHERE cells.fare = orders.fare)",
    "star in exists": (
        "EXISTS (SELECT d.* FROM public.cells d WHERE d.fare = orders.fare AND d.id = orders.id)"
    ),
}

#: Client aliases each rule's own names collide with.
_DELETES = {
    "alias d": "DELETE FROM public.orders AS d WHERE d.id > 0",
    "alias e": "DELETE FROM public.orders AS e WHERE e.id > 0",
    "alias q": "DELETE FROM public.orders AS q WHERE q.id > 0",
    "alias x": "DELETE FROM public.orders AS x WHERE x.id > 0",
    "alias v": "DELETE FROM public.orders AS v WHERE v.id > 0",
    "alias c": "DELETE FROM public.orders AS c WHERE c.id > 0",
    'alias "D"': 'DELETE FROM public.orders AS "D" WHERE "D".id > 0',
    "alias O": "DELETE FROM public.orders AS O WHERE O.id > 0",
    "alias cells": "DELETE FROM public.orders AS cells WHERE cells.id > 0",
    "unqualified target": "DELETE FROM orders AS d WHERE d.id > 0",
    "unqualified no alias": "DELETE FROM orders WHERE orders.id > 0",
    "cte named cells": (
        "WITH cells AS (SELECT 2 AS id, 20 AS fare) DELETE FROM public.orders AS d WHERE d.id > 0"
    ),
    "cte named orders": (
        "WITH orders AS (SELECT 2 AS id, 99 AS fare) DELETE FROM public.orders AS o WHERE o.id > 0"
    ),
    "cte named as the alias": (
        "WITH d AS (SELECT 2 AS id, 10 AS fare) DELETE FROM public.orders AS d WHERE d.id > 0"
    ),
    "write in a cte": (
        "WITH w AS (DELETE FROM public.orders AS d WHERE d.id > 0 RETURNING d.id) "
        "SELECT count(*) FROM w"
    ),
    "correlated client subquery": (
        "DELETE FROM public.orders AS cells WHERE EXISTS "
        "(SELECT 1 FROM public.cells d WHERE d.id = cells.id)"
    ),
    "using cells as orders": (
        f"DELETE FROM public.orders AS cells USING {_CLIENT_ROWS} AS orders "
        "WHERE cells.id = orders.id"
    ),
    "using d as d": (
        f"DELETE FROM public.orders AS o USING {_CLIENT_ROWS} AS d, {_CLIENT_ROWS} AS e, "
        f"{_CLIENT_ROWS} AS q, {_CLIENT_ROWS} AS x WHERE o.id = d.id AND o.id = e.id "
        "AND o.id = q.id AND o.id = x.id"
    ),
}


@pytest.fixture(scope="module")
def pg(embedded_postgres):
    return governed_database(embedded_postgres, "test_write_rule_target_alias_review")


def _after(pg, sql: str, rule: str, *, two_steps: bool = False) -> list[tuple]:
    governed = apply_governance(sql, _gov(rule), session_vars={})
    try:
        return pg.written(governed, _ROWS, two_steps=two_steps).after["public.orders"]
    except Refused as refused:
        pytest.fail(f"a write governance admits is refused by the engine: {refused}\n{governed}")


@pytest.mark.parametrize("rule", list(_RULES.values()), ids=list(_RULES))
@pytest.mark.parametrize("two_steps", [False, True], ids=["one", "keyed"])
@pytest.mark.parametrize("sql", list(_DELETES.values()), ids=list(_DELETES))
def test_a_delete_reaches_only_the_rows_each_rule_shape_keeps(pg, sql, rule, two_steps):
    assert _after(pg, sql, rule, two_steps=two_steps) == _DELETED, sql


_UPDATES = {
    "alias d": "UPDATE public.orders AS d SET note = 'x' WHERE d.id > 0",
    "alias x": "UPDATE public.orders AS x SET note = 'x' WHERE x.id > 0",
    "alias O": "UPDATE public.orders AS O SET note = 'x' WHERE O.id > 0",
    'alias "O"': 'UPDATE public.orders AS "O" SET note = \'x\' WHERE "O".id > 0',
    "from e as orders": (
        f"UPDATE public.orders AS e SET note = 'x' FROM {_CLIENT_ROWS} AS orders "
        "WHERE e.id = orders.id"
    ),
    "from orders table": (
        "UPDATE public.orders AS d SET note = 'x' FROM public.orders AS orders "
        "WHERE d.id = orders.id"
    ),
    "cte named orders": (
        "WITH orders AS (SELECT 2 AS id, 99 AS fare) "
        "UPDATE public.orders AS q SET note = 'x' WHERE q.id > 0"
    ),
}


@pytest.mark.parametrize("rule", list(_RULES.values()), ids=list(_RULES))
@pytest.mark.parametrize("sql", list(_UPDATES.values()), ids=list(_UPDATES))
def test_an_update_reaches_only_the_rows_each_rule_shape_keeps(pg, sql, rule):
    assert _after(pg, sql, rule) == _UPDATED, sql


_MERGE_RULES = {
    "by name": "orders.fare = 10",
    "bare": "fare = 10",
    "in full": "public.orders.fare = 10",
    "quoted": '"orders".fare = 10',
}
_MERGES = {
    "source orders": (
        f"MERGE INTO public.orders AS t USING {_CLIENT_ROWS} AS orders ON t.id = orders.id "
        "WHEN MATCHED THEN DELETE"
    ),
    "source fare column": (
        "MERGE INTO public.orders AS t USING (SELECT 1 AS id, 10 AS fare UNION ALL "
        "SELECT 2, 10) AS s ON t.id = s.id WHEN MATCHED THEN DELETE"
    ),
    "upper alias": (
        f"MERGE INTO public.orders AS T USING {_CLIENT_ROWS} AS orders ON T.id = orders.id "
        "WHEN MATCHED THEN DELETE"
    ),
}


@pytest.mark.parametrize("rule", list(_MERGE_RULES.values()), ids=list(_MERGE_RULES))
@pytest.mark.parametrize("sql", list(_MERGES.values()), ids=list(_MERGES))
def test_a_merges_delete_reads_the_targets_row_under_any_rule_spelling(pg, sql, rule):
    governed = apply_governance(sql, _gov(None, rule), session_vars={})
    try:
        after = pg.written(governed, _ROWS).after["public.orders"]
    except Refused as refused:
        pytest.fail(f"a write governance admits is refused by the engine: {refused}\n{governed}")
    assert after == _DELETED, governed


@pytest.mark.parametrize(
    "rule",
    ['"ORDERS".fare = 10', "t.fare = 10", "s.fare = 10"],
    ids=["quoted upper", "client alias", "client source"],
)
def test_a_rule_naming_no_name_of_its_table_is_refused_by_name(rule):
    sql = (
        f"MERGE INTO public.orders AS t USING {_CLIENT_ROWS} AS s ON t.id = s.id "
        "WHEN MATCHED THEN DELETE"
    )
    with pytest.raises(RuleNameUnanswered):
        apply_governance(sql, _gov(None, rule), session_vars={})


@pytest.mark.parametrize(
    "alias",
    [
        "_provisa_target",
        "_PROVISA_TARGET",
        '"_provisa_target"',
        "_provisa_rule_0",
        "_Provisa_Rule_0",
        '"_provisa_rule_1"',
        '"_PROVISA_RULE_0"',
    ],
)
@pytest.mark.parametrize(
    "template",
    [
        "DELETE FROM public.orders AS {a} WHERE {a}.id > 0",
        "UPDATE public.orders AS {a} SET note = 'x' WHERE {a}.id > 0",
        f"UPDATE public.orders AS o SET note = 'x' FROM {_CLIENT_ROWS} AS {{a}} WHERE o.id = {{a}}.id",
        f"DELETE FROM public.orders AS o USING {_CLIENT_ROWS} AS {{a}} WHERE o.id = {{a}}.id",
        "WITH {a} AS (SELECT 1 AS id) DELETE FROM public.orders AS o WHERE o.id > 0",
        f"MERGE INTO public.orders AS {{a}} USING {_CLIENT_ROWS} AS s ON {{a}}.id = s.id "
        "WHEN MATCHED THEN DELETE",
    ],
    ids=["delete", "update", "update from", "delete using", "cte", "merge"],
)
def test_a_write_naming_one_of_provisas_own_relations_is_refused(template, alias):
    """``_provisa_rule_0`` as the target's alias would be what the rule's own relation is read
    by: the statement is refused before governance (V008), in every spelling."""
    tree = sqlglot.parse_one(template.format(a=alias), read="postgres")
    assert [v.code for v in reserved_name_violations(tree)] == ["V008"], template
