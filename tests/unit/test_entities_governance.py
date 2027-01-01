# Copyright (c) 2026 Kenneth Stott
# Canary: 5d3f8a2e-6c41-4b7e-9a10-2f8e7c3b9d64
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 GOVERNANCE: a domain's link table is governed by the inputs it draws on -- a role
that cannot see an input column reads none of its links, a row rule on an input table is a
semi-join on that input, and a mask on an input column masks the raw values drawn from it."""

# Requirements: REQ-2281

from __future__ import annotations

import sqlglot
from sqlglot import exp

from provisa.entities.governance import (
    LinkInput,
    link_inputs,
    views_behind,
    with_link_masks,
    with_link_rules,
)
from provisa.security.masking import MaskingRule, MaskType, mask_expression

#: The registered id of domain crm's link view (REQ-2281, amended 2026-12-01).
_LINK = 9001
_CUSTOMERS = 7
_LEADS = 8
_INPUTS = (
    LinkInput(_LINK, _CUSTOMERS, "crm", "customers", "email"),
    LinkInput(_LINK, _LEADS, "crm", "leads", "email"),
)


def _table(tid: int, name: str, readers: list[str]) -> dict:
    return {
        "id": tid,
        "domain_id": "crm",
        "table_name": name,
        "columns": [
            {"column_name": "id", "visible_to": ["a", "b"]},
            {"column_name": "email", "visible_to": readers},
        ],
    }


def _roles(*ids: str, reach: tuple[str, ...] = ("*",)) -> list[dict]:
    """Roles reaching ``reach``, as the schema build flattens them (every data domain: ``*``)."""
    return [{"id": i, "domain_access": list(reach)} for i in ids]


def _sql(rule: exp.Expr) -> str:
    return rule.sql(dialect="postgres")


def _rule_of(rules: list[dict], role: str) -> str | None:
    found = [r for r in rules if r["role_id"] == role and r["table_id"] == _LINK]
    assert len(found) <= 1, found
    return _sql(found[0]["filter_expr"]) if found else None


def test_the_inputs_are_each_served_link_tables_tagged_columns():
    declared = [
        {"entity": "party", "table_id": 7, "domain_id": "crm", "table_name": "customers",
         "column_name": "email", "formula": None, "suggested": ()},
        {"entity": "party", "table_id": 9, "domain_id": "billing", "table_name": "accounts",
         "column_name": "email", "formula": None, "suggested": ()},
    ]  # fmt: skip
    assert link_inputs(declared, {"crm": _LINK}, {}) == [
        LinkInput(_LINK, 7, "crm", "customers", "email")
    ]
    assert LinkInput(_LINK, 7, "crm", "customers", "email").source_ref == "customers.email"


def test_a_role_that_cannot_see_an_input_column_reads_none_of_its_links():
    tables = [_table(_CUSTOMERS, "customers", ["a"]), _table(_LEADS, "leads", ["a", "b"])]
    rules = with_link_rules([], tables, _INPUTS, _roles("a", "b"))
    assert _rule_of(rules, "a") == "source_ref IN ('customers.email', 'leads.email')"
    assert _rule_of(rules, "b") == (
        "(source_ref IN ('customers.email', 'leads.email')) AND (source_ref <> 'customers.email')"
    )


def test_an_input_table_missing_from_the_build_reads_no_links():
    rules = with_link_rules([], [_table(_LEADS, "leads", ["a"])], _INPUTS, _roles("a"))
    assert _rule_of(rules, "a") == (
        "(source_ref IN ('customers.email', 'leads.email')) AND (source_ref <> 'customers.email')"
    )


def test_a_row_rule_on_an_input_table_is_a_semi_join_on_that_input():
    tables = [_table(_CUSTOMERS, "customers", ["a"]), _table(_LEADS, "leads", ["a"])]
    resolved = [
        {"role_id": "a", "table_id": _CUSTOMERS, "right": "R",
         "filter_expr": sqlglot.parse_one("id > 1", read="postgres")},
    ]  # fmt: skip
    rules = with_link_rules(resolved, tables, _INPUTS, _roles("a"))
    assert _rule_of(rules, "a") == (
        "(source_ref IN ('customers.email', 'leads.email')) AND ((source_ref <> 'customers.email') OR (raw_value IN "
        '(SELECT "email" FROM "crm"."customers" WHERE id > 1)))'
    )
    # The input table keeps its own rule.
    assert [r for r in rules if r["table_id"] == _CUSTOMERS] == resolved


def test_a_write_rule_on_an_input_is_no_read_of_its_links():
    tables = [_table(_CUSTOMERS, "customers", ["a"]), _table(_LEADS, "leads", ["a"])]
    resolved = [
        {"role_id": "a", "table_id": _CUSTOMERS, "right": "U",
         "filter_expr": sqlglot.parse_one("id > 1", read="postgres")},
    ]  # fmt: skip
    assert _rule_of(with_link_rules(resolved, tables, _INPUTS, _roles("a")), "a") == (
        "source_ref IN ('customers.email', 'leads.email')"
    )


def test_the_link_tables_own_resolved_rules_are_replaced_by_the_derived_ones():
    # A domain rule over the domain's tables names their columns, not the link table's: the
    # link table is governed by its inputs alone.
    tables = [_table(_CUSTOMERS, "customers", ["a"]), _table(_LEADS, "leads", ["a"])]
    resolved = [
        {"role_id": "a", "table_id": _LINK, "right": "R",
         "filter_expr": sqlglot.parse_one("region = 'eu'", read="postgres")},
    ]  # fmt: skip
    rules = with_link_rules(resolved, tables, _INPUTS, _roles("a"))
    assert [r["table_id"] for r in rules] == [_LINK]
    assert _rule_of(rules, "a") == "source_ref IN ('customers.email', 'leads.email')"


def test_a_mask_on_an_input_column_masks_the_raw_values_drawn_from_it():
    stars = MaskingRule(mask_type=MaskType.constant, value="***")
    rules = {(_CUSTOMERS, "a"): {"email": (stars, "varchar")}, (_CUSTOMERS, "b"): {}}
    out = with_link_masks(rules, _INPUTS)
    rule, dtype = out[(_LINK, "a")]["raw_value"]
    assert dtype == "varchar"
    column = exp.column("raw_value", table="l", quoted=True)
    assert mask_expression(rule, column, dtype).sql(dialect="postgres") == (
        'CASE WHEN "l"."source_ref" = \'customers.email\' THEN \'***\' ELSE "l"."raw_value" END'
    )
    assert (_LINK, "b") not in out
    assert out[(_CUSTOMERS, "a")] == rules[(_CUSTOMERS, "a")]


def test_each_masked_input_is_its_own_branch():
    stars = MaskingRule(mask_type=MaskType.constant, value="***")
    dots = MaskingRule(mask_type=MaskType.regex, pattern="^.*$", replace="...")
    rules = {
        (_CUSTOMERS, "a"): {"email": (stars, "varchar")},
        (_LEADS, "a"): {"email": (dots, "varchar")},
    }
    rule, _ = with_link_masks(rules, _INPUTS)[(_LINK, "a")]["raw_value"]
    sql = mask_expression(rule, exp.column("raw_value", quoted=True), "varchar").sql(
        dialect="postgres"
    )
    assert sql.startswith("CASE WHEN \"source_ref\" = 'customers.email' THEN '***' WHEN ")
    assert "'leads.email' THEN PROVISA_REGEX_REPLACE(" in sql


def test_a_faked_input_column_reads_as_the_complete_mask_in_its_links():
    fake = MaskingRule(mask_type=MaskType.fake, fake="email")
    rule, _ = with_link_masks({(_CUSTOMERS, "a"): {"email": (fake, "varchar")}}, _INPUTS)[
        (_LINK, "a")
    ]["raw_value"]
    sql = mask_expression(rule, exp.column("raw_value", quoted=True), "varchar").sql(
        dialect="postgres"
    )
    assert "'customers.email' THEN '****'" in sql


def test_a_mask_on_an_input_column_masks_its_normalized_values_too():
    stars = MaskingRule(mask_type=MaskType.constant, value="***")
    out = with_link_masks({(_CUSTOMERS, "a"): {"email": (stars, "varchar")}}, _INPUTS)
    rule, _ = out[(_LINK, "a")]["norm_value"]
    sql = mask_expression(rule, exp.column("norm_value", quoted=True), "varchar").sql(
        dialect="postgres"
    )
    assert sql == "CASE WHEN \"source_ref\" = 'customers.email' THEN '***' ELSE \"norm_value\" END"


# --- an input that is a view ----------------------------------------------------------------------

_ORDERS, _V = 11, 12
#: ``crm.v``, a view of ``crm.customers``, grounded as a link input of its own.
_VIEW = LinkInput(_LINK, _V, "crm", "v", "email", frozenset({_CUSTOMERS}))


def _registered(tid: int, name: str, view_sql: str | None = None) -> dict:
    return {
        "id": tid,
        "source_id": "pg" if view_sql is None else "__derived__",
        "domain_id": "crm",
        "schema_name": "public",
        "table_name": name,
        "view_sql": view_sql,
    }


def test_the_tables_behind_a_view_are_told_at_any_depth():
    tables = [
        _registered(_CUSTOMERS, "customers"),
        _registered(_ORDERS, "orders"),
        _registered(_V, "v", "SELECT email FROM crm.customers"),
        _registered(13, "w", "SELECT v.email FROM crm.v v JOIN crm.orders o ON o.id = v.id"),
        _registered(14, "x", "SELECT email FROM crm.nowhere"),
    ]
    assert views_behind(tables, {}) == {
        _V: frozenset({_CUSTOMERS}),
        13: frozenset({_V, _CUSTOMERS, _ORDERS}),
        14: None,
    }


def test_a_row_rule_behind_a_view_input_withholds_its_links():
    tables = [_table(_CUSTOMERS, "customers", ["a"]), _table(_V, "v", ["a"])]
    resolved = [
        {"role_id": "a", "table_id": _CUSTOMERS, "right": "R",
         "filter_expr": sqlglot.parse_one("id > 1", read="postgres")},
    ]  # fmt: skip
    assert _rule_of(with_link_rules(resolved, tables, [_VIEW], _roles("a")), "a") == (
        "(source_ref IN ('v.email')) AND (source_ref <> 'v.email')"
    )
    assert _rule_of(with_link_rules([], tables, [_VIEW], _roles("a")), "a") == (
        "source_ref IN ('v.email')"
    )


def test_a_view_input_whose_tables_cannot_be_told_reads_no_links():
    tables = [_table(_V, "v", ["a"])]
    unknown = LinkInput(_LINK, _V, "crm", "v", "email", None)
    assert _rule_of(with_link_rules([], tables, [unknown], _roles("a")), "a") == (
        "(source_ref IN ('v.email')) AND (source_ref <> 'v.email')"
    )


def test_a_mask_behind_a_view_input_masks_its_links_whole():
    partial = MaskingRule(mask_type=MaskType.regex, pattern="^.*$", replace="...")
    rules = {(_CUSTOMERS, "a"): {"id": (partial, "integer")}, (_V, "a"): {}}
    out = with_link_masks(rules, [_VIEW])
    for column in ("raw_value", "norm_value"):
        rule, _ = out[(_LINK, "a")][column]
        sql = mask_expression(rule, exp.column(column, quoted=True), "varchar").sql(
            dialect="postgres"
        )
        assert "'v.email' THEN '****'" in sql


# --- a view input read through tables narrowed for the role ----------------------------------------

_PEOPLE, _TAX = 21, 22
_SALES_LINK = 9002


def _people(domain: str = "sales", ssn_to: tuple[str, ...] = ("admin",)) -> dict:
    return {
        "id": _PEOPLE, "source_id": "pg", "domain_id": domain, "schema_name": "public",
        "table_name": "people", "view_sql": None,
        "columns": [
            {"column_name": "id", "visible_to": ["analyst", "admin"]},
            {"column_name": "ssn", "visible_to": list(ssn_to)},
        ],
    }  # fmt: skip


def _tax_view(sql: str = "SELECT ssn AS tax_id FROM sales.people") -> dict:
    """``sales.v``: a view whose ``tax_id`` every role is granted, read from ``people``."""
    return {
        "id": _TAX, "source_id": "__derived__", "domain_id": "sales", "schema_name": "public",
        "table_name": "v", "view_sql": sql,
        "columns": [{"column_name": "tax_id", "visible_to": ["analyst", "admin"]}],
    }  # fmt: skip


#: A role's rule on the sales link table: rows of its one input, and none of them.
_TAX_ONLY = "source_ref IN ('v.tax_id')"
_NO_TAX = f"({_TAX_ONLY}) AND (source_ref <> 'v.tax_id')"


def _tax_rules(tables: list[dict], roles: list[dict]) -> dict[str, str | None]:
    declared = [
        {
            "table_id": _TAX,
            "domain_id": "sales",
            "table_name": "v",
            "column_name": "tax_id",
            "formula": None,
            "suggested": (),
        },
    ]
    inputs = link_inputs(declared, {"sales": _SALES_LINK}, views_behind(tables, {}))
    rules = with_link_rules([], tables, inputs, roles)
    out: dict[str, str | None] = {r["id"]: None for r in roles}
    for r in rules:
        assert r["table_id"] == _SALES_LINK
        out[r["role_id"]] = _sql(r["filter_expr"])
    return out


def test_a_view_input_over_a_column_the_role_is_not_served_reads_no_links():
    # The view renames people.ssn, which only admin is served, and grants it to analyst too.
    assert _tax_rules([_people(), _tax_view()], _roles("analyst", "admin")) == {
        "analyst": _NO_TAX,
        "admin": _TAX_ONLY,
    }


def test_a_view_input_over_a_domain_the_role_does_not_reach_reads_no_links():
    tables = [_people("hr", ("analyst", "admin")), _tax_view("SELECT ssn AS tax_id FROM hr.people")]
    assert _tax_rules(tables, _roles("analyst", reach=("sales",))) == {"analyst": _NO_TAX}
    assert _tax_rules(tables, _roles("analyst", reach=("sales", "hr"))) == {"analyst": _TAX_ONLY}


def test_a_view_input_over_a_table_the_build_does_not_serve_reads_no_links():
    tables = [_tax_view()]
    behind = LinkInput(_SALES_LINK, _TAX, "sales", "v", "tax_id", frozenset({_PEOPLE}))
    [rule] = with_link_rules([], tables, [behind], _roles("admin"))
    assert _sql(rule["filter_expr"]) == _NO_TAX


def test_a_view_that_calls_a_command_cannot_be_told():
    # A command reads the tables it is given: what a call returns may be any of them.
    called = _tax_view("SELECT x AS tax_id FROM clips('people')")
    assert views_behind([_people(ssn_to=("analyst", "admin")), called], {}) == {_TAX: None}
    assert _tax_rules([_people(ssn_to=("analyst", "admin")), called], _roles("analyst")) == {
        "analyst": _NO_TAX
    }


def _orders(tid: int, domain: str, source: str, sql: str | None = None, name: str = "orders"):
    return {
        "id": tid, "source_id": source, "domain_id": domain, "schema_name": "public",
        "table_name": name, "view_sql": sql, "columns": [],
    }  # fmt: skip


def test_a_reference_is_read_as_every_table_it_may_name():
    tables = [
        _orders(1, "sales", "pg"),
        _orders(4, "hr", "pg2"),
        _orders(2, "sales", "__derived__", "SELECT * FROM sales.orders", "v1"),
        _orders(3, "sales", "__derived__", "SELECT * FROM public.orders", "v2"),
        _orders(5, "sales", "__derived__", 'SELECT * FROM "pg_prod"."public"."orders"', "v3"),
        _orders(6, "sales", "__derived__", "SELECT * FROM v1", "v4"),
    ]
    assert views_behind(tables, {"pg": "pg_prod", "pg2": "pg2_prod"}) == {
        2: frozenset({1}),
        # Two sources hold a public.orders: a reader's statement reads one of them.
        3: frozenset({1, 4}),
        # By the source's engine catalog, as a lowered view body names it.
        5: frozenset({1}),
        6: frozenset({2, 1}),
    }
