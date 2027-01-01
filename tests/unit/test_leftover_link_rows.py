# Copyright (c) 2026 Kenneth Stott
# Canary: 3f6c2a1e-8d4b-4c7a-9e51-0b2d7f9a4c63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 GOVERNANCE: a link or edge row is served to a role only as far as the role reads the
input it was drawn from, and a row no current input is the source of is served to nobody. Each
derived rule is run against real rows."""

# Requirements: REQ-2281

from __future__ import annotations

import duckdb
import pytest
import sqlglot
from sqlglot import exp

from provisa.core.models import DERIVED_SOURCE_ID
from provisa.entities.governance import EdgeInput, LinkInput, link_inputs, with_link_rules
from provisa.entities.served import VIEW_SCHEMA, edge_table, link_table

_CUSTOMERS, _ORDERS = 7, 8


def _view_row(view) -> dict:
    """The registered row of entity view ``view`` with the id it is served under."""
    return {
        "id": {"links": 9001, "edges": 9002}[view.kind],
        "source_id": DERIVED_SOURCE_ID,
        "schema_name": VIEW_SCHEMA,
        "domain_id": view.domain_id,
        "table_name": view.table_name,
        "columns": [],
    }


_LINK_ROW = _view_row(link_table("crm"))
_EDGE_ROW = _view_row(edge_table("crm"))
_LINK, _EDGE = _LINK_ROW["id"], _EDGE_ROW["id"]


def _table(tid: int, name: str, columns: dict[str, list[str]]) -> dict:
    return {
        "id": tid,
        "domain_id": "crm",
        "table_name": name,
        "columns": [{"column_name": c, "visible_to": r} for c, r in columns.items()],
    }


def _tables(email_to: list[str]) -> list[dict]:
    return [
        _table(_CUSTOMERS, "customers", {"id": ["full", "part"], "email": email_to}),
        _table(_ORDERS, "orders", {"id": ["full", "part"], "customer_id": ["full"]}),
        _LINK_ROW,
        _EDGE_ROW,
    ]


def _roles(*ids: str) -> list[dict]:
    return [{"id": i, "domain_access": ["*"]} for i in ids]


@pytest.fixture
def db():
    con = duckdb.connect()
    con.execute("CREATE SCHEMA crm")
    con.execute("CREATE TABLE crm.customers (id INTEGER, email TEXT)")
    con.execute("INSERT INTO crm.customers VALUES (1, 'a@x'), (2, 'b@x')")
    con.execute("CREATE TABLE crm.orders (id INTEGER, customer_id TEXT)")
    con.execute("INSERT INTO crm.orders VALUES (1, 'c-1')")
    con.execute("CREATE TABLE links (source_ref TEXT, raw_value TEXT)")
    con.execute(
        "INSERT INTO links VALUES ('customers.email', 'a@x'), ('customers.email', 'b@x'),"
        " ('orders.customer_id', 'c-1'), ('vendors.name', 'Acme'), ('customers.name', 'Bo')"
    )
    con.execute("CREATE TABLE edges (source_ref TEXT, source_row TEXT)")
    con.execute("INSERT INTO edges VALUES ('orders#1', 'r1'), ('orders#2', 'r2')")
    yield con
    con.close()


def _rules(rules: list[dict], table_id: int) -> dict[str, exp.Expr]:
    out: dict[str, exp.Expr] = {}
    for r in rules:
        if r["table_id"] == table_id:
            assert r["role_id"] not in out
            out[r["role_id"]] = r["filter_expr"]
    return out


def _served(db, table: str, rule: exp.Expr | None, column: str = "raw_value") -> list[str]:
    where = "" if rule is None else f" WHERE {rule.sql(dialect='duckdb')}"
    return sorted(r[0] for r in db.execute(f"SELECT {column} FROM {table}{where}").fetchall())


_EMAIL = LinkInput(_LINK, _CUSTOMERS, "crm", "customers", "email")


def test_a_row_no_input_is_the_source_of_is_served_to_no_reader(db):
    rules = _rules(with_link_rules([], _tables(["full"]), [_EMAIL], _roles("full", "part")), _LINK)
    assert _served(db, "links", rules.get("full")) == ["a@x", "b@x"]
    assert _served(db, "links", rules.get("part")) == []


def test_a_row_rule_on_the_input_still_admits_only_its_rows(db):
    resolved = [
        {"role_id": "full", "table_id": _CUSTOMERS, "right": "R",
         "filter_expr": sqlglot.parse_one("id = 1", read="postgres")},
    ]  # fmt: skip
    rules = _rules(with_link_rules(resolved, _tables(["full"]), [_EMAIL], _roles("full")), _LINK)
    assert _served(db, "links", rules.get("full")) == ["a@x"]


def test_a_link_table_no_input_feeds_any_more_serves_nothing(db):
    rules = with_link_rules([], _tables(["full"]), [], _roles("full", "part"))
    held = _rules(rules, _LINK)
    assert set(held) == {"full", "part"}
    assert all(_served(db, "links", r) == [] for r in held.values())


def test_the_link_tables_resolved_rule_gives_way_with_no_input_left(db):
    resolved = [
        {"role_id": "full", "table_id": _LINK, "right": "R",
         "filter_expr": sqlglot.parse_one("1 = 1", read="postgres")},
    ]  # fmt: skip
    held = _rules(with_link_rules(resolved, _tables(["full"]), [], _roles("full")), _LINK)
    assert _served(db, "links", held["full"]) == []


def test_an_edge_row_no_input_is_the_source_of_is_served_to_nobody(db):
    stating = EdgeInput(_EDGE, _ORDERS, "crm", "orders", "orders#1", ("customer_id",))
    rules = _rules(with_link_rules([], _tables(["full"]), [stating], _roles("full", "part")), _EDGE)
    assert _served(db, "edges", rules.get("full"), "source_row") == ["r1"]
    assert _served(db, "edges", rules.get("part"), "source_row") == []


def _declared(suggested: tuple = ()) -> list[dict]:
    return [
        {"entity": "party", "table_id": _ORDERS, "domain_id": "crm", "table_name": "orders",
         "column_name": "id", "formula": None, "suggested": suggested},
    ]  # fmt: skip


def test_a_candidate_from_a_suggested_column_is_served_to_its_reader_only(db):
    inputs = link_inputs(_declared((("customer_id", "rel-1", 0.8),)), {"crm": _LINK}, {})
    assert LinkInput(_LINK, _ORDERS, "crm", "orders", "customer_id") in inputs
    rules = _rules(with_link_rules([], _tables(["full"]), inputs, _roles("full", "part")), _LINK)
    assert _served(db, "links", rules.get("full")) == ["c-1"]
    assert _served(db, "links", rules.get("part")) == []


def test_two_inputs_of_one_reference_withhold_it_where_either_is_unread(db):
    # Two registered tables of one name in a domain draw links of one source_ref.
    twin = LinkInput(_LINK, 99, "crm", "customers", "email")
    tables = [*_tables(["full", "part"]), _table(99, "customers", {"email": ["full"]})]
    rules = _rules(with_link_rules([], tables, [_EMAIL, twin], _roles("full", "part")), _LINK)
    assert _served(db, "links", rules.get("full")) == ["a@x", "b@x"]
    assert _served(db, "links", rules.get("part")) == []
