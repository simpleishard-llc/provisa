# Copyright (c) 2026 Kenneth Stott
# Canary: 8d2f4c61-93ab-4e07-b5c8-1f6a0e7d2b39
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1366, amended 2026-12-15 (names compare the same in rules and statements; a rule reads its
tables as they are now): a statement compares a table name without case as a rule does, the domain
name winning; a rule that reads a table at another time is refused by name, never stripped."""

# Requirements: REQ-1366

from __future__ import annotations

import pytest
import sqlglot
from sqlglot import exp

from provisa.compiler.rls import RLSContext, RuleNameUnanswered, read_rule
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.rule_naming_fixture import PLAIN_NAMING
from tests.unit.test_approval_hook_holds import _PATHS, _every_path, two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401

#: Domain sales' payments (2) beside domain hr's (7), whose physical schema is ``Sales``, as
#: build_governance_context names them: by domain, and physically.
_DOMAIN_NAMED = {"sales.payments": 2, "payments": 2, "hr.payments": 7}
_PHYSICAL = {
    "public.payments": 2,
    "pg.public.payments": 2,
    "Sales.payments": 7,
    "pg2.Sales.payments": 7,
}


@pytest.mark.parametrize(
    ("said", "expected"),
    [
        ("sales.payments", 2),
        ("Sales.payments", 2),
        ("SALES.PAYMENTS", 2),
        ('"Sales".payments', 2),
        ("HR.Payments", 7),
        ("pg2.Sales.payments", 7),
        ("PG2.sales.PAYMENTS", 7),
        ("PG.PUBLIC.payments", 2),
    ],
)
def test_a_statement_compares_names_without_case_the_domain_name_winning(said, expected):
    """The text a rule reads as domain sales' table is domain sales' table in a statement too;
    hr's table is reached by its own domain's name or its catalog-physical one."""
    from provisa.compiler.naming import table_id_of
    from provisa.compiler.rls import name_tables_as_registered
    from provisa.compiler.stage2 import _domain_names_first

    table_map = _domain_names_first(dict(_DOMAIN_NAMED), dict(_PHYSICAL))
    (table,) = sqlglot.parse_one(f"SELECT id FROM {said}", read="postgres").find_all(exp.Table)
    assert table_id_of(table, table_map) == expected
    rule = read_rule(f"id IN (SELECT id FROM {said})")
    domains = frozenset(name for name in _DOMAIN_NAMED if "." in name)
    assert name_tables_as_registered(rule, table_map, domains) == []
    (named,) = rule.find_all(exp.Table)
    assert table_id_of(named, table_map) == expected


#: A rule's table read at another time: every time travel clause the dialect reads.
_AT_ANOTHER_TIME = {
    "FOR TIMESTAMP AS OF": "id IN (SELECT id FROM sales.orders FOR TIMESTAMP AS OF '2020-01-01')",
    "FOR SYSTEM_TIME AS OF": (
        "id IN (SELECT id FROM sales.orders FOR SYSTEM_TIME AS OF '2020-01-01')"
    ),
    "FOR VERSION AS OF": "id IN (SELECT id FROM sales.orders FOR VERSION AS OF 3)",
    "AT": "id IN (SELECT id FROM sales.orders AT (TIMESTAMP => '2020-01-01'))",
}


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("form", list(_AT_ANOTHER_TIME))
async def test_a_rule_reading_a_table_at_another_time_is_refused_by_name(two, path, form):  # noqa: F811
    two.state.rls_contexts["analyst"] = RLSContext({1: read_rule(_AT_ANOTHER_TIME[form])})
    with pytest.raises(RuleNameUnanswered, match="another time"):
        await _PATHS[path](two, "SELECT id FROM sales.orders")


@pytest.mark.parametrize("form", list(_AT_ANOTHER_TIME))
def test_the_validator_refuses_a_rule_reading_a_table_at_another_time(form):
    from provisa.compiler.rls_validate import validate_rls_predicate

    orders = {
        "id": 1,
        "source_id": "pg",
        "schema_name": "public",
        "table_name": "orders",
        "alias": None,
        "domain_id": "sales",
        "columns": [{"column_name": "id", "data_type": "integer", "visible_to": ["analyst"]}],
    }
    refused = validate_rls_predicate(
        _AT_ANOTHER_TIME[form], [orders], [orders], naming=PLAIN_NAMING
    )
    assert refused is not None and "another time" in refused, refused
