# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 6d2c9e41-0b7a-4f35-9e18-c4a7f3b2d815
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A name the model gives a table's row that the physical relation does not hold -- a computed
column (REQ-2378) or an API parameter column (REQ-301) -- is not answered by the physical row when
a row rule leaves it bare inside a subquery: the engine reads it of the client's relation around
the rule. Such a rule is refused where it is applied, never served (REQ-039, REQ-1676, REQ-263)."""

# Requirements: REQ-039, REQ-1676, REQ-263

from __future__ import annotations

import duckdb
import pytest

from provisa.compiler.rls import RuleNameUnanswered
from tests.unit import test_governed_relation_source_name as source

#: trips holds ``fare``; the model computes ``band`` from it and takes ``region`` as an API
#: parameter, neither a column of trips' physical relation. zones holds both physically.
_REGISTERED = {
    "trips": [("id", "integer"), ("fare", "integer")],
    "zones": [("id", "integer"), ("band", "integer"), ("region", "integer")],
    "cells": [("id", "integer")],
}
_DUCKDB = """
CREATE SCHEMA s;
CREATE TABLE s.trips(id INT, fare INT);
INSERT INTO s.trips VALUES (1, 10), (2, 20);
CREATE TABLE s.zones(id INT, band INT, region INT);
INSERT INTO s.zones VALUES (1, 99, 99), (2, 0, 0);
CREATE TABLE s.cells(id INT);
INSERT INTO s.cells VALUES (1), (2);
"""
_CORRELATED = (
    "SELECT z.id FROM s.zones z WHERE EXISTS (SELECT 1 FROM s.trips part WHERE part.id = z.id)"
    " ORDER BY z.id"
)


def _with_model_only_columns(served):
    def wrapped(rule, mask):
        state = served(rule, mask)
        trips = next(t for t in state.tables if t["table_name"] == "trips")
        trips["computed_columns"] = [{"name": "band", "expression": "fare"}]
        trips["columns"].append(
            {
                "column_name": "region",
                "data_type": "integer",
                "visible_to": ["analyst"],
                "native_filter_type": "query",
            }
        )
        return state

    return wrapped


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["band", "region"])
async def test_a_model_only_name_inside_a_subquery_is_refused(monkeypatch, name):
    """The rule means trip 2 alone (its band, its fare, is 20), so the client sees zone 2 alone.
    Served, the bare name is read of zones (trips' physical relation has no such column): zone
    1's 99 keeps every trip, and zone 1 is answered through trip 1, which the rule withholds."""
    monkeypatch.setattr(source, "_REGISTERED", _REGISTERED)
    monkeypatch.setattr(source, "_served", _with_model_only_columns(source._served))
    rule = f"id IN (SELECT c.id FROM s.cells c WHERE {name} > 15)"
    with pytest.raises(RuleNameUnanswered):
        physical = await source._physical(monkeypatch, _CORRELATED, rule)
        written = source._written(physical, "duckdb")
        with duckdb.connect() as con:
            con.execute(_DUCKDB)
            rows = con.execute(written).fetchall()
        pytest.fail(f"served, answering zones {[r[0] for r in rows]}: {written}")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "instead"),
    [
        ("band", 'Write its expression over the row\'s columns there: "fare"'),
        ("region", "API input"),
    ],
)
@pytest.mark.parametrize(
    "inner", ["s.cells c", "s.trips t2"], ids=["other relation", "the table's own relation"]
)
async def test_the_refusal_names_what_to_write(monkeypatch, name, instead, inner):
    """Read of the table's own physical relation inside the rule, the name is not there either:
    the engine looks past it as it looks past any other. The refusal says what to write in its
    place: a computed column's expression over the physical columns, or a column of the row."""
    monkeypatch.setattr(source, "_REGISTERED", _REGISTERED)
    monkeypatch.setattr(source, "_served", _with_model_only_columns(source._served))
    rule = f"id IN (SELECT id FROM {inner} WHERE {name} > 15)"
    with pytest.raises(RuleNameUnanswered, match=instead):
        await source._physical(monkeypatch, _CORRELATED, rule)
