# Copyright (c) 2026 Kenneth Stott
# Canary: 6a3195a7-1925-4dc4-9865-122f0ee5d23d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The fixes of review 6 of fix/view-masks-follow-lineage, beside its probes
(test_view_masks_review6_probes.py): what each fix leaves served as stored, and the names its
refusals give (REQ-2131, REQ-2249)."""

# Requirements: REQ-2131, REQ-2249

from __future__ import annotations

import pytest
from sqlglot import exp

from tests.unit.test_view_masks_review3_probes import _EMP, _gov, _state
from tests.unit.test_view_masks_review5_fixes import _PAIRUP, _reads

pytestmark = pytest.mark.unit

_VIEW = [("id", "integer"), ("ssn", "varchar")]


def _items(definition: str, gov) -> dict[str, str]:
    from provisa.mv.transform_view_rules import reader_rows

    read = reader_rows(
        "fx.v", 2, exp.to_table("fx.v"), definition, gov, _state(), {}, {}, frozenset()
    )
    return {e.alias_or_name: e.this.sql(dialect="postgres") for e in read.expressions}


def test_pg_catalogs_operators_and_types_are_no_unknown_call():
    """Only an operator or a type qualified by a schema other than pg_catalog is the engine's."""
    definition = (
        "SELECT d.id, d.label OPERATOR(pg_catalog.||) 'x' AS ssn, d.label::pg_catalog.text AS t, "
        "d.emp_id::int AS n FROM dept d WHERE d.emp_id OPERATOR(pg_catalog.=) 1"
    )
    assert _reads(definition)[1] == []


def test_an_unknown_operator_and_cast_are_named_as_written():
    calls = _reads("SELECT d.label OPERATOR(fx.===) 'x' AS a, d.label::fx.mytype AS b FROM dept d")[
        1
    ]
    assert sorted(calls) == ["CAST AS fx.mytype", "OPERATOR(fx.===)"]


def test_a_hidden_column_narrows_no_read_it_knows():
    """A column of emp hidden from the reader narrows only an unknown read: a definition reading
    dept alone is served as stored."""
    gov = _gov(_VIEW)
    gov.visible_columns[1] = frozenset(c for c, _ in _EMP if c != "ssn")
    assert _items("SELECT d.id, d.label AS ssn FROM dept d", gov)["ssn"] == '"v"."ssn"'


def test_a_bitemporal_view_reading_no_unknown_narrows_by_its_tables_only():
    from provisa.mv.view_read import _narrows_history

    gov = _gov(_VIEW, ("ssn",))
    definition = "SELECT d.id, d.label AS ssn FROM dept d"
    assert not _narrows_history("fx.v", {"fx.v": definition}, gov, {})


def test_the_key_exemption_holds_for_the_commands_key_output():
    """The command's own emp_id output, stored as the relationship's view column, is derived from
    emp.id alone; its other output is computed from every column of emp."""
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
    read = reader_rows(
        "fx.v",
        2,
        exp.to_table("fx.v"),
        "SELECT c.emp_id, c.score FROM pairup('fx.emp') AS c",
        gov,
        state,
        {},
        {"pairup": _PAIRUP},
        frozenset(),
    )
    items = {e.alias_or_name: e.this.sql(dialect="postgres") for e in read.expressions}
    assert items["emp_id"] == '"v"."emp_id"'
    assert items["score"] != '"v"."score"'


@pytest.mark.parametrize(
    ("definition", "name"),
    [
        (
            "SELECT d.id, j.ssn FROM dept d, "
            "JSON_TABLE(d.label, '$' COLUMNS (ssn text PATH '$.a')) AS j",
            "json_table",
        ),
        (
            "SELECT d.id, x.ssn FROM dept d, "
            "XMLTABLE('/r' PASSING d.label COLUMNS ssn text PATH 'a') AS x",
            "xmltable",
        ),
    ],
)
def test_json_table_and_xmltable_are_refused_by_the_name_written(definition, name):
    from provisa.mv.transform_view_rules import ViewOutputUntraced
    from provisa.security.masking import MaskingRule, MaskType

    gov = _gov(_VIEW)
    gov.masking_rules[(3, "label")] = (MaskingRule(MaskType.constant, value="***"), "varchar")
    with pytest.raises(ViewOutputUntraced, match=rf"\b{name}\b"):
        _items(definition, gov)


def test_json_table_is_postgres_own_and_narrows_by_the_tables_it_reads():
    """PostgreSQL 17's json_table reads only its argument: a reader masked on emp alone reads a
    view over dept as stored."""
    gov = _gov(_VIEW, ("ssn",))
    definition = "SELECT d.id, j.ssn FROM dept d, JSON_TABLE(d.label, '$' COLUMNS (ssn text PATH '$.a')) AS j"
    assert _reads(definition) == ([], [])
    assert _items(definition, gov)["ssn"] == '"v"."ssn"'
