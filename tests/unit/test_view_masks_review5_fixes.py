# Copyright (c) 2026 Kenneth Stott
# Canary: 8a1d4c27-6e3f-4b95-a0d8-2f7c9e1b5a64
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The fixes for review 5 of the stored view's lineage (REQ-2131, REQ-2249), each beside the
probe it answers (tests/unit/test_view_masks_review5_probes.py): a function read through LATERAL,
a call sqlglot builds with no name written or as no function, a call that is none of
PostgreSQL's nor a registered transform, and a code command output's token kept by its call's
place in a tree held for the whole trace."""

# Requirements: REQ-2131, REQ-2249

from __future__ import annotations

import pytest

from tests.unit.test_view_masks_review3_probes import _DEPT, _EMP, _gov, _lineage, _read

pytestmark = pytest.mark.unit

_TABLES = {"fx.emp": 1, "emp": 1, "fx.v": 2, "v": 2, "fx.dept": 3, "dept": 3}


def _reads(definition: str, transforms: tuple[str, ...] = ()) -> tuple[list[str], list[str]]:
    """The relations and the calls ``definition`` reads that are no registered table, view or
    command, nor PostgreSQL's own (nor, for a call, a registered transform), each call's
    arguments typed by the fixture's columns, as ``reader_rows`` types them."""
    from provisa.mv.transform_view_rules import column_types, table_reads

    unknown: list[str] = []
    calls: list[str] = []
    table_reads(
        definition,
        _TABLES,
        {},
        {},
        unknown=unknown,
        transforms=transforms,
        calls=calls,
        columns=column_types(_gov([])),
    )
    return unknown, calls


# --- 1: a function read through LATERAL ------------------------------------------------------------


@pytest.mark.parametrize(
    "definition",
    [
        "SELECT f.id FROM dept d, LATERAL read_emp(d.emp_id) AS f(id int, ssn text)",
        "SELECT f.id FROM LATERAL read_emp() AS f(id int, ssn text)",
        "SELECT d.id FROM dept d JOIN LATERAL fx.read_emp(d.emp_id) AS f(id int, ssn text) ON true",
        "SELECT d.id FROM dept d CROSS JOIN LATERAL read_emp(d.emp_id) AS f(id int, ssn text)",
    ],
)
def test_a_function_read_through_lateral_is_an_unknown_relation(definition):
    from provisa.mv.transform_view_rules import ViewOutputUntraced

    assert _reads(definition)[0] == ["f"]
    with pytest.raises(ViewOutputUntraced, match="read_emp"):
        _lineage(definition)


@pytest.mark.parametrize(
    "definition",
    [
        "SELECT d.id, g FROM dept d, LATERAL generate_series(1, d.emp_id) AS g",
        "SELECT d.id, u FROM dept d CROSS JOIN LATERAL unnest(ARRAY[d.emp_id]) AS u",
        "SELECT d.id, g FROM dept d, LATERAL pg_catalog.generate_series(1, d.emp_id) AS g",
    ],
)
def test_a_function_of_postgresqls_read_through_lateral_is_traced(definition):
    assert _reads(definition) == ([], [])
    assert (3, "emp_id") in _lineage(definition)["id"]


# --- 2: a call sqlglot builds with no name written, or as no function ------------------------------


@pytest.mark.parametrize("call", ["if(ssn, 1, 2)", "connect_by_root(ssn)", "glob(ssn, 'x')"])
def test_a_call_postgresql_lacks_is_none_of_its_own_whatever_node_sqlglot_builds(call):
    assert _reads(f"SELECT id, {call} AS p FROM emp")[1] == [call.split("(")[0]]


@pytest.mark.parametrize(
    "call",
    [
        "ssn LIKE 'x'",
        "like(ssn, 'x')",
        "mod(salary, 2)",
        "salary % 2",
        "ssn ~ 'x'",
        "CAST(ssn AS int)",
        "EXTRACT(year FROM now())",
        "position('a' IN ssn)",
        "current_date",
        "ARRAY(SELECT 1)",
        "ROW(1, 2)",
    ],
)
def test_postgresqls_own_calls_and_syntax_return_one_row(call):
    """None of these is a set-returning call or an unknown read: the row is chosen by none."""
    assert _reads(f"SELECT id, {call} AS p FROM emp") == ([], [])
    assert (1, "ssn") not in _lineage(f"SELECT id, {call} AS p FROM emp")["id"]


# --- 3: a call that is none of PostgreSQL's nor a registered transform ------------------------------


@pytest.mark.parametrize(
    "definition, named",
    [
        ("SELECT d.id, read_ssn(d.emp_id) AS s FROM dept d", ["read_ssn"]),
        ("SELECT d.id, fx.upper(d.label) AS s FROM dept d", ["upper"]),
        ("SELECT d.id FROM dept d WHERE read_ssn(d.emp_id) = 'x'", ["read_ssn"]),
        ("SELECT d.id, pg_catalog.upper(d.label) AS s FROM dept d", []),
        ("SELECT d.id, upper(d.label) AS s FROM dept d", []),
    ],
)
def test_a_call_none_of_postgresqls_is_an_unknown_read(definition, named):
    assert _reads(definition)[1] == named


def test_a_registered_transforms_call_is_no_unknown_read():
    assert _reads("SELECT d.id, enrich(d.label) FROM dept d", ("enrich",))[1] == []
    assert _reads("SELECT d.id, other.enrich(d.label) FROM dept d", ("enrich",))[1] == ["enrich"]


def test_a_command_read_as_a_relation_is_no_unknown_call():
    from provisa.mv.transform_view_rules import table_reads

    calls: list[str] = []
    command = {"arguments": [{"name": "t", "arg_kind": "table_ref"}], "output_columns": []}
    table_reads(
        "SELECT c.x FROM pairup('fx.emp') AS c", _TABLES, {}, {"pairup": command}, calls=calls
    )
    assert calls == []


def test_a_user_function_in_a_select_list_is_refused_when_the_read_narrows():
    from provisa.mv.transform_view_rules import ViewOutputUntraced

    definition = "SELECT d.id, read_ssn(d.emp_id) AS s FROM dept d"
    with pytest.raises(ViewOutputUntraced, match="read_ssn"):
        _read(definition, [("id", "integer"), ("s", "varchar")], ("ssn",))


def test_a_user_function_is_read_as_stored_when_the_reader_has_no_rule():
    definition = "SELECT d.id, read_ssn(d.emp_id) AS s FROM dept d"
    assert _read(definition, [("id", "integer"), ("s", "varchar")])["s"] == '"v"."s"'


# --- 4: a command output's token, by its call's place in a tree held for the trace ------------------


_PAIRUP = {
    "name": "pairup",
    "impl_kind": "code_command",
    "kind": "query",
    "arguments": [{"name": "t", "arg_kind": "table_ref"}],
    "output_columns": [{"name": "emp_id", "type": "integer"}, {"name": "score", "type": "double"}],
}


def test_each_command_calls_token_is_its_own_in_views_below():
    """Two views below call the command at the same place of their definitions, each given
    another table: each output is computed from its own call's table."""
    from provisa.mv.transform_view_rules import _traced

    views = {
        "fx.a": "SELECT c.score FROM pairup('fx.emp') AS c",
        "fx.b": "SELECT c.score FROM pairup('fx.dept') AS c",
    }
    gov = _gov([])
    lineage, outputs = _traced(
        "fx.v",
        "SELECT a.score AS sa, b.score AS sb FROM fx.a a, fx.b b",
        gov,
        views,
        {},
        {"pairup": _PAIRUP},
    )
    found = {name: lineage.expand(lin) for name, lin in outputs}
    assert {c for t, c in found["sa"] if t == 1} == {c for c, _ in _EMP}
    assert all(t != 3 for t, _ in found["sa"])
    assert {c for t, c in found["sb"] if t == 3} == {c for c, _ in _DEPT}
    assert all(t != 1 for t, _ in found["sb"])
    # Each key names a tree the trace holds, and the call's path in it: no two calls share one.
    for tree, path, _ in lineage.token_of:
        node = lineage.trees[tree]
        for key, index in path:
            node = node.args[key] if index is None else node.args[key][index]
        assert node.this.name == "pairup"
