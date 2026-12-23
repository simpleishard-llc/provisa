# Copyright (c) 2026 Kenneth Stott
# Canary: 4e7a2c91-0b5d-4f38-a6e1-9d3c57b2e810
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Review 9 of fix/view-masks-follow-lineage (d3f24305cb): probes of the save-time refusal of a
call the build engine cannot express (``transform_view_rules.unexpressed_calls``,
``schema_common.check_view_calls``) and of the read of a stored view whose definition calls a
function (REQ-2131, amended 2026-12-22; REQ-2236; REQ-1318; REQ-2249).

Each probe asserts the behaviour the requirement states. The read fixture is review 3's:
emp(1){id, name, ssn, salary, region}, dept(3){id, emp_id integer, label}, the stored view
fx.v(2); the save fixture is test_mv_register_guard's (table ``o``)."""

# Requirements: REQ-2131, REQ-2236, REQ-1318, REQ-2249

from __future__ import annotations

import pytest

from provisa.mv.transform_view_rules import unexpressed_calls
from tests.unit.test_mv_register_guard import fake_state  # noqa: F401  (a fixture)
from tests.unit.test_view_masks_review3_probes import _gov, _read
from tests.unit.test_view_masks_review5_fixes import _reads

pytestmark = pytest.mark.unit

_VIEW = [("id", "integer"), ("ssn", "varchar")]


# --- 1: PostgreSQL's own syntax is no unknown call ---------------------------------------------------

_ORDINARY = {
    "searched CASE": "SELECT region, CASE WHEN amt > 0 THEN 1 ELSE 0 END AS x FROM o",
    "simple CASE": "SELECT region, CASE amt WHEN 1 THEN 'one' END AS x FROM o",
    "CASE in WHERE": "SELECT region FROM o WHERE CASE WHEN amt > 0 THEN true END",
    "GROUPING": "SELECT region, GROUPING(region) AS g FROM o GROUP BY ROLLUP (region)",
}


@pytest.mark.parametrize("form", list(_ORDINARY))
def test_postgresql_syntax_is_expressed_when_the_view_is_defined(fake_state, form):  # noqa: F811
    """A CASE expression and GROUPING() are PostgreSQL's grammar, which every build engine
    expresses: a view using them saves (REQ-2131: ordinary views still answer)."""
    from provisa.api.admin import schema_common

    assert unexpressed_calls(_ORDINARY[form], {}, {}) == []
    schema_common.check_view_calls("ordinary", _ORDINARY[form])


@pytest.mark.parametrize(
    "definition",
    [
        "SELECT d.id, CASE WHEN d.id > 0 THEN d.label END AS ssn FROM dept d",
        "SELECT d.id, CASE d.id WHEN 1 THEN d.label ELSE 'x' END AS ssn FROM dept d",
    ],
)
def test_a_case_expression_is_no_unknown_read(definition):
    """A CASE over dept's columns reads dept alone: it is no call of a function that may read
    any table, so a reader masked on emp.ssn only reads the stored rows, not a refusal."""
    assert _reads(definition) == ([], [])
    assert _read(definition, _VIEW, ("ssn",)) == {"id": '"v"."id"', "ssn": '"v"."ssn"'}


# --- 2: a code command is called as a relation, never as a value ------------------------------------

_COMMANDS = {"get_emp_ssn": {"name": "get_emp_ssn", "output_columns": [{"name": "ssn"}]}}


@pytest.mark.parametrize(
    "definition",
    [
        "SELECT region, get_emp_ssn(amt) AS x FROM o",
        "SELECT region FROM o WHERE get_emp_ssn(amt) = 'x'",
        "SELECT region, upper(get_emp_ssn(amt)) AS x FROM o",
    ],
)
def test_a_command_called_as_a_value_is_refused_when_the_view_is_defined(
    fake_state,  # noqa: F811
    definition,
):
    """REQ-2249: a code command's rows are read as a relation (FROM cmd(...)), the only place
    Provisa runs it; called as a value, the name is whatever function of that name the engine
    or the source it is pushed to holds, which may read any table. The build engine cannot
    express it (REQ-2131): the save is refused naming it, as any unknown name is."""
    from provisa.api.admin import schema_common

    assert unexpressed_calls(definition, {}, _COMMANDS) == ["get_emp_ssn"]
    fake_state.tracked_functions = dict(_COMMANDS)
    with pytest.raises(ValueError, match="get_emp_ssn"):
        schema_common.check_view_calls("by_value", definition)


def test_a_command_read_as_a_relation_still_saves(fake_state):  # noqa: F811
    """The call a command is made for -- a relation in FROM -- is not judged as a value."""
    definition = "SELECT t.ssn FROM get_emp_ssn('o') AS t"
    assert unexpressed_calls(definition, {}, _COMMANDS) == []


# --- 3: a polyfill is Provisa's own only by its own name ---------------------------------------------


@pytest.mark.parametrize(
    "call",
    [
        "fx.person_name(region, region, region, region)",
        '"FX".person_name(region, region, region, region)',
    ],
)
def test_a_schema_qualified_call_named_like_a_polyfill_is_refused(call):
    """REQ-2236: person_name is Provisa's own, expanded by the grid only by its name alone.
    fx.person_name is a function of schema fx, which may read any table, and the lowering
    writes it as fx.TRIM(...): no PostgreSQL function of its own (REQ-2131, THE NATIVE SQL IS
    ALWAYS CORRECTLY EXPRESSED). Refused naming it, as fx.upper(...) is."""
    definition = f"SELECT {call} AS x FROM o"
    assert unexpressed_calls(definition, {}, {}) != []


def test_a_polyfill_called_by_its_own_name_still_saves():
    assert unexpressed_calls("SELECT person_name(a, b, c, d) AS x FROM o", {}, {}) == []


def test_a_polyfill_a_view_saves_with_is_read_under_a_mask():
    """A view the save accepts for calling person_name -- whose form is PostgreSQL's own over its
    arguments -- is read by a reader masked on emp.ssn only (dept alone is read), not refused as
    a function no one can trace."""
    definition = "SELECT d.id, person_name(d.label, d.label, d.label, d.label) AS ssn FROM dept d"
    assert _read(definition, _VIEW, ("ssn",)) == {"id": '"v"."id"', "ssn": '"v"."ssn"'}


# --- 4: a name of PostgreSQL's is its own only for a signature it has --------------------------------


@pytest.mark.parametrize(
    "definition",
    [
        # pg_catalog has initcap(text) alone: a two-argument call is a user's overload.
        "SELECT d.id, initcap(d.label, d.label) AS ssn FROM dept d",
        # ... and no initcap(integer): d.emp_id is an integer, so the call resolves to a user's.
        "SELECT d.id, initcap(d.emp_id) AS ssn FROM dept d",
        # initcap has no zero-argument overload.
        "SELECT d.id, initcap() AS ssn FROM dept d",
    ],
)
def test_a_call_postgresql_has_no_overload_of_is_an_unknown_read(definition):
    """REQ-2131 (amended 2026-12-22, A USER OVERLOAD IS MATCHED BY ITS SIGNATURE; THE NATIVE SQL
    IS ALWAYS CORRECTLY EXPRESSED): a call is PostgreSQL's own only where it resolves, by name,
    arity and argument types, to a function of pg_catalog. One no overload of pg_catalog takes
    resolves to a user's function of that name, which may read emp.ssn: it is an unknown call,
    so a reader masked on emp.ssn is refused by name (V003), and the save refuses it."""
    from provisa.mv.transform_view_rules import ViewRelationUntraced, column_types

    assert _reads(definition)[1] != []
    # The save types d.emp_id by the registered columns, as check_view_calls does: with no
    # type given, an argument fits any overload (eval-test-fail: test-code, review9-fixes).
    assert unexpressed_calls(definition, {}, {}, column_types(_gov(_VIEW))) != []
    with pytest.raises(ViewRelationUntraced, match=r"\[V003\]"):
        _read(definition, _VIEW, ("ssn",))


# --- 5: metric() is known only as the reference REQ-1318 expands ------------------------------------


@pytest.mark.parametrize(
    "definition, named",
    [
        ("SELECT region, metric('no_such_metric') AS n FROM o GROUP BY region", "no_such_metric"),
        ("SELECT region, metric(amt) AS n FROM o GROUP BY region", "metric"),
    ],
)
def test_a_metric_call_no_metric_expands_is_refused_when_the_view_is_defined(
    fake_state,  # noqa: F811
    definition,
    named,
):
    """REQ-1318: metric('name') is replaced by a registered metric's governed expression; any
    other metric(...) -- an unknown name, an argument that is no string literal -- is expanded
    by nothing (``metric_expand.expand_metric_calls_in_sql`` refuses it when the model is next
    loaded). The build engine cannot express it, so the save refuses it, naming it."""
    from provisa.api.admin import schema_common

    fake_state.metrics = {}
    with pytest.raises(ValueError, match=named):
        schema_common.check_view_calls("metric_ref", definition)
