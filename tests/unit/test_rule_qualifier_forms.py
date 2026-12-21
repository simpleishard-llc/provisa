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
row (``(trips).fare``) and a registered table read through a column alias list, whose order the
model does not hold. A rule on a table published under another name reads it by the names the save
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
#: another letter case or as a whole row, or that read a registered table through a column alias
#: list. The save refuses each; so does every read.
_REFUSED = [
    _over("(VALUES (1)) AS trips", "Trips.fare"),
    _over("(VALUES (1)) AS trips", "TRIPS.fare"),
    _over("(SELECT * FROM (VALUES (1)) v) AS trips", "Trips.fare"),
    "EXISTS (WITH trips AS (SELECT * FROM (VALUES (1)) v) SELECT 1 FROM trips WHERE Trips.fare > 15)",
    _over("(VALUES (1)) AS trips", "(trips).fare"),
    _over("(SELECT * FROM (VALUES (1)) v) AS trips", "(trips).fare"),
    _over("(VALUES (1)) AS g", "(Trips).fare"),
    "(trips).fare > 15",
    "(Trips).fare > 15",
    "EXISTS (SELECT 1 FROM s.trips AS trips(a) WHERE trips.a = 2)",
    "id IN (SELECT t.a FROM s.trips AS t(a, b, c) WHERE t.b = 20)",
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
