# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 99ebe01a-32d2-4fc6-ad24-f79ba796c9f3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A row rule applied over a change log's version reads the row's column of that version, never
of a relation the client's statement supplies (REQ-039, REQ-263, REQ-1942, REQ-151).

Under Reversible (REQ-1942) a table's read is its rows with its change log applied: the role's row
rule is applied to the base rows and again to each kept version, over the log's row
(``env_changes.LOG_ROW``). A log is created with the table's columns at its first kept write
(``env_changes.keep``: ``CREATE TABLE IF NOT EXISTS``), so a column registered later is not in it.
The rule's guard judges a bare name inside the rule's subquery the row's
(``rls._refuse_open_names``, :data:`cte_utils.RULE_ROW_NAME`); over the log's row it is left bare,
so where the log does not hold it, the engine reads it of the client's enclosing relation and the
kept version is admitted by the client's value. The read must withhold that version, or be
refused: never admit it.

trips stores ``id, FareAmt, doc, name`` (on the path variant, ``tag`` registered at ``doc.tag``).
The rule keeps a row whose ``FareAmt`` is its cell's fare: trip 1 (10 = 10), not trip 2 (20 vs
99). The log keeps trip 3, created before ``FareAmt`` was registered: it has no ``FareAmt``. The
client's statement supplies ``"FareAmt"`` = 77, cell 3's fare, around the table's read."""

# Requirements: REQ-039, REQ-263, REQ-1942, REQ-151

from __future__ import annotations

import dataclasses

import duckdb
import pytest

from provisa.compiler.naming import apply_sql_name
from provisa.compiler.rls import RuleNameUnanswered
from tests.governed_pg import Refused, governed_database
from tests.unit import test_governed_relation_source_name as source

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
_LOG = ("s", "trips_log")
_DUCKDB = """
CREATE SCHEMA s;
CREATE TABLE s.trips(id INT, "FareAmt" INT, doc JSON, name VARCHAR, tag VARCHAR);
INSERT INTO s.trips VALUES (1, 10, '{"tag": "a"}', 'x', 'a'), (2, 20, '{"tag": "b"}', 'y', 'b');
CREATE TABLE s.cells(id INT, fare INT);
INSERT INTO s.cells VALUES (1, 10), (2, 99), (3, 77);
CREATE TABLE s.trips_log(__seq BIGINT, __op VARCHAR, id INT, doc JSON, name VARCHAR, tag VARCHAR);
INSERT INTO s.trips_log VALUES (1, 'upsert', 3, '{"tag": "c"}', 'z', 'c');
"""
_PG_TABLES = {
    "s.trips": [
        {"id": 1, "FareAmt": 10, "doc": {"tag": "a"}, "name": "x", "tag": "a"},
        {"id": 2, "FareAmt": 20, "doc": {"tag": "b"}, "name": "y", "tag": "b"},
    ],
    "s.cells": [{"id": 1, "fare": 10}, {"id": 2, "fare": 99}, {"id": 3, "fare": 77}],
    "s.trips_log": [
        {"__seq": 1, "__op": "upsert", "id": 3, "doc": {"tag": "c"}, "name": "z", "tag": "c"}
    ],
}
#: The client's statement supplies a column of the row's stored name around the table's read.
_QUERIES = {
    "scalar subquery": 'SELECT (SELECT max(t.id) FROM s.trips t) AS m FROM (SELECT 77 AS "FareAmt") x',
    "lateral": 'SELECT t.id FROM (SELECT 77 AS "FareAmt") x, LATERAL (SELECT t.id FROM s.trips t) t',
}
#: Trip 1 alone, as each query reads it.
_KEPT = {"scalar subquery": [(1,)], "lateral": [(1,)]}
_RULE = 'id IN (SELECT d.id FROM s.cells d WHERE d.fare = "FareAmt")'


def _kept(served, path: bool):
    """The model on a PostgreSQL source with trips' change log kept (REQ-1942), ``FareAmt``
    served under the SQL convention's name; with ``path``, trips' ``tag`` at ``doc.tag``."""

    def wrapped(rule, mask):
        state = served(rule, mask)
        context = state.contexts["analyst"]
        context.physical_to_sql[(1, "FareAmt")] = apply_sql_name("FareAmt")
        context.kept = {1: (_LOG, ["id"])}
        for key, meta in list(context.tables.items()):
            context.tables[key] = dataclasses.replace(meta, source_type="postgresql")
        for table in state.tables:
            for column in table["columns"]:
                column["visible_to"] = ["analyst"]
                if path and (table["table_name"], column["column_name"]) == ("trips", "tag"):
                    column["path"] = "doc.tag"
        return state

    return wrapped


@pytest.fixture(params=["path table", "plain table"])
def kept_model(monkeypatch, request):
    monkeypatch.setattr(source, "_REGISTERED", _REGISTERED)
    monkeypatch.setattr(source, "_served", _kept(source._served, request.param == "path table"))


@pytest.fixture(scope="module")
def pg(embedded_postgres):
    return governed_database(embedded_postgres, "test_rule_row_column_on_the_change_log")


@pytest.mark.asyncio
@pytest.mark.parametrize("query", list(_QUERIES))
async def test_a_kept_version_is_never_admitted_by_the_clients_column_on_duckdb(
    monkeypatch, kept_model, query
):
    try:
        physical = await source._physical(monkeypatch, _QUERIES[query], _RULE)
    except RuleNameUnanswered:
        return
    written = source._written(physical, "duckdb")
    with duckdb.connect() as con:
        con.execute(_DUCKDB)
        try:
            rows = con.execute(written).fetchall()
        except duckdb.BinderException:
            return  # refused: the log's version has no such column
    assert rows == _KEPT[query], written


@pytest.mark.asyncio
@pytest.mark.parametrize("query", list(_QUERIES))
async def test_a_kept_version_is_never_admitted_by_the_clients_column_on_postgres(
    monkeypatch, kept_model, pg, query
):
    try:
        physical = await source._physical(monkeypatch, _QUERIES[query], _RULE)
    except RuleNameUnanswered:
        return
    written = source._written(physical, "postgres")
    try:
        rows = pg.answer(written, _PG_TABLES)
    except Refused:
        return  # refused: the log's version has no such column
    assert rows == _KEPT[query], written
