# Copyright (c) 2026 SimpleIsHard LLC
# Canary: bf4776df-2adf-4f85-964f-7e26c6be6aa0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A row rule's subquery reads the row's column of the row, wherever the rule is applied: it is
never read of a relation the client's statement supplies (REQ-039, REQ-1676, REQ-263).

Two places the rule is applied put something other than the row's physical relation around the
rule's subquery:

- a table registering a column at a path in a JSON column (REQ-151) is read through a derived
  relation exposing only the columns a level above reads, so a bare row column the guard admits
  inside the rule's subquery is read of the client's enclosing query, and a qualified one is not
  there at all;
- an UPDATE or DELETE applies the rule under the client's own alias of the target, so a client
  alias equal to the rule's subquery alias turns the rule's correlation with the row into a
  comparison of the rule's relation with itself.

Each is either refused by name or keeps only the rows the rule keeps."""

# Requirements: REQ-039, REQ-1676, REQ-263, REQ-151

from __future__ import annotations

import dataclasses

import duckdb
import pytest

from provisa.compiler.rls import RuleNameUnanswered
from provisa.compiler.stage2 import GovernanceContext
from provisa.compiler.write_admission import WriteNotAdmitted
from tests.governed_pg import Refused, governed_database
from tests.sql_text import apply_governance
from tests.unit import test_governed_relation_source_name as source

# --- a table with a path column ------------------------------------------------------------------

#: trips stores ``id, FareAmt, doc`` and registers ``tag`` at ``doc.tag``. Trip 1's fare matches
#: cell 1's; trip 2's (20) does not match cell 2's (99): the rule keeps trip 1 alone.
_REGISTERED = {
    "trips": [("id", "integer"), ("FareAmt", "integer"), ("doc", "json"), ("tag", "varchar")],
    "cells": [("id", "integer"), ("fare", "integer")],
}
_DUCKDB = """
CREATE SCHEMA s;
CREATE TABLE s.trips(id INT, "FareAmt" INT, doc JSON);
INSERT INTO s.trips VALUES (1, 10, '{"tag": "a"}'), (2, 20, '{"tag": "b"}');
CREATE TABLE s.cells(id INT, fare INT);
INSERT INTO s.cells VALUES (1, 10), (2, 99);
"""
_PG_TABLES = {
    "s.trips": [
        {"id": 1, "FareAmt": 10, "doc": '{"tag": "a"}'},
        {"id": 2, "FareAmt": 20, "doc": '{"tag": "b"}'},
    ],
    "s.cells": [{"id": 1, "fare": 10}, {"id": 2, "fare": 99}],
}
#: The client's statement supplies a column of the row's name around the table's read.
_QUERY = 'SELECT (SELECT max(t.id) FROM s.trips t) AS m FROM (SELECT 99 AS "FareAmt") x'
_RULES = {
    "bare": 'id IN (SELECT d.id FROM s.cells d WHERE d.fare = "FareAmt")',
    "qualified": 'id IN (SELECT d.id FROM s.cells d WHERE d.fare = trips."FareAmt")',
}


def _with_path(served):
    def wrapped(rule, mask):
        state = served(rule, mask)
        tables = state.contexts["analyst"].tables
        for key, meta in list(tables.items()):
            tables[key] = dataclasses.replace(meta, source_type="postgresql")
        for table in state.tables:
            for column in table["columns"]:
                column["visible_to"] = ["analyst"]
                if (table["table_name"], column["column_name"]) == ("trips", "tag"):
                    column["path"] = "doc.tag"
        return state

    return wrapped


@pytest.fixture
def path_model(monkeypatch):
    monkeypatch.setattr(source, "_REGISTERED", _REGISTERED)
    monkeypatch.setattr(source, "_served", _with_path(source._served))


@pytest.fixture(scope="module")
def pg(embedded_postgres):
    return governed_database(embedded_postgres, "test_rule_row_column_reaches_the_row")


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", list(_RULES))
async def test_a_path_tables_rule_reads_the_rows_column_on_postgres(
    monkeypatch, path_model, pg, rule
):
    try:
        physical = await source._physical(monkeypatch, _QUERY, _RULES[rule])
    except RuleNameUnanswered:
        return
    written = source._written(physical, "postgres")
    try:
        assert pg.answer(written, _PG_TABLES) == [(1,)], written
    except Refused as refused:
        pytest.fail(f"a rule that applies is refused by the engine: {refused}\n{written}")


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", list(_RULES))
async def test_a_path_tables_rule_reads_the_rows_column_on_duckdb(monkeypatch, path_model, rule):
    try:
        physical = await source._physical(monkeypatch, _QUERY, _RULES[rule])
    except RuleNameUnanswered:
        return
    written = source._written(physical, "duckdb")
    with duckdb.connect() as con:
        con.execute(_DUCKDB)
        assert con.execute(written).fetchall() == [(1,)], written


# --- a write under the client's alias ------------------------------------------------------------

_ORDERS_RULE = "id IN (SELECT d.id FROM public.cells d WHERE d.fare = orders.fare)"
_ROWS = {
    "public.orders": [{"id": 1, "fare": 10}, {"id": 2, "fare": 20}],
    "public.cells": [{"id": 1, "fare": 10}, {"id": 2, "fare": 99}],
}


def _gov() -> GovernanceContext:
    gov = GovernanceContext()
    gov.role_id = "customer"
    gov.can_write = True
    gov.table_map = {"public.orders": 1, "orders": 1, "public.cells": 2, "cells": 2}
    gov.all_columns = {
        1: [("id", "integer"), ("fare", "integer")],
        2: [("id", "integer"), ("fare", "integer")],
    }
    gov.write_grants = {
        1: {
            "delete": {
                "role": "customer",
                "operation": "delete",
                "columns": [],
                "rows": None,
                "check": None,
                "presets": [],
            }
        }
    }
    gov.rls_rules = {1: _ORDERS_RULE}
    gov.write_ops = {1: frozenset({"insert", "update", "delete"})}
    gov.write_returns_rows = {1: True}
    gov.write_refused_forms = {1: frozenset()}
    return gov


@pytest.mark.parametrize("alias", ["o", "d"])
def test_a_delete_reaches_only_the_rows_the_rule_keeps_whatever_the_clients_alias(pg, alias):
    """Order 1 alone is readable (its fare matches cell 1's), so a DELETE of every order deletes
    order 1 alone, whatever alias the client gives the target -- ``d`` included, the alias of the
    rule's own subquery relation."""
    try:
        governed = apply_governance(
            f"DELETE FROM public.orders AS {alias} WHERE {alias}.id > 0", _gov(), session_vars={}
        )
    except (RuleNameUnanswered, WriteNotAdmitted):
        return
    after = pg.written(governed, _ROWS).after["public.orders"]
    assert after == [(2, 20)], governed
