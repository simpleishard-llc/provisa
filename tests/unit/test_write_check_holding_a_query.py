# Copyright (c) 2027 Kenneth Stott
# Canary: 5d0c7c1e-3f0b-4a55-9c4e-6a7f1b2e8d93
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A row whose check asks whether a query gives rows is not decided before it is written
(REQ-2074): the write is refused, whatever form the query is written in, and by whichever way the
row comes (an INSERT, a COPY, rows an approval hook filters, an UPDATE's new values)."""

# Requirements: REQ-2074, REQ-039, REQ-1676

from __future__ import annotations

import psycopg
import pytest

from provisa.compiler.rls import RuleNameUnanswered, read_rule
from provisa.compiler.write_admission import WriteNotAdmitted, admit_rows, hold_rows
from tests.embedded_pg import own_database
from tests.sql_text import apply_governance
from tests.unit import test_rule_column_lists as lists
from tests.unit.test_write_admission import _gov

_ALLOWED = "SELECT 1 FROM sales.allowed"
#: A FETCH outside the parentheses of its query, which is parsed without the query. Each gives no row.
_FETCHED = [
    f"EXISTS (({_ALLOWED}) FETCH FIRST 0 ROWS ONLY)",
    f"EXISTS ((({_ALLOWED})) FETCH FIRST 0 ROWS ONLY)",
    f"EXISTS (({_ALLOWED}) ORDER BY 1 FETCH FIRST 0 ROWS ONLY)",
    f"EXISTS (({_ALLOWED} UNION SELECT 2) FETCH FIRST 0 ROWS ONLY)",
    "EXISTS ((VALUES (1)) FETCH FIRST 0 ROWS ONLY)",
    f"region = 'east' AND EXISTS (({_ALLOWED}) FETCH FIRST 0 ROWS ONLY)",
    f"CASE WHEN EXISTS (({_ALLOWED}) FETCH FIRST 0 ROWS ONLY) THEN true ELSE false END",
]
#: A query of literal rows, which reads no table. Each gives no row.
_LITERAL = [
    "EXISTS (VALUES (1) LIMIT 0)",
    "EXISTS ((VALUES (1)) LIMIT 0)",
    "region = 'east' AND EXISTS (VALUES (1) LIMIT 0)",
    "CASE WHEN EXISTS (VALUES (1) LIMIT 0) THEN true ELSE false END",
]
_NO_ROW = [*_FETCHED, *_LITERAL]
_INSERT = "INSERT INTO sales.orders (id, region) VALUES (1, 'east')"
_UNDECIDED = "cannot be decided before writing"


@pytest.fixture(scope="module")
def reference(embedded_postgres):
    """PostgreSQL itself, which each rule is put to as written."""
    with own_database(embedded_postgres, "write_check_holding_a_query") as database:
        with psycopg.connect(embedded_postgres.dsn(database), autocommit=True) as con:
            con.execute(
                "CREATE SCHEMA sales; CREATE TABLE sales.allowed (region text);"
                "INSERT INTO sales.allowed VALUES ('east');"
            )
            yield con


def _granted(rule: str):
    """Every row may be read; the insert and update grants state ``rule`` as their check."""
    gov = _gov()
    for operation in ("insert", "update"):
        gov.write_grants[1][operation]["check"] = read_rule(rule)
    return gov


@pytest.mark.parametrize("rule", _NO_ROW)
def test_an_insert_outside_the_rule_is_refused(reference, rule):
    row = "(VALUES (1, 'east')) AS orders (id, region)"
    assert reference.execute(f"SELECT id FROM {row} WHERE {rule}").fetchall() == []  # outside it
    for gov in (_gov(rls={1: rule}), _granted(rule)):
        with pytest.raises(WriteNotAdmitted, match=_UNDECIDED):
            apply_governance(_INSERT, gov)


@pytest.mark.parametrize("rule", _NO_ROW)
def test_rows_given_as_values_outside_the_rule_are_refused(rule):
    for gov in (_gov(rls={1: rule}), _granted(rule)):
        with pytest.raises(WriteNotAdmitted, match=_UNDECIDED):
            admit_rows(gov, 1, "orders", ["id", "region"], [[1, "east"]])
    with pytest.raises(WriteNotAdmitted, match=_UNDECIDED):
        hold_rows(
            _gov(),
            1,
            "orders",
            read_rule(rule),
            ["id", "region"],
            [[1, "east"]],
            {},
            kind="ingest into",
            label="approval filter",
        )


@pytest.mark.parametrize("rule", ["region = 'east' AND EXISTS (VALUES (1) LIMIT 0)"])
def test_an_updates_new_value_outside_the_check_is_refused(rule):
    with pytest.raises(WriteNotAdmitted, match=_UNDECIDED):
        apply_governance("UPDATE sales.orders SET region = 'east' WHERE id = 1", _granted(rule))


@pytest.mark.parametrize("rule", _FETCHED)
@pytest.mark.parametrize(
    "sql",
    ["UPDATE sales.orders SET region = 'east' WHERE id = 1", "DELETE FROM sales.orders"],
)
def test_a_change_of_held_rows_refuses_the_fetch_by_name(rule, sql):
    with pytest.raises(RuleNameUnanswered, match="a FETCH stands outside the parentheses"):
        apply_governance(sql, _gov(rls={1: rule}))


def test_a_save_refuses_the_fetch_by_name(monkeypatch):
    rule = "EXISTS ((SELECT 1 FROM s.trips) FETCH FIRST 0 ROWS ONLY)"
    said = lists._saved(monkeypatch, rule, lists._TRIPS)
    assert said is not None and "a FETCH stands outside the parentheses" in said


@pytest.mark.parametrize("rule", ["region = 'east'", "region = 'east' OR id IN ((VALUES (7)))"])
def test_a_rule_the_row_decides_is_still_decided(rule):
    assert apply_governance(_INSERT, _gov(rls={1: rule}))
    admit_rows(_gov(rls={1: rule}), 1, "orders", ["id", "region"], [[1, "east"]])


def test_a_row_the_rule_decides_against_is_still_named_as_outside():
    with pytest.raises(WriteNotAdmitted, match="outside role"):
        apply_governance(_INSERT, _gov(rls={1: "region = 'west'"}))
