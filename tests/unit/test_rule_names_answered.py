# Copyright (c) 2026 Kenneth Stott
# Canary: 94c1b01d-4c06-4633-8b66-fda8974ca1a8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every name a row rule reads is answered by the rule's own relations or by the row it judges
(REQ-039, REQ-1676): one that PostgreSQL would refuse -- a qualifier of the nearest relation of
that name, which has no such column -- is refused where the rule is saved, where a configuration is
loaded and where the rule is applied."""

# Requirements: REQ-039, REQ-041, REQ-1676

from __future__ import annotations

import pytest
from pydantic import ValidationError

from provisa.compiler.rls import RuleNameUnanswered, as_rule, qualified_filter, read_rule
from provisa.compiler.rls_validate import validate_rls_predicate
from provisa.core.models import RLSRule, WriteGrant
from tests.unit import test_governed_relation_source_name as source
from tests.unit.rule_naming_fixture import PLAIN_NAMING

_NO_COLUMN = "'trips.fare' names a relation the rule reads that has no such column"


def _over(item: str, value: str = "trips.fare") -> str:
    return f"EXISTS (SELECT 1 FROM {item} WHERE {value} > 15)"


#: A rule on ``trips`` whose own relation of that name is written out without the column it reads.
_WITHOUT_THE_COLUMN = [
    _over("(SELECT 1 AS id) trips"),
    _over("((SELECT 1 AS id)) trips"),
    _over("(SELECT 1 AS id UNION ALL SELECT 2 AS fare) trips"),
    _over("(SELECT fare AS price FROM s.trips) trips"),
    _over("(SELECT id, fare FROM s.trips) trips(id, price)"),
    _over("(SELECT * FROM (SELECT 1 AS id) x) trips"),
    _over("(SELECT x.* FROM (SELECT 1 AS id) x) trips"),
    _over('(SELECT 1 AS "Fare") trips'),
    _over("(VALUES (1)) AS trips(id)"),
    _over("generate_series(1, 2) AS trips(id)"),
    _over("unnest(ARRAY[1]) AS trips(id)"),
    _over("s.zones z, LATERAL (SELECT z.id) trips"),
    _over("((SELECT 1 AS id) x JOIN (SELECT 2 AS n) y ON true) AS trips"),
    "EXISTS (WITH trips AS (SELECT 1 AS id) SELECT 1 FROM trips WHERE trips.fare > 15)",
    "EXISTS (WITH trips(id, n) AS (SELECT 1, 2) SELECT 1 FROM trips WHERE trips.fare > 15)",
    "EXISTS (WITH g AS (SELECT 1 AS id) SELECT 1 FROM g AS trips WHERE trips.fare > 15)",
    "EXISTS (WITH RECURSIVE trips AS (SELECT 1 AS id UNION ALL SELECT trips.id + 1 FROM trips"
    " WHERE trips.id < 3) SELECT 1 FROM trips WHERE trips.fare > 15)",
    _over("(SELECT 1 AS id) trips", "16 > 1 AND EXISTS (SELECT 1 FROM s.zones z WHERE trips.fare > 1) AND 16"),
]  # fmt: skip
#: One whose relation of that name is, or reads all of, a table the model registers without it.
_WITHOUT_IT_IN_THE_MODEL = [
    _over("s.zones AS trips"),
    _over("(SELECT * FROM s.zones) trips"),
    _over("s.zones AS trips, s.zones z", "16 > 1 AND EXISTS (SELECT 1 FROM s.zones y WHERE trips.fare > 1) AND 16"),
    _over("s.trips AS trips(a, b)"),
    "EXISTS (WITH trips AS (SELECT * FROM s.zones) SELECT 1 FROM trips WHERE trips.fare > 15)",
]  # fmt: skip
#: The same forms with the column, and a relation that says nothing of its columns.
_ANSWERED = [
    _over("s.trips"),
    _over("s.zones z"),
    _over("(SELECT 16 AS fare) trips"),
    _over("(SELECT * FROM s.trips) trips"),
    _over("(SELECT x.* FROM s.trips x) trips"),
    _over("(SELECT 1, 16) trips(id, fare)"),
    _over("(SELECT id AS n, fare FROM s.trips) trips(n)"),
    _over("(VALUES (1, 16)) AS trips(id, fare)"),
    _over("((SELECT 1 AS id) x JOIN (SELECT 16 AS fare) y ON true) AS trips"),
    _over("((s.zones z JOIN s.trips t ON true)) AS trips"),
    "EXISTS (WITH trips AS (SELECT * FROM s.trips) SELECT 1 FROM trips WHERE trips.fare > 15)",
    "EXISTS (WITH RECURSIVE trips AS (SELECT 1 AS fare UNION ALL SELECT trips.fare + 1 FROM trips"
    " WHERE trips.fare < 20) SELECT 1 FROM trips WHERE trips.fare > 15)",
]


def _saved(rule: str) -> str | None:
    tables = source._served(None, None).tables
    return validate_rls_predicate(rule, tables[:1], tables, naming=PLAIN_NAMING)


@pytest.mark.parametrize("rule", [*_WITHOUT_THE_COLUMN, *_WITHOUT_IT_IN_THE_MODEL])
def test_a_rule_whose_relation_lacks_the_column_is_refused_when_it_is_saved(rule):
    assert _saved(rule) is not None


@pytest.mark.parametrize("rule", _WITHOUT_THE_COLUMN)
def test_it_is_refused_by_name_when_a_configuration_is_loaded(rule):
    with pytest.raises(ValidationError, match=_NO_COLUMN):
        RLSRule(table_id="trips", role_id="analyst", filter=rule, description="d")
    for given in ({"rows": rule}, {"check": rule}):
        with pytest.raises(ValidationError, match=_NO_COLUMN):
            WriteGrant(role="analyst", operation="update", columns=["fare"], **given)
    with pytest.raises(RuleNameUnanswered, match=_NO_COLUMN):
        read_rule(rule)


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _WITHOUT_IT_IN_THE_MODEL)
async def test_it_is_refused_by_name_where_it_is_applied(monkeypatch, rule):
    with pytest.raises(RuleNameUnanswered, match=_NO_COLUMN):
        await source._physical(monkeypatch, "SELECT id FROM s.trips", rule)


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _ANSWERED)
async def test_a_rule_whose_relation_has_the_column_is_loaded_and_applied(monkeypatch, rule):
    assert RLSRule(table_id="t", role_id="a", filter=rule, description="d").filter == rule
    assert await source._physical(monkeypatch, "SELECT id FROM s.trips", rule)


@pytest.mark.asyncio
async def test_a_rule_reading_a_table_function_is_refused_where_it_is_applied(monkeypatch):
    """REQ-1366: a function in a rule's FROM reads no registered table, so the rule is refused
    wherever it comes from, though it has the column it reads."""
    rule = _over("generate_series(1, 16) AS trips(fare)")
    with pytest.raises(RuleNameUnanswered, match="a function"):
        await source._physical(monkeypatch, "SELECT id FROM s.trips", rule)


@pytest.mark.parametrize("rule", [_over("s.trips"), _over("s.zones z"), _over("(SELECT * FROM s.trips) trips")])  # fmt: skip
def test_a_rule_whose_relation_has_the_column_is_saved(rule):
    assert _saved(rule) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["zones.id", '"Trips".fare', "trips.part.id", "(trips).fare"])
async def test_a_rule_still_holding_a_name_nothing_in_it_answers_is_refused_where_it_is_applied(
    monkeypatch, value
):
    """The last guard, whatever put the rule in the store."""
    with pytest.raises(RuleNameUnanswered, match="no relation the rule reads"):
        await source._physical(monkeypatch, "SELECT id FROM s.trips", _over("s.zones z", value))


@pytest.mark.asyncio
async def test_the_tables_name_unquoted_in_another_letter_case_is_the_rows(monkeypatch):
    """REQ-1676: ``Trips`` unquoted is ``trips`` as PostgreSQL folds it, the rule's own table, so
    ``Trips.fare`` is the row's column, as the save takes it (test_rule_qualifier_forms runs it)."""
    assert await source._physical(
        monkeypatch, "SELECT id FROM s.trips", _over("s.zones z", "Trips.fare")
    )


@pytest.mark.asyncio
async def test_a_column_named_as_its_table_is_no_read_of_the_table(monkeypatch):
    """``trips`` read of a relation of the rule's that has it."""
    rule = "id IN (SELECT trips FROM (SELECT 2 AS trips) x)"
    assert await source._physical(monkeypatch, "SELECT id FROM s.trips", rule)


def test_a_write_holds_no_name_of_its_target_the_statement_gives_another():
    with pytest.raises(RuleNameUnanswered):
        qualified_filter(as_rule("trips.fare > 15"), "t")
    assert qualified_filter(as_rule("trips.fare > 15"), "trips")
