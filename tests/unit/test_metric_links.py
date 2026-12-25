# Copyright (c) 2026 Kenneth Stott
# Canary: 3a33e767-7d8f-401b-934a-a863fa0cf139
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The ids a metric's panel links by are the server's, and none is given for a thing its reader is
not answered (REQ-2259, REQ-1958)."""

# Requirements: REQ-2259, REQ-1317, REQ-1319, REQ-1958

from __future__ import annotations

import pytest

from provisa.api.admin._metric_links import MetricLinks
from provisa.api.admin.catalog_scope import CatalogScope
from provisa.api.admin.read_rights import DependentsReader
from provisa.compiler.metric_expand import expression_references

pytestmark = pytest.mark.unit


def _table(table_id, name, domain, *columns, alias=None, view_metrics=None):
    return {
        "id": table_id,
        "table_name": name,
        "alias": alias,
        "domain_id": domain,
        "view_metrics": view_metrics,
        "columns": [{"column_name": c, "alias": None, "is_primary_key": False} for c in columns],
    }


TABLES = [
    _table(1, "orders", "sales", "amount", "status"),
    _table(2, "raw_invoices", "finance", "amount", alias="invoices"),
    _table(3, "dim_date", "sales", "year"),
    _table(4, "revenue_by_status", "sales", view_metrics={"metrics": ["revenue"]}),
    _table(5, "revenue_by_payer", "finance", view_metrics={"metrics": ["revenue"]}),
    _table(6, "costs_by_status", "sales", view_metrics={"metrics": ["costs"]}),
]
SERVED = {1: {"amount"}, 3: {"year"}, 4: set()}


def _links(*, whole: bool = False) -> MetricLinks:
    """The links of a reader served orders.amount, dim_date and one view, in domain sales."""
    scope = CatalogScope(
        whole=whole,
        reach=frozenset({"sales"}),
        served=SERVED,
        governance=False,
        role="sales_reader",
        compiled=frozenset(t["id"] for t in TABLES),
    )
    reader = DependentsReader(
        column=scope.lists_column,
        metric=lambda row: True,
        term=lambda domains: whole or not domains or "sales" in domains,
        command=lambda name: True,
        agent=lambda row: True,
    )
    return MetricLinks(scope, reader, TABLES, {7: {"sales"}, 8: {"finance"}})


def _parts(links: MetricLinks, expression: str) -> list[tuple[str, int | None, str | None]]:
    parts = links.expression_parts("m", expression)
    assert "".join(p.text for p in parts) == expression
    return [(p.text, p.table_id, p.column) for p in parts]


def test_an_expression_is_cut_where_it_names_a_table_or_a_column():
    assert _parts(_links(whole=True), 'SUM(orders.amount) / SUM("invoices".Amount)') == [
        ("SUM(", None, None),
        ("orders", 1, None),
        (".", None, None),
        ("amount", 1, "amount"),
        (") / SUM(", None, None),
        # A table by its alias and a column in any case: the ids are of what they name.
        ('"invoices"', 2, None),
        (".", None, None),
        ("Amount", 2, "amount"),
        (")", None, None),
    ]


def test_what_the_reader_is_not_answered_stays_plain_text():
    assert _parts(_links(), "SUM(orders.amount) FILTER (WHERE orders.status = 'x')") == [
        ("SUM(", None, None),
        ("orders", 1, None),
        (".", None, None),
        ("amount", 1, "amount"),
        (") FILTER (WHERE ", None, None),
        ("orders", 1, None),
        (".status = 'x')", None, None),
    ]
    assert _parts(_links(), "SUM(invoices.amount)") == [("SUM(invoices.amount)", None, None)]


@pytest.mark.parametrize(
    "expression", ["metric('a') / metric('b')", "SUM(gone.amount)", "'orders.amount'"]
)
def test_text_naming_no_registered_table_is_left_whole(expression):
    assert _parts(_links(whole=True), expression) == [(expression, None, None)]


def test_a_counted_table_is_named_and_its_star_is_not():
    assert _parts(_links(whole=True), "COUNT(orders.*)") == [
        ("COUNT(", None, None),
        ("orders", 1, None),
        (".*)", None, None),
    ]


def test_the_term_and_the_fact_carry_their_ids_only_when_readable():
    links = _links()
    assert [links.term_id(t) for t in (7, 8, 9, None)] == [7, None, 9, None]
    assert [links.fact_table_id(f) for f in ("orders", "invoices", None)] == [1, None, None]
    assert _links(whole=True).fact_table_id("invoices") == 2


def test_only_the_domains_the_reader_is_listed_are_linked():
    assert _links().listed_domains(["finance", "sales"]) == ["sales"]
    assert _links(whole=True).listed_domains(["finance", "sales"]) == ["finance", "sales"]


def test_a_dimension_names_its_table_its_column_and_its_path():
    got = _links().dimension_columns(["orders.amount", "ship_date.dim_date.year"])
    assert [(d.name, d.table_id, d.table, d.column, d.path) for d in got] == [
        ("orders.amount", 1, "orders", "amount", []),
        ("ship_date.dim_date.year", 3, "dim_date", "year", ["ship_date"]),
    ]


def test_the_views_composed_from_it_are_those_the_reader_is_answered():
    def named(links: MetricLinks) -> list[tuple[int, str]]:
        return [(v.table_id, v.name) for v in links.dependent_views("revenue")]

    assert named(_links()) == [(4, "revenue_by_status")]
    assert named(_links(whole=True)) == [(4, "revenue_by_status"), (5, "revenue_by_payer")]


@pytest.mark.parametrize("column", ["date", "type", "year", "user", "order", '"order"'])
def test_a_column_named_by_a_keyword_is_found_in_the_text(column):
    text = f"SUM(orders.{column}::numeric) FILTER (WHERE orders.{column} > 0)"
    named = [text[a:b] for a, b, _table, _column in expression_references("m", text)]
    assert named == ["orders", column, "orders", column]
