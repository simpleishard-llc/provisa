# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 3b1f6e0a-9c47-4d2e-8a51-7f0c2d9e4b63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A bare name left inside a row rule's subquery is read by the engine of the relations around it,
the row's physical relation first: it is answered by the row only where the row holds a column of
that name as the engine reads it (REQ-039, REQ-1676). A name the model serves the row's column by
(the SQL convention's, an alias) is not one the physical row answers, so the engine reads it of
the client's relation around the rule; such a rule is refused where it is applied, never served."""

# Requirements: REQ-039, REQ-1676, REQ-263

from __future__ import annotations

import duckdb
import pytest

from provisa.compiler.rls import RuleNameUnanswered
from tests.unit import test_governed_relation_source_name as source

#: trips holds ``FareAmt``, which the SQL convention serves as ``fare_amt``; zones holds a column
#: physically named ``fare_amt``; cells holds neither.
_REGISTERED = {
    "trips": [("id", "integer"), ("FareAmt", "integer")],
    "zones": [("id", "integer"), ("fare_amt", "integer")],
    "cells": [("id", "integer")],
}
_DUCKDB = """
CREATE SCHEMA s;
CREATE TABLE s.trips(id INT, "FareAmt" INT);
INSERT INTO s.trips VALUES (1, 10), (2, 20);
CREATE TABLE s.zones(id INT, fare_amt INT);
INSERT INTO s.zones VALUES (1, 99), (2, 0);
CREATE TABLE s.cells(id INT);
INSERT INTO s.cells VALUES (1), (2);
"""
#: The rule on trips: the trips whose fare is over 15, read through the convention's name.
_RULE = "id IN (SELECT c.id FROM s.cells c WHERE fare_amt > 15)"
#: The client reads trips inside a subquery correlated with zones: zones is a relation of an
#: outer level of the rule.
_CORRELATED = (
    "SELECT z.id FROM s.zones z WHERE EXISTS (SELECT 1 FROM s.trips part WHERE part.id = z.id)"
    " ORDER BY z.id"
)


@pytest.mark.asyncio
async def test_a_served_name_inside_a_subquery_is_refused_where_the_physical_row_lacks_it(
    monkeypatch,
):
    """The rule keeps trip 2 alone (fare 20), so the client sees zone 2 alone. Served, the rule's
    bare ``fare_amt`` is read of zones (the physical row holds ``FareAmt``): zone 1's fare_amt 99
    keeps every trip, and zone 1 is answered through trip 1, which the rule withholds."""
    monkeypatch.setattr(source, "_REGISTERED", _REGISTERED)
    with pytest.raises(RuleNameUnanswered, match="'fare_amt' names no column of the row"):
        physical = await source._physical(monkeypatch, _CORRELATED, _RULE)
        with duckdb.connect() as con:
            con.execute(_DUCKDB)
            rows = con.execute(source._written(physical, "duckdb")).fetchall()
        pytest.fail(f"served, answering zones {[r[0] for r in rows]}")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "said",
    ["fare_amt", "fareamt", '"fareamt"', '"FAREAMT"'],
)
@pytest.mark.parametrize(
    "inner", ["s.cells c", "s.trips c"], ids=["other relation", "the table's own relation"]
)
async def test_a_name_the_physical_row_lacks_is_refused_naming_its_physical_column(
    monkeypatch, said, inner
):
    """REQ-263: the convention's name and every letter-case variant of ``FareAmt`` are read of the
    relations around the row -- and of the relations beyond the table's own relation where the
    rule reads that one (its stored relation holds ``FareAmt`` alone), or, a letter-case variant
    of a name the rule's own relation holds, of that relation where the engine binds names in any
    letter case (DuckDB); the refusal names the physical column to write."""
    monkeypatch.setattr(source, "_REGISTERED", _REGISTERED)
    rule = f"id IN (SELECT c.id FROM {inner} WHERE {said} > 15)"
    with pytest.raises(RuleNameUnanswered, match="'FareAmt'"):
        await source._physical(monkeypatch, _CORRELATED, rule)


@pytest.mark.asyncio
async def test_the_physical_name_inside_a_subquery_keeps_the_rows_the_rule_keeps(monkeypatch):
    """The physical name, as written, is the row's: the rule keeps trip 2, so zone 2 alone."""
    monkeypatch.setattr(source, "_REGISTERED", _REGISTERED)
    rule = 'id IN (SELECT c.id FROM s.cells c WHERE "FareAmt" > 15)'
    physical = await source._physical(monkeypatch, _CORRELATED, rule)
    with duckdb.connect() as con:
        con.execute(_DUCKDB)
        assert con.execute(source._written(physical, "duckdb")).fetchall() == [(2,)]
