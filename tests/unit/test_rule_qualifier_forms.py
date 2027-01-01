# Copyright (c) 2026 Kenneth Stott
# Canary: 3f0b7c52-9a1e-4d6b-8e27-c4d15a90b6e3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A row rule's qualifiers are read as PostgreSQL reads them, wherever the rule came from (REQ-039,
REQ-263, REQ-1676): an unquoted name in any letter case is the folded name, so ``Trips.fare`` on
the rule's own table is the row's column, and inside a subquery the nearest relation called
``trips`` -- one whose columns the model cannot judge is refused, as is a relation read as a whole
row (``(trips).fare``); and ``trips.fare`` through ``s.trips AS trips(a)``, a list shorter than
the table, is refused at save and on read alike. A rule on a table published under another name reads it by the names the save
accepts. Each statement is run on DuckDB and ClickHouse (chdb)."""

# Requirements: REQ-039, REQ-263, REQ-1676

from __future__ import annotations

import dataclasses

import duckdb
import pytest

import provisa.api.app as app_mod
from provisa.compiler.rls import RuleNameUnanswered
from provisa.compiler.rls_validate import validate_rls_predicate
from provisa.compiler.sql_rewrite import lowered_to_physical
from provisa.pgwire import _pipeline
from tests.unit import test_governed_relation_source_name as source
from tests.unit.rule_naming_fixture import PLAIN_NAMING
from tests.unit.test_governed_relation_source_name import clickhouse  # noqa: F401

_READ = "SELECT id FROM s.trips ORDER BY id"


def _state(rule: str, alias: str | None = None):
    """The model of ``source`` with ``rule`` on ``s.trips``; ``alias`` the name it is published
    under, where it has one."""
    state = source._served(rule, None)
    if alias is not None:
        state.tables[0]["alias"] = alias
        tables = state.contexts["analyst"].tables
        tables[alias] = dataclasses.replace(
            tables.pop("trips"), field_name=alias, type_name=alias.title(), display_name=alias
        )
    return state


async def _physical(monkeypatch, rule: str, alias: str | None = None):
    monkeypatch.setattr(app_mod, "state", _state(rule, alias), raising=False)
    governed = await _pipeline.govern_statement(_READ, "analyst")
    return lowered_to_physical(governed.tree.copy(), governed.ctx)


def _saved(rule: str, alias: str | None = None) -> str | None:
    tables = _state(rule, alias).tables
    return validate_rls_predicate(rule, tables[:1], tables, naming=PLAIN_NAMING)


def _on_duckdb(physical) -> list[int]:
    with duckdb.connect() as con:
        con.execute(source._DUCKDB)
        return [row[0] for row in con.execute(source._written(physical, "duckdb")).fetchall()]


def _over(item: str, value: str) -> str:
    return f"EXISTS (SELECT 1 FROM {item} WHERE {value} > 15)"


#: Rules that name a relation whose columns the model cannot judge, by the rule's table name in
#: another letter case or as a whole row, or read a column through a column alias list shorter
#: than the table. The save refuses each; so does every read.
_REFUSED = [
    _over("(VALUES (1)) AS trips", "Trips.fare"),
    _over("(VALUES (1)) AS trips", "TRIPS.fare"),
    _over("(SELECT * FROM (VALUES (1)) v) AS trips", "Trips.fare"),
    "EXISTS (WITH trips AS (SELECT * FROM (VALUES (1)) v) SELECT 1 FROM trips WHERE Trips.fare > 15)",
    _over("(VALUES (1)) AS trips", "(trips).fare"),
    _over("(SELECT * FROM (VALUES (1)) v) AS trips", "(trips).fare"),
    _over("(VALUES (1)) AS g", "(Trips).fare"),
    _over("s.zones AS trips", "(trips).fare"),
    _over("s.trips AS trips", "(trips).fare"),
    "(trips).fare > 15",
    "(Trips).fare > 15",
    "EXISTS (SELECT 1 FROM s.trips AS trips(a) WHERE trips.fare > 15)",
]  # fmt: skip

#: Rules that name the rule's own table in another letter case: the row's column, as PostgreSQL
#: folds the name. Each saves and reads the row with fare 20.
_THE_ROW = [
    "Trips.fare > 15",
    "TRIPS.fare > 15",
    "S.Trips.fare > 15",
    "EXISTS (SELECT 1 FROM s.zones z WHERE z.id = 1 AND Trips.fare > 15)",
]


@pytest.mark.parametrize("rule", _REFUSED)
def test_the_save_refuses_a_rule_naming_what_the_model_cannot_judge(rule):
    assert _saved(rule) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _REFUSED)
async def test_every_read_refuses_it(monkeypatch, rule):
    with pytest.raises(RuleNameUnanswered):
        await _physical(monkeypatch, rule)


@pytest.mark.parametrize("rule", _THE_ROW)
def test_the_save_takes_the_tables_name_in_any_letter_case(rule):
    assert _saved(rule) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _THE_ROW)
async def test_it_reads_the_row_on_duckdb_and_clickhouse(monkeypatch, clickhouse, rule):  # noqa: F811
    physical = await _physical(monkeypatch, rule)
    assert _on_duckdb(physical) == [2]
    assert source._on_clickhouse(clickhouse, physical) == ["2"]


#: Rules on ``s.trips`` published as ``journeys`` that read it by its stored name or its
#: published one, each with the ids it admits.
_PUBLISHED = [
    ("EXISTS (SELECT 1 FROM trips WHERE trips.fare = 20)", [1, 2]),
    ("id IN (SELECT trips.id FROM trips WHERE trips.fare > 15)", [2]),
    ("id IN (SELECT t.id FROM trips t WHERE t.fare > 15)", [2]),
    ("id IN (SELECT journeys.id FROM journeys WHERE journeys.fare > 15)", [2]),
    ("id IN (SELECT trips.id FROM s.trips WHERE trips.fare > 15)", [2]),
    ("trips.fare > 15", [2]),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("rule", "ids"), _PUBLISHED)
async def test_a_rule_on_a_published_table_reads_what_it_saves(monkeypatch, rule, ids):
    assert _saved(rule, "journeys") is None
    assert _on_duckdb(await _physical(monkeypatch, rule, "journeys")) == ids


#: Rules that name the rule's table by a quoted name in another letter case, by a schema it is
#: not in, or by a name PostgreSQL does not answer: a quoted name keeps its case, so ``"Trips"``
#: is not ``trips``; a schema-qualified name is a table of that schema. The save refuses each, as
#: every read does, on the table and on the same table published under another name.
_NOT_THE_TABLE = [
    ('"Trips".fare > 15', None),
    ('EXISTS (SELECT 1 FROM s.zones z WHERE z.id = 2 AND "Trips".id = 2)', None),
    ("x.trips.fare > 15", None),
    ("zones.trips.fare > 15", None),
    ('"Journeys".fare > 15', "journeys"),
    ("x.journeys.fare > 15", "journeys"),
]


@pytest.mark.parametrize(("rule", "alias"), _NOT_THE_TABLE)
def test_the_save_refuses_a_name_the_table_does_not_go_by(rule, alias):
    assert _saved(rule, alias) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize(("rule", "alias"), _NOT_THE_TABLE)
async def test_every_read_refuses_a_name_the_table_does_not_go_by(monkeypatch, rule, alias):
    with pytest.raises(RuleNameUnanswered):
        await _physical(monkeypatch, rule, alias)


#: Bare names, outside the rule's subqueries, that are the table's name quoted in another letter
#: case: no column of the row, which PostgreSQL refuses and an engine binding a name without case
#: would read of a column the model does not register. The save refuses each; so does every read,
#: on the table and on the same table published under another name.
_WHOLE_ROW = [
    ('"TRIPS" IS NOT NULL', None),
    ('"Trips" IS NOT NULL', None),
    ('"Fare" > 15 OR "TRIPS" IS NOT NULL', None),
    ('"JOURNEYS" IS NOT NULL', "journeys"),
]


@pytest.mark.parametrize(("rule", "alias"), _WHOLE_ROW)
def test_the_save_refuses_the_tables_name_quoted_in_another_case(rule, alias):
    assert _saved(rule, alias) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize(("rule", "alias"), _WHOLE_ROW)
async def test_every_read_refuses_the_tables_name_quoted_in_another_case(monkeypatch, rule, alias):
    with pytest.raises(RuleNameUnanswered):
        await _physical(monkeypatch, rule, alias)


#: A schema-qualified name is not the relation a subquery reads under an alias of that name: it is
#: the rule's own table, as PostgreSQL reads it. Each saves and reads the row with fare 20.
_SCHEMA_QUALIFIED = [
    "EXISTS (SELECT 1 FROM s.zones AS trips WHERE s.trips.fare > 15)",
    "EXISTS (SELECT 1 FROM s.zones AS trips WHERE S.Trips.fare > 15)",
]


@pytest.mark.parametrize("rule", _SCHEMA_QUALIFIED)
def test_the_save_takes_a_schema_qualified_name_as_the_table(rule):
    assert _saved(rule) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _SCHEMA_QUALIFIED)
async def test_a_schema_qualified_name_reads_the_row(monkeypatch, clickhouse, rule):  # noqa: F811
    physical = await _physical(monkeypatch, rule)
    assert _on_duckdb(physical) == [2]
    assert source._on_clickhouse(clickhouse, physical) == ["2"]


#: An unquoted qualifier folds before it is compared with a relation's name: ``TRIPS`` is
#: ``trips``, not the subquery's ``"TRIPS"``, so it reads the row. It saves and reads the row
#: with fare 20 (ClickHouse refuses a correlated IN of its own accord, so DuckDB alone runs it).
_FOLDED = 'id IN (SELECT "TRIPS".id FROM s.zones AS "TRIPS" WHERE TRIPS.fare > 15)'


def test_the_save_folds_an_unquoted_qualifier():
    assert _saved(_FOLDED) is None


@pytest.mark.asyncio
async def test_a_folded_qualifier_reads_the_row(monkeypatch):
    assert _on_duckdb(await _physical(monkeypatch, _FOLDED)) == [2]


#: A quoted name keeps its letter case: ``"FARE"`` is no column of the row, whose column is
#: ``fare``, so PostgreSQL refuses it. The save refuses it; so does every read.
_QUOTED_IN_ANOTHER_CASE = ['"FARE" > 15', '"Fare" > 15', 'trips."FARE" > 15']


@pytest.mark.parametrize("rule", _QUOTED_IN_ANOTHER_CASE)
def test_the_save_refuses_a_quoted_column_in_another_case(rule):
    assert _saved(rule) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _QUOTED_IN_ANOTHER_CASE)
async def test_every_read_refuses_a_quoted_column_in_another_case(monkeypatch, rule):
    with pytest.raises(RuleNameUnanswered):
        await _physical(monkeypatch, rule)


def _fare_published_as(rule: str, name: str):
    """The model of ``source`` with ``rule`` on ``s.trips`` and its column ``fare`` published as
    ``name``."""
    state = _state(rule)
    for column in state.tables[0]["columns"]:
        if column["column_name"] == "fare":
            column["alias"] = name
    state.contexts["analyst"].physical_to_sql[(1, "fare")] = name
    return state


async def _published_physical(monkeypatch, rule: str, name: str):
    monkeypatch.setattr(app_mod, "state", _fare_published_as(rule, name), raising=False)
    governed = await _pipeline.govern_statement(_READ, "analyst")
    return lowered_to_physical(governed.tree.copy(), governed.ctx)


def _published_saved(rule: str, name: str) -> str | None:
    tables = _fare_published_as(rule, name).tables
    return validate_rls_predicate(rule, tables[:1], tables, naming=PLAIN_NAMING)


#: A column published under its stored name in another letter case is read by that name quoted,
#: as PostgreSQL reads a quoted name: it saves and reads the row with fare 20.
@pytest.mark.asyncio
async def test_a_quoted_published_name_in_another_case_reads_the_row(monkeypatch):
    assert _published_saved('"Fare" > 15', "Fare") is None
    assert _on_duckdb(await _published_physical(monkeypatch, '"Fare" > 15', "Fare")) == [2]


#: The stored name in a third letter case, quoted, is no name of the column: refused at save and
#: on read.
@pytest.mark.asyncio
async def test_a_quoted_name_in_a_third_case_is_refused(monkeypatch):
    assert _published_saved('"FARE" > 15', "Fare") is not None
    with pytest.raises(RuleNameUnanswered):
        await _published_physical(monkeypatch, '"FARE" > 15', "Fare")


#: A schema-qualified name of a table a subquery reads by a name without a schema: the inner
#: table is the one that name resolves to (``s.trips``), so ``x.trips`` is neither it nor the
#: rule's own table, and PostgreSQL refuses it. The save refuses each; so does every read.
_ANOTHER_SCHEMA = [
    "NOT EXISTS (SELECT 1 FROM trips WHERE x.trips.fare > 15)",
    "EXISTS (SELECT 1 FROM trips WHERE x.trips.id = 1)",
    "NOT EXISTS (SELECT 1 FROM s.zones z JOIN trips ON true WHERE x.trips.fare > 15)",
]


@pytest.mark.parametrize("rule", _ANOTHER_SCHEMA)
def test_the_save_refuses_another_schema_of_an_inner_table(rule):
    assert _saved(rule) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _ANOTHER_SCHEMA)
async def test_every_read_refuses_another_schema_of_an_inner_table(monkeypatch, rule):
    with pytest.raises(RuleNameUnanswered):
        await _physical(monkeypatch, rule)


#: An action's rule reads its response by the action's own name, as the save takes it: each saves
#: and reads the rows with id above 2 (REQ-1679).
_BY_THE_ACTIONS_NAME = ["customer_lookup.id > 2", "Customer_Lookup.id > 2", "id > 2"]


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _BY_THE_ACTIONS_NAME)
async def test_an_action_rule_by_the_actions_name_reads_what_it_saves(rule):
    from provisa.api.admin.schema_mutation import _action_rule_target
    from provisa.api.data.action_governance import govern_action_rows
    from provisa.compiler.rls import RLSContext
    from provisa.compiler.rls_validate import validate_action_rls_predicate
    from tests.unit import test_action_governance as actions

    target = _action_rule_target(actions.FN)
    assert target is not None
    assert validate_action_rls_predicate(rule, target) is None
    state = actions._state(
        {"analyst": RLSContext(rules={}, domain_rules={}, action_rules={"customer_lookup": rule})}
    )
    rows, _ = await govern_action_rows(actions.ROWS, actions.FN, "analyst", state)
    assert [r["id"] for r in rows] == [3]


#: Rules that read ``s.trips`` through a column alias list, each with the ids it admits: a listed
#: name is the table's column at its place in the list, as PostgreSQL reads it, so ``t(fare, id)``
#: reads ``id`` as ``t.fare`` and ``fare`` as ``t.id``.
_LISTED = [
    ("id NOT IN (SELECT t.fare FROM s.trips AS t(fare, id) WHERE t.id > 15)", [1]),
    ("id NOT IN (SELECT fare FROM s.trips AS t(fare, id) WHERE id > 15)", [1]),
    ("id NOT IN (SELECT t.Fare FROM s.trips AS t(Fare, Id) WHERE t.Id > 15)", [1]),
    ("EXISTS (SELECT 1 FROM s.trips AS trips(a) WHERE trips.a = 2)", [1, 2]),
    ("id IN (SELECT t.a FROM s.trips AS t(a) WHERE t.a = 2)", [2]),
    (
        "EXISTS (SELECT 1 FROM s.zones z JOIN s.trips AS t(a, b) ON t.a = z.id"
        " WHERE t.b = 20 AND z.id = trips.id)",
        [2],
    ),
]


@pytest.mark.parametrize(("rule", "ids"), _LISTED)
def test_the_save_takes_a_column_alias_list(rule, ids):
    del ids
    assert _saved(rule) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("rule", "ids"), _LISTED)
async def test_a_listed_name_reads_the_column_at_its_place(monkeypatch, clickhouse, rule, ids):  # noqa: F811
    physical = await _physical(monkeypatch, rule)
    assert _on_duckdb(physical) == ids
    assert source._on_clickhouse(clickhouse, physical) == [str(i) for i in ids]


#: A listed name that is also the published name of another column is still the column at its
#: place in the list: ``t.cost`` here is ``fare``, published as ``cost``, by place, not by name.
_LISTED_PUBLISHED = [
    ("id NOT IN (SELECT t.fare FROM s.trips AS t(fare, cost) WHERE t.cost > 15)", [1]),
    ("id NOT IN (SELECT t.cost FROM s.trips AS t(cost, fare) WHERE t.fare > 15)", [1]),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("rule", "ids"), _LISTED_PUBLISHED)
async def test_a_listed_name_is_read_by_place_over_a_published_name(
    monkeypatch,
    clickhouse,  # noqa: F811
    rule,
    ids,
):
    assert _published_saved(rule, "cost") is None
    physical = await _published_physical(monkeypatch, rule, "cost")
    assert _on_duckdb(physical) == ids
    assert source._on_clickhouse(clickhouse, physical) == [str(i) for i in ids]
