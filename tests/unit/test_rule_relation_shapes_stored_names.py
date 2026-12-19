# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 3c4f0e57-9b1d-4a63-8f2e-6d1a7b9c2e48
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Inside a row rule, every relation that reaches a registered table answers a name only by that
table's stored names, as the engine reads them, however the rule reaches the table: directly,
through a derived table, a CTE, a nested derived table, a set operation, a LATERAL or a join. A
name the model serves the column by (the SQL convention's, a published alias), a letter-case
variant of the stored name, and a name the model gives the row that its stored relation does not
hold (a computed column, an API input) are none of that relation's, bare or qualified. Left bare,
the engine would read such a name of the client's relation around the rule; qualified, the engine
fails every read. Either way the rule is refused where it is applied, reads and writes alike
(REQ-039, REQ-1676, REQ-263)."""

# Requirements: REQ-039, REQ-1676, REQ-263, REQ-151

from __future__ import annotations

import duckdb
import pytest

from provisa.compiler.rls import RuleNameUnanswered
from tests.governed_pg import governed_database
from tests.sql_text import apply_governance
from tests.unit import test_governed_relation_source_name as source
from tests.unit import test_write_grants_admission as writes

#: cells stores ``FareAmt``; the SQL convention serves it as ``fare_amt`` and the model publishes it
#: as ``price``. trips, the row, stores ``id, fare`` and the model computes ``band`` and takes
#: ``region`` as an API input. zones, the client's relation, stores every one of those names, so a
#: name read past the rule's relations is read of zones: zone 1's 99 keeps every trip.
_REGISTERED = {
    "trips": [("id", "integer"), ("fare", "integer")],
    "zones": [
        ("id", "integer"),
        ("fare_amt", "integer"),
        ("fareamt", "integer"),
        ("price", "integer"),
        ("band", "integer"),
        ("region", "integer"),
    ],
    "cells": [("id", "integer"), ("FareAmt", "integer")],
}
_ZONES = '"id" INT, fare_amt INT, fareamt INT, price INT, band INT, region INT'
_DUCKDB = f"""
CREATE SCHEMA s;
CREATE TABLE s.trips(id INT, fare INT);
INSERT INTO s.trips VALUES (1, 10), (2, 20);
CREATE TABLE s.zones({_ZONES});
INSERT INTO s.zones VALUES (1, 99, 99, 99, 99, 99), (2, 0, 0, 0, 0, 0);
CREATE TABLE s.cells(id INT, "FareAmt" INT);
INSERT INTO s.cells VALUES (1, 10), (2, 20);
"""
_PG_TABLES = {
    "s.trips": [{"id": 1, "fare": 10}, {"id": 2, "fare": 20}],
    "s.zones": [
        {"id": 1, "fare_amt": 99, "fareamt": 99, "price": 99, "band": 99, "region": 99},
        {"id": 2, "fare_amt": 0, "fareamt": 0, "price": 0, "band": 0, "region": 0},
    ],
    "s.cells": [{"id": 1, "FareAmt": 10}, {"id": 2, "FareAmt": 20}],
}
_CORRELATED = (
    "SELECT z.id FROM s.zones z WHERE EXISTS (SELECT 1 FROM s.trips part WHERE part.id = z.id)"
    " ORDER BY z.id"
)

#: Each way a rule's relation ``d`` reaches cells. ``{name}`` is the name the rule reads of it.
SHAPES = {
    "table": "id IN (SELECT d.id FROM s.cells d WHERE {name} > 15)",
    "derived table": "id IN (SELECT d.id FROM (SELECT * FROM s.cells) d WHERE {name} > 15)",
    "derived table, listed": (
        'id IN (SELECT d.id FROM (SELECT id, "FareAmt" FROM s.cells) d WHERE {name} > 15)'
    ),
    "cte": "id IN (WITH d AS (SELECT * FROM s.cells) SELECT d.id FROM d WHERE {name} > 15)",
    "nested derived table": (
        "id IN (SELECT d.id FROM (SELECT * FROM (SELECT * FROM s.cells) i) d WHERE {name} > 15)"
    ),
    "cte in a derived table": (
        "id IN (SELECT d.id FROM (WITH i AS (SELECT * FROM s.cells) SELECT * FROM i) d"
        " WHERE {name} > 15)"
    ),
    "cte over a cte": (
        "id IN (WITH i AS (SELECT * FROM s.cells), d AS (SELECT * FROM i)"
        " SELECT d.id FROM d WHERE {name} > 15)"
    ),
    "union": (
        "id IN (SELECT d.id FROM (SELECT * FROM s.cells UNION ALL SELECT * FROM s.cells) d"
        " WHERE {name} > 15)"
    ),
    "lateral": (
        "id IN (SELECT d.id FROM (SELECT 1 AS k) k CROSS JOIN LATERAL (SELECT * FROM s.cells) d"
        " WHERE {name} > 15)"
    ),
    "joined": (
        "id IN (SELECT d.id FROM s.trips t2 JOIN (SELECT * FROM s.cells) d ON d.id = t2.id"
        " WHERE {name} > 15)"
    ),
    "joined table": (
        "id IN (SELECT d.id FROM s.trips t2 JOIN s.cells d ON d.id = t2.id WHERE {name} > 15)"
    ),
}

#: Names the relation does not hold as cells stores it, nor the row (trips).
REFUSED = {
    "served": "fare_amt",
    "quoted served": '"fare_amt"',
    "lower case": "fareamt",
    "quoted lower case": '"fareamt"',
    "quoted upper case": '"FAREAMT"',
    "published alias": "price",
    "computed": "band",
    "parameter": "region",
}
#: The stored name, as stored: quoted, and unquoted (the rule is written quoted as written).
HELD = {"quoted stored": '"FareAmt"', "stored": "FareAmt"}


def _with_model_names(served):
    """The model of :data:`_REGISTERED` with cells' ``FareAmt`` published as ``price`` and trips'
    ``band`` computed and ``region`` an API input."""

    def wrapped(rule, mask):
        state = served(rule, mask)
        tables = {t["table_name"]: t for t in state.tables}
        for column in tables["cells"]["columns"]:
            if column["column_name"] == "FareAmt":
                column["alias"] = "price"
        tables["trips"]["computed_columns"] = [{"name": "band", "expression": "fare"}]
        tables["trips"]["columns"].append(
            {
                "column_name": "region",
                "data_type": "integer",
                "visible_to": ["analyst"],
                "native_filter_type": "query",
            }
        )
        return state

    return wrapped


@pytest.fixture
def model(monkeypatch):
    monkeypatch.setattr(source, "_REGISTERED", _REGISTERED)
    monkeypatch.setattr(source, "_served", _with_model_names(source._served))


@pytest.fixture(scope="module")
def pg(embedded_postgres):
    return governed_database(embedded_postgres, "test_rule_relation_shapes_stored_names")


def _on_duckdb(written: str) -> list[int]:
    with duckdb.connect() as con:
        con.execute(_DUCKDB)
        return [row[0] for row in con.execute(written).fetchall()]


@pytest.mark.asyncio
@pytest.mark.parametrize("said", list(REFUSED.values()), ids=list(REFUSED))
@pytest.mark.parametrize("shape", list(SHAPES))
@pytest.mark.parametrize("qualified", [False, True], ids=["bare", "qualified"])
async def test_a_name_the_stored_relation_lacks_is_refused(
    monkeypatch, model, shape, said, qualified
):
    """Served, a bare name is read of zones and answers zone 1 through trip 1, which the rule
    withholds; a qualified one fails every read of trips at the engine."""
    rule = SHAPES[shape].format(name=f"d.{said}" if qualified else said)
    with pytest.raises(RuleNameUnanswered):
        physical = await source._physical(monkeypatch, _CORRELATED, rule)
        written = source._written(physical, "duckdb")
        try:
            zones = _on_duckdb(written)
        except duckdb.Error as error:
            pytest.fail(f"served, failing at the engine: {error}: {written}")
        pytest.fail(f"served, answering zones {zones}: {written}")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("shape", "said"),
    [
        pytest.param(shape, said, id=f"{shape}-{held}")
        for shape in SHAPES
        for held, said in HELD.items()
        if (shape, held) != ("derived table, listed", "stored")
    ],
)
@pytest.mark.parametrize("qualified", [False, True], ids=["bare", "qualified"])
async def test_the_stored_name_keeps_the_rows_the_rule_keeps(
    monkeypatch, model, pg, shape, said, qualified
):
    """The rule keeps trip 2, whose cell's fare is 20: zone 2 alone, on DuckDB and PostgreSQL."""
    rule = SHAPES[shape].format(name=f"d.{said}" if qualified else said)
    physical = await source._physical(monkeypatch, _CORRELATED, rule)
    assert _on_duckdb(source._written(physical, "duckdb")) == [2]
    assert pg.answer(source._written(physical, "postgres"), _PG_TABLES) == [(2,)]


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", list(SHAPES))
async def test_a_qualified_name_the_relation_lacks_is_refused_by_name(monkeypatch, model, shape):
    """Qualified, the refusal names the column and says the relation has no such column."""
    rule = SHAPES[shape].format(name="d.fare_amt")
    with pytest.raises(RuleNameUnanswered, match="'d.fare_amt' names a relation .* no such column"):
        await source._physical(monkeypatch, _CORRELATED, rule)


@pytest.mark.asyncio
async def test_a_name_folded_past_the_listed_column_is_refused(monkeypatch, model):
    """PostgreSQL folds ``d.FareAmt`` unquoted to ``fareamt``, which the derived table's quoted
    ``"FareAmt"`` is not: refused where the rule is read."""
    rule = SHAPES["derived table, listed"].format(name="d.FareAmt")
    with pytest.raises(RuleNameUnanswered, match="no such column"):
        await source._physical(monkeypatch, _CORRELATED, rule)


# --- the row read through a derived table: a path column (REQ-151) --------------------------------

#: trips stores ``TripFare`` (served as ``trip_fare``) and registers ``tag`` at ``doc.tag``, so its
#: governed relation reads it through a derived table standing in for it as stored. The rule
#: correlates each shape's ``d`` with the row's ``TripFare``: trip 2 alone, whose fare is its
#: cell's and over 15. zones, the client's relation, stores ``TripFare`` too: read past the derived
#: table, a row name answers zone 2 nothing.
_PATH_REGISTERED = {
    "trips": [("id", "integer"), ("TripFare", "integer"), ("doc", "json"), ("tag", "varchar")],
    "zones": [("id", "integer"), ("TripFare", "integer")],
    "cells": [("id", "integer"), ("FareAmt", "integer")],
}
_PATH_DUCKDB = """
CREATE SCHEMA s;
CREATE TABLE s.trips(id INT, "TripFare" INT, doc JSON);
INSERT INTO s.trips VALUES (1, 10, '{"tag": "a"}'), (2, 20, '{"tag": "b"}');
CREATE TABLE s.zones(id INT, "TripFare" INT);
INSERT INTO s.zones VALUES (1, 0), (2, 0);
CREATE TABLE s.cells(id INT, "FareAmt" INT);
INSERT INTO s.cells VALUES (1, 10), (2, 20);
"""
_PATH_PG_TABLES = {
    "s.trips": [
        {"id": 1, "TripFare": 10, "doc": {"tag": "a"}},
        {"id": 2, "TripFare": 20, "doc": {"tag": "b"}},
    ],
    "s.zones": [{"id": 1, "TripFare": 0}, {"id": 2, "TripFare": 0}],
    "s.cells": [{"id": 1, "FareAmt": 10}, {"id": 2, "FareAmt": 20}],
}
#: The row's ``TripFare`` as the rule names it: qualified by its table's name, or bare. Bare, a
#: shape reading trips itself (``t2``, joined on the cell's id) answers it, as SQL binds the name:
#: the same fare, read of the rule's own relation through its derived table, never of zones.
_ROW_SAID = {"qualified row": 'trips."TripFare"', "bare row": '"TripFare"'}


def _with_path(served):
    """The model of :data:`_PATH_REGISTERED` on a PostgreSQL source, trips' ``tag`` at
    ``doc.tag`` and ``TripFare`` served under the SQL convention's name, as the compilation
    context records it (``context.physical_to_sql``)."""
    import dataclasses

    from provisa.compiler.naming import apply_sql_name

    def wrapped(rule, mask):
        state = served(rule, mask)
        context = state.contexts["analyst"]
        context.physical_to_sql[(1, "TripFare")] = apply_sql_name("TripFare")
        for key, meta in list(context.tables.items()):
            context.tables[key] = dataclasses.replace(meta, source_type="postgresql")
        for table in state.tables:
            for column in table["columns"]:
                column["visible_to"] = ["analyst"]
                if (table["table_name"], column["column_name"]) == ("trips", "tag"):
                    column["path"] = "doc.tag"
        return state

    return wrapped


@pytest.fixture
def path_model(monkeypatch):
    monkeypatch.setattr(source, "_REGISTERED", _PATH_REGISTERED)
    monkeypatch.setattr(source, "_served", _with_path(source._served))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("shape", "said", "row"),
    [
        pytest.param(shape, said, row, id=f"{shape}-{held}-{form}")
        for shape in SHAPES
        for held, said in HELD.items()
        if (shape, held) != ("derived table, listed", "stored")
        for form, row in _ROW_SAID.items()
    ],
)
async def test_a_path_tables_rule_reads_the_rows_stored_name_of_the_row(
    monkeypatch, path_model, pg, shape, said, row
):
    """The rule keeps trip 2 alone: zone 2, on DuckDB and PostgreSQL, the row's ``TripFare``
    read of the row through its derived table, never of zones, and never refused by the engine."""
    rule = SHAPES[shape].format(name=f"{said} = {row} AND {said}")
    physical = await source._physical(monkeypatch, _CORRELATED, rule)
    written = source._written(physical, "duckdb")
    with duckdb.connect() as con:
        con.execute(_PATH_DUCKDB)
        assert [r[0] for r in con.execute(written).fetchall()] == [2], written
    written = source._written(physical, "postgres")
    assert pg.answer(written, _PATH_PG_TABLES) == [(2,)], written


# --- a write ---------------------------------------------------------------------------------------

_CELLS = 2
_CUSTOMERS = 3


def _write_gov(rule: str):
    """orders, ruled by ``rule``, beside customers (the client's relation, holding every name the
    rule might misread) and cells (the rule's, storing ``FareAmt``)."""
    every = ["id", "customer_id", "status", "ship_to"]
    gov = writes._gov(
        writes._g("insert", every), writes._g("update", every), writes._g("delete"), rls=rule
    )
    gov.table_map.update(
        {
            "public.cells": _CELLS,
            "cells": _CELLS,
            "public.customers": _CUSTOMERS,
            "customers": _CUSTOMERS,
        }
    )
    gov.all_columns[_CELLS] = [("id", "integer"), ("FareAmt", "integer")]
    gov.all_columns[_CUSTOMERS] = [("id", "integer"), ("fare_amt", "integer")]
    gov.pk_columns = {writes._ORDERS: ["id"], _CELLS: ["id"], _CUSTOMERS: ["id"]}
    return gov


#: Writes that put the client's relation beside the rule.
WRITES = {
    "update from": (
        "UPDATE public.orders SET status = 'x' FROM public.customers c WHERE c.id = orders.id"
    ),
    "delete using": "DELETE FROM public.orders USING public.customers c WHERE c.id = orders.id",
}
#: A MERGE beside the client's relation: a row rule cannot stand in its WHEN conditions.
_MERGE = (
    "MERGE INTO public.orders USING public.customers c ON c.id = orders.id WHEN MATCHED THEN DELETE"
)
_WRITE_SHAPES = {
    shape: rule.replace("s.cells", "public.cells").replace("s.trips", "public.orders")
    for shape, rule in SHAPES.items()
}


@pytest.mark.parametrize("statement", list(WRITES))
@pytest.mark.parametrize("said", ["fare_amt", '"fareamt"', "d.fare_amt"])
@pytest.mark.parametrize("shape", list(_WRITE_SHAPES))
def test_a_write_refuses_a_name_the_stored_relation_lacks(statement, said, shape):
    with pytest.raises(RuleNameUnanswered):
        gov = _write_gov(_WRITE_SHAPES[shape].format(name=said))
        apply_governance(WRITES[statement], gov, session_vars=writes._ME)


@pytest.mark.parametrize("statement", list(WRITES))
@pytest.mark.parametrize("said", ['"FareAmt"', 'd."FareAmt"'])
@pytest.mark.parametrize("shape", list(_WRITE_SHAPES))
def test_a_write_admits_the_stored_name(statement, said, shape):
    gov = _write_gov(_WRITE_SHAPES[shape].format(name=said))
    assert apply_governance(WRITES[statement], gov, session_vars=writes._ME)


@pytest.mark.parametrize("said", ['"FareAmt"', "fare_amt", "d.fare_amt"])
@pytest.mark.parametrize("shape", list(_WRITE_SHAPES))
def test_a_merge_never_serves_a_rule_that_reads_another_relation(said, shape):
    """A MERGE cannot check a rule that reads another relation, whatever name it reads: refused
    by name, before any of the rule stands in it."""
    from provisa.compiler.write_admission import WriteNotAdmitted

    with pytest.raises((WriteNotAdmitted, RuleNameUnanswered)):
        gov = _write_gov(_WRITE_SHAPES[shape].format(name=said))
        apply_governance(_MERGE, gov, session_vars=writes._ME)
