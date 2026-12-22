# Copyright (c) 2026 Kenneth Stott
# Canary: 7b3e9d20-4c1a-4f85-a6e2-1d90c5f3b847
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The fixes for review 3 of the stored view's lineage (REQ-2131, REQ-2249), each beside the
probe it answers (tests/unit/test_view_masks_review3_probes.py): a set operation that compares
rows, a set-returning call in the select list, a window or a row bound under a row rule, a plain
DISTINCT, an ordered nested query, and a schema-qualified call's name."""

# Requirements: REQ-2131, REQ-2249

from __future__ import annotations

import pytest

from tests.unit.test_view_masks_review3_probes import _EAST, _lineage, _read

pytestmark = pytest.mark.unit


# --- a set operation that compares rows -----------------------------------------------------------


@pytest.mark.parametrize("operation", ["INTERSECT ALL", "EXCEPT ALL"])
def test_a_set_operation_with_all_that_compares_rows_reaches_every_output(operation):
    """INTERSECT ALL and EXCEPT ALL still match rows by every column of both sides."""
    definition = f"SELECT d.id, d.label FROM dept d {operation} SELECT x.id, x.ssn FROM emp x"
    assert (1, "ssn") in _lineage(definition)["id"]


def test_union_all_compares_no_rows_and_merges_by_position_only():
    lineage = _lineage("SELECT d.id, d.label FROM dept d UNION ALL SELECT x.id, x.ssn FROM emp x")
    assert lineage["id"] == {(3, "id"), (1, "id")}


# --- a set-returning call in the select list ------------------------------------------------------


@pytest.mark.parametrize(
    "item",
    [
        "unnest(string_to_array(ssn, '-')) AS part",
        "jsonb_array_elements(to_jsonb(ssn)) AS part",
        "pg_catalog.generate_series(1, length(ssn)) AS part",
    ],
)
def test_a_set_returning_call_in_the_select_list_chooses_every_outputs_rows(item):
    assert (1, "ssn") in _lineage(f"SELECT id, {item} FROM emp")["id"]


def test_a_scalar_call_in_the_select_list_chooses_no_rows():
    assert _lineage("SELECT id, upper(ssn) AS u FROM emp")["id"] == {(1, "id")}


# --- a row rule over a window or a row bound ------------------------------------------------------


@pytest.mark.parametrize(
    "definition, columns",
    [
        (
            "SELECT id, percent_rank() OVER (ORDER BY salary) AS pr FROM emp",
            [("id", "integer"), ("pr", "double")],
        ),
        (
            "SELECT id, row_number() OVER (PARTITION BY name) AS rn FROM emp",
            [("id", "integer"), ("rn", "bigint")],
        ),
        ("SELECT id FROM emp ORDER BY salary FETCH FIRST 3 ROWS ONLY", [("id", "integer")]),
        ("SELECT id FROM emp LIMIT 3", [("id", "integer")]),
    ],
)
def test_a_row_rule_over_a_window_or_a_bound_is_refused(definition, columns):
    with pytest.raises(PermissionError, match="cannot filter view"):
        _read(definition, columns, rule=_EAST)


@pytest.mark.parametrize(
    "definition",
    ["SELECT id, name FROM emp", "SELECT id, name FROM emp ORDER BY salary"],
)
def test_a_row_rule_over_a_projection_is_still_read(definition):
    items = _read(definition, [("id", "integer"), ("name", "varchar")], rule=_EAST)
    assert items == {"id": '"v"."id"', "name": '"v"."name"'}


# --- a plain DISTINCT ------------------------------------------------------------------------------


def test_a_plain_distinct_folds_every_output_into_every_other():
    lineage = _lineage("SELECT DISTINCT name, salary FROM emp")
    assert lineage["name"] == lineage["salary"] == {(1, "name"), (1, "salary")}


# --- an ordered nested query -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "definition",
    [
        "WITH o AS (SELECT id FROM emp ORDER BY ssn) SELECT row_number() OVER () AS rk FROM o",
        "SELECT rk FROM (SELECT row_number() OVER () AS rk FROM "
        "(SELECT id FROM emp ORDER BY ssn) AS a) AS b",
    ],
)
def test_the_order_of_a_cte_or_a_nested_derived_table_reaches_its_reader(definition):
    assert (1, "ssn") in _lineage(definition)["rk"]


def test_the_definitions_own_order_reaches_every_output():
    """Review 4: a build lands its rows in the definition's own order, which a read of the stored
    table with no order of its own is given (tests/unit/test_view_masks_review4_probes.py)."""
    assert _lineage("SELECT id FROM emp ORDER BY ssn")["id"] == {(1, "id"), (1, "ssn")}


def test_the_definitions_own_order_reaches_a_window_with_no_order_of_its_own():
    """PostgreSQL sorts the rows of ``row_number() OVER ()`` by the query's ORDER BY."""
    lineage = _lineage("SELECT id, row_number() OVER () AS rk FROM emp ORDER BY ssn")
    assert (1, "ssn") in lineage["rk"]


# --- a schema-qualified call's name ----------------------------------------------------------------


def test_a_schema_qualified_call_is_named_by_its_function():
    assert set(_lineage("SELECT pg_catalog.lower(name), pg_catalog.length(ssn) FROM emp")) == {
        "lower",
        "length",
    }


# --- a function the parser does not know ----------------------------------------------------------

_MASKED_ITEMS = [("id", "integer"), ("part", "varchar")]


@pytest.mark.parametrize(
    "item",
    [
        "explode_ssn(ssn) AS part",
        "util.explode_ssn(ssn) AS part",
        '"Upper"(ssn) AS part',
    ],
)
def test_a_function_not_known_as_a_scalar_built_in_chooses_every_outputs_rows(item):
    """A user-defined function may return a set: called in the select list, its arguments choose
    the rows of every output. It may also read any table, so a reader with ssn masked is refused
    (review 5, lead decision: fail closed)."""
    from provisa.mv.transform_view_rules import ViewRelationUntraced

    assert (1, "ssn") in _lineage(f"SELECT id, {item} FROM emp")["id"]
    with pytest.raises(ViewRelationUntraced):
        _read(f"SELECT id, {item} FROM emp", _MASKED_ITEMS, ("ssn",))


def test_a_known_scalar_built_in_chooses_no_rows():
    columns = [("id", "integer"), ("u", "varchar"), ("c", "varchar")]
    definition = "SELECT id, upper(ssn) AS u, coalesce(name, ssn) AS c FROM emp"
    items = _read(definition, columns, ("ssn",))
    assert items["id"] == '"v"."id"'
    assert items["u"] != '"v"."u"'
    assert items["c"] != '"v"."c"'
