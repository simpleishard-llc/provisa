# Copyright (c) 2026 SimpleIsHard LLC
# Canary: bf4776df-2adf-4f85-964f-7e26c6be6aa0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A row rule reads the row's column of the row, wherever the rule is applied: it is never read
of a relation the client's statement supplies, and a rule that saves runs (REQ-039, REQ-1676,
REQ-263, REQ-151).

A table registering a column at a path in a JSON column (REQ-151) is read through a derived
relation standing in for the table as its source stores it, exposing each column by the name the
levels above read it by (the SQL convention's) and only the columns they read. The rule names the
row's columns by their stored names: a bare one inside the rule's subquery would be read of the
client's enclosing query past the derived relation, and a qualified one, or one outside a
subquery, would name nothing there. Each keeps only the rows the rule keeps.

The same collision under a write's alias (a client alias equal to the rule's subquery alias) is
job write-rule-target-alias's, tested there."""

# Requirements: REQ-039, REQ-1676, REQ-263, REQ-151

from __future__ import annotations

import dataclasses

import duckdb
import pytest

from provisa.compiler.naming import apply_sql_name
from provisa.compiler.rls import RuleNameUnanswered
from provisa.fakes import digest as digest_mod
from provisa.fakes.duckdb_functions import register
from provisa.security.masking import MaskingRule, MaskType
from tests.governed_pg import Refused, governed_database
from tests.unit import test_governed_relation_source_name as source

#: trips stores ``id, FareAmt, doc, name`` and registers ``tag`` at ``doc.tag``. Trip 1's fare
#: matches cell 1's; trip 2's (20) does not match cell 2's (99): the rule keeps trip 1 alone.
_REGISTERED = {
    "trips": [
        ("id", "integer"),
        ("FareAmt", "integer"),
        ("doc", "json"),
        ("name", "varchar"),
        ("tag", "varchar"),
    ],
    "cells": [("id", "integer"), ("fare", "integer")],
}
_DUCKDB = """
CREATE SCHEMA s;
CREATE TABLE s.trips(id INT, "FareAmt" INT, doc JSON, name VARCHAR);
INSERT INTO s.trips VALUES (1, 10, '{"tag": "a"}', 'x'), (2, 20, '{"tag": "b"}', 'y');
CREATE TABLE s.cells(id INT, fare INT);
INSERT INTO s.cells VALUES (1, 10), (2, 99);
"""
_PG_TABLES = {
    "s.trips": [
        {"id": 1, "FareAmt": 10, "doc": {"tag": "a"}, "name": "x"},
        {"id": 2, "FareAmt": 20, "doc": {"tag": "b"}, "name": "y"},
    ],
    "s.cells": [{"id": 1, "fare": 10}, {"id": 2, "fare": 99}],
}
#: The client's statement supplies a column of the row's name around the table's read.
_QUERY = 'SELECT (SELECT max(t.id) FROM s.trips t) AS m FROM (SELECT 99 AS "FareAmt") x'
_RULES = {
    "bare": 'id IN (SELECT d.id FROM s.cells d WHERE d.fare = "FareAmt")',
    "qualified": 'id IN (SELECT d.id FROM s.cells d WHERE d.fare = trips."FareAmt")',
    "outside a subquery": '"FareAmt" = 10',
    "outside a subquery, qualified": 'trips."FareAmt" = 10',
}


#: Each way the governed relation reads the row under the rule: as the table itself, or through
#: the faked projection of a column faked for the role (REQ-1494).
_ROUTES = ["plain", "faked"]


def _with_path(served, route):
    """The model with trips' ``tag`` registered at ``doc.tag`` on a PostgreSQL source, and
    ``FareAmt`` served under the SQL convention's name ``fare_amt``, as the compilation context
    records it (``context.physical_to_sql``); on the faked route, trips' ``name`` faked."""

    def wrapped(rule, mask):
        state = served(rule, mask)
        if route == "faked":
            fake = MaskingRule(mask_type=MaskType.fake, fake="email()")
            state.masking_rules = {(1, "analyst"): {"name": (fake, "varchar")}}
        state.contexts["analyst"].physical_to_sql[(1, "FareAmt")] = apply_sql_name("FareAmt")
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


@pytest.fixture(params=_ROUTES)
def path_model(monkeypatch, request):
    monkeypatch.setattr(digest_mod, "_key", b"k" * 32)
    monkeypatch.setattr(source, "_REGISTERED", _REGISTERED)
    monkeypatch.setattr(source, "_served", _with_path(source._served, request.param))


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
        register(con)
        con.execute(_DUCKDB)
        assert con.execute(written).fetchall() == [(1,)], written
