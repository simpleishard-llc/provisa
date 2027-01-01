# Copyright (c) 2026 Kenneth Stott
# Canary: 5e2a8c4f-9b1d-4c7e-a3f6-0d8b2e4c6a91
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 GOVERNANCE: a text link is visible only to a reader of both the text and the link
table (the scanned column is an input of its domain's link table), and a document never reveals a
table or column name its reader cannot see (each role's rule on the link table admits only the
schema mentions it sees)."""

# Requirements: REQ-2282

from __future__ import annotations

import sqlglot

from provisa.entities.governance import link_inputs, with_link_rules
from tests.unit.test_entities_governance import _roles
from provisa.entities.text.governance import (
    visible_edge,
    visible_targets,
    with_schema_mention_rules,
)
from provisa.entities.text.scope import ScanTarget, link_input_rows

#: The registered id of domain sales's link view (REQ-2281, amended 2026-12-01).
_LINK = 9001
_NOTES = 5
_CUSTOMERS = 7


def _tables() -> list[dict]:
    return [
        {
            "id": _NOTES,
            "domain_id": "sales",
            "table_name": "sales_notes",
            "columns": [{"column_name": "body", "visible_to": ["reader"]}],
        },
        {
            "id": _CUSTOMERS,
            "domain_id": "crm",
            "table_name": "customers",
            "columns": [
                {"column_name": "customer_email", "visible_to": ["reader"]},
                {"column_name": "ssn", "visible_to": []},
            ],
        },
    ]


def _sql(rule) -> str:
    return rule.sql(dialect="postgres")


def test_a_scanned_column_is_an_input_of_its_domains_link_table():
    target = ScanTarget(_NOTES, "pg", "public", "sales_notes", "sales", "body")
    (inp,) = link_inputs(link_input_rows([target]), {"sales": _LINK}, {})
    assert (inp.link_table_id, inp.source_ref) == (_LINK, "sales_notes.body")
    # A role not served the text reads none of its mentions.
    rules = with_link_rules([], _tables(), [inp], _roles("reader", "outsider"))
    by_role = {r["role_id"]: _sql(r["filter_expr"]) for r in rules}
    assert by_role["outsider"] == (
        "(source_ref IN ('sales_notes.body')) AND (source_ref <> 'sales_notes.body')"
    )
    # A reader of the text reads its mentions, and nothing drawn from another source.
    assert by_role["reader"] == "source_ref IN ('sales_notes.body')"


def test_a_role_sees_a_column_or_table_name_only_where_it_is_served_one():
    keys = ["7", "7.customer_email", "7.ssn", "99"]
    assert visible_targets(_tables(), keys, "reader") == ["7", "7.customer_email"]
    assert visible_targets(_tables(), keys, "outsider") == []


def test_each_roles_rule_admits_only_the_schema_mentions_it_sees():
    rules = with_schema_mention_rules(
        [], _tables(), [_LINK], ["7.customer_email", "7.ssn"], ["reader", "outsider"]
    )
    by_role = {r["role_id"]: _sql(r["filter_expr"]) for r in rules}
    assert by_role["reader"] == ("(entity <> 'text:schema') OR (hub_key IN ('7.customer_email'))")
    assert by_role["outsider"] == "entity <> 'text:schema'"


def test_the_schema_mention_rule_is_anded_with_the_rule_derived_from_the_inputs():
    target = ScanTarget(_NOTES, "pg", "public", "sales_notes", "sales", "body")
    derived = with_link_rules(
        [],
        _tables(),
        link_inputs(link_input_rows([target]), {"sales": _LINK}, {}),
        _roles("outsider"),
    )
    rules = with_schema_mention_rules(derived, _tables(), [_LINK], [], ["outsider"])
    assert len(rules) == 1
    sql = _sql(rules[0]["filter_expr"])
    assert "sales_notes.body" in sql and "text:schema" in sql
    assert sqlglot.parse_one(f"SELECT 1 WHERE {sql}", dialect="postgres") is not None


def test_an_edge_is_shown_to_a_reader_of_its_text_and_of_its_target():
    edge = {
        "source_domain": "policy",
        "source_table": "library_sections__p",
        "source_column": "body",
        "target_kind": "column",
        "target_key": "7.customer_email",
    }

    def judge(domains: set[str], columns: set[str], targets: set[str]) -> bool:
        return visible_edge(
            edge,
            reads_domain=lambda d: d in domains,
            sees_column=lambda _d, t, c: f"{t}.{c}" in columns,
            sees_target=lambda k: k in targets,
        )

    text = {"library_sections__p.body"}
    assert judge({"policy"}, text, {"7.customer_email"})
    assert not judge(set(), text, {"7.customer_email"})  # cannot read the domain
    assert not judge({"policy"}, set(), {"7.customer_email"})  # cannot read the text
    assert not judge({"policy"}, text, set())  # cannot see the column it names
