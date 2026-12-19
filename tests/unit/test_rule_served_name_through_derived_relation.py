# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 74f1471e-778f-40bf-9a8b-b91318d167a8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A registered table read inside a row rule through a derived table or a CTE (``SELECT *``) holds
only its stored columns, as the engine reads them: the name the SQL convention serves a column by,
or a letter-case variant of it, is no output of that derived relation. Left bare inside the rule's
subquery, the engine reads such a name of the relations further out -- past the row, of the
client's relation around the rule. Such a rule is refused where it is applied, never served
(REQ-039, REQ-1676, REQ-263)."""

# Requirements: REQ-039, REQ-1676, REQ-263

from __future__ import annotations

import duckdb
import pytest

from provisa.compiler.rls import RuleNameUnanswered
from tests.unit import test_governed_relation_source_name as source

#: cells holds ``FareAmt``, which the SQL convention serves as ``fare_amt``; trips holds neither;
#: zones, the client's relation, holds a column physically named ``fare_amt``.
_REGISTERED = {
    "trips": [("id", "integer"), ("fare", "integer")],
    "zones": [("id", "integer"), ("fare_amt", "integer")],
    "cells": [("id", "integer"), ("FareAmt", "integer")],
}
_DUCKDB = """
CREATE SCHEMA s;
CREATE TABLE s.trips(id INT, fare INT);
INSERT INTO s.trips VALUES (1, 10), (2, 20);
CREATE TABLE s.zones(id INT, fare_amt INT);
INSERT INTO s.zones VALUES (1, 99), (2, 0);
CREATE TABLE s.cells(id INT, "FareAmt" INT);
INSERT INTO s.cells VALUES (1, 10), (2, 20);
"""
_CORRELATED = (
    "SELECT z.id FROM s.zones z WHERE EXISTS (SELECT 1 FROM s.trips part WHERE part.id = z.id)"
    " ORDER BY z.id"
)
_DERIVED = {
    "derived table": "id IN (SELECT d.id FROM (SELECT * FROM s.cells) d WHERE {said} > 15)",
    "cte": "id IN (WITH d AS (SELECT * FROM s.cells) SELECT d.id FROM d WHERE {said} > 15)",
}


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", list(_DERIVED))
async def test_a_served_name_of_a_derived_relation_is_refused(monkeypatch, shape):
    """The rule means the trips whose cell's fare is over 15: trip 2, so zone 2 alone. Served,
    ``fare_amt`` is no output of ``d`` (cells is stored with ``FareAmt``) nor of trips, so it is
    read of zones: zone 1's 99 keeps every trip, and zone 1 is answered through trip 1, which the
    rule withholds."""
    monkeypatch.setattr(source, "_REGISTERED", _REGISTERED)
    rule = _DERIVED[shape].format(said="fare_amt")
    with pytest.raises(RuleNameUnanswered):
        physical = await source._physical(monkeypatch, _CORRELATED, rule)
        written = source._written(physical, "duckdb")
        with duckdb.connect() as con:
            con.execute(_DUCKDB)
            rows = con.execute(written).fetchall()
        pytest.fail(f"served, answering zones {[r[0] for r in rows]}: {written}")


@pytest.mark.asyncio
@pytest.mark.parametrize("said", ["fare_amt", '"fareamt"', '"FAREAMT"'])
@pytest.mark.parametrize("shape", list(_DERIVED))
async def test_a_name_a_derived_relation_lacks_is_refused(monkeypatch, shape, said):
    """REQ-263: on PostgreSQL a quoted name is exact, so a letter-case variant of ``FareAmt`` is no
    output of ``d`` either and is read further out; the convention's name is none on any engine."""
    monkeypatch.setattr(source, "_REGISTERED", _REGISTERED)
    with pytest.raises(RuleNameUnanswered):
        await source._physical(monkeypatch, _CORRELATED, _DERIVED[shape].format(said=said))


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", list(_DERIVED))
async def test_the_stored_name_of_a_derived_relation_keeps_the_rows_the_rule_keeps(
    monkeypatch, shape
):
    """The stored name, as written, is ``d``'s: the rule keeps trip 2, so zone 2 alone."""
    monkeypatch.setattr(source, "_REGISTERED", _REGISTERED)
    rule = _DERIVED[shape].format(said='"FareAmt"')
    physical = await source._physical(monkeypatch, _CORRELATED, rule)
    with duckdb.connect() as con:
        con.execute(_DUCKDB)
        assert con.execute(source._written(physical, "duckdb")).fetchall() == [(2,)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rule",
    [
        "id IN (SELECT c.id FROM s.cells c WHERE c.fare_amt > 15)",
        "id IN (SELECT d.id FROM (SELECT * FROM s.cells) d WHERE d.fare_amt > 15)",
    ],
    ids=["table", "derived table"],
)
async def test_a_served_name_qualified_by_a_relation_of_the_rule_is_refused(monkeypatch, rule):
    """REQ-263: the rule's own relation is read as cells is stored, so ``c.fare_amt`` is a column
    the engine does not find. Refused where the rule is applied, naming the stored column, not
    served for the engine to fail every read of trips."""
    monkeypatch.setattr(source, "_REGISTERED", _REGISTERED)
    with pytest.raises(RuleNameUnanswered):
        physical = await source._physical(monkeypatch, _CORRELATED, rule)
        written = source._written(physical, "duckdb")
        with duckdb.connect() as con:
            con.execute(_DUCKDB)
            try:
                rows = con.execute(written).fetchall()
            except duckdb.Error as error:
                pytest.fail(f"served, failing at the engine: {error}")
        pytest.fail(f"served, answering zones {[r[0] for r in rows]}: {written}")
