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

from provisa.entities.governance import LinkInput, link_inputs, with_link_masks, with_link_rules
from provisa.security.masking import MaskingRule, MaskType, mask_expression

#: The registered id of domain crm\'s link view.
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


def _sql(rule: exp.Expr) -> str:
    return rule.sql(dialect="postgres")


def _rule_of(rules: list[dict], role: str) -> str | None:
    found = [r for r in rules if r["role_id"] == role and r["table_id"] == _LINK]
    assert len(found) <= 1, found
    return _sql(found[0]["filter_expr"]) if found else None


def test_the_inputs_are_each_served_link_tables_tagged_columns():
    declared = [
        {"entity": "party", "table_id": 7, "domain_id": "crm", "table_name": "customers",
         "column_name": "email"},
        {"entity": "party", "table_id": 9, "domain_id": "billing", "table_name": "accounts",
         "column_name": "email"},
    ]  # fmt: skip
    assert link_inputs(declared, {"crm": _LINK}) == [
        LinkInput(_LINK, 7, "crm", "customers", "email")
    ]
    assert LinkInput(_LINK, 7, "crm", "customers", "email").source_ref == "customers.email"


def test_a_role_that_cannot_see_an_input_column_reads_none_of_its_links():
    tables = [_table(_CUSTOMERS, "customers", ["a"]), _table(_LEADS, "leads", ["a", "b"])]
    rules = with_link_rules([], tables, _INPUTS, ["a", "b"])
    assert _rule_of(rules, "a") is None
    assert _rule_of(rules, "b") == "source_ref <> 'customers.email'"


def test_an_input_table_missing_from_the_build_reads_no_links():
    rules = with_link_rules([], [_table(_LEADS, "leads", ["a"])], _INPUTS, ["a"])
    assert _rule_of(rules, "a") == "source_ref <> 'customers.email'"


def test_a_row_rule_on_an_input_table_is_a_semi_join_on_that_input():
    tables = [_table(_CUSTOMERS, "customers", ["a"]), _table(_LEADS, "leads", ["a"])]
    resolved = [
        {"role_id": "a", "table_id": _CUSTOMERS, "right": "R",
         "filter_expr": sqlglot.parse_one("id > 1", read="postgres")},
    ]  # fmt: skip
    rules = with_link_rules(resolved, tables, _INPUTS, ["a"])
    assert _rule_of(rules, "a") == (
        "(source_ref <> 'customers.email') OR (raw_value IN "
        '(SELECT "email" FROM "crm"."customers" WHERE id > 1))'
    )
    # The input table keeps its own rule.
    assert [r for r in rules if r["table_id"] == _CUSTOMERS] == resolved


def test_a_write_rule_on_an_input_is_no_read_of_its_links():
    tables = [_table(_CUSTOMERS, "customers", ["a"]), _table(_LEADS, "leads", ["a"])]
    resolved = [
        {"role_id": "a", "table_id": _CUSTOMERS, "right": "U",
         "filter_expr": sqlglot.parse_one("id > 1", read="postgres")},
    ]  # fmt: skip
    assert _rule_of(with_link_rules(resolved, tables, _INPUTS, ["a"]), "a") is None


def test_the_link_tables_own_resolved_rules_are_replaced_by_the_derived_ones():
    # A domain rule over the domain's tables names their columns, not the link table's: the
    # link table is governed by its inputs alone.
    tables = [_table(_CUSTOMERS, "customers", ["a"]), _table(_LEADS, "leads", ["a"])]
    resolved = [
        {"role_id": "a", "table_id": _LINK, "right": "R",
         "filter_expr": sqlglot.parse_one("region = 'eu'", read="postgres")},
    ]  # fmt: skip
    assert with_link_rules(resolved, tables, _INPUTS, ["a"]) == []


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
