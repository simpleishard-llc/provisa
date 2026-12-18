# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 7d2b9e14-5a6c-4f08-b3e1-9c4a8f6d2e71
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A bare name inside a row rule's subquery that the guard admits as the row's own physical column
must be read of the row where the rule runs. Where a relation of the rule serves that name (the SQL
convention's name or a published alias of another stored column), the published-name lowering
(sql_rewrite._lower_column_aliases) renames it to that relation's stored column, and on DuckDB a
letter-case variant binds to the rule's relation as it stands: the rule's correlation with the row
then compares the rule's relation with itself, and the rule keeps rows it withholds. The rule is
either refused by name or keeps only the rows it keeps (REQ-039, REQ-1676, REQ-263)."""

# Requirements: REQ-039, REQ-1676, REQ-263

from __future__ import annotations

import duckdb
import pytest

from provisa.compiler.rls import RuleNameUnanswered
from tests.governed_pg import governed_database
from tests.unit import test_governed_relation_source_name as source

#: trips, the row, stores ``id, fare_amt, price, fareamt``; cells, the rule's relation, stores
#: ``id, FareAmt``, which the SQL convention serves as ``fare_amt`` and the model publishes as
#: ``price``. Trip 1's fare matches cell 1's; trip 2's (20) does not match cell 2's (99), so a
#: rule correlating the cell's fare with the trip's keeps trip 1 alone.
_REGISTERED = {
    "trips": [
        ("id", "integer"),
        ("fare_amt", "integer"),
        ("price", "integer"),
        ("fareamt", "integer"),
    ],
    "cells": [("id", "integer"), ("FareAmt", "integer")],
}
_DUCKDB = """
CREATE SCHEMA s;
CREATE TABLE s.trips(id INT, fare_amt INT, price INT, fareamt INT);
INSERT INTO s.trips VALUES (1, 10, 10, 10), (2, 20, 20, 20);
CREATE TABLE s.cells(id INT, "FareAmt" INT);
INSERT INTO s.cells VALUES (1, 10), (2, 99);
"""
_PG_TABLES = {
    "s.trips": [
        {"id": 1, "fare_amt": 10, "price": 10, "fareamt": 10},
        {"id": 2, "fare_amt": 20, "price": 20, "fareamt": 20},
    ],
    "s.cells": [{"id": 1, "FareAmt": 10}, {"id": 2, "FareAmt": 99}],
}
_QUERY = "SELECT t.id FROM s.trips t ORDER BY t.id"

_RULE = 'id IN (SELECT d.id FROM s.cells d WHERE d."FareAmt" = {name})'


def _with_names(served, alias):
    """The model of :data:`_REGISTERED`, cells' ``FareAmt`` published as ``alias`` (None: served
    by the SQL convention's name alone), with the role's context naming every column as the
    context build names it (context.py: ``physical_to_sql``, the alias, else the convention's)."""
    from provisa.compiler.naming import apply_sql_name

    def wrapped(rule, mask):
        state = served(rule, mask)
        ctx = state.contexts["analyst"]
        for table in state.tables:
            for column in table["columns"]:
                if alias is not None and (table["table_name"], column["column_name"]) == (
                    "cells",
                    "FareAmt",
                ):
                    column["alias"] = alias
                phys = column["column_name"]
                ctx.physical_to_sql[(table["id"], phys)] = column.get("alias") or apply_sql_name(
                    phys
                )
        return state

    return wrapped


#: How the model names cells' ``FareAmt``, and the row's own physical column of that name.
NAMINGS = {
    "published alias": ("price", "price"),
    "sql convention": (None, "fare_amt"),
    "case variant": (None, "fareamt"),
}


@pytest.fixture(params=list(NAMINGS))
def model(monkeypatch, request):
    alias, name = NAMINGS[request.param]
    monkeypatch.setattr(source, "_REGISTERED", _REGISTERED)
    monkeypatch.setattr(source, "_served", _with_names(source._served, alias))
    return name


@pytest.fixture(scope="module")
def pg(embedded_postgres):
    return governed_database(embedded_postgres, "test_rule_bare_name_lowered_into_rule_relation")


def _on_duckdb(written: str) -> list[int]:
    with duckdb.connect() as con:
        con.execute(_DUCKDB)
        return [row[0] for row in con.execute(written).fetchall()]


@pytest.mark.asyncio
async def test_the_rows_name_in_a_subquery_keeps_only_the_rows_the_rule_keeps_on_postgres(
    monkeypatch, model, pg
):
    try:
        physical = await source._physical(monkeypatch, _QUERY, _RULE.format(name=model))
    except RuleNameUnanswered:
        return
    written = source._written(physical, "postgres")
    assert pg.answer(written, _PG_TABLES) == [(1,)], written


@pytest.mark.asyncio
async def test_the_rows_name_in_a_subquery_keeps_only_the_rows_the_rule_keeps_on_duckdb(
    monkeypatch, model
):
    try:
        physical = await source._physical(monkeypatch, _QUERY, _RULE.format(name=model))
    except RuleNameUnanswered:
        return
    written = source._written(physical, "duckdb")
    assert _on_duckdb(written) == [1], written


# --- a save and the rule's application agree ---------------------------------------------------

#: A rule reading cells' ``FareAmt`` by its published name, qualified by the rule's own relation.
_PUBLISHED_QUALIFIED = "id IN (SELECT d.id FROM s.cells d WHERE d.price > 15)"


@pytest.mark.asyncio
async def test_a_rule_the_save_admits_is_applied(monkeypatch):
    """The save admits a column of a relation the rule reads by its published name, and the
    lowering reads it by its stored name where the rule runs; the rule's application refuses it,
    so every read of the table by the role fails after a save that succeeded."""
    from provisa.compiler.rls_validate import validate_rls_predicate

    monkeypatch.setattr(source, "_REGISTERED", _REGISTERED)
    monkeypatch.setattr(source, "_served", _with_names(source._served, "price"))
    rows = {t["table_name"]: t for t in source._served(None, None).tables}
    assert (
        validate_rls_predicate(_PUBLISHED_QUALIFIED, [rows["trips"]], list(rows.values())) is None
    )
    physical = await source._physical(monkeypatch, _QUERY, _PUBLISHED_QUALIFIED)
    assert _on_duckdb(source._written(physical, "duckdb")) == [2]
