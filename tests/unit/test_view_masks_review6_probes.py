# Copyright (c) 2026 Kenneth Stott
# Canary: 7b4e2d90-1a6c-4f3e-8d25-c9e0f3a71b48
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Review 6 of fix/view-masks-follow-lineage (6d5c62e8b8): probes of whether a masked, hidden or
row-ruled column reaches an output of a stored view unmasked (REQ-2131, REQ-2249).

Each probe asserts the safe behaviour. The fixture is review 3's: emp(1){id, name, ssn, salary,
region}, dept(3){id, emp_id, label}, the stored view fx.v(2)."""

# Requirements: REQ-2131, REQ-2249

from __future__ import annotations

import pytest
from sqlglot import exp

from tests.unit.test_view_masks_review3_probes import _EMP, _gov, _lineage, _read, _state
from tests.unit.test_view_masks_review5_fixes import _PAIRUP, _reads

pytestmark = pytest.mark.unit

_VIEW = [("id", "integer"), ("ssn", "varchar")]


def _read_hidden(definition: str) -> dict[str, str]:
    """fx.v read by a role that sees every column of emp but ssn, with no mask and no row rule."""
    from provisa.mv.transform_view_rules import reader_rows

    gov = _gov(_VIEW)
    gov.visible_columns[1] = frozenset(c for c, _ in _EMP if c != "ssn")
    read = reader_rows(
        "fx.v", 2, exp.to_table("fx.v"), definition, gov, _state(), {}, {}, frozenset()
    )
    return {e.alias_or_name: e.this.sql(dialect="postgres") for e in read.expressions}


# --- 1: a user-defined operator is a call of a function that is none of PostgreSQL's -------------


@pytest.mark.parametrize(
    "definition",
    [
        "SELECT d.id, d.label OPERATOR(fx.===) 'x' AS ssn FROM dept d",
        "SELECT d.id, d.label AS ssn FROM dept d WHERE d.emp_id OPERATOR(fx.~~~) 1",
    ],
)
def test_a_user_defined_operator_is_an_unknown_call(definition):
    """``OPERATOR(fx.===)`` calls the function its CREATE OPERATOR names, a function of the
    engine's that may read any table (REQ-2131, amended 2026-12-22). The definition reads dept
    alone, so a reader masked only on emp.ssn is served the stored ssn as it is."""
    assert _reads(definition)[1] != []


def test_a_user_defined_operator_is_refused_when_the_read_narrows():
    try:
        items = _read(
            "SELECT d.id, d.label OPERATOR(fx.===) 'x' AS ssn FROM dept d", _VIEW, ("ssn",)
        )
    except PermissionError:
        return
    assert items["ssn"] != '"v"."ssn"'


# --- 2: a column hidden from the reader, read by a call or relation no one can trace -------------


@pytest.mark.parametrize(
    "definition",
    [
        "SELECT d.id, read_ssn(d.emp_id) AS ssn FROM dept d",
        "SELECT f.id, f.ssn FROM read_emp() AS f(id int, ssn text)",
        "SELECT f.id, f.ssn FROM dept d, LATERAL read_emp(d.emp_id) AS f(id int, ssn text)",
    ],
)
def test_a_hidden_column_read_by_an_unknown_call_or_relation_is_refused(definition):
    """A base table's hidden column is refused by the V-rules only where the definition names it.
    A function of the engine's, called or read as a relation, may read emp.ssn by no name the
    V-rules see; the reader sees all of emp but ssn, with no mask or rule, so _narrows (which
    counts a base table's visibility for no table) serves the stored ssn as it is."""
    try:
        items = _read_hidden(definition)
    except PermissionError:
        return
    assert items["ssn"] != '"v"."ssn"'


# --- 3: a bitemporal view's history, read past the narrowing of an unknown call or relation ------


@pytest.mark.parametrize(
    "definition",
    [
        "SELECT d.id, read_ssn(d.emp_id) AS ssn FROM dept d",
        "SELECT f.id, f.ssn FROM read_emp() AS f(id int, ssn text)",
    ],
)
def test_a_bitemporal_views_unknown_reads_narrow_by_any_rule(definition):
    """view_read._narrows_history decides whether a bitemporal view's kept history is read under
    the reader's rules (reader_rows) or served as kept. It counts only tables_read, so a call or
    relation that is no registered table never narrows: a reader masked on emp.ssn is served the
    kept history without reader_rows, whose unknown-read check would refuse it."""
    from provisa.mv.view_read import _narrows_history

    gov = _gov(_VIEW, ("ssn",))
    assert _narrows_history("fx.v", {"fx.v": definition}, gov, {})


# --- 4: the relationship-key exemption is given to any command output under the key's name -------


def test_the_key_exemption_holds_only_for_the_commands_key_output():
    """``c.score`` is computed from every column of emp, ssn among them. Stored under the view's
    relationship column emp_id, it is taken for the key and derived from emp.id alone, so a reader
    masked on emp.ssn reads it in clear."""
    from provisa.mv.transform_view_rules import reader_rows

    state = _state()
    state.relationships = [
        {
            "source_table_id": 1,
            "source_column": "id",
            "target_table_id": 2,
            "target_column": "emp_id",
        }
    ]
    gov = _gov([("emp_id", "integer"), ("score", "double")], ("ssn",))
    definition = "SELECT c.score AS emp_id, c.emp_id AS score FROM pairup('fx.emp') AS c"
    try:
        read = reader_rows(
            "fx.v",
            2,
            exp.to_table("fx.v"),
            definition,
            gov,
            state,
            {},
            {"pairup": _PAIRUP},
            frozenset(),
        )
    except PermissionError:
        return
    items = {e.alias_or_name: e.this.sql(dialect="postgres") for e in read.expressions}
    assert items["emp_id"] != '"v"."emp_id"'


# --- 5: a cast to a type of the engine's ----------------------------------------------------------


def test_a_cast_to_a_schema_qualified_type_is_an_unknown_call():
    """A cast to a type no one registered runs that type's cast or input function, or its
    domain's CHECK, which may call a function of the engine's."""
    assert _reads("SELECT d.id, d.label::fx.mytype AS ssn FROM dept d")[1] != []


# --- green: json_table and xmltable are refused when the read narrows -----------------------------


@pytest.mark.parametrize(
    "definition",
    [
        "SELECT d.id, j.ssn FROM dept d, JSON_TABLE(d.label, '$' COLUMNS (ssn text PATH '$.a')) AS j",
        "SELECT d.id, x.ssn FROM dept d, XMLTABLE('/r' PASSING d.label COLUMNS ssn text PATH 'a') AS x",
    ],
)
def test_json_table_and_xmltable_are_refused_when_the_read_narrows(definition):
    from provisa.mv.transform_view_rules import ViewOutputUntraced, reader_rows
    from provisa.security.masking import MaskingRule, MaskType

    gov = _gov(_VIEW)
    gov.masking_rules[(3, "label")] = (MaskingRule(MaskType.constant, value="***"), "varchar")
    with pytest.raises(ViewOutputUntraced):
        reader_rows("fx.v", 2, exp.to_table("fx.v"), definition, gov, _state(), {}, {}, None)


# --- green: calls outside the select list, views below, grouping sets, chained windows -----------


@pytest.mark.parametrize(
    "definition",
    [
        "SELECT d.id FROM dept d ORDER BY read_ssn(d.emp_id)",
        "SELECT d.id FROM dept d GROUP BY d.id, read_ssn(d.emp_id)",
        "SELECT DISTINCT ON (read_ssn(d.emp_id)) d.id FROM dept d",
        "SELECT d.id FROM dept d JOIN emp e ON read_ssn(e.id) = d.label",
        "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT read_n(n) FROM r) SELECT n AS id FROM r",
        "SELECT d.id FROM dept d WHERE EXISTS (SELECT 1 FROM emp e WHERE fx.f(e.ssn))",
    ],
)
def test_an_unknown_call_anywhere_is_named(definition):
    assert _reads(definition)[1] != []


def test_an_unknown_call_in_a_view_below_is_refused_when_the_read_narrows():
    from provisa.mv.transform_view_rules import ViewRelationUntraced, reader_rows

    gov = _gov(_VIEW, ("ssn",))
    gov.table_map.update({"fx.w": 4, "w": 4})
    gov.all_columns[4] = [("id", "integer"), ("s", "varchar")]
    views = {"fx.w": "SELECT d.id, read_ssn(d.emp_id) AS s FROM dept d"}
    state = _state()
    state.role_build_inputs["tables"].append({"id": 4, "source_id": "fx", "domain_id": "fx"})
    with pytest.raises(ViewRelationUntraced, match="read_ssn"):
        reader_rows(
            "fx.v",
            2,
            exp.to_table("fx.v"),
            "SELECT w.id, w.s AS ssn FROM fx.w w",
            gov,
            state,
            views,
            {},
            None,
        )


@pytest.mark.parametrize(
    "grouping", ["ROLLUP (region, ssn)", "CUBE (region, ssn)", "GROUPING SETS ((region, ssn))"]
)
def test_grouping_sets_choose_rows(grouping):
    assert (1, "ssn") in _lineage(f"SELECT region, count(*) AS n FROM emp GROUP BY {grouping}")["n"]


def test_a_chained_window_reads_its_base_window():
    traced = _lineage(
        "SELECT id, rank() OVER (w2 ROWS UNBOUNDED PRECEDING) AS r FROM emp "
        "WINDOW w1 AS (PARTITION BY ssn), w2 AS (w1 ORDER BY id)"
    )
    assert (1, "ssn") in traced["r"]


def test_a_set_returning_call_in_order_by_chooses_rows():
    assert (1, "ssn") in _lineage("SELECT d.id FROM dept d, emp e ORDER BY myf(e.ssn)")["id"]
