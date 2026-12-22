# Copyright (c) 2026 Kenneth Stott
# Canary: 3e7b9c41-0d52-4a8f-9b16-c2f4e8a07d39
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Review 5 of fix/view-masks-follow-lineage (d11ed01a2f): probes of whether a masked column
reaches an output of a stored view unmasked (REQ-2131, REQ-2249).

Each probe asserts the safe behaviour. The fixture is review 3's: emp(1){id, name, ssn, salary,
region}, dept(3){id, emp_id, label}, the stored view fx.v(2); a reader has a constant mask on an
emp column."""

# Requirements: REQ-2131, REQ-2249

from __future__ import annotations

import pytest

from tests.unit.test_view_masks_review3_probes import _lineage, _read

pytestmark = pytest.mark.unit

_VIEW = [("id", "integer"), ("ssn", "varchar")]


# --- a function of the engine's read through LATERAL is an unregistered relation -------------------


@pytest.mark.parametrize(
    "definition",
    [
        "SELECT f.id, f.ssn FROM dept d, LATERAL read_emp(d.emp_id) AS f(id int, ssn text)",
        "SELECT f.id, f.ssn FROM LATERAL read_emp() AS f(id int, ssn text)",
        "SELECT d.id, f.ssn FROM dept d JOIN LATERAL fx.read_emp(d.emp_id) AS f(id int, ssn text)"
        " ON true",
        "SELECT d.id, f.ssn FROM dept d CROSS JOIN LATERAL read_emp(d.emp_id) AS f(id int, ssn text)",
    ],
)
def test_a_function_read_through_lateral_narrows_by_any_rule(definition):
    """``FROM read_emp() AS f(...)`` is refused (review 4, finding 4); with LATERAL the same call
    is neither named as unknown by table_reads nor refused by the lineage, so a reader with a mask
    on emp.ssn is served the stored ssn as it is."""
    try:
        items = _read(definition, _VIEW, ("ssn",))
    except PermissionError:
        return
    assert items["ssn"] != '"v"."ssn"'


# --- a function of the engine's called in a select list -------------------------------------------


def test_a_user_function_in_a_select_list_narrows_by_any_rule():
    """``read_ssn(d.emp_id)`` is none of PostgreSQL's functions: like a function read as a
    relation, it may read any table. The definition reads dept alone, so a reader masked on
    emp.ssn is served ``s`` as stored."""
    try:
        items = _read(
            "SELECT d.id, read_ssn(d.emp_id) AS s FROM dept d",
            [("id", "integer"), ("s", "varchar")],
            ("ssn",),
        )
    except PermissionError:
        return
    assert items["s"] != '"v"."s"'


# --- a call sqlglot builds with no name written, or as no function ---------------------------------


@pytest.mark.parametrize(
    "call",
    ["if(ssn, 1, 2)", "connect_by_root(ssn)", "glob(ssn, 'x')"],
)
def test_a_call_postgresql_lacks_is_taken_to_return_a_set_whatever_node_sqlglot_builds(call):
    """PostgreSQL has no if, connect_by_root or glob: in a view each is a user-defined function,
    which may return a set. sqlglot builds If and ConnectByRoot with no position of the name
    written (so _postgres_own judges them by node type, and neither type is in
    _other_dialects_calls), and Glob as no Func at all (so rows() never looks at it)."""
    assert (1, "ssn") in _lineage(f"SELECT id, {call} AS p FROM emp")["id"]


# --- the name as written survives text before it that is not ASCII (green) -------------------------


def test_a_written_name_is_read_at_its_place_after_text_that_is_not_ascii():
    traced = _lineage(
        "SELECT 'ééé' AS a, upper(ssn) AS u, myfunc(label) AS m, d.id FROM emp, dept d"
    )
    assert (3, "label") in traced["id"]  # myfunc: taken to return a set
    assert (1, "ssn") not in traced["id"]  # upper: one of PostgreSQL's scalar functions
