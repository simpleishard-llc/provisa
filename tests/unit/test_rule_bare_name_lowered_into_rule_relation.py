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

from tests.unit.rule_naming_fixture import PLAIN_NAMING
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
    """A column of a relation the rule reads, by its published name: were the save to admit it
    and the rule's application refuse it, every read of the table by the role would fail after a
    save that succeeded. The save refuses what the application refuses, with the application's
    reason, which names the stored column (REQ-1676, REQ-263)."""
    from provisa.compiler.rls_validate import validate_rls_predicate

    monkeypatch.setattr(source, "_REGISTERED", _REGISTERED)
    monkeypatch.setattr(source, "_served", _with_names(source._served, "price"))
    rows = {t["table_name"]: t for t in source._served(None, None).tables}
    problem = validate_rls_predicate(
        _PUBLISHED_QUALIFIED, [rows["trips"]], list(rows.values()), naming=PLAIN_NAMING
    )
    try:
        physical = await source._physical(monkeypatch, _QUERY, _PUBLISHED_QUALIFIED)
    except RuleNameUnanswered as refused:
        assert problem == str(refused)
        assert '"FareAmt"' in problem, problem
        return
    assert problem is None
    assert _on_duckdb(source._written(physical, "duckdb")) == [2]


#: Rules the rule's application refuses inside a subquery, with how the model names cells'
#: ``FareAmt`` (its published alias; None: the SQL convention's name alone).
_REFUSED_IN_SUBQUERY = {
    "published alias": ("price", 'id IN (SELECT d.id FROM s.cells d WHERE d."FareAmt" = price)'),
    "sql convention": (None, 'id IN (SELECT d.id FROM s.cells d WHERE d."FareAmt" = fare_amt)'),
    "case variant": (None, 'id IN (SELECT d.id FROM s.cells d WHERE d."FareAmt" = fareamt)'),
    "published, qualified": ("price", "id IN (SELECT d.id FROM s.cells d WHERE d.price > 15)"),
    "row's case variant": (
        None,
        'id IN (SELECT d.id FROM s.cells d WHERE d.id = trips."FARE_AMT")',
    ),
    "no column": (None, "id IN (SELECT d.id FROM s.cells d WHERE d.id = trips.fare)"),
}
#: Those whose refusal names cells' stored column.
_NAMES_STORED = {"published alias", "sql convention", "case variant", "published, qualified"}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_REFUSED_IN_SUBQUERY))
async def test_the_save_refuses_what_the_application_refuses(monkeypatch, case):
    """A rule the application refuses is refused at its save, for the application's reason, which
    names the stored column (REQ-1676, REQ-263; lead's decision, fix 7: the save gives exactly the
    apply's refusal)."""
    from provisa.compiler.rls_validate import validate_rls_predicate

    alias, rule = _REFUSED_IN_SUBQUERY[case]
    monkeypatch.setattr(source, "_REGISTERED", _REGISTERED)
    monkeypatch.setattr(source, "_served", _with_names(source._served, alias))
    rows = {t["table_name"]: t for t in source._served(None, None).tables}
    problem = validate_rls_predicate(
        rule, [rows["trips"]], list(rows.values()), naming=PLAIN_NAMING
    )
    with pytest.raises(RuleNameUnanswered) as refused:
        await source._physical(monkeypatch, _QUERY, rule)
    assert problem == str(refused.value)
    if case in _NAMES_STORED:
        assert '"FareAmt"' in problem, problem


# --- the lowering reads a rule's subquery as the guard judged it ------------------------------
#: A rule the guard admits: cells' column by its stored name, the row's by its physical name
#: qualified with the rule's table.
_ADMITTED = 'id IN (SELECT d.id FROM s.cells d WHERE d."FareAmt" = trips.fare_amt)'


@pytest.mark.asyncio
async def test_the_lowering_renames_no_name_of_a_rule_subquery(monkeypatch):
    """Every column of a rule's subquery carries the guard's mark, and the published-name
    lowering leaves a marked column as written: a published name of cells' ``FareAmt`` written
    there stays as written, where an unmarked one is renamed (REQ-263)."""
    from sqlglot import exp

    from provisa.compiler.cte_utils import RULE_NAME_AS_JUDGED
    from provisa.compiler.rls import RULE_RELATION
    from provisa.compiler.sql_rewrite import lowered_to_physical
    from provisa.pgwire import _pipeline

    import provisa.api.app as app_mod

    monkeypatch.setattr(source, "_REGISTERED", _REGISTERED)
    served = _with_names(source._served, "price")
    monkeypatch.setattr(app_mod, "state", served(_ADMITTED, None), raising=False)
    governed = await _pipeline.govern_statement(_QUERY, "analyst")
    judged = [c for c in governed.tree.find_all(exp.Column) if c.meta.get(RULE_NAME_AS_JUDGED)]
    assert {c.name for c in judged} == {"id", "FareAmt", "fare_amt"}, governed.tree.sql()
    stored = next(c for c in judged if c.name == "FareAmt")
    stored.set("this", exp.to_identifier("price", quoted=True))
    unmarked = stored.copy()
    unmarked.meta.pop(RULE_NAME_AS_JUDGED)
    twin = exp.EQ(this=unmarked, expression=exp.Literal.number(0))
    where = stored.find_ancestor(exp.Where)
    assert where is not None
    where.set("this", exp.and_(where.this, twin))
    physical = lowered_to_physical(governed.tree.copy(), governed.ctx)
    # Cells, read as ``d``, under the name governance reads a rule's relation by (REQ-266).
    names = [c.name for c in physical.find_all(exp.Column) if c.table == f"{RULE_RELATION}_0"]
    assert names.count("price") == 1 and names.count("FareAmt") == 1, physical.sql()


@pytest.mark.asyncio
async def test_a_rule_written_by_stored_names_keeps_the_rows_it_keeps(monkeypatch):
    """The refusals' own advice: cells' column by its stored name, the row's qualified with the
    rule's table, keeps trip 1 alone on DuckDB."""
    monkeypatch.setattr(source, "_REGISTERED", _REGISTERED)
    monkeypatch.setattr(source, "_served", _with_names(source._served, "price"))
    physical = await source._physical(monkeypatch, _QUERY, _ADMITTED)
    assert _on_duckdb(source._written(physical, "duckdb")) == [1]
