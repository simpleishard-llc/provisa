# Copyright (c) 2026 Kenneth Stott
# Canary: 7c1e2a90-4b5d-4f3e-9a8c-2d6b0e1f7a34
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Review probes for fix/rule-names-settled (REQ-039, REQ-1676): each rule's rows on DuckDB,
compared with the rows PostgreSQL admits for ``SELECT id FROM s.trips WHERE <rule>`` over the
same data (trips 1 fare 10, trip 2 fare 20; zones 1 and 2)."""

# Requirements: REQ-039, REQ-1676

from __future__ import annotations

import pytest

from provisa.compiler.rls import RuleNameUnanswered
from tests.unit import test_rule_qualifier_forms as forms

#: (rule, the ids PostgreSQL admits). Each must save and read exactly those rows.
_AS_POSTGRES = [
    # The inner unaliased s.trips is what s.trips.fare names: the trip with fare 20 exists.
    ("NOT EXISTS (SELECT 1 FROM s.trips WHERE s.trips.fare > 15)", []),
    ("NOT EXISTS (SELECT 1 FROM S.TRIPS WHERE s.trips.fare > 15)", []),
    ("NOT EXISTS (SELECT 1 FROM trips WHERE s.trips.fare > 15)", []),
    ("NOT EXISTS (SELECT 1 FROM s.zones z JOIN s.trips ON true WHERE s.trips.fare > 15)", []),
    # An alias hides the inner table from a schema-qualified name: it is the row's.
    ("NOT EXISTS (SELECT 1 FROM s.trips t WHERE s.trips.fare > 15)", [1]),
    # A CTE is no relation a schema-qualified name reads: the row's.
    (
        "NOT EXISTS (WITH trips AS (SELECT * FROM s.trips) "
        "SELECT 1 FROM trips WHERE s.trips.fare > 15)",
        [1],
    ),
    # The nearest relation called trips is the inner one, whatever case the qualifier is in.
    ("NOT EXISTS (SELECT 1 FROM s.trips WHERE TRIPS.fare > 15)", []),
    ("NOT EXISTS (SELECT 1 FROM (SELECT * FROM s.trips) trips WHERE Trips.fare > 15)", []),
    ('NOT EXISTS (SELECT 1 FROM s.trips WHERE "trips".fare > 15)', []),
    # The row's table by its quoted, exact name.
    ('"trips".fare > 15', [2]),
    ('"s"."trips".fare > 15', [2]),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("rule", "ids"), _AS_POSTGRES)
async def test_saves_and_reads_what_postgres_reads(monkeypatch, rule, ids):
    assert forms._saved(rule) is None
    assert forms._on_duckdb(await forms._physical(monkeypatch, rule)) == ids


#: Rules PostgreSQL refuses (no such relation, a whole row the engine may read otherwise).
_REFUSED = [
    "trips IS NOT NULL",
    'NOT ("trips" IS NULL)',
    "EXISTS (SELECT 1 FROM s.zones WHERE trips IS NOT NULL)",
    "x.trips.fare > 15",
]


@pytest.mark.parametrize("rule", _REFUSED)
def test_the_save_refuses(rule):
    assert forms._saved(rule) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _REFUSED)
async def test_the_read_refuses(monkeypatch, rule):
    with pytest.raises(RuleNameUnanswered):
        await forms._physical(monkeypatch, rule)


@pytest.mark.asyncio
async def test_a_catalog_qualified_name_is_the_row(monkeypatch):
    rule = "pg.s.trips.fare > 15"
    assert forms._saved(rule) is None
    assert forms._on_duckdb(await forms._physical(monkeypatch, rule)) == [2]


def _with_another_trips(rule: str):
    """The model of ``forms`` with a second table called trips, x.trips (id 3)."""
    import dataclasses

    state = forms._state(rule)
    first = state.tables[0]
    state.tables.append({**first, "id": 3, "schema_name": "x", "domain_id": "x"})
    tables = state.contexts["analyst"].tables
    tables["x_trips"] = dataclasses.replace(
        tables["trips"], table_id=3, schema_name="x", domain_id="x", field_name="x_trips"
    )
    return state


_BARE = ["trips.fare > 15", "Trips.fare > 15", "s.trips.fare > 15"]


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _BARE)
async def test_the_rules_table_beside_another_called_trips(monkeypatch, rule):
    """A bare name another table shares is still the rule's own table where the rule names it."""
    import provisa.api.app as app_mod
    from provisa.compiler.rls_validate import validate_rls_predicate
    from provisa.compiler.sql_rewrite import lowered_to_physical
    from provisa.pgwire import _pipeline
    from tests.unit.rule_naming_fixture import PLAIN_NAMING

    tables = _with_another_trips(rule).tables
    assert validate_rls_predicate(rule, tables[:1], tables, naming=PLAIN_NAMING) is None
    monkeypatch.setattr(app_mod, "state", _with_another_trips(rule), raising=False)
    governed = await _pipeline.govern_statement(forms._READ, "analyst")
    assert forms._on_duckdb(lowered_to_physical(governed.tree.copy(), governed.ctx)) == [2]
