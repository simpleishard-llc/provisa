# Copyright (c) 2026 Kenneth Stott
# Canary: 0d6f3b2a-7c41-4e8f-9a15-b3e2c8d47f06
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Review probes: every table name a row rule reads resolves to the registered table it means
(REQ-039), whatever form the administrator wrote it in, and the caller's statement never changes
what the rule reads."""

# Requirements: REQ-039

from __future__ import annotations

import pytest

from provisa.compiler.rls import RLSContext, read_rule
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.test_approval_hook_filter_names import _rows
from tests.unit.test_approval_hook_holds import _PATHS, _every_path, two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401

#: Each form reads the paid orders: order 1 alone has a payment above 5.
_FORMS = {
    "domain-qualified columns": (
        "id IN (SELECT sales.payments.id FROM sales.payments WHERE sales.payments.amount > 5)"
    ),
    "quoted mixed-case table and columns": (
        'id IN (SELECT "Payments".id FROM "Payments" WHERE "Payments".amount > 5)'
    ),
    "schema-qualified table, table-qualified column": (
        "id IN (SELECT payments.id FROM sales.payments WHERE payments.amount > 5)"
    ),
}

_ORDERS_ALONE = "SELECT id FROM sales.orders"


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize("form", list(_FORMS))
async def test_every_form_of_a_rules_table_reads_the_registered_table(two, path, form):  # noqa: F811
    two.state.rls_contexts["analyst"] = RLSContext({1: read_rule(_FORMS[form])})
    assert _rows(await _PATHS[path](two, _ORDERS_ALONE)) == [1]


@pytest.mark.asyncio
@_every_path
@pytest.mark.parametrize(
    "rule",
    [
        "id IN (SELECT id FROM read_csv('payments.csv'))",
        "id IN (SELECT id FROM generate_series(1, 1) AS g(id))",
    ],
)
async def test_a_rule_reading_no_registered_table_by_a_function_is_refused(two, path, rule):  # noqa: F811
    from provisa.compiler.rls import RuleNameUnanswered

    two.state.rls_contexts["analyst"] = RLSContext({1: read_rule(rule)})
    with pytest.raises(RuleNameUnanswered):
        await _PATHS[path](two, _ORDERS_ALONE)


def _payments(table_id: int, domain: str, schema: str, source: str) -> dict:
    columns = [
        {"column_name": c, "data_type": "integer", "visible_to": ["analyst"]}
        for c in ("id", "amount")
    ]
    return {
        "id": table_id,
        "source_id": source,
        "schema_name": schema,
        "table_name": "payments",
        "domain_id": domain,
        "columns": columns,
    }


@pytest.mark.parametrize("hr_first", [False, True])
def test_a_domain_qualified_name_is_the_domains_table_where_a_schema_shares_it(hr_first):
    """``sales.payments`` (domain sales) beside ``hr.payments``, a table of the hr domain whose
    physical schema is also ``sales``, the role served neither: the rule's domain-qualified name,
    the form a refused ambiguous name is told to take, reads the sales domain's table, whichever
    table is registered first."""
    import copy

    from provisa.compiler.sql_gen import CompilationContext
    from provisa.compiler.stage2 import build_governance_context
    from sqlglot import exp
    from tests.unit.test_governed_sql_engine_internals import _ORDERS, _TABLES

    ctx = CompilationContext()
    ctx.tables = {"orders": copy.deepcopy(_ORDERS)}
    sales, hr = _payments(2, "sales", "sales", "pg"), _payments(7, "hr", "sales", "pg2")
    tables = [*copy.deepcopy(_TABLES), *([hr, sales] if hr_first else [sales, hr])]
    rls = RLSContext({1: read_rule("id IN (SELECT id FROM sales.payments WHERE amount > 5)")})
    role = {"id": "analyst", "capabilities": [], "domain_access": ["sales", "hr"]}
    gov = build_governance_context("analyst", rls, {}, ctx, tables, role)
    (read,) = list(gov.rls_rules[1].find_all(exp.Table))
    assert gov.table_map[f"{read.db}.{read.name}"] == 2, gov.rls_rules[1].sql()
