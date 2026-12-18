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
from sqlglot import exp

from provisa.compiler.rls import RLSContext, read_rule
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.rule_naming_fixture import PLAIN_NAMING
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

    from sqlglot import exp

    from provisa.compiler.sql_gen import CompilationContext
    from provisa.compiler.stage2 import build_governance_context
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


@pytest.mark.asyncio
@_every_path
async def test_a_single_quoted_name_holding_a_dot_is_one_name_and_refused(two, path):  # noqa: F811
    """``"sales.payments"`` is one identifier, no domain-qualified name: no table is registered
    under it, so the rule is refused, as the save-time validator refuses it."""
    from provisa.compiler.rls import RuleNameUnanswered

    rule = 'id IN (SELECT id FROM "sales.payments" WHERE amount > 5)'
    two.state.rls_contexts["analyst"] = RLSContext({1: read_rule(rule)})
    with pytest.raises(RuleNameUnanswered):
        await _PATHS[path](two, _ORDERS_ALONE)


#: Domain sales' payments (2, in catalog pg, schema sales) beside domain hr's (7, in catalog pg2,
#: physical schema also sales), as governance's table map holds them with their catalog names.
_SHARED_SCHEMA = {
    "sales.payments": 2,
    "pg.sales.payments": 2,
    "hr.payments": 7,
    "pg2.sales.payments": 7,
}
_SHARED_DOMAIN_NAMES = frozenset({"sales.payments", "hr.payments"})


@pytest.mark.parametrize(
    ("said", "expected"),
    [
        ("sales.payments", ("sales", "payments")),
        ("hr.payments", ("hr", "payments")),
        ("pg2.sales.payments", ("hr", "payments")),
        ("pg.sales.payments", ("sales", "payments")),
    ],
)
def test_a_domain_name_and_a_catalog_name_each_read_their_own_table(said, expected):
    """With the catalog names in the map too, the domain-qualified name is still the domain's
    table and not ambiguous with the other catalog's ``sales.payments``; the other table is read
    by its own domain's name and its catalog-physical name."""
    from provisa.compiler.rls import name_tables_as_registered

    parsed = read_rule(f"id IN (SELECT id FROM {said})")
    assert name_tables_as_registered(parsed, _SHARED_SCHEMA, _SHARED_DOMAIN_NAMES) == []
    (table,) = parsed.find_all(exp.Table)
    assert (table.db, table.name) == expected


def test_a_schema_two_sources_share_with_no_domain_of_that_name_is_ambiguous():
    """Two sources' ``public.customers``, neither domain named public: the schema-qualified name
    is more than one table's, refused, never whichever was registered last."""
    from provisa.compiler.rls import name_tables_as_registered

    table_map = {
        "eu.customers": 1,
        "pg_eu.public.customers": 1,
        "us.customers": 2,
        "pg_us.public.customers": 2,
        "public.customers": 2,
    }
    parsed = read_rule("id IN (SELECT id FROM public.customers)")
    (problem,) = name_tables_as_registered(
        parsed, table_map, frozenset({"eu.customers", "us.customers"})
    )
    assert "more than one" in problem


def _row(table_id: int, name: str, domain: str, schema: str, source: str) -> dict:
    return {
        "id": table_id,
        "table_name": name,
        "domain_id": domain,
        "schema_name": schema,
        "source_id": source,
        "columns": [{"column_name": c, "data_type": "integer"} for c in ("id", "amount")],
    }


_ORDERS_ROW = _row(1, "orders", "sales", "public", "pg")


@pytest.mark.parametrize(
    "rule",
    [
        'id IN (SELECT "Payments".id FROM "Payments" WHERE "Payments".amount > 5)',
        "id IN (SELECT id FROM PAYMENTS)",
        "id IN (SELECT payments.id FROM public.payments WHERE payments.amount > 5)",
        "id IN (SELECT id FROM pg.public.payments)",
        "id IN (SELECT id FROM sales.payments)",
    ],
)
def test_the_validator_accepts_every_form_the_query_path_resolves(rule):
    from provisa.compiler.rls_validate import validate_rls_predicate

    registry = [_ORDERS_ROW, _row(2, "payments", "sales", "public", "pg")]
    assert validate_rls_predicate(rule, [_ORDERS_ROW], registry, naming=PLAIN_NAMING) is None


def test_the_validator_reads_a_domain_name_as_the_domains_table_where_a_schema_shares_it():
    from provisa.compiler.rls_validate import validate_rls_predicate

    registry = [
        _ORDERS_ROW,
        _row(7, "payments", "hr", "sales", "pg2"),
        _row(2, "payments", "sales", "sales", "pg"),
    ]
    rule = "id IN (SELECT id FROM sales.payments WHERE amount > 5)"
    assert validate_rls_predicate(rule, [_ORDERS_ROW], registry, naming=PLAIN_NAMING) is None


@pytest.mark.parametrize(
    "rule",
    [
        'id IN (SELECT id FROM "sales.payments")',
        "id IN (SELECT id FROM read_csv('payments.csv'))",
        "id IN (SELECT id FROM other.public.payments)",
    ],
)
def test_the_validator_refuses_what_the_query_path_refuses(rule):
    from provisa.compiler.rls_validate import validate_rls_predicate

    registry = [_ORDERS_ROW, _row(2, "payments", "sales", "public", "pg")]
    assert validate_rls_predicate(rule, [_ORDERS_ROW], registry, naming=PLAIN_NAMING) is not None
