# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 77b74e6c-6cd5-44e0-90de-d43b9d321543
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A reader's row rule on an input of a stored view (REQ-2131, REQ-2249) stands in the reader's
statement as every row rule does (REQ-039, REQ-266, REQ-1366 as amended 2026-12-14): each
relation it reads goes by a reserved name of governance's own and is read as it is now, and a
column of the row it reads inside a subquery is the stored row's kept input column, never a name
the statement around it answers."""

# Requirements: REQ-2131, REQ-2249, REQ-039, REQ-266, REQ-1366

from __future__ import annotations

import asyncio

import duckdb
import pytest
import sqlglot
from sqlglot import exp

from provisa.compiler.rls import read_rule, rule_own_relation
from provisa.mv.models import MVStatus
from provisa.mv.time_travel import Travel
from tests.sql_text import apply_governance, read_stored_views
from tests.unit import test_transform_view_read as stored

pytestmark = pytest.mark.unit

_AT = "2026-10-04T23:00:00"


def _reader(rule: str):
    """The stored view, built under ``rule`` on its input ``suppliers``, and its reader under it;
    the rule reads ``fx.regions`` (table 3)."""
    state = stored._state(MVStatus.FRESH, {1: read_rule(rule)})
    state.role_build_inputs["tables"].append(stored.registered_table(3, "region", "manager"))
    gov = stored._reader()
    gov.table_map.update({"fx.regions": 3, "regions": 3})
    gov.all_columns[3] = [("region", "varchar"), ("manager", "varchar")]
    gov.rls_rules = {1: read_rule(rule)}
    return state, gov


def _regions(sql: str) -> exp.Table:
    (table,) = [
        t
        for t in sqlglot.parse_one(sql, read="postgres").find_all(exp.Table)
        if t.name == "regions"
    ]
    return table


def test_a_relation_a_readers_rule_reads_is_read_as_it_is_now():
    state, gov = _reader("region IN (SELECT r.region FROM fx.regions r WHERE r.manager = 'ann')")
    answered = stored._answered(stored.STATEMENT, state, gov)
    regions = _regions(answered)
    assert rule_own_relation(regions)
    assert Travel(default=_AT, by_alias={"r": _AT}).of(regions) is None


def test_a_column_of_the_row_inside_a_readers_rule_is_the_stored_rows_kept_input():
    from provisa.mv.transform_view_rules import kept_inputs, roles_rules

    rule = "EXISTS (SELECT 1 FROM fx.regions r WHERE r.region = suppliers.region)"
    state, gov = _reader(rule)
    assert kept_inputs(stored.DEFINITION, gov.table_map, roles_rules(state)) == [
        ("suppliers", 1, "region")
    ]
    answered = stored._answered(stored.STATEMENT, state, gov)
    columns = {
        c.sql(dialect="postgres")
        for c in sqlglot.parse_one(answered, read="postgres").find_all(exp.Column)
    }
    assert stored.HELD in columns
    assert not any(c.lower().startswith(("suppliers.", '"suppliers".')) for c in columns)


def test_the_rows_a_readers_rule_is_held_through_a_relationship_by_are_read_as_they_are_now():
    """A code command view's rows are filtered through the input's relationship to the view: the
    input's rows the reader's rule is read over decide access, as the relations the rule reads do,
    and are read as they are now, under governance's own names."""
    rule = "region IN (SELECT r.region FROM fx.regions r WHERE r.manager = 'ann')"
    _, gov = _reader(rule)
    state = stored._state(MVStatus.FRESH, definition=stored.CALLED_ONLY)
    state.role_build_inputs["tables"].append(stored.registered_table(3, "region", "manager"))
    state.relationships = [stored.SUPPLIER_TO_VIEW]
    gov.all_columns[2] = [("id", "integer"), ("score", "double")]
    answered = stored._answered(stored.RANKED_STATEMENT, state, gov)
    tree = sqlglot.parse_one(answered, read="postgres")
    read = {t.name: t for t in tree.find_all(exp.Table) if t.name in ("suppliers", "regions")}
    assert set(read) == {"suppliers", "regions"}
    travel = Travel(default=_AT)
    for table in read.values():
        assert rule_own_relation(table), table.sql(dialect="postgres")
        assert travel.of(table) is None


def test_a_bare_column_of_the_row_inside_a_readers_rule_the_build_keeps_not_is_refused():
    """A bare name inside the rule's subquery that governance judges the row's is a column of the
    row; the build keeps only the columns it can tell are the row's without the model, so the
    read is refused by name, never answered by a name the statement around it gives."""
    state, gov = _reader("EXISTS (SELECT 1 FROM fx.regions AS _r1 WHERE _r1.region = raw_address)")
    with pytest.raises(PermissionError, match="stored without input raw_address"):
        stored._answered(stored.STATEMENT, state, gov)


def _rule_relations(sql: str) -> list[str]:
    """The reserved name of each relation a rule reads by one, in ``sql``. A stored view's read
    stands under its reference's name and reads the stored table under it too: one relation."""
    return [
        t.alias
        for t in sqlglot.parse_one(sql, read="postgres").find_all(exp.Table)
        if t.alias.startswith("_provisa_rule_")
    ]


_OF_ITS_OWN_VIEW = (
    "EXISTS (SELECT 1 FROM fx.clean_suppliers c "
    "WHERE c.id = suppliers.id AND suppliers.region = 'east')"
)
_OF_ANOTHER_TABLE = (
    "EXISTS (SELECT 1 FROM fx.regions r WHERE r.region = suppliers.region AND r.manager = 'ann')"
)
_THROUGH_THE_VIEW = "EXISTS (SELECT 1 FROM fx.clean_suppliers c WHERE c.id = other.id)"


def _rule_reading_the_view(rule: str, outer: str = _THROUGH_THE_VIEW):
    """:func:`_reader` under ``rule`` on ``suppliers``, whose row rule ``outer`` on ``fx.other``
    (table 4) reads the stored view."""
    state, gov = _reader(rule)
    state.role_build_inputs["tables"].append(stored.registered_table(4, "id", "x"))
    gov.table_map.update({"fx.other": 4, "other": 4})
    gov.all_columns[4] = [("id", "integer"), ("x", "varchar")]
    gov.rls_rules = {4: read_rule(outer), 1: read_rule(rule)}
    return state, gov


def _read(statement: str, state, gov) -> str:
    governed = apply_governance(statement, gov, session_vars={})
    return asyncio.run(read_stored_views(governed, state, gov))


def _rows(sql: str) -> list[tuple]:
    """``sql`` over supplier 1 of the east, which ann manages, and supplier 2 of the west."""
    with duckdb.connect() as con:
        con.execute("CREATE SCHEMA fx")
        con.execute("CREATE TABLE fx.other AS SELECT * FROM (VALUES (1, 'a'), (2, 'b')) t(id, x)")
        con.execute(
            "CREATE TABLE fx.regions AS "
            "SELECT * FROM (VALUES ('east', 'ann'), ('west', 'bob')) t(region, manager)"
        )
        con.execute(
            "CREATE TABLE fx.clean_suppliers AS SELECT * FROM (VALUES "
            "(1, 's', 'c', 'k', 1, 'east'), (2, 's', 'c', 'k', 2, 'west')) "
            't(id, street, city, country, "__rule_input_suppliers__id", '
            '"__rule_input_suppliers__region")'
        )
        return sorted(con.execute(sqlglot.transpile(sql, "postgres", "duckdb")[0]).fetchall())


@pytest.mark.parametrize("rule", [_OF_ITS_OWN_VIEW, _OF_ANOTHER_TABLE])
def test_a_stored_view_a_rule_reads_is_filtered_by_its_own_row(rule):
    """The reader's rule on the view's input is held inside the relation another rule reads the
    view as: each of its columns of the row is that stored row's, never one of the relation the
    inner rule reads."""
    state, gov = _rule_reading_the_view(rule)
    sql = _read("SELECT id FROM fx.other", state, gov)
    assert _rows(sql) == [(1,)], sql
    names = _rule_relations(sql)
    assert len(names) == 2
    assert len(set(names)) == 2, sql


@pytest.mark.parametrize("rule", [_OF_ITS_OWN_VIEW, _OF_ANOTHER_TABLE])
def test_every_stored_view_of_a_statement_is_filtered_under_names_of_its_own(rule):
    """A rule that reads the view twice, in a statement that reads it once more."""
    outer = f"{_THROUGH_THE_VIEW} AND id IN (SELECT v.id FROM fx.clean_suppliers v)"
    state, gov = _rule_reading_the_view(rule, outer)
    sql = _read("SELECT o.id FROM fx.other o JOIN fx.clean_suppliers s ON s.id = o.id", state, gov)
    assert _rows(sql) == [(1,)], sql
    names = _rule_relations(sql)
    assert len(names) == 5
    assert len(set(names)) == 5, sql


def test_a_view_filtered_through_a_relationship_inside_a_rule_has_names_of_its_own():
    """A code command view a rule reads: the input's rows it is filtered through, and the
    relations of the reader's rule on that input, each go by a name of their own."""
    rule = "region IN (SELECT r.region FROM fx.regions r WHERE r.manager = 'ann')"
    _, gov = _rule_reading_the_view(rule)
    state = stored._state(MVStatus.FRESH, definition=stored.CALLED_ONLY)
    state.relationships = [stored.SUPPLIER_TO_VIEW]
    gov.all_columns[2] = [("id", "integer"), ("score", "double")]
    sql = _read("SELECT id FROM fx.other", state, gov)
    names = _rule_relations(sql)
    assert len(names) == 3
    assert len(set(names)) == 3, sql


def test_a_relation_reserved_again_keeps_its_authors_name():
    from provisa.compiler.rls import own_relations_reserved, relation_said

    rule = read_rule("EXISTS (SELECT 1 FROM fx.regions r WHERE r.region = 'east')")
    taken = {"_provisa_rule_0"}
    again = own_relations_reserved(own_relations_reserved(rule), taken)
    (table,) = again.find_all(exp.Table)
    (column,) = again.find_all(exp.Column)
    assert (table.alias, column.table) == ("_provisa_rule_1", "_provisa_rule_1")
    assert relation_said(table) == "r"
    assert taken == {"_provisa_rule_0", "_provisa_rule_1"}


@pytest.mark.parametrize(
    "rule",
    ["Region = 'east'", "REGION = 'east'", "suppliers.Region = 'east'", "region = 'east'"],
)
def test_a_readers_rule_reads_its_kept_column_in_any_letter_case(rule):
    state, gov = _reader(rule)
    assert f"WHERE {stored.HELD} = 'east'" in stored._answered(stored.STATEMENT, state, gov)


def test_a_column_stored_in_mixed_case_is_kept_and_read_by_its_stored_name():
    from provisa.mv.transform_view_rules import kept_inputs, roles_rules, rule_input

    state, gov = _reader("region = 'east'")
    state.role_build_inputs["tables"][0] = stored.registered_table(1, "id", "raw_address", "Region")
    gov.all_columns[1] = [("id", "integer"), ("raw_address", "varchar"), ("Region", "varchar")]
    kept = kept_inputs(stored.DEFINITION, gov.table_map, roles_rules(state))
    assert kept == [("suppliers", 1, "Region")]
    state.federation_engine.columns = [*stored._OUTPUTS, rule_input("suppliers", "Region")]
    answered = stored._answered(stored.STATEMENT, state, gov)
    assert "\"__rule_input_suppliers__Region\" = 'east'" in answered


def test_roles_that_spell_a_column_differently_keep_it_once():
    from provisa.mv.transform_view_rules import kept_inputs, roles_rules

    state, gov = _reader("Region = 'east'")
    state.role_build_inputs["rls_rules"].append(
        {"role_id": "west_reader", "table_id": 1, "filter_expr": read_rule("REGION = 'west'")}
    )
    assert kept_inputs(stored.DEFINITION, gov.table_map, roles_rules(state)) == [
        ("suppliers", 1, "region")
    ]
