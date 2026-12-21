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

import pytest
import sqlglot
from sqlglot import exp

from provisa.compiler.rls import read_rule, rule_own_relation
from provisa.mv.models import MVStatus
from provisa.mv.time_travel import Travel
from tests.unit import test_transform_view_read as stored

pytestmark = pytest.mark.unit

_AT = "2026-10-04T23:00:00"


def _reader(rule: str):
    """The stored view, built under ``rule`` on its input ``suppliers``, and its reader under it;
    the rule reads ``fx.regions`` (table 3)."""
    state = stored._state(MVStatus.FRESH, {1: read_rule(rule)})
    state.role_build_inputs["tables"].append({"id": 3, "source_id": "fx", "domain_id": "fx"})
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
    state.role_build_inputs["tables"].append({"id": 3, "source_id": "fx", "domain_id": "fx"})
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
